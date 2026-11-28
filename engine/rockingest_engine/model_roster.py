"""Cold-start assumptions and release order, separate from measured quality.

Provider catalog metadata wins. The documented family/version grammars below
are a registry fallback, not a benchmark or an alphabetical model ranking.
Sources: https://developers.openai.com/api/docs/models
https://platform.claude.com/docs/en/about-claude/models/overview
"""
import re
from datetime import datetime, timezone

VERSION='task-roster-2026-11-28'
PROFILES=('routine','reasoning')
ROUTINE_KINDS=frozenset(('categorize_source','climb_photo_check','format_interpretation'))


def task_profile(request):
    return 'routine' if request.get('unit_kind') in ROUTINE_KINDS else 'reasoning'


def metadata(provider, model, entry=None):
    entry=entry or {}
    family=None;generation=None;model_class=None
    identifier=re.sub(r'-(preview|experimental|exp)(?:-.*)?$','',model)
    if provider=='openai':
        match=re.fullmatch(r'gpt-(\d+)(?:\.(\d+))?-(astra|sol|terra|luna)(?:-\d{4}-\d{2}-\d{2})?',identifier)
        if match:
            family=match[3];generation=[int(match[1]),int(match[2] or 0)]
            model_class='rapid' if family=='luna' else 'reasoning'
    elif provider=='anthropic':
        match=re.fullmatch(r'claude-(fable|opus|sonnet|haiku)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?',identifier)
        if match:
            family=match[1];generation=[int(match[2]),int(match[3] or 0)]
            model_class='rapid' if family=='haiku' else 'reasoning'
    channel=entry.get('releaseChannel')
    if channel not in ('stable','preview'):
        channel='preview' if re.search(r'(^|[-_.])(preview|experimental|exp)([-_.]|$)',model) else 'stable' if family else 'unknown'
    return {'family':entry.get('family') or family,'generation':entry.get('generation') or generation,
        'modelClass':entry.get('modelClass') or model_class or 'unknown','releaseChannel':channel,
        'releasedAt':entry.get('releasedAt'), 'firstSeenAt':entry.get('firstSeenAt'),
        'provenance':'provider_catalog' if entry.get('generation') else VERSION if family else 'unclassified'}


def entries(configuration):
    result={}
    for account in configuration.get('connections',[]):
        for entry in (account.get('capabilities') or {}).get('modelCatalog',{}).get('entries',[]):
            result[(account['provider'],entry['model'])]=entry
    return result


def suitable(choice, profile, catalog=None):
    meta=metadata(choice['provider'],choice['model'],(catalog or {}).get((choice['provider'],choice['model'])))
    # Unknown models can be commissioned, but cannot enter a semantic task
    # before their declared class is known. Explicit legacy routes are retained
    # by the caller until a suitable commissioned replacement exists.
    return meta['modelClass']==('rapid' if profile=='routine' else 'reasoning')


def experiment_order(choices, configuration, profile, *, provider_turns=None):
    catalog=entries(configuration);provider_turns=provider_turns or {}
    described=[(choice,metadata(choice['provider'],choice['model'],catalog.get((choice['provider'],choice['model'])))) for choice in choices]
    newest={}
    universe=described+[(dict(provider=provider,model=model),metadata(provider,model,entry))
                        for (provider,model),entry in catalog.items()]
    for choice,meta in universe:
        if meta['family'] and meta['generation']:
            key=(choice['provider'],meta['family'],meta['releaseChannel'])
            newest[key]=max(newest.get(key,()),tuple(meta['generation']))
    def order(item):
        choice,meta=item
        generation=tuple(meta['generation'] or ())
        current=bool(generation and generation==newest.get((choice['provider'],meta['family'],meta['releaseChannel'])))
        stage=(0 if meta['releaseChannel']=='stable' else 1) if current else 2 if not generation else 3
        return (stage,provider_turns.get(choice['provider'],0),choice['provider'],tuple(-n for n in generation),choice['model'])
    return [choice for choice,meta in sorted(described,key=order)
            if profile is None or suitable(choice,profile,catalog)]


def enrich_catalog(provider, catalog, previous=None):
    old={entry['model']:entry for entry in (previous or {}).get('entries',[])}
    now=datetime.now(timezone.utc).isoformat()
    for entry in catalog['entries']:
        known=old.get(entry['model'],{})
        entry['firstSeenAt']=known.get('firstSeenAt') or now
        entry.update(metadata(provider,entry['model'],entry))
    return catalog

"""Reuse source-grounded native interpretations without making them authoritative.

Fresh page jobs share earlier container interpretations and native review
findings. They still produce their own candidate and require independent review.
Pin this context before the first provider attempt so retries cannot see a
different prompt, and keep the queued source input immutable.
"""
import json

from .db import audit, digest
from .image_scope import text_only
from .semantics import evidence_text, normalize

RECIPE = 'native-source-interpretation-context-v1'
ACTION = 'source.interpretation_context'


def related_pages(page, data, section):
    """A reviewed section is a retrieval index, never a factual parent rule."""
    path = (section or {}).get('path', [])
    prefix = path[:2]
    result = [str(page['id'])]
    for other in data.get('context', []):
        other_path = (other.get('guidebookSection') or {}).get('path', [])
        if (other.get('url') == page.get('url') and page.get('url') or
                prefix and other_path[:len(prefix)] == prefix):
            result.append(str(other['id']))
    return result


def select(page, data, established, reviews, validations=()):
    evidence = {str(p['id']): p for p in [page, *data.get('context', [])]}
    identities, identity_budget = [], 10000
    for entity in sorted(established, key=lambda e: (len(e['path']), e['citation']['pageNumber'], e['key'])):
        if entity['kind'] not in ('area', 'sector', 'boulder', 'place'):
            continue
        cite = entity['citation']
        original = evidence.get(str(cite['pageId']))
        if original is None or not cite['sourceText'].strip() or normalize(cite['sourceText']) not in normalize(evidence_text(original)):
            continue
        item = {key: entity[key] for key in ('key', 'kind', 'name', 'label', 'path')} | {
            'citation': {'pageNumber': cite['pageNumber'], 'quote': cite['sourceText']}}
        size = len(json.dumps(item, ensure_ascii=False))
        if size > identity_budget:
            continue
        identities.append(item)
        identity_budget -= size
        if len(identities) == 24:
            break
    findings, checks, seen, budget = [], [], set(), 5000
    for rows, output, identifier in ((reviews, findings, 'reviewId'), (validations, checks, 'unitId')):
        for row in rows:
            issues = []
            for issue in row['issues']:
                if issue not in seen and len(issue) <= budget:
                    issues.append(issue)
                    seen.add(issue)
                    budget -= len(issue)
            if issues:
                output.append({identifier: str(row['id']), 'pageNumber': row['page_number'], 'issues': issues})
    return {'recipe': RECIPE, 'identities': identities, 'reviewFindings': findings,
            'validationFindings': checks}


def collect(db, unit):
    from .workflows import established_text_identities
    data = unit['input']
    page = db.execute('SELECT * FROM pages WHERE id=%s AND version_id=%s',
                      (data['pageId'], unit['version_id'])).fetchone()
    established = established_text_identities(db, unit['version_id'])
    if not text_only(data):
        # Image jobs need the same named containers, but text-only correction
        # requests and another image's coordinates are not their work scope.
        return select(page, data, established, [])
    section = db.execute('SELECT section FROM review_document_pages WHERE page_id=%s', (page['id'],)).fetchone()
    page_ids = related_pages(page, data, section['section'] if section else None)
    # Related written pages from this captured article or reviewed guide section
    # provide examples even when a table came from a different source URL.
    # Keep native opinions separate from deterministic source-evidence checks.
    reviews = db.execute('''SELECT u.id,p.number AS page_number,u.receipt->'assessment'->'issues' AS issues
        FROM units u JOIN pages p ON p.id=(u.input->>'pageId')::uuid
        WHERE u.version_id=%s AND u.kind='verify' AND u.input->>'evidenceScope'='text'
        AND u.receipt ? 'provider' AND u.receipt->'assessment'->>'accepted'='false'
        AND p.version_id=u.version_id AND p.id=ANY(%s::uuid[])
        ORDER BY u.completed_at DESC,u.ordinal DESC LIMIT 4''',
        (unit['version_id'], page_ids)).fetchall()
    validations = db.execute('''SELECT u.id,p.number AS page_number,u.receipt->'issues' AS issues
        FROM units u JOIN pages p ON p.id=(u.input->>'pageId')::uuid
        WHERE u.version_id=%s AND u.kind IN ('extract','correct') AND u.input->>'evidenceScope'='text'
        AND u.receipt ? 'provider' AND jsonb_typeof(u.receipt->'issues')='array'
        AND p.version_id=u.version_id AND p.id=ANY(%s::uuid[])
        ORDER BY u.completed_at DESC,u.ordinal DESC LIMIT 2''',
        (unit['version_id'], page_ids)).fetchall()
    return select(page, data, established, reviews, validations)


def restore_snapshot(context):
    """Restore the original v1 request order after JSONB reorders object keys.

    Keep the first deployed request byte-for-byte reproducible. Sorting all
    keys now would change already recorded native request hashes instead.
    """
    def ordered(value, keys):
        return {key: value[key] for key in (*keys, *sorted(set(value) - set(keys))) if key in value}

    restored = ordered(context, ('recipe', 'identities', 'reviewFindings', 'validationFindings'))
    if 'identities' in restored:
        identities = []
        for entity in restored['identities']:
            item = ordered(entity, ('key', 'kind', 'name', 'label', 'path', 'citation'))
            if 'citation' in item:
                item['citation'] = ordered(item['citation'], ('pageNumber', 'quote'))
            identities.append(item)
        restored['identities'] = identities
    for key, identifier in (('reviewFindings', 'reviewId'), ('validationFindings', 'unitId')):
        if key in restored:
            restored[key] = [ordered(item, (identifier, 'pageNumber', 'issues')) for item in restored[key]]
    return restored


def attach(db, unit):
    data = unit['input']
    if ('sourceInterpretationContext' in data or unit['kind'] != 'extract' or not data.get('webEvidence')
            or data.get('evidenceScope') not in ('text', 'image')):
        return unit
    # Serialize just this snapshot. No lock is retained during a provider call.
    db.execute('SELECT id FROM units WHERE id=%s FOR UPDATE', (unit['id'],))
    saved = db.execute('SELECT details FROM audit WHERE action=%s AND resource_id=%s ORDER BY id LIMIT 1',
                       (ACTION, unit['id'])).fetchone()
    if saved:
        context = saved['details']['context']
    else:
        # A deployment must not change a previously started provider request.
        if db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s LIMIT 1', (unit['id'],)).fetchone():
            return unit
        context = collect(db, unit)
        audit(db, None, ACTION, unit['id'], {'recipe': RECIPE, 'context': context, 'sha256': digest(context)})
    # Inherited child inputs returned above already used database ordering on
    # their first request. Only newly attached snapshots need v1 restoration.
    return {**unit, 'input': {**data, 'sourceInterpretationContext': restore_snapshot(context)}}


def prompt(data):
    context = data.get('sourceInterpretationContext') or {}
    if not any(context.get(key) for key in ('identities', 'reviewFindings', 'validationFindings')):
        return ''
    return ('\nEARLIER NATIVE INTERPRETATIONS AND REVIEWS FROM THIS SOURCE:\n'
            + json.dumps(context, ensure_ascii=False) + '''
These are fallible earlier interpretations, not source evidence or approval.
Check their original cited pages in FULL PAGE/CONTEXT PAGE before reusing them.
For the same supported physical subjects, preserve the complete established
parent chain, source name and type instead of inventing a new root for each page.
The earlier review findings and source-evidence check failures show mistakes to check for in this new target,
including field meanings, source spellings and omitted information. Apply only
what the current original evidence supports. They do not add coverage targets:
do not copy older climbs, their attributes or page-specific correction requests
into this output. Do not force unrelated places beneath a guide-area root.
If earlier interpretations conflict with the source, follow the original source.
The new candidate will be checked independently against that original evidence.
''')

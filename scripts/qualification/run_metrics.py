"""Read-only cost, throughput and convergence metrics for every current source.

Runs inside an engine container (it imports rockingest_engine) against the
database named by ENGINE_DATABASE_URL, in one REPEATABLE READ READ ONLY
snapshot. Prints one JSON document.

Token accounting is normalized across providers: OpenAI reports input_tokens
including cached tokens; Anthropic and Grok report cached reads separately.
"""
import json

from rockingest_engine.db import connect
from rockingest_engine.interpretation_views import page_status

STAGES = {'understand': 'extraction', 'extract': 'extraction', 'inspect_interpretation': 'extraction',
          'review_interpretation': 'verification', 'verify': 'verification',
          'repair_interpretation': 'correction', 'diagnose_interpretation': 'correction',
          'format_interpretation': 'correction', 'correct': 'correction'}

USAGE = '''
  CASE WHEN a.provider='openai' THEN coalesce((a.usage->>'input_tokens')::bigint,0)
       ELSE coalesce((a.usage->>'input_tokens')::bigint,0)+coalesce((a.usage->>'cache_read_input_tokens')::bigint,0)
            +coalesce((a.usage->>'cache_creation_input_tokens')::bigint,0) END AS input_total,
  CASE WHEN a.provider='openai' THEN coalesce((a.usage->>'cached_input_tokens')::bigint,0)
       ELSE coalesce((a.usage->>'cache_read_input_tokens')::bigint,0) END AS input_cached,
  coalesce((a.usage->>'output_tokens')::bigint,0) AS output_tokens'''


def rounded(value, digits=1):
    return None if value is None else round(float(value), digits)


def source_metrics(db, source):
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()
    vid = version['id']
    pages = page_status(db, vid) or []
    calls = db.execute(f'''SELECT u.kind, a.provider, a.model, a.state, a.reused_from_id IS NOT NULL AS reused,
            extract(epoch FROM a.finished_at-a.created_at) AS seconds,
            (SELECT count(*) FROM inference_events e WHERE e.attempt_id=a.id) AS events, {USAGE}
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s''', (vid,)).fetchall()
    stages = {}
    for call in calls:
        stage = STAGES.get(call['kind'], 'preparation')
        row = stages.setdefault(stage, {'calls': 0, 'failed': 0, 'reused': 0, 'modelMinutes': 0.0, 'events': 0,
                                        'inputTokens': 0, 'cachedInputTokens': 0, 'outputTokens': 0})
        row['calls'] += 1
        row['failed'] += call['state'] not in ('succeeded', 'partial')
        row['reused'] += call['reused']
        row['modelMinutes'] += float(call['seconds'] or 0) / 60
        row['events'] += call['events']
        row['inputTokens'] += call['input_total']
        row['cachedInputTokens'] += call['input_cached']
        row['outputTokens'] += call['output_tokens']
    totals = {key: sum(row[key] for row in stages.values()) for key in
              ('calls', 'failed', 'reused', 'modelMinutes', 'events', 'inputTokens', 'cachedInputTokens', 'outputTokens')}
    page_count = max(len(pages), 1)
    roots = db.execute('''SELECT i.id, i.state, i.created_at, i.completed_at,
            (SELECT count(*) FROM interpretation_revisions r WHERE r.interpretation_id=i.id) AS revisions,
            (SELECT count(*) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
               WHERE u.version_id=i.version_id AND u.input->>'interpretationId'=i.id::text) AS calls
        FROM interpretation_units i WHERE i.version_id=%s AND i.state<>'excluded' ''', (vid,)).fetchall()
    complete = [root for root in roots if root['state'] == 'complete']
    findings = {row['state']: row['n'] for row in db.execute('''SELECT f.state, count(*) n FROM interpretation_findings f
        JOIN interpretation_units i ON i.id=f.interpretation_id WHERE i.version_id=%s AND i.state<>'excluded'
        GROUP BY 1''', (vid,)).fetchall()}
    window = db.execute('''SELECT min(a.created_at) AS first, max(a.finished_at) AS last FROM agent_attempts a
        JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s''', (vid,)).fetchone()
    ready = db.execute('SELECT count(*) n FROM facts WHERE version_id=%s AND ready AND NOT superseded AND NOT removed',
                       (vid,)).fetchone()['n']
    per_root_calls = sorted(root['calls'] for root in roots)
    return {
        'source': source['display_name'], 'sourceId': str(source['id']), 'versionId': str(vid),
        'completeAt': version['complete_at'],
        'pages': {'total': len(pages), 'extracted': sum(p['extracted'] for p in pages),
                  'verified': sum(p['checked'] for p in pages)},
        'roots': {'total': len(roots), 'complete': len(complete),
                  'firstPassAccepted': sum(root['revisions'] == 1 for root in complete),
                  'meanRevisions': rounded(sum(r['revisions'] for r in roots) / len(roots), 2) if roots else None,
                  'maxRevisions': max((r['revisions'] for r in roots), default=0),
                  'callsP50': per_root_calls[len(per_root_calls) // 2] if per_root_calls else 0,
                  'callsMax': per_root_calls[-1] if per_root_calls else 0},
        'findings': findings, 'readyFacts': ready,
        'stages': {stage: {**row, 'modelMinutes': rounded(row['modelMinutes'])} for stage, row in stages.items()},
        'totals': {**totals, 'modelMinutes': rounded(totals['modelMinutes'])},
        'perPage': {'calls': rounded(totals['calls'] / page_count, 2),
                    'inputTokens': round(totals['inputTokens'] / page_count),
                    'uncachedInputTokens': round((totals['inputTokens'] - totals['cachedInputTokens']) / page_count),
                    'outputTokens': round(totals['outputTokens'] / page_count),
                    'modelMinutes': rounded(totals['modelMinutes'] / page_count, 2)},
        'reviewAndRepairShare': rounded(
            (stages.get('verification', {}).get('modelMinutes', 0) + stages.get('correction', {}).get('modelMinutes', 0))
            / totals['modelMinutes'], 3) if totals['modelMinutes'] else None,
        'aiWindow': {'first': window['first'], 'last': window['last'],
                     'hours': rounded((window['last'] - window['first']).total_seconds() / 3600, 2)
                     if window['first'] and window['last'] else None},
    }


def main():
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        settings = db.execute('SELECT revision, interpretation_recipe, paused FROM settings WHERE id=1').fetchone()
        sources = db.execute('SELECT id, display_name FROM sources WHERE retired_at IS NULL ORDER BY display_name').fetchall()
        print(json.dumps({'observedAt': db.execute('SELECT now() AS t').fetchone()['t'], 'settings': settings,
                          'sources': [source_metrics(db, source) for source in sources]}, default=str, indent=1))


main()

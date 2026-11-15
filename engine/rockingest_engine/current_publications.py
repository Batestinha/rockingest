"""Current native projections are separate from immutable approval history.

A checked replacement may stop projecting an old parent, photo or value without
rewriting its Raw Fact, approval or evidence. Unfinished native work cannot
retire evidence. A removed target waits for independent coverage of the whole
current reading; the remaining checks stay visible to climb scheduling.
"""
from psycopg.types.json import Jsonb

POLICY = 'verified-native-projection-heads-v1'


def active_sql(alias='f'):
    return f'''(NOT EXISTS(SELECT 1 FROM interpretation_publications cp
        WHERE cp.fact_id={alias}.id) OR EXISTS(
        SELECT 1 FROM interpretation_publications cp
        LEFT JOIN interpretation_projection_heads ch ON ch.interpretation_id=cp.interpretation_id
        WHERE cp.fact_id={alias}.id AND (ch.interpretation_id IS NULL
            OR ch.active_fact_ids ? {alias}.id::text)))'''


def required_fact(row):
    from .climb_readiness import REQUIRED_FIELDS
    if row['field'] not in REQUIRED_FIELDS:
        return False
    # Overview links do not define an area's physical parent.
    return row['field'] != 'subject_relation' or (
        isinstance(row['value'], dict) and row['value'].get('relation') == 'parent')


def advance(db, row, emitted, strict_targets, dependencies, checks, blocked, coverage_targets):
    """Advance only the derived view; no fact, approval or check is changed."""
    previous = db.execute('SELECT * FROM interpretation_projection_heads WHERE interpretation_id=%s',
                          (row['id'],)).fetchone()
    saved = db.execute('''SELECT DISTINCT p.target,f.id,f.subject_key,f.field,f.value
        FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        WHERE p.interpretation_id=%s AND NOT f.superseded LIMIT 100001''', (row['id'],)).fetchall()
    if len(saved) > 100000:
        raise ValueError('native_projection_bound')
    old = set(previous['active_fact_ids']) if previous else {str(f['id']) for f in saved}
    active = set(emitted)
    waiting = set()
    missing = {target for target in coverage_targets if checks.get(target) != 'accepted' or target in blocked}
    complete = bool(coverage_targets) and 'graph' not in blocked and not missing
    for fact in saved:
        identifier = str(fact['id'])
        if identifier not in old or identifier in emitted:
            continue
        target = fact['target']
        if target in strict_targets or (target not in dependencies and complete and target not in blocked):
            continue
        active.add(identifier)
        if target not in dependencies and required_fact(fact):
            waiting.add(identifier)
    # Missing targets of a removed observation need an actual reviewed reading,
    # including source coverage. They are not an absence assessment.
    required = sorted(missing | ({'graph'} if 'graph' in blocked else set()) |
                      {f['target'] for f in saved if str(f['id']) in waiting and f['target'] in blocked}) if waiting else []
    value = (str(row['revision_id']), row['evidence_blob'], POLICY,
             sorted(active), sorted(waiting), required)
    if previous and value == (str(previous['revision_id']), previous['evidence_blob'], previous['policy'],
                              previous['active_fact_ids'], previous['pending_fact_ids'], previous['required_targets']):
        return set()
    db.execute('''INSERT INTO interpretation_projection_heads(interpretation_id,revision_id,evidence_blob,
        policy,active_fact_ids,pending_fact_ids,required_targets) VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(interpretation_id) DO UPDATE SET revision_id=excluded.revision_id,
        evidence_blob=excluded.evidence_blob,policy=excluded.policy,active_fact_ids=excluded.active_fact_ids,
        pending_fact_ids=excluded.pending_fact_ids,required_targets=excluded.required_targets,
        updated_at=clock_timestamp()''',
        (row['id'], *value[:3], *(Jsonb(v) for v in value[3:])))
    return {fact['subject_key'] for fact in saved if str(fact['id']) in old-active}

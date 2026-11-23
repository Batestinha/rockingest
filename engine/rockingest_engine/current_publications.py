"""Current native projections are separate from immutable approval history.

A checked replacement may stop projecting an old parent, photo or value without
rewriting its Raw Fact, approval or evidence. Unfinished native work cannot
retire evidence. A removed target waits for independent coverage of the whole
current reading; the remaining checks stay visible to climb scheduling.
"""
from psycopg.types.json import Jsonb

POLICY = 'verified-native-projection-heads-v1'


def active_sql(alias='f', *, keyed_absence=False):
    # Publication readiness tests many facts from one version. PostgreSQL can
    # otherwise hash-scan every publication for each branch of that query.
    # OFFSET 0 preserves EXISTS semantics while retaining the fact_id index
    # probe. Other callers keep their existing planner choice.
    absence_offset = ' OFFSET 0' if keyed_absence else ''
    return f'''(NOT EXISTS(SELECT 1 FROM interpretation_publications cp
        WHERE cp.fact_id={alias}.id{absence_offset}) OR EXISTS(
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


def advance(db, row, emitted, strict_targets, dependencies, checks, blocked, coverage_targets, identities=None):
    """Advance only the derived view; no fact, approval or check is changed.

    ``identities`` maps a target to the subject key its entity has in this revision. An unchecked target keeps its
    last verified fact only while that fact is still this entity's: after a re-read gives the entity a new key, the old
    fact is not carried on the old subject. The target is required again, and the entity's current subject is held on
    it (a fact of the current key marks it pending), so the claim is checked for the identity it now has. Cabo da Roca,
    root 98f02c7d (2026-11-20): pitch largo-superior's grade, height and description stayed active on its old subject
    while its parent relation moved to the new one. The old pitch assembled without a parent, and the new one would
    have been delivered without them."""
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
    identities = identities or {}
    rekeyed = {}
    for fact in saved:
        identifier = str(fact['id'])
        if identifier not in old or identifier in emitted:
            continue
        target = fact['target']
        if target in strict_targets or (target not in dependencies and complete and target not in blocked):
            continue
        current = identities.get(target)
        if current and str(fact['subject_key']) != str(current):
            rekeyed.setdefault(str(current), {})[identifier] = target
            continue
        active.add(identifier)
        if target not in dependencies and required_fact(fact):
            waiting.add(identifier)
    again = set()
    for key, stale in rekeyed.items():
        marker = sorted(str(f['id']) for f in saved if str(f['id']) in active and str(f['subject_key']) == key)
        if not marker:
            # Nothing of the current identity is projected yet: the old facts stay, and assembly holds the split.
            active.update(stale)
            continue
        waiting.add(marker[0])
        again.update(stale.values())
    # Missing targets of a removed observation need an actual reviewed reading,
    # including source coverage. They are not an absence assessment.
    required = sorted(missing | ({'graph'} if 'graph' in blocked else set()) | again |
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

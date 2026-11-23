"""Read every adopted outline sector, including those with no earlier climbs.

This schedules the ordinary native inventory and its independent review. It
creates no climb, fact, approval, omission or delivery from a missing reading.
"""
from . import climb_inventory as inventory, guide_outline as outline
from .db import audit


def admission_sql(alias='u', *, version_sql=None):
    """An opted-in source owns its sector coverage even without a climb edge."""
    scoped = f"AND r.version_id={version_sql}" if version_sql else ""
    return f'''({alias}.kind IN ('{inventory.READ}','{inventory.VERIFY}')
        AND {alias}.input->>'policy'='{inventory.POLICY}'
        AND {alias}.input->>'stage' IS DISTINCT FROM '{inventory.ROCKS}'
        AND coalesce(({alias}.version_id,{alias}.id,{alias}.input->>'sectorSubjectId') IN (
            SELECT r.version_id,unnest(r.work_ids),r.input->>'sectorSubjectId'
            FROM climb_requirements r JOIN versions v ON v.id=r.version_id
            JOIN sources s ON s.id=v.source_id JOIN guide_outlines g ON g.version_id=v.id
            WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1' {scoped}
            AND s.climb_rollout_subjects IS NULL AND s.climb_inventory_policy='{inventory.POLICY}'
            AND s.structure_policy='{outline.POLICY}' AND g.policy='{outline.POLICY}'
            AND r.kind='{inventory.REQUIREMENT}' AND r.input->>'policy'='{inventory.POLICY}'
            AND r.receipt IS NULL AND r.state NOT IN ('verified','absent')
            AND g.structure->'nodes'->(r.input->>'sectorSubjectId')->>'kind'='SECTOR'),false))'''


def admitted(db, units):
    ids = [u['id'] for u in units if u['kind'] in inventory.KINDS]
    if not ids:
        return set()
    return {str(row['id']) for row in db.execute(
        'SELECT u.id FROM units u WHERE u.id=ANY(%s::uuid[]) AND '+admission_sql(), (ids,))}


def maintain(db):
    """Plan at most one unread sector per pass, respecting busy source locks."""
    rows = db.execute('''SELECT v.id,v.source_id,g.structure,n.key sector
        FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN guide_outlines g ON g.version_id=v.id
        CROSS JOIN LATERAL jsonb_each(g.structure->'nodes') n
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND s.climb_rollout_subjects IS NULL AND s.climb_inventory_policy=%s
        AND s.structure_policy=%s AND g.policy=%s AND n.value->>'kind'='SECTOR'
        AND NOT EXISTS(SELECT 1 FROM climb_inventories i
            WHERE i.version_id=v.id AND i.sector_subject_id::text=n.key)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.kind=%s
            AND u.input->>'sectorSubjectId'=n.key)
        ORDER BY s.created_at,v.id,n.key LIMIT 8''',
        (inventory.POLICY, outline.POLICY, outline.POLICY, inventory.READ)).fetchall()
    for row in rows:
        if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                          (row['id'],)).fetchone():
            continue
        if db.execute('''SELECT 1 FROM units WHERE version_id=%s AND kind=%s
            AND input->>'sectorSubjectId'=%s LIMIT 1''', (row['id'], inventory.READ, row['sector'])).fetchone():
            continue
        inventory.ensure(db, row, row['structure'], row['sector'])
        audit(db, None, 'climb_inventory.coverage_planned', row['id'],
              {'sector': row['sector'], 'acceptedCoverage': False, 'createdClimbs': False})
        return 1
    return 0

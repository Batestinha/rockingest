"""Operator preview for one exhausted sector inventory after its original pages become usable.

No native work is started by a preview. Apply is an explicit, hash-bound operator
decision; the ordinary inventory scheduler and eight-round budget own the new read.
"""
import argparse
import json
import re

from . import climb_inventory as inventory, climb_requirements as requirements, guide_outline as outline
from .climb_assembly import source_rebuild_held
from .db import add_unit, audit, connect, stable_id
from .fact_revisions import wire_digest

ACTION = 'climb_inventory.visual_rearm'
REASON = 'inventory_originals_changed'


def changed_originals_only(old, current, pages):
    """An old text-only attempt and the new, exact originals of its cited pages."""
    originals = current.get('originalImages') or []
    if old.get('originalImages') or not originals:
        return False
    if sorted(p['pageNumber'] for p in originals) != sorted(pages):
        return False
    if len(set(pages)) != len(pages) or any(not isinstance(p.get('sha256'), str)
                                         or not re.fullmatch(r'[a-f0-9]{64}', p['sha256'])
                                         for p in originals):
        return False
    cited = {p['pageNumber'] for p in old.get('pages') or [] if p.get('image') is True}
    if set(pages) != cited:
        return False
    return {k: v for k, v in current.items() if k != 'originalImages'} == old


def plan(db, source_id, version_id, sector_id, pages, by, request_id, *, apply=False, expected=None):
    if not re.fullmatch(r'[A-Za-z0-9._:@-]{1,120}', by or '') or not re.fullmatch(
            r'[A-Za-z0-9._:@-]{1,120}', request_id or ''):
        raise ValueError('inventory_visual_rearm_operator_reference_required')
    if not pages or any(not isinstance(n, int) or n < 0 for n in pages):
        raise ValueError('inventory_visual_rearm_pages_required')
    row = db.execute('''SELECT v.*,g.structure FROM versions v JOIN sources s ON s.id=v.source_id
        JOIN guide_outlines g ON g.version_id=v.id WHERE v.id=%s AND v.source_id=%s
        AND v.current AND v.capture_closed AND v.sha256 IS NOT NULL AND s.retired_at IS NULL
        AND s.climb_workflow='requirements-v1' AND s.climb_rollout_subjects IS NULL
        AND s.climb_inventory_policy=%s AND s.structure_policy=%s AND g.policy=%s
        AND g.structure->'nodes'->%s->>'kind'='SECTOR' '''+
        ('FOR NO KEY UPDATE OF v' if apply else ''),
        (version_id, source_id, inventory.POLICY, outline.POLICY, outline.POLICY, str(sector_id))).fetchone()
    if not row or source_rebuild_held(db, source_id):
        raise ValueError('inventory_visual_rearm_source_unavailable')
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        raise ValueError('inventory_visual_rearm_paused')
    inputs = {'policy': inventory.POLICY, 'sourceDocumentId': str(version_id), 'sectorSubjectId': str(sector_id)}
    requirement = requirements.lookup(db, version_id, inventory.resource(version_id, sector_id),
                                      inventory.REQUIREMENT, inputs)
    if not requirement:
        raise ValueError('inventory_visual_rearm_requirement_missing')
    prior = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        AND details->>'requestId'=%s ORDER BY id DESC LIMIT 1''',
        (requirement['id'], ACTION, request_id)).fetchone()
    if prior:
        if not apply or prior['details'].get('planHash') != expected or prior['details'].get('by') != by:
            raise ValueError('inventory_visual_rearm_request_already_used')
        return {**prior['details'], 'applied': False, 'alreadyApplied': True}
    if (requirement['state'] != 'blocked' or requirement['reason'] != 'climb_inventory_unverified'
            or requirement['receipt'] is not None or inventory.adopted(db, version_id, sector_id)):
        raise ValueError('inventory_visual_rearm_requires_spent_inventory')
    units = db.execute('''SELECT id,kind,input,receipt FROM units WHERE id=ANY(%s::uuid[]) ORDER BY ordinal''',
                       (requirement['work_ids'],)).fetchall()
    reads = [u for u in units if u['kind'] == inventory.READ and u['input'].get('stage') != inventory.ROCKS]
    checks = [u for u in units if u['kind'] == inventory.VERIFY and u['input'].get('stage') != inventory.ROCKS]
    if (len(units) != 2 * inventory.MAX_ROUNDS or len(reads) != inventory.MAX_ROUNDS
            or len(checks) != inventory.MAX_ROUNDS or any(u['receipt'] is None for u in units)
            or sorted(u['input'].get('round') for u in reads) != list(range(inventory.MAX_ROUNDS))
            or sorted(u['input'].get('round') for u in checks) != list(range(inventory.MAX_ROUNDS))):
        raise ValueError('inventory_visual_rearm_round_history_changed')
    latest = max(reads, key=lambda u: u['input']['round'])
    verified = max(checks, key=lambda u: u['input']['round'])
    if (verified['input'].get('readUnitId') != str(latest['id'])
            or verified['receipt'].get('verified') is not False
            or latest['input'].get('inputSha256') != wire_digest(latest['input']['inventoryInput'])):
        raise ValueError('inventory_visual_rearm_last_review_changed')
    old = latest['input']['inventoryInput']
    current = inventory.inputs(db, row, row['structure'], str(sector_id))
    if not changed_originals_only(old, current, pages):
        raise ValueError('inventory_visual_rearm_no_qualifying_evidence_change')
    digest = wire_digest(current)
    key = str(sector_id) + ':' + digest + ':0'
    unit_id = stable_id(version_id, inventory.READ, key)
    if db.execute('SELECT 1 FROM units WHERE id=%s', (unit_id,)).fetchone():
        raise ValueError('inventory_visual_rearm_input_already_read')
    preview = {'sourceId': str(source_id), 'versionId': str(version_id), 'sectorId': str(sector_id),
               'sourceSha256': row['sha256'], 'requirementId': str(requirement['id']),
               'lastReadUnitId': str(latest['id']), 'lastVerifyUnitId': str(verified['id']),
               'fromInputSha256': latest['input']['inputSha256'], 'toInputSha256': digest,
               'originalImages': current['originalImages'], 'by': by, 'requestId': request_id}
    preview['planHash'] = wire_digest(preview)
    if not apply:
        return {**preview, 'applied': False}
    if expected != preview['planHash']:
        raise ValueError('inventory_visual_rearm_preview_changed')
    created = add_unit(db, version_id, inventory.READ, key,
                       {'policy': inventory.POLICY, 'round': 0, 'sectorSubjectId': str(sector_id),
                        'inventoryInput': current, 'inputSha256': digest})
    if str(created) != str(unit_id):
        raise ValueError('inventory_visual_rearm_unit_changed')
    attached = requirements.require(db, version_id, inventory.resource(version_id, sector_id),
                                    inventory.REQUIREMENT, inputs, work_ids=[created])
    if str(attached['id']) != str(requirement['id']):
        raise ValueError('inventory_visual_rearm_requirement_changed')
    requirements.finish(db, requirement['id'], 'pending', reason=REASON)
    result = {**preview, 'readUnitId': str(created)}
    audit(db, None, ACTION, requirement['id'], result)
    return {**result, 'applied': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--sector', required=True)
    parser.add_argument('--pages', required=True, help='comma-separated original page numbers from the reviewed finding')
    parser.add_argument('--by', required=True)
    parser.add_argument('--request', required=True)
    parser.add_argument('--apply', metavar='PLAN_HASH')
    args = parser.parse_args()
    pages = [int(part) for part in args.pages.split(',')]
    with connect() as db:
        if not args.apply:
            db.execute('SET TRANSACTION READ ONLY')
        print(json.dumps(plan(db, args.source, args.version, args.sector, pages, args.by, args.request,
                              apply=bool(args.apply), expected=args.apply), default=str))


if __name__ == '__main__':
    main()

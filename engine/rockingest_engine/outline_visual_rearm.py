"""Exact operator preview for a spent image-only guide outline with new originals.

The normal guide_outline.retry owns the native work and all existing budgets. This
entry point admits that retry only when its *supplied* source evidence changed.
"""
import argparse
import json
import re

from . import guide_outline as outline
from .climb_assembly import source_rebuild_held
from .db import audit, connect
from .fact_revisions import wire_digest

ACTION = 'guide_outline.visual_rearm'


def _other_input(data):
    # A newly attached opening original and a newly completed map inspection
    # may change the old image-only input. Other changed readings need their
    # own review rather than being smuggled into this narrow retry.
    result = {k: value for k, value in data.items() if k not in ('structuralOriginals', 'reviewedLateMap')}
    result['mapInventory'] = {k: value for k, value in data['mapInventory'].items()
                              if k != 'inspectedCandidatePages'}
    return result


def plan(db, source_id, version_id, by, request_id, *, apply=False, expected=None, reviewed_late_map=None):
    if not re.fullmatch(r'[A-Za-z0-9._:@-]{1,120}', by or '') or not re.fullmatch(
            r'[A-Za-z0-9._:@-]{1,120}', request_id or ''):
        raise ValueError('outline_visual_rearm_operator_reference_required')
    if reviewed_late_map is not None:
        outline.validate_reviewed_map(reviewed_late_map)
    version = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.source_id=%s AND v.current AND v.capture_closed AND v.sha256 IS NOT NULL
        AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND s.structure_policy=%s AND s.climb_rollout_subjects IS NULL'''+
        (' FOR NO KEY UPDATE OF v' if apply else ''),
        (version_id, source_id, outline.POLICY)).fetchone()
    if not version or source_rebuild_held(db, source_id):
        raise ValueError('outline_visual_rearm_source_unavailable')
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        raise ValueError('outline_visual_rearm_paused')
    prior = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        AND details->>'requestId'=%s ORDER BY id DESC LIMIT 1''',
        (version_id, ACTION, request_id)).fetchone()
    if prior:
        if (not apply or expected != prior['details']['planHash']
                or prior['details']['sourceSha256'] != version['sha256']
                or prior['details']['by'] != by
                or prior['details'].get('reviewedLateMap') != reviewed_late_map):
            raise ValueError('outline_visual_rearm_request_already_used')
        return {**prior['details'], 'applied': False, 'alreadyApplied': True}
    if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action=%s
        AND details->>'requestId'=%s LIMIT 1''',
        (version_id, outline.RETRIED, request_id)).fetchone():
        raise ValueError('outline_visual_rearm_request_already_used')
    if outline.adopted(db, version_id) or not outline.held(db, version_id):
        raise ValueError('outline_visual_rearm_requires_spent_outline')
    latest = db.execute('''SELECT id,input FROM units u WHERE u.version_id=%s AND u.kind=%s
        AND '''+outline.NOT_DRY+''' ORDER BY u.ordinal DESC LIMIT 1''',
        (version_id, outline.READ)).fetchone()
    if not latest:
        raise ValueError('outline_visual_rearm_requires_prior_read')
    old = latest['input']['outlineInput']
    if old.get('reviewedLateMap') or wire_digest(old) != latest['input']['inputSha256']:
        raise ValueError('outline_visual_rearm_prior_input_invalid')
    current = outline.inputs(db, version)
    originals = current.get('structuralOriginals') or []
    if reviewed_late_map is not None:
        if old['textPages'] or (old.get('structuralOriginals') and old['structuralOriginals'] != originals):
            raise ValueError('outline_visual_rearm_no_qualifying_evidence_change')
        current = outline.with_reviewed_late_map(db, version, current, reviewed_late_map)
        if db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s
            AND details#>>'{reviewedLateMap,imageBlob}'=%s LIMIT 1""",
            (version_id, ACTION, current['reviewedLateMap']['imageBlob'])).fetchone():
            raise ValueError('outline_visual_rearm_late_map_already_used')
    elif old.get('structuralOriginals') or not originals:
        raise ValueError('outline_visual_rearm_no_qualifying_evidence_change')
    if (_other_input(old) != _other_input(current)
            or current['mapInventory']['inspectedCandidatePages'] < old['mapInventory']['inspectedCandidatePages']):
        raise ValueError('outline_visual_rearm_no_qualifying_evidence_change')
    from_hash, to_hash = latest['input']['inputSha256'], wire_digest(current)
    if from_hash == to_hash:
        raise ValueError('outline_visual_rearm_no_qualifying_evidence_change')
    preview = {'sourceId': str(source_id), 'versionId': str(version_id),
               'sourceSha256': version['sha256'], 'requestId': request_id, 'by': by,
               'fromInputSha256': from_hash, 'toInputSha256': to_hash,
               'openingOriginals': [{'pageNumber': row['pageNumber'], 'imageBlob': row['imageBlob']}
                                    for row in originals],
               'inspectedCandidatePages': [old['mapInventory']['inspectedCandidatePages'],
                                           current['mapInventory']['inspectedCandidatePages']]}
    if reviewed_late_map is not None:
        preview['reviewedLateMap'] = current['reviewedLateMap']
    preview['planHash'] = wire_digest(preview)
    if not apply:
        return {**preview, 'applied': False}
    if expected != preview['planHash']:
        raise ValueError('outline_visual_rearm_preview_changed')
    # retry() retains the old technical requirement and its audit trail; it
    # makes a fresh round-0 unit under the ordinary native budget. Re-read its
    # pinned input before commit so a concurrent page change rolls back all.
    unit_id = outline.retry(db, version, by, request_id, reviewed_late_map=reviewed_late_map)
    unit = db.execute('SELECT input FROM units WHERE id=%s', (unit_id,)).fetchone()
    if unit['input']['inputSha256'] != to_hash or unit['input']['outlineInput'] != current:
        raise ValueError('outline_visual_rearm_input_changed')
    result = {**preview, 'readUnitId': str(unit_id)}
    audit(db, None, ACTION, version_id, result)
    return {**result, 'applied': True}


def reviewed_map_argument(raw):
    if len(raw.encode()) > 2048:
        raise argparse.ArgumentTypeError('reviewed map reference too large')
    try:
        value = json.loads(raw)
        outline.validate_reviewed_map(value)
    except (ValueError, TypeError) as error:
        raise argparse.ArgumentTypeError('invalid reviewed map reference') from error
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--by', required=True)
    parser.add_argument('--request', required=True)
    parser.add_argument('--reviewed-late-map', metavar='REFERENCE_JSON', type=reviewed_map_argument,
                        help='one reviewed same-edition area/sector original')
    parser.add_argument('--apply', metavar='PLAN_HASH')
    args = parser.parse_args()
    with connect() as db:
        if not args.apply:
            db.execute('SET TRANSACTION READ ONLY')
        print(json.dumps(plan(db, args.source, args.version, args.by, args.request,
                              apply=bool(args.apply), expected=args.apply, reviewed_late_map=args.reviewed_late_map), default=str))


if __name__ == '__main__':
    main()

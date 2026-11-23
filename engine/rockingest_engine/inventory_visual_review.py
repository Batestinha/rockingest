"""Prepare a read-only review of a legacy sector inventory verified without its raster."""
import argparse
import json
import re

from . import climb_inventory as inventory
from psycopg.types.json import Jsonb

from .db import add_unit, audit, connect, stable_id
from .fact_revisions import wire_digest


def original_input(read, verify, page_images):
    """Change only the evidence attachment, preserving the immutable original inputs."""
    old = read['inventoryInput']
    if (old.get('originalImages') or verify['inventoryInput'] != old
            or read['inputSha256'] != verify['inputSha256']
            or wire_digest(old) != read['inputSha256']):
        raise ValueError('legacy_inventory_input_invalid')
    expected = sorted(p['pageNumber'] for p in old['pages'] if p.get('image'))
    if (not expected or len(expected) > inventory.INVENTORY_IMAGES
            or len(set(expected)) != len(expected) or set(page_images) != set(expected)
            or any(not re.fullmatch(r'[0-9a-f]{64}', sha or '') for sha in page_images.values())):
        raise ValueError('legacy_inventory_originals_missing_or_exceed_cap')
    result = {**old, 'originalImages': [{'pageNumber': n, 'sha256': page_images[n]} for n in expected]}
    if len(json.dumps(result, ensure_ascii=False)) > inventory.INPUT_CHARACTERS:
        raise ValueError('legacy_inventory_input_bound')
    return result


KEY = 'visual-review:'
DRY = 'inventoryVisualReview'
SUPERSEDED = 'climb_inventory.visual_superseded'


def _preview(db, source_id, version_id, source_sha, sector_id, inventory_sha, verify_id):
    """A held source can be inspected. No unit is queued and no cached facts are published."""
    row = db.execute('''SELECT i.read_unit_id,i.verify_unit_id,i.inventory_sha256,i.inventory
        FROM climb_inventories i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE v.id=%s AND v.source_id=%s AND v.sha256=%s AND v.current
        AND v.capture_closed AND s.climb_workflow='requirements-v1'
        AND s.climb_inventory_policy=i.policy AND s.climb_rollout_subjects IS NULL AND i.sector_subject_id=%s AND i.inventory_sha256=%s
        AND i.verify_unit_id=%s AND i.policy=%s''',
        (version_id, source_id, source_sha, sector_id, inventory_sha, verify_id, inventory.POLICY)).fetchone()
    if not row:
        raise ValueError('legacy_inventory_pin_changed')
    if wire_digest(row['inventory']) != inventory_sha:
        raise ValueError('legacy_inventory_pin_changed')
    units = db.execute('''SELECT id,kind,input,receipt->>'verified' verified
        FROM units WHERE id=ANY(%s::uuid[]) AND version_id=%s''',
        ([row['read_unit_id'], row['verify_unit_id']], version_id)).fetchall()
    indexed = {u['kind']: u for u in units}
    read, verify = indexed.get(inventory.READ), indexed.get(inventory.VERIFY)
    if (len(units) != 2 or not read or not verify or read['id'] != row['read_unit_id']
            or verify['id'] != row['verify_unit_id'] or verify['verified'] != 'true'
            or verify['input'].get('readUnitId') != str(read['id'])
            or any(u['input'].get('stage') or u['input'].get('sectorSubjectId') != str(sector_id) for u in units)):
        raise ValueError('legacy_inventory_unit_chain_invalid')
    pages = [p['pageNumber'] for p in read['input']['inventoryInput']['pages'] if p.get('image')]
    if len(pages) > inventory.INVENTORY_IMAGES:
        raise ValueError('legacy_inventory_originals_missing_or_exceed_cap')
    images = db.execute('''SELECT number,image_blob FROM pages
        WHERE version_id=%s AND number=ANY(%s)''', (version_id, pages)).fetchall()
    new = original_input(read['input'], verify['input'], {p['number']: p['image_blob'] for p in images})
    prior_rows = [{k: c[k] for k in ('id', 'kind', 'label')} for c in row['inventory']['climbs']]
    evidence = {'sourceId': str(source_id), 'versionId': str(version_id), 'sourceSha256': source_sha,
                'sectorSubjectId': str(sector_id), 'inventorySha256': inventory_sha,
                'priorReadUnitId': str(read['id']), 'priorVerifyUnitId': str(verify['id']),
                'priorInputSha256': read['input']['inputSha256'], 'reviewInputSha256': wire_digest(new),
                'originalImages': new['originalImages'], 'priorRowsSha256': wire_digest(prior_rows),
                'rulesSha256': wire_digest([inventory.VISUAL_REVIEW_RULES, inventory.RULES, inventory.VERIFY_RULES])}
    return {**evidence, 'planHash': wire_digest(evidence)}, new, prior_rows


def preview(db, *scope):
    return _preview(db, *scope)[0]


def _scope(plan):
    return tuple(plan[k] for k in ('sourceId', 'versionId', 'sourceSha256', 'sectorSubjectId',
                                  'inventorySha256', 'priorVerifyUnitId'))


def _hold(db, source, identifier):
    return db.execute('''SELECT id FROM climb_source_rebuilds
        WHERE id=%s AND source_id=%s AND released_at IS NULL''', (identifier, source)).fetchone()


def _locks(db, source, version, hold):
    db.execute('SELECT id FROM sources WHERE id=%s FOR NO KEY UPDATE', (source,))
    db.execute('SELECT id FROM versions WHERE id=%s AND source_id=%s FOR NO KEY UPDATE', (version, source))
    if not _hold(db, source, hold):
        raise ValueError('inventory_visual_review_hold_changed')


def _key(plan, hold):
    return KEY + wire_digest([plan['planHash'], str(hold)])


def queue(db, scope, hold, expected, by):
    _locks(db, *scope[:2], hold)
    plan, data, prior_rows = _preview(db, *scope)
    if plan['planHash'] != expected or not re.fullmatch(r'[A-Za-z0-9._:@-]{1,120}', by or ''):
        raise ValueError('inventory_visual_review_queue_pin_changed')
    key = _key(plan, hold)
    identifier = stable_id(plan['versionId'], inventory.READ, key)
    if db.execute('SELECT id FROM units WHERE id=%s', (identifier,)).fetchone():
        return identifier
    unit = add_unit(db, plan['versionId'], inventory.READ, key, {
        'policy': inventory.POLICY, 'round': 0, 'sectorSubjectId': plan['sectorSubjectId'],
        'inventoryInput': data, 'inputSha256': plan['reviewInputSha256'], 'priorRows': prior_rows,
        DRY: plan, 'holdId': str(hold)})
    audit(db, None, 'climb_inventory.visual_queued', identifier,
          {'by': by, 'planHash': expected, 'holdId': str(hold)})
    return unit


def _current(db, unit):
    data = unit['input']
    plan = data[DRY]
    if str(unit['version_id']) != plan['versionId'] or not _hold(db, plan['sourceId'], data['holdId']):
        return False
    try:
        current, source_input, prior_rows = _preview(db, *_scope(plan))
    except ValueError:
        return False
    return current == plan and data['inventoryInput'] == source_input and (
        data['inputSha256'] == plan['reviewInputSha256'] and data['priorRows'] == prior_rows)


def _save(db, unit, receipt):
    return db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE id=%s AND receipt IS NULL RETURNING id''', (Jsonb(receipt), unit['id'])).fetchone()


def stop(db, unit, reason):
    _save(db, unit, {'visualReview': 'stopped', 'reason': reason})


def ready(db, unit):
    if not _current(db, unit):
        return False
    data = unit['input']
    key = _key(data[DRY], data['holdId'])
    if unit['kind'] == inventory.READ:
        return unit['input_key'] == key
    read_id = stable_id(unit['version_id'], inventory.READ, key)
    if unit['input_key'] != key + ':verify' or data.get('readUnitId') != read_id:
        return False
    author = db.execute('SELECT receipt FROM units WHERE id=%s', (read_id,)).fetchone()
    receipt = author['receipt'] if author else None
    return bool(receipt and (receipt.get('provider') or {}).get('attemptId')
                and all(receipt.get(k) == data['proposal'][k] for k in ('climbs', 'readings', 'summary')))


def commit(db, unit, result):
    if not ready(db, unit):
        stop(db, unit, 'evidence_changed')
        return
    data = unit['input']
    # Use the standard parsed results, with a distinct immutable provenance namespace.
    if not _save(db, unit, result):
        return
    if unit['kind'] != inventory.READ:
        audit(db, None, 'climb_inventory.visual_verified', unit['id'],
              {'verified': result.get('verified') is True and not result.get('findings'),
               'planHash': data[DRY]['planHash']})
        return
    proposal = {k: result[k] for k in ('climbs', 'readings', 'summary')}
    errors = inventory.structural_errors(data['inventoryInput'], proposal)
    audit(db, None, 'climb_inventory.visual_read', unit['id'],
          {'structuralErrorCount': len(errors), 'planHash': data[DRY]['planHash']})
    if errors:
        return
    key = _key(data[DRY], data['holdId'])
    add_unit(db, unit['version_id'], inventory.VERIFY, key + ':verify',
             {**data, 'readUnitId': str(unit['id']), 'proposal': proposal, 'structuralErrors': []})


def _identities(proposal):
    # New evidence may correct fields, but a different roster or ownership needs
    # its own review path. IDs are compared, not reassigned by a name match.
    return ({c['id']: (c['kind'], c['label']) for c in proposal['climbs']},
            {r['subjectId']: (r['disposition'], r['climbId']) for r in proposal['readings']})


def adoption(db, scope, hold, *, expected=None, by=None):
    if expected:
        _locks(db, *scope[:2], hold)
        if not re.fullmatch(r'[A-Za-z0-9._:@-]{1,120}', by or ''):
            raise ValueError('inventory_visual_review_operator_required')
    if not _hold(db, scope[0], hold):
        raise ValueError('inventory_visual_review_hold_changed')
    audit_id = stable_id(*scope, str(hold), SUPERSEDED)
    prior = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s LIMIT 1',
                       (audit_id, SUPERSEDED)).fetchone()
    if prior:
        details = prior['details']
        if expected and (details['approvalHash'] != expected or details['by'] != by):
            raise ValueError('inventory_visual_review_adoption_pin_changed')
        return {'approvalHash': details['approvalHash'], 'applied': False, 'alreadyApplied': True}
    plan, source_input, prior_rows = _preview(db, *scope)
    key = _key(plan, hold)
    version, sector = scope[1], scope[3]
    old = db.execute('''SELECT * FROM climb_inventories WHERE version_id=%s AND sector_subject_id=%s'''
                     + (' FOR UPDATE' if expected else ''), (version, sector)).fetchone()
    read_id, verify_id = (stable_id(version, kind, key + suffix) for kind, suffix in
                          ((inventory.READ, ''), (inventory.VERIFY, ':verify')))
    rows = db.execute('SELECT id,input,receipt FROM units WHERE id=ANY(%s::uuid[]) AND version_id=%s',
                      ([read_id, verify_id], version)).fetchall()
    by_id = {str(row['id']): row for row in rows}
    read, verify = by_id.get(read_id), by_id.get(verify_id)
    if not read or not verify or not read['receipt'] or not verify['receipt']:
        raise ValueError('inventory_visual_review_unfinished')
    proposal = verify['input']['proposal']
    attempt = lambda row: (row['receipt'].get('provider') or {}).get('attemptId')
    if (verify['receipt'].get('verified') is not True or verify['receipt'].get('findings') != []
            or not attempt(read) or not attempt(verify) or attempt(read) == attempt(verify)
            or any(r['input'].get(DRY) != plan or r['input'].get('holdId') != str(hold)
                   or r['input'].get('inventoryInput') != source_input or r['input'].get('priorRows') != prior_rows
                   or r['input'].get('inputSha256') != plan['reviewInputSha256'] for r in (read, verify))
            or verify['input'].get('readUnitId') != read_id
            or any(read['receipt'].get(k) != proposal[k] for k in ('summary', 'climbs', 'readings'))
            or inventory.structural_errors(source_input, proposal)):
        raise ValueError('inventory_visual_review_verification_invalid')
    if _identities(old['inventory']) != _identities(proposal):
        raise ValueError('inventory_visual_review_ownership_change')
    old_rocks = {c['id']: c.get('rockId') for c in old['inventory']['climbs']}
    source_rocks = {r['subjectId']: r.get('rockId') for r in source_input['readings']}
    original_parent = {r['climbId']: source_rocks[r['subjectId']] for r in proposal['readings']
                       if r['disposition'] == 'SAME_CLIMB'}
    for climb in proposal['climbs']:
        entry, rock = climb['id'], climb.get('rockId')
        # Preserve existing placement. Visual evidence can confirm an omitted
        # rock from the same frozen original subject input, with no new assignment.
        if rock != old_rocks[entry] and (old_rocks[entry] or rock != original_parent.get(entry)):
            raise ValueError('inventory_visual_review_ownership_change')
    old_entries = {c['id']: c for c in old['inventory']['climbs']}
    new_entries = {c['id']: c for c in proposal['climbs']}
    old_readings = old['structure']['readings']
    confirmed = [r for r in proposal['readings'] if r['facts'] == 'MATCH' and (
        old_readings[r['subjectId']]['facts'] != 'MATCH'
        or old_entries[r['climbId']] != new_entries[r['climbId']])]
    if len(confirmed) > 32 or len(proposal['climbs']) > 250:
        raise ValueError('inventory_visual_review_operator_scope_bound')
    if confirmed:
        from .guide_outline import adopted as outline_adopted
        outline = outline_adopted(db, version)
        if not outline:
            raise ValueError('inventory_visual_review_outline_missing')
        for item in confirmed:
            printed = new_entries[item['climbId']]
            current = inventory.current_reading(db, version, outline['structure'], item['subjectId'])
            if (inventory.classify(printed, current)[0] != 'match'
                    or printed.get('rockId') and printed['rockId'] != current['rockId']):
                raise ValueError('inventory_visual_review_current_facts_differ')
    # Existing reviewed rock bindings are carried over. The dry result cannot
    # alter them or erase an earlier applied correction/reassessment.
    structure = inventory.structure_for(sector, verify_id, proposal, review={'visualReview': plan['planHash']})
    if 'rocks' in old['structure']:
        structure['rocks'] = old['structure']['rocks']
    for subject, prior_reading in old['structure']['readings'].items():
        if prior_reading.get('corrected') or prior_reading.get('reassessed'):
            if structure['readings'].get(subject) != {k: prior_reading[k] for k in ('disposition', 'climbId', 'facts')}:
                raise ValueError('inventory_visual_review_existing_correction')
            if old['structure']['climbs'].get(prior_reading['climbId']) != structure['climbs'].get(prior_reading['climbId']):
                raise ValueError('inventory_visual_review_existing_correction')
            structure['readings'][subject] = prior_reading
    original_units = db.execute('SELECT id,input,receipt FROM units WHERE id=ANY(%s::uuid[]) AND version_id=%s',
                                ([old['read_unit_id'], old['verify_unit_id']], version)).fetchall()
    if len(original_units) != 2:
        raise ValueError('inventory_visual_review_original_units_missing')
    old_pin = {'inventory': old['inventory'], 'structure': old['structure'], 'inputSha256': old['input_sha256'],
               'readUnitId': str(old['read_unit_id']), 'verifyUnitId': str(old['verify_unit_id']),
               'units': {str(u['id']): {'input': u['input'], 'receipt': u['receipt']} for u in original_units}}
    review = {'planHash': plan['planHash'], 'holdId': str(hold), 'priorStateSha256': wire_digest(old_pin),
              'readUnitId': read_id, 'verifyUnitId': verify_id, 'newInventorySha256': wire_digest(proposal),
              'verdictSha256': wire_digest(verify['receipt'])}
    approval = wire_digest(review)
    if not expected:
        changed = [{'before': old_entries[c['id']], 'after': c}
                   for c in proposal['climbs'] if c != old_entries[c['id']]]
        changed_readings = [
            {'before': old['structure']['readings'][r['subjectId']], 'after': r}
            for r in proposal['readings'] if old['structure']['readings'][r['subjectId']]['facts'] != r['facts']]
        return {**review, 'approvalHash': approval, 'applied': False,
                'changedPrintedRows': changed, 'changedReadingVerdicts': changed_readings}
    if expected != approval:
        raise ValueError('inventory_visual_review_adoption_pin_changed')
    updated = db.execute('''UPDATE climb_inventories SET input_sha256=%s,read_unit_id=%s,verify_unit_id=%s,
        inventory=%s,inventory_sha256=%s,structure=%s WHERE version_id=%s AND sector_subject_id=%s
        AND inventory_sha256=%s AND verify_unit_id=%s RETURNING version_id''',
        (plan['reviewInputSha256'], read_id, verify_id, Jsonb(proposal), review['newInventorySha256'], Jsonb(structure),
         version, sector, scope[4], scope[5])).fetchone()
    if not updated:
        raise ValueError('inventory_visual_review_adoption_pin_changed')
    audit(db, None, SUPERSEDED, audit_id,
          {**review, 'approvalHash': approval, 'by': by, 'prior': old_pin, 'scope': list(scope)})
    return {**review, 'approvalHash': approval, 'applied': True}



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for pin in ('source', 'version', 'source-sha', 'sector', 'inventory-sha', 'verify-unit'):
        parser.add_argument('--' + pin, required=True)
    parser.add_argument('--hold')
    parser.add_argument('--by')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--queue', metavar='PLAN_HASH')
    actions.add_argument('--review', action='store_true')
    actions.add_argument('--adopt', metavar='APPROVAL_HASH')
    args = parser.parse_args()
    scope = (args.source, args.version, args.source_sha, args.sector, args.inventory_sha, args.verify_unit)
    if (args.queue or args.review or args.adopt) and not args.hold:
        parser.error('--hold is required for queued review or adoption')
    with connect(statement_timeout_ms=1500) as db:
        if not args.queue and not args.adopt:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL lock_timeout='220ms'")
        if args.queue:
            result = {'readUnitId': queue(db, scope, args.hold, args.queue, args.by)}
        elif args.review or args.adopt:
            result = adoption(db, scope, args.hold, expected=args.adopt, by=args.by)
        else:
            result = preview(db, *scope)
    if args.queue:
        from .climb_execution import hand_off
        hand_off(args.version)
    print(json.dumps(result))


if __name__ == '__main__':
    main()

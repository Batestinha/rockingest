"""Prepare a read-only review of a legacy sector inventory verified without its raster."""
import argparse
import json
import re

from . import climb_inventory as inventory
from .db import connect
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


def preview(db, source_id, version_id, source_sha, sector_id, inventory_sha, verify_id):
    """A held source can be inspected. No unit is queued and no cached facts are published."""
    row = db.execute('''SELECT i.read_unit_id,i.verify_unit_id,i.inventory_sha256
        FROM climb_inventories i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE v.id=%s AND v.source_id=%s AND v.sha256=%s AND v.current
        AND v.capture_closed AND i.sector_subject_id=%s AND i.inventory_sha256=%s
        AND i.verify_unit_id=%s AND i.policy=%s''',
        (version_id, source_id, source_sha, sector_id, inventory_sha, verify_id, inventory.POLICY)).fetchone()
    if not row:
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
    evidence = {'sourceId': str(source_id), 'versionId': str(version_id), 'sourceSha256': source_sha,
                'sectorSubjectId': str(sector_id), 'inventorySha256': inventory_sha,
                'priorReadUnitId': str(read['id']), 'priorVerifyUnitId': str(verify['id']),
                'priorInputSha256': read['input']['inputSha256'], 'reviewInputSha256': wire_digest(new),
                'originalImages': new['originalImages']}
    return {**evidence, 'planHash': wire_digest(evidence)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for pin in ('source', 'version', 'source-sha', 'sector', 'inventory-sha', 'verify-unit'):
        parser.add_argument('--' + pin, required=True)
    args = parser.parse_args()
    with connect(statement_timeout_ms=1500) as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL lock_timeout='220ms'")
        print(json.dumps(preview(db, args.source, args.version, args.source_sha, args.sector,
                                 args.inventory_sha, args.verify_unit)))


if __name__ == '__main__':
    main()

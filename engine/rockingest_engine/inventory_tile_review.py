"""Preview and recheck one supervised inventory entry with reviewed PDF crop evidence."""
import argparse
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from uuid import UUID

from . import inventory_recovery as recovery
from .db import connect, digest

POLICY = 'inventory-tile-review-v1'


def require(condition):
    if not condition:
        raise ValueError('reviewed_tile_evidence_invalid')


def span_receipt(spans):
    """Bind native original offsets, glyph boxes and rotation at capture precision."""
    return digest([[s["start"], s["end"],
                    *(round(float(s["box"][k]), 6) for k in ("x", "y", "width", "height")),
                    s["rotation"]] for s in spans])


def centers(page, expected):
    geometry = page['geometry']
    require(geometry.get('version') == 'source-text-locations-v1')
    layers = geometry.get('layers', [])
    require(len(layers) == 1 and layers[0]['text'] == page['text'])
    spans = layers[0]['spans']
    require(0 < len(spans) <= 4000 and span_receipt(spans) == expected)
    offsets = {}
    for span in spans:
        start, end = span['start'], span['end']
        box = span['box']
        x, y, w, h = (box[key] for key in ('x', 'y', 'width', 'height'))
        require(0 <= start < end <= len(page['text']) and all(
            math.isfinite(v) for v in (x, y, w, h)) and w > 0 and h > 0)
        key = (start, end)
        require(key not in offsets)
        offsets[key] = (x + w / 2, y + h / 2, span['rotation'],
                        x > .0001 and y > .0001 and x + w < .9999 and y + h < .9999)
    return offsets


def mapped_offsets(poster, crop, axes):
    require(len(axes) == 2 and all(len(a) == 2 for a in axes))
    require(all(.1 <= a <= 20 and -20 <= b <= 20 for a, b in axes))
    common = poster.keys() & crop.keys()
    mapped = {k for k in common if poster[k][2] == crop[k][2] and math.hypot(
        *(a * poster[k][i] + b - crop[k][i] for i, (a, b) in enumerate(axes))) <= .0001}
    projected = [poster[k] for k in mapped if poster[k][3] and crop[k][3]]
    comparable = sum(poster[k][3] and crop[k][3] for k in common)
    require(len(projected) >= 20 and len(projected) >= .9 * comparable)
    # Multiple original rows and columns must agree with the same transform.
    require(all(max(p[i] for p in projected) - min(p[i] for p in projected) > .02 for i in (0, 1)))
    require(any(abs(a - 1) > .01 or abs(b) > .01 for a, b in axes))
    return mapped


def quote_interval(text, quote, visible):
    normalized = unicodedata.normalize('NFKC', text).casefold()
    # Refuse if normalization cannot preserve the captured code-point offsets.
    require(len(normalized) == len(text) and all(
        unicodedata.normalize('NFKC', char).casefold() == folded
        for char, folded in zip(text, normalized, strict=True)))
    tokens = list(re.finditer(r'\w+|[+/?−-]', normalized))
    hits = list(recovery._quote_offsets(quote, text, 3))
    require(len(hits) == 1)
    found = tokens[hits[0]:hits[0] + len(recovery.words(quote))]
    cursor = found[0].start()
    intervals = iter(sorted(visible))
    for token in found:
        cursor = max(cursor, token.start())
        while cursor < token.end():
            start, end = next(intervals, (len(text), len(text)))
            require(start <= cursor)
            cursor = max(cursor, end)
    return [found[0].start(), found[-1].end()]


def reviewed_anchor(db, proof, citation):
    version = proof['versionId']
    requested = [proof[key] for key in ('poster', 'citation', 'owner')]
    numbers = [r['number'] for r in requested]
    require(len(set(numbers)) == 3 and citation['pageNumber'] == numbers[1]
            and abs(numbers[1] - numbers[2]) > 2)
    pages = db.execute("""SELECT p.id,p.number,p.sha256,p.blob=v.original_blob original,
        u.kind='page' AND u.input->>'number'=p.number::text native,p.image_blob IS NOT NULL image,
        CASE WHEN octet_length(p.text)<=65536 THEN p.text END text,
        CASE WHEN p.number=ANY(%s::int[]) AND pg_column_size(p.geometry)<=524288
             THEN p.geometry END geometry
        FROM pages p JOIN versions v ON v.id=p.version_id JOIN units u ON u.id=p.unit_id
        WHERE p.version_id=%s ORDER BY p.number LIMIT 21""", (numbers, version)).fetchall()
    require(len(pages) <= 20 and all(p['text'] is not None for p in pages))
    by_number = {p['number']: p for p in pages}
    require(len(by_number) == len(pages) and all(n in by_number for n in numbers))
    poster, cited, owner = (by_number[n] for n in numbers)
    require(all(p['sha256'] == record['sha256'] and p['original'] and p['image'] and p['native']
                and p['geometry'] and p['text'] == poster['text']
                for p, record in zip((poster, cited, owner), requested, strict=True)))
    require(hashlib.sha256(poster['text'].encode()).hexdigest() == proof['fullTextSha256'])
    origin, source_crop, owner_crop = (centers(p, r['spansSha256'])
        for p, r in zip((poster, cited, owner), requested, strict=True))
    require(len(origin) > max(len(source_crop), len(owner_crop)))
    mapped_offsets(origin, source_crop, proof['citation']['axes'])
    visible = mapped_offsets(origin, owner_crop, proof['owner']['axes'])
    require(quote_interval(poster['text'], citation['quote'], visible) == proof['offsets'])

    # See every native-owned candidate on the exact original text layer, even
    # crops with insufficient geometry for a positive match. They can veto it.
    same = [p for p in pages if p['text'] == poster['text']]
    rows = db.execute("""WITH same AS (SELECT * FROM unnest(%s::uuid[],%s::text[]) p(page,key))
        SELECT a.page_id,a.id,a.content_sha256,
          CASE WHEN octet_length(a.data->>'text')<=4096 THEN a.data->>'text' END text,
          i.id root,i.revision_id,i.state,i.technical_blocker,i.settled_reason,i.settled_revision_id,
          EXISTS(SELECT 1 FROM interpretation_checks c WHERE c.interpretation_id=i.id
                 AND c.target='coverage:'||a.id) coverage
        FROM same JOIN interpretation_units i ON i.version_id=%s AND i.source_key=same.key
        JOIN evidence_anchors a ON a.interpretation_id=i.id AND a.page_id=same.page
        WHERE a.kind='text' AND i.state<>'excluded' LIMIT 257""",
        ([p['id'] for p in same], ['pdf:'+str(p['number']) for p in same], version)).fetchall()
    require(len(rows) <= 256 and all(r['text'] is not None for r in rows))
    matches = [r for r in rows if recovery.quoted(citation['quote'], r['text'])]
    require(len(matches) == 1)
    row = matches[0]
    require(row['coverage'] and row['revision_id'] and row['page_id'] == owner['id'] and str(row['root']) == proof['owner']['root']
            and row['id'] == proof['owner']['anchor'] and row['content_sha256'] == proof['owner']['anchorSha256']
            and len(list(recovery._quote_offsets(citation['quote'], row['text'], 3))) == 1)
    return {**row, 'tiledSibling': True, 'number': cited['number']}


def run(db, proof, expected=None):
    require(proof['policy'] == POLICY)
    version, sector = (UUID(proof[key]) for key in ('versionId', 'sectorId'))
    # Keep the same supervision → version lock order as maintenance. A disable
    # concurrent with a preview invalidates apply before native work can change.
    supervised = db.execute("""SELECT enabled FROM source_import_supervision
        WHERE version_id=%s AND source_sha256=%s"""+(' FOR UPDATE' if expected else ''),
        (version, proof['originalSha256'])).fetchone()
    require(supervised and supervised['enabled'])
    row, missing = recovery.active_inventory(db, version, sector, expected)
    require(row['sha256'] == proof['originalSha256'] and row['inventory_sha256'] == proof['inventorySha256'])
    matching = [entry for entry in missing if entry['id'] == proof['entryId']]
    require(len(matching) == 1 and len(matching[0]['evidence']) == 1)
    entry = matching[0]
    citation = entry['evidence'][0]
    require(1 <= len(citation['quote']) <= 512)
    page = citation['pageNumber']
    index = recovery.original_anchors(db, version, {page})
    require(not recovery.cited_anchors(entry, index) and not recovery.translated_mentions(entry, index))
    anchor = reviewed_anchor(db, proof, citation)
    trace = recovery.trace_entry(db, entry, {page: [anchor]}, reviewed_tile=True)
    plan = {'versionId': str(version), 'sectorId': str(sector), 'sourceSha256': row['sha256'],
            'inventorySha256': row['inventory_sha256'], 'reviewProofSha256': digest(proof),
            'reviewedOriginal': {'pageNumber': proof['owner']['number'],
                                 'pageSha256': proof['owner']['sha256'],
                                 'originalTextOffsets': proof['offsets']}}
    if trace['state'] == 'native_coverage_review':
        root, target = trace['rootId'], 'coverage:' + trace['anchorId']
        request = recovery.reviewed_tile_request(plan, root, [target])
        prior = db.execute("""SELECT details->>'workId' work FROM audit
            WHERE action='interpretation.claim_recheck_requested' AND resource_id=%s
            AND details->>'requestId'=%s ORDER BY id LIMIT 1""", (root, request)).fetchone()
        if prior:
            trace.update(state='native_review_already_requested', workId=prior['work'])
    plan['entries'] = [{'id': entry['id'], 'evidence': entry['evidence'], **trace}]
    sha = digest(plan)
    if expected:
        if expected != sha:
            raise ValueError('source_recovery_preview_changed')
        recovery.apply_plan(db, row, plan)
    return {**plan, 'sha256': sha, 'applied': bool(expected)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('proof', type=Path)
    parser.add_argument('--apply', metavar='PREVIEW_SHA256')
    args = parser.parse_args()
    with args.proof.open('rb') as file:
        body = file.read(8193)
    require(len(body) <= 8192)
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ'+('' if args.apply else ' READ ONLY'))
        print(json.dumps(run(db, json.loads(body), args.apply)))


if __name__ == '__main__':
    main()

"""Web guides' topos: photos captured as pages of their own, with their approved climb lines (plan B5, 2026-11-12).

A web guide publishes its topos as photos (Cabo da Roca: the croquis of each sector), which the capture keeps
as pages of their own beside the page that shows them. Each traced line already lies on that photo, as
fractions of its width and height, so no repair or matching is needed: the photo goes out as published, with
the printed lines still on it (provisional, as for PDF pages until their cleaned photo is ready), and an
editable line per climb on top.

Only lines a person approved go out: a web source publishes nothing on its own. Problems, routes and pitches
alike; Rockdev puts each line's photo on its climb's parent (a problem's boulder, a route's cliff or sector, a
pitch's route). A photo whose further lines are approved later goes out again as its next revision, repeating
the lines already sent, which RockDB takes as an update and Rockdev draws on the photo it already has.
"""
import hashlib
import io

from psycopg.types.json import Jsonb

from . import blobs
from .db import audit, stable_id
from .source_topos import display_photo

BATCH = 3  # Photos per pass; each is one small image already captured.


def _approved_lines(db, version_id):
    return db.execute("""SELECT f.page_id,f.value,b.source_subject_id FROM facts f
        JOIN pages p ON p.id=f.page_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND f.field='topo_line' AND f.subject_kind IN ('problem','route','pitch')
          AND NOT f.superseded AND NOT f.removed AND p.image_blob IS NOT NULL AND p.container_page_id IS NOT NULL
          AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved')
        ORDER BY p.number,f.subject_key,f.created_at DESC""", (version_id,)).fetchall()


def due(db):
    """Current web sources with an approved line on a captured photo that has not gone out yet."""
    return db.execute("""SELECT DISTINCT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.kind='web'
        AND EXISTS(SELECT 1 FROM facts f JOIN pages p ON p.id=f.page_id
            WHERE f.version_id=v.id AND f.field='topo_line' AND f.subject_kind IN ('problem','route','pitch') AND NOT f.superseded AND NOT f.removed
              AND jsonb_array_length(coalesce(f.value#>'{geometry,points}','[]'::jsonb))>=2
              AND p.image_blob IS NOT NULL AND p.container_page_id IS NOT NULL
              AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved')
              AND NOT EXISTS(SELECT 1 FROM source_topos t CROSS JOIN LATERAL jsonb_array_elements(t.payload->'lines') line
                  JOIN source_entity_bindings b ON b.source_subject_id::text=line->>'sourceSubjectId'
                  WHERE t.version_id=v.id AND b.entity_key=f.subject_key))
        ORDER BY v.id LIMIT 1""").fetchall()


def queue(db, version):
    """Queue the photos of one web source whose approved lines have not all gone out; returns how many."""
    from PIL import Image
    title = db.execute('SELECT display_name FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['display_name']
    sent = {line['sourceSubjectId'] for row in db.execute('SELECT payload FROM source_topos WHERE version_id=%s', (version['id'],)).fetchall()
            for line in row['payload']['lines']}
    pages = {}
    for row in _approved_lines(db, version['id']):
        subject = str(row['source_subject_id'])
        points = [{'x': min(1.0, max(0.0, float(p['x']))), 'y': min(1.0, max(0.0, float(p['y'])))}
                  for p in ((row['value'] or {}).get('geometry') or {}).get('points') or [] if 'x' in p and 'y' in p][:1024]
        if subject in sent or len(points) < 2:
            continue
        lines = pages.setdefault(str(row['page_id']), {})
        # One line per climb and photo: the most recent reading of it.
        lines.setdefault(subject, {'sourceSubjectId': subject, 'label': ((row['value'] or {}).get('label') or '?')[:100], 'points': points})
    queued = 0
    for page_id, lines in list(pages.items())[:BATCH]:
        page = db.execute('''SELECT p.number,p.image_blob,c.title AS container_title,c.url AS container_url FROM pages p
            JOIN pages c ON c.id=p.container_page_id WHERE p.id=%s''', (page_id,)).fetchone()
        data = display_photo(blobs.read(page['image_blob']))
        with Image.open(io.BytesIO(data)) as shown:
            if shown.format != 'JPEG':
                buffer = io.BytesIO(); shown.convert('RGB').save(buffer, 'JPEG', quality=92, optimize=True); data = buffer.getvalue()
        with Image.open(io.BytesIO(data)) as shown:
            width, height = shown.size
        sha = hashlib.sha256(data).hexdigest()
        earlier = db.execute('SELECT revision,payload FROM source_topos WHERE version_id=%s AND image_sha256=%s ORDER BY revision DESC LIMIT 1',
                             (version['id'], sha)).fetchone()
        place = ' · '.join(part for part in (page['container_title'], page['container_url']) if part)
        citation = f"{title}, {place} (as published, with its printed lines)"[:2000]
        revision = earlier['revision'] + 1 if earlier else 1
        payload = {'schemaVersion': 1, 'contract': 'rockingest.source-topo.v1', 'sourceId': str(version['source_id']),
                   'sourceDocumentId': str(version['id']), 'imageSha256': sha, 'mimeType': 'image/jpeg', 'width': width, 'height': height,
                   'page': page['number'], 'citation': earlier['payload']['citation'] if earlier else citation,
                   'lines': (earlier['payload']['lines'] if earlier else []) + list(lines.values()), 'provisional': True}
        key = f'web:{sha}' if revision == 1 else f'web:{sha}:{revision}'
        inserted = db.execute("""INSERT INTO source_topos(id,version_id,image_sha256,revision,image_blob,payload) VALUES(%s,%s,%s,%s,%s,%s)
            ON CONFLICT (version_id,image_sha256,revision) DO NOTHING RETURNING id""",
            (stable_id(version['id'], 'source-topo', key), version['id'], sha, revision, blobs.put(data), Jsonb(payload))).fetchone()
        queued += bool(inserted)
    if queued:
        audit(db, None, 'source.web_topos_queued', version['source_id'], {'count': queued, 'versionId': str(version['id'])})
    return queued


def maintain(db):
    """One web source per pass; a photo that cannot be read is retried on a later pass."""
    for version in due(db):
        return queue(db, version)
    return 0

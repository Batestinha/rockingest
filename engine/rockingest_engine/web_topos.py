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
from .publication_readiness import held_subjects_cte

BATCH = 3  # Photos per pass; each is one small image already captured.

# Facts on current guidebook pages retain geometry in the original image's
# coordinates. Resolve that exact captured asset, never the composed review page.
# Legacy photo pages without an image hash still identify their own photo.
PHOTO_JOIN = """JOIN LATERAL (
    SELECT image.image_blob,coalesce(container.title,p.title) container_title,
           coalesce(container.url,p.url) container_url
    FROM pages image JOIN units asset ON asset.id=image.unit_id
    LEFT JOIN pages container ON container.id=image.container_page_id
    WHERE image.version_id=f.version_id AND image.image_blob IS NOT NULL AND (
      (f.value ? 'imageSha256' AND asset.kind='asset' AND image.image_blob=f.value->>'imageSha256') OR
      (NOT f.value ? 'imageSha256' AND image.id=f.page_id AND image.container_page_id IS NOT NULL))
    ORDER BY image.id LIMIT 1
) photo ON true"""


def _approved_lines(db, version_id):
    rows = db.execute(f"""WITH RECURSIVE {held_subjects_cte('%(version)s')}
        SELECT p.number,photo.*,f.value,b.source_subject_id FROM facts f
        JOIN pages p ON p.id=f.page_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        {PHOTO_JOIN}
        WHERE f.version_id=%(version)s AND f.field='topo_line' AND f.subject_kind IN ('problem','route','pitch')
          AND NOT f.superseded AND NOT f.removed AND f.ready
          AND NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key)
          AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved')
        ORDER BY p.number,f.subject_key,f.created_at DESC LIMIT 100001""", {'version': version_id}).fetchall()
    if len(rows) > 100000:
        raise ValueError('Web topo publication exceeds its fact bound')
    return rows


def due(db):
    """Current web sources with an approved line on a captured photo that has not gone out yet."""
    # Sources join by primary key and the remaining predicates are semi-joins.
    # Let ORDER BY/LIMIT stop at the first eligible version without deduplicating every match.
    return db.execute(f"""SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.kind='web'
        AND EXISTS(WITH RECURSIVE {held_subjects_cte('v.id')}
            SELECT 1 FROM facts f JOIN pages p ON p.id=f.page_id {PHOTO_JOIN}
            WHERE f.version_id=v.id AND f.field='topo_line' AND f.subject_kind IN ('problem','route','pitch') AND NOT f.superseded AND NOT f.removed
              AND jsonb_array_length(coalesce(f.value#>'{{geometry,points}}','[]'::jsonb))>=2
              AND f.ready
              AND NOT EXISTS(SELECT 1 FROM held_publication_subjects h WHERE h.subject_key=f.subject_key)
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
        page = pages.setdefault(row['image_blob'], {'page': row, 'lines': {}})
        lines = page['lines']
        # One line per climb and photo: the most recent reading of it.
        lines.setdefault(subject, {'sourceSubjectId': subject, 'label': ((row['value'] or {}).get('label') or '?')[:100], 'points': points})
    queued = 0
    for item in list(pages.values())[:BATCH]:
        page, lines = item['page'], item['lines']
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

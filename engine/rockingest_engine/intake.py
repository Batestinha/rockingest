import hashlib
import json
import math
from datetime import timedelta

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .db import uid, digest, stable_id, add_unit, enqueue, schedule_next, audit
from . import blobs, capture
from .views import iso


def fail(code, status=409):
    raise HTTPException(status, detail={'error': code, 'message': code.replace('_', ' ')})


def restore_website_root(db, source, url):
    # Older archive registrations could keep only the canonical identity and
    # inherit the page-scope default without a stored start URL.
    return db.execute("""UPDATE sources s SET url=%s,scope='website'
        WHERE s.id=%s AND s.identity=%s AND s.kind='web' AND s.retired_at IS NULL
          AND s.url IS NULL AND s.scope='page' AND s.parent_id IS NULL AND s.origin_url IS NULL
          AND s.url_aliases='[]'::jsonb
          AND EXISTS (SELECT 1 FROM versions v WHERE v.source_id=s.id AND v.current
                      AND v.media_type='application/zip' AND v.capture_closed
                      AND v.original_blob=v.sha256 AND v.sha256 ~ '^[0-9a-f]{64}$'
                      AND NOT EXISTS (SELECT 1 FROM units u WHERE u.version_id=v.id AND u.kind=%s))
          AND NOT EXISTS (SELECT 1 FROM sources other WHERE other.id<>s.id AND other.kind='web'
                          AND other.retired_at IS NULL AND other.scope='website'
                          AND (other.url=%s OR other.url_aliases ? %s))
        RETURNING s.*""", (url,source['id'],f'web:{url}:website',WEBSITE_ALIAS,url,url)).fetchone() or source


def accept(db, actor, identity, kind, name, *, url=None, scope='page', monitoring=None,
           original=None, media=None, parent=None, origin=None, web_recipe=None, reuse_page_pdf=False):
    # Serialize duplicate concurrent intake before publishing any workflow.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (identity,))
    prior = db.execute('SELECT * FROM sources WHERE identity=%s', (identity,)).fetchone()
    if (prior and kind=='web' and prior['kind']=='web' and web_recipe and scope=='website' and url
            and prior['url'] is None and prior['scope']=='page' and not prior['retired_at']
            and identity==f'web:{url}:website'):
        from .web_inventory import website_root
        if url==website_root(url):
            prior=restore_website_root(db,prior,url)
    if not prior and reuse_page_pdf:
        prior=db.execute("""SELECT s.* FROM sources s JOIN versions v ON v.source_id=s.id AND v.current
            WHERE s.identity=%s AND s.retired_at IS NULL AND v.media_type='application/pdf' AND v.sha256 IS NOT NULL""",
            (f'web:{url}:page',)).fetchone()
    if not prior and kind=='web' and web_recipe:
        prior=db.execute('SELECT * FROM sources WHERE kind=\'web\' AND retired_at IS NULL AND scope=%s AND (url=%s OR url_aliases ? %s) ORDER BY created_at LIMIT 1',
                         (scope,url,url)).fetchone()
    if prior:
        from . import source_imports
        if source_imports.enabled():
            source_imports.submit_current(db,prior['id'])
        return prior
    source_id, version_id = uid(), uid()
    # Only the climb-requirements workflow exists (user, 2026-11-19: "retire the old pipeline"). A guidebook
    # file also reads its verified outline; adopting that outline turns on its sector inventories. An
    # attachment (a document its parent source links from its own host) has no structure of its own.
    # guide_outline.POLICY, spelled out: intake also runs where the outline reader's imaging stack is not loaded.
    OUTLINE = 'guide-outline-v1'
    source = db.execute('''INSERT INTO sources(id,identity,kind,display_name,url,scope,monitor_minutes,actor_id,parent_id,origin_url,
            climb_workflow,structure_policy)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'requirements-v1',%s) RETURNING *''',
        (source_id, identity, kind, name, url, scope, monitoring, actor, parent, origin,
         OUTLINE if kind == 'file' and scope != 'attachment' else None)).fetchone()
    db.execute('''INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type)
        VALUES(%s,%s,1,%s,%s,%s)''', (version_id, source_id, original, original, media))
    if web_recipe:
        db.execute('UPDATE versions SET web_recipe=%s WHERE id=%s',(web_recipe,version_id))
    from . import source_imports
    if source_imports.enabled():
        source_imports.submit_current(db,source_id)
        audit(db,actor,'source.accepted',source_id,{'kind':kind,'versionId':version_id})
        return source
    if web_recipe:
        if scope=='website':add_unit(db,version_id,'discover_web',url,{'url':url})
    if original:
        add_unit(db, version_id, 'file', 'original', {})
    else:
        add_unit(db, version_id, 'capture' if kind == 'web' else 'download', url, {'url': url})
    if scope != 'attachment':  # An attachment is categorised as part of its parent.
        from .source_categorization import KIND, RECIPE
        add_unit(db, version_id, KIND, RECIPE, {'recipe': RECIPE})
    schedule_next(db, version_id)
    if monitoring:
        enqueue(db, 'monitor', f'monitor:{source_id}:2', [source_id, 2], delay=monitoring * 60)
        db.execute('UPDATE sources SET next_check_at=now()+make_interval(mins=>%s),monitor_workflow_id=%s WHERE id=%s',
                   (monitoring, f'monitor:{source_id}:2', source_id))
    audit(db, actor, 'source.accepted', source_id, {'kind': kind, 'versionId': version_id})
    return source


WEBSITE_ALIAS = 'deterministic_website_alias'


def website_alias(db, source_id):
    return db.execute("""SELECT u.version_id,u.input->>'canonicalSourceId' canonical_source_id
        FROM versions v JOIN units u ON u.version_id=v.id AND u.kind=%s
        WHERE v.source_id=%s AND v.current LIMIT 1""",(WEBSITE_ALIAS,source_id)).fetchone()


def choose_pdf(db, actor, pdf_id, decision, monitoring=None, scope='page'):
    if decision not in ('ingest', 'ignore'):
        fail('invalid_pdf_choice', 400)
    if monitoring is not None and (type(monitoring) is not int or not 5 <= monitoring <= 525600):
        fail('invalid_monitor_interval', 400)
    row = db.execute('SELECT * FROM discovered_pdfs WHERE id=%s FOR UPDATE', (pdf_id,)).fetchone()
    if not row:
        fail('pdf_link_not_found', 404)
    if row['decision'] == 'ingest':
        if decision != 'ingest':
            fail('pdf_already_ingested')
        return row
    child_id = None
    if decision == 'ingest':
        referrer = db.execute('SELECT page_url FROM pdf_referrers WHERE pdf_id=%s ORDER BY page_url LIMIT 1', (pdf_id,)).fetchone()
        child = accept(db, actor, f"pdf:{row['source_id']}:{row['url']}", 'file', row['label'], url=row['url'],
                       scope=scope, parent=row['source_id'], origin=referrer['page_url'], monitoring=monitoring)
        child_id = child['id']
    row = db.execute('''UPDATE discovered_pdfs SET decision=%s,actor_id=%s,decided_at=now(),child_id=%s,monitor_minutes=%s
        WHERE id=%s RETURNING *''', (decision, actor, child_id, monitoring, pdf_id)).fetchone()
    audit(db, actor, 'pdf.' + decision, pdf_id, {'url': row['url'], 'monitorMinutes': monitoring})
    return row


def upload_status(row):
    return {'uploadId': str(row['id']), 'requestId': str(row['request_id']), 'manifestSha256': row['manifest_sha256'],
            'sizeBytes': row['manifest']['sizeBytes'], 'chunkSizeBytes': 8388608, 'committedBytes': row['committed_bytes'],
            'status': row['state'], 'expiresAt': iso(row['updated_at'] + timedelta(days=7))}


def create_upload(db, actor, body):
    manifest = body['manifest']
    media = manifest.get('mediaType', '')
    size = manifest.get('sizeBytes', 0)
    if type(size) is not int or not 0 < size <= 10_000_000_000 or manifest.get('chunkSizeBytes') != 8388608:
        fail('invalid_upload_size', 400)
    if media not in ('application/pdf', 'application/zip', 'application/x-7z-compressed',
                     'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                     'image/png', 'image/jpeg', 'image/webp', 'image/tiff', 'image/bmp'):
        fail('unsupported_file_format', 415)
    chunks = manifest.get('chunkSha256s', [])
    if len(chunks) != math.ceil(size / 8388608) or any(len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha) for sha in chunks):
        fail('invalid_upload_manifest', 400)
    ordered = {key: manifest[key] for key in ('fileName', 'mediaType', 'sizeBytes', 'chunkSizeBytes', 'chunkSha256s')}
    if 'expectedSha256' in manifest:
        ordered['expectedSha256'] = manifest['expectedSha256']
    manifest_sha = hashlib.sha256(json.dumps(ordered, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    db.execute('''INSERT INTO upload_sessions(id,request_id,actor_id,manifest,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(request_id) DO NOTHING''', (uid(), body['requestId'], actor, Jsonb(ordered), manifest_sha))
    row = db.execute('SELECT * FROM upload_sessions WHERE request_id=%s', (body['requestId'],)).fetchone()
    if str(row['actor_id']) != actor or row['manifest_sha256'] != manifest_sha:
        fail('idempotency_conflict')
    return upload_status(row)


def get_upload(db, actor, upload_id, lock=False):
    row = db.execute('SELECT * FROM upload_sessions WHERE id=%s' + (' FOR UPDATE' if lock else ''), (upload_id,)).fetchone()
    if not row or str(row['actor_id']) != actor:
        fail('upload_not_found', 404)
    return row


def upload_chunk(db, actor, upload_id, offset, data, claimed_sha):
    row = get_upload(db, actor, upload_id, True)
    manifest = row['manifest']
    sha = hashlib.sha256(data).hexdigest()
    index = offset // 8388608
    if offset < 0 or offset % 8388608 or index >= len(manifest['chunkSha256s']):
        fail('invalid_chunk_offset', 400)
    if sha != claimed_sha or sha != manifest['chunkSha256s'][index] or len(data) != min(8388608, manifest['sizeBytes'] - offset):
        fail('upload_chunk_mismatch')
    if offset < row['committed_bytes']:
        return upload_status(row)
    if row['state'] != 'active' or row['committed_bytes'] != offset:
        fail('upload_checkpoint_mismatch')
    blobs.put(data)
    db.execute('INSERT INTO upload_chunks(upload_id,offset_bytes,sha256,size_bytes) VALUES(%s,%s,%s,%s)', (upload_id, offset, sha, len(data)))
    row = db.execute('UPDATE upload_sessions SET committed_bytes=committed_bytes+%s,updated_at=now() WHERE id=%s RETURNING *',
                     (len(data), upload_id)).fetchone()
    return upload_status(row)


def finish_upload(db, actor, upload_id):
    db.execute('SET LOCAL idle_in_transaction_session_timeout=300000')
    row = get_upload(db, actor, upload_id, True)
    manifest = row['manifest']
    if row['committed_bytes'] != manifest['sizeBytes']:
        fail('upload_incomplete')
    sha = blobs.join(manifest['chunkSha256s'])
    if manifest.get('expectedSha256') and sha != manifest['expectedSha256']:
        fail('upload_file_mismatch')
    source = accept(db, actor, f'file:{sha}', 'file', manifest['fileName'], original=sha, media=manifest['mediaType'])
    db.execute("UPDATE upload_sessions SET state='completed',source_id=%s,updated_at=now() WHERE id=%s", (source['id'], upload_id))
    return {'capture': {'id': str(source['id']), 'filename': manifest['fileName'], 'state': 'accepted'},
            'preparation': {'status': 'queued', 'recipeVersion': 'engine-v1'}, 'document': None, 'ingestionRun': None, 'verifiedSha256': sha}

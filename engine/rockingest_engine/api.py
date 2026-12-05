from __future__ import annotations

from collections import OrderedDict
import hmac
import os
import re
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response

from . import intake, views, blobs, capture
from .db import connect, audit
from . import review
from psycopg.types.json import Jsonb
from datetime import date, datetime, timezone
from decimal import Decimal
import json


def account_activity(rows):
    return {'attempts': len(rows), 'succeeded': sum(row['state'] == 'succeeded' for row in rows),
            'failed': sum(row['state'] == 'failed' for row in rows), 'active': sum(row['state'] == 'running' for row in rows),
            'inputTokens': sum((row['usage'] or {}).get('input_tokens', 0) for row in rows) or None,
            'outputTokens': sum((row['usage'] or {}).get('output_tokens', 0) for row in rows) or None,
            'averageDurationMs': None, 'lastAttemptAt': views.iso(max((row['created_at'] for row in rows), default=None))}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
WORKSPACE_CACHE_ENTRIES = 4  # Cabo's summary is 24 MB.
_workspaces = OrderedDict()
from .accounts import router as accounts_router
app.include_router(accounts_router)
from .notifications import router as notifications_router
app.include_router(notifications_router)
from .source_categories import router as categories_router
app.include_router(categories_router)
from . import guide_marked_delivery, guide_observer, guide_external_findings
from .guide_literal_offer import PATH as MARKED_PATH
app.include_router(guide_observer.router)
app.include_router(guide_external_findings.router)
app.include_router(guide_marked_delivery.router)


@app.exception_handler(capture.CaptureError)
async def invalid_source(request, error):
    return JSONResponse({'error': error.code, 'message': error.code.replace('_', ' ')}, 400)


@app.middleware('http')
async def private_boundary(request: Request, call_next):
    if guide_observer.scoped_path(request.url.path):
        return await guide_observer.boundary(request,call_next)
    if request.url.path == MARKED_PATH:
        return await guide_marked_delivery.boundary(request,call_next)
    token_file = os.environ.get('ENGINE_TOKEN_FILE')
    if not token_file:
        return JSONResponse({'error': 'engine_credentials_unavailable'}, 503)
    token = Path(token_file).read_text().strip()
    if not token or not hmac.compare_digest(request.headers.get('x-engine-token', ''), token):
        return JSONResponse({'error': 'private_engine_only'}, 403)
    if request.url.path not in ('/health', '/approval-seal', '/climb-seal'):
        try:
            UUID(request.headers.get('x-engine-actor', ''))
        except ValueError:
            return JSONResponse({'error': 'authenticated_actor_required'}, 403)
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not (
        request.method == 'POST' and request.url.path in ('/approval-seal', '/climb-seal', '/automation-control')
    ):
        from . import source_imports
        path=request.url.path
        intake_route=(request.method=='POST' and path in ('/web-sources','/uploads') or
                      request.method=='POST' and re.fullmatch(r'/uploads/[0-9a-fA-F-]{36}/complete',path) or
                      request.method=='PUT' and re.fullmatch(r'/uploads/[0-9a-fA-F-]{36}/chunks/[0-9]+',path))
        if not source_imports.enabled() or not intake_route:
            return scheduler_retired()
        with connect() as db:
            source_imports.check_lane(db)
    return await call_next(request)


def scheduler_retired():
    return JSONResponse({'error': 'ingestion_scheduler_retired',
                         'message': 'The ingestion scheduler was retired. The workspace is read-only.'}, 410)


@app.exception_handler(HTTPException)
async def known_error(request, error):
    if (guide_observer.scoped_path(request.url.path) or request.url.path == MARKED_PATH) and isinstance(error.detail,str):
        return JSONResponse({'error':error.detail},error.status_code)
    return JSONResponse(error.detail if isinstance(error.detail, dict) else {'error': 'request_rejected', 'message': error.detail}, error.status_code)


@app.get('/health')
def health():
    from . import source_imports
    with connect() as db:
        db.execute('SELECT 1')
        if source_imports.enabled():
            source_imports.check_lane(db)
            worker = getattr(app.state,'source_worker',None)
            if worker is None or not worker.is_alive():
                return JSONResponse({'ok':False,'engine':'qualification','scheduler':'worker_unavailable'},503)
            return {'ok':True,'engine':'qualification','workspace':'active','scheduler':'deterministic'}
    return {'ok': True, 'engine': 'read-only', 'workspace': 'active', 'scheduler': 'retired'}


@app.get('/workspace-state')
def state():
    return {'mode': 'active', 'engine': 'read-only', 'archiveAvailable': True, 'scheduler': 'retired'}


@app.get('/sources-overview/v2')
def overview(q: str = '', offset: int = 0, reviewPageProgress: bool = False, processingDetails: bool = False, interpretation: str | None = None, reviewedPages: bool = False, humanReview: bool = False, lifecycle: bool = False, section: str | None = None, categories: bool = False, category: str | None = None, captureDetails: bool = False, climbDetails: bool = False, families: bool = False):
    with connect() as db:
        return views.overview(db, q[:200], max(0, offset), review_page_progress=reviewPageProgress, processing_details=processingDetails,
                              interpretation='v3' if interpretation=='v3' else interpretation=='v2', reviewed_pages=reviewedPages, human_review=humanReview, lifecycle=lifecycle,
                              section=section, categories=categories, category=category, capture_details=captureDetails, climb_details=climbDetails, family_search=families)


@app.get('/processing-activity')
def processing_activity(sourceId: UUID | None = None):
    from .processing_activity import snapshot
    with connect() as db:
        db.execute('SET TRANSACTION READ ONLY')
        return snapshot(db,sourceId)


@app.get('/sources/{source_id}/processing-history')
def processing_history(source_id: UUID, documentId: UUID | None = None, offset: int = 0, category: str = 'all'):
    from .processing import history
    with connect() as db:
        result = history(db, source_id, documentId, max(0, offset), category)
        if result is None:
            intake.fail('source_not_found', 404)
        return result


@app.get('/sources/{source_id}/processing-history/{entry_id}')
def processing_changes(source_id: UUID, entry_id: UUID):
    from .processing import changes
    with connect() as db:
        result = changes(db, source_id, entry_id)
        if result is None:
            intake.fail('processing_entry_not_found', 404)
        return result


def review_payload(result, *, compact=False):
    """Only the locator keys the review UI reads. On 2026-10-31 provenance copies
    made Cabo's review 247 MB and its 2 GB render killed the engine."""
    summary = compact and result.get('scope') == 'summary'
    for subject in result.get('subjects', []):
        for fact in subject['facts']:
            fact['citation'] = views.review_citation_display(fact['citation'], views.REVIEW_LOCATOR_KEYS)
            if 'supportingCitations' in fact:
                fact['supportingCitations'] = [views.review_citation_display(c, views.REVIEW_LOCATOR_KEYS)
                                               for c in fact['supportingCitations']]
            if summary:
                # Full evidence remains available through the subject detail
                # request. The summary needs page membership and the immutable
                # primary hash, never repeated quotes or feature geometry.
                fact['citation'] = {**fact['citation'], 'sourceText': '', 'locator': {}}
                fact['evidencePageIds'] = list(dict.fromkeys([fact['citation']['pageId'],
                    *[cite['pageId'] for cite in fact.get('supportingCitations', [])]]))
                fact.pop('supportingCitations', None)
                if fact.get('delivery'):
                    fact['deliverySummary'] = {key: fact['delivery'][key] for key in ('revision', 'visibility')}
                    fact.pop('delivery')
    return result


def json_default(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return str(value)


@app.get('/sources/{source_id}/facts')
def facts(source_id: UUID, documentId: UUID | None = None, language: str | None = None, guidebook: bool = False, interpretation: str | None = None,
          scope: str | None = None, subjects: str | None = None, modes: bool = False):
    detail = set(subjects.split(',')) if subjects else None
    if (scope not in (None, 'summary', 'summary-v2')) or (detail is not None and (scope or len(detail) > 1000)):
        intake.fail('invalid_workspace_scope', 400)
    with connect() as db:
        # A large source's summary takes seconds and is asked for repeatedly while
        # someone reviews it. It is the same until something about the source changes.
        key = (source_id, documentId, language, guidebook, interpretation, scope, modes)
        if detail is None:
            version = db.execute('SELECT id FROM versions WHERE source_id=%s AND ' + ('id=%s' if documentId else 'current'),
                                 (source_id, documentId) if documentId else (source_id,)).fetchone()
            fingerprint = version and views.source_fingerprints(db, [version['id']]).get(str(version['id']))
            if fingerprint:
                # Turning proposal review on or off, or changing the operation mode, changes which
                # review the workspace offers.
                from .climb_proposals import enabled as proposal_review
                from .operation_modes import current as operation_mode
                fingerprint = (fingerprint, proposal_review(db), operation_mode(db))
            cached = _workspaces.get(key)
            if cached and cached[0] == fingerprint:
                _workspaces.move_to_end(key)
                return Response(cached[1], media_type='application/json')
        result = views.workspace(db, source_id, documentId, language=language, guidebook=guidebook,
                                 interpretation=False if detail is not None else 'v3' if interpretation=='v3' else interpretation=='v2',
                                 summary=scope in ('summary', 'summary-v2'), detail=detail, compact=scope == 'summary-v2', modes=modes)
        if result is None:
            intake.fail('source_not_found', 404)
    # Serialized directly: FastAPI's encoder copies the whole workspace first.
    body = json.dumps(review_payload(result, compact=scope == 'summary-v2'), default=json_default, ensure_ascii=False,
                      separators=(',', ':')).encode()
    if detail is None and fingerprint:
        _workspaces[key] = (fingerprint, body)
        _workspaces.move_to_end(key)
        while len(_workspaces) > WORKSPACE_CACHE_ENTRIES:
            _workspaces.popitem(last=False)
    return Response(body, media_type='application/json')


@app.get('/sources/{source_id}/climb-ledger')
def climb_ledger(source_id: UUID, documentId: UUID | None = None, sector: UUID | None = None, offset: int = 0, limit: int = 25):
    from .source_supervision import guide_ledger
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        try:
            return guide_ledger(db, source_id, documentId, sector, offset, limit)
        except LookupError as error:
            raise HTTPException(404, str(error)) from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error


@app.get('/sources/{source_id}/import-progress')
def import_progress(source_id: UUID, documentId: UUID | None = None, offset: int = 0, limit: int = 50,
                    section: str | None = Query(None,max_length=2048), historyInventoryId: UUID | None = None):
    from .guide_marked_reconciliation import decorate
    from .source_appearances import report
    from .source_imports import reader_compatibility
    if offset < 0 or not 1 <= limit <= 100 or historyInventoryId is not None and (documentId is None or not section):
        raise HTTPException(400, 'invalid_progress_page')
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        try:
            alias=intake.website_alias(db,source_id)
            if alias and documentId in (None,alias['version_id']):
                result=report(db,alias['canonical_source_id'],alias['version_id'] if historyInventoryId else None,offset=offset,limit=limit,section=section,history_inventory=historyInventoryId)
                result.update(submittedSourceId=str(source_id),canonicalSourceId=alias['canonical_source_id'])
            else:
                result=report(db,source_id,documentId,offset=offset,limit=limit,section=section,history_inventory=historyInventoryId)
                if historyInventoryId is None:
                    result=decorate(db,result,include_age=True)
            if historyInventoryId is not None:
                return result
            if holds:=reader_compatibility(db,result['versionId']):
                result['readerCompatibility']=holds
            return result
        except LookupError as error:
            raise HTTPException(404,str(error)) from error


@app.get('/facility-work')
def facility_work(limit: int = 200):
    """Each venue's facility assembly: queued, delivered, withdrawn, or waiting with its blocker and next step."""
    from .facility_assembly import work_view
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return work_view(db, max(1, min(500, limit)))


@app.get('/sources/{source_id}/climb-proposals')
def climb_proposals_list(source_id: UUID, state: str = 'awaiting_review', sector: str | None = None, offset: int = 0, limit: int = 50):
    from .climb_proposal_review import listing
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return listing(db, str(source_id), state=state, sector=sector, offset=offset, limit=limit)


@app.get('/climb-proposals/{proposal_id}')
def climb_proposal_detail(proposal_id: UUID):
    from .climb_proposal_review import detail
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return detail(db, str(proposal_id))


@app.get('/climb-proposals/{proposal_id}/media/{asset_id}')
def climb_proposal_media(proposal_id: UUID, asset_id: UUID):
    """A prepared photograph exactly as the proposal would deliver it; only one the proposal cites."""
    with connect() as db:
        row = db.execute('''SELECT m.image_blob,m.mime_type FROM climb_proposals p JOIN climb_assemblies a ON a.id=p.assembly_id
            JOIN climb_media_assets m ON m.asset_id=%s AND m.version_id=p.version_id
            WHERE p.id=%s AND EXISTS(SELECT 1 FROM jsonb_array_elements(a.candidate->'records') r
                CROSS JOIN LATERAL jsonb_array_elements(coalesce(r->'fields'->'media','[]'::jsonb)) media
                WHERE media->>'assetId'=%s::text)''', (asset_id, proposal_id, asset_id)).fetchone()
        if not row:
            intake.fail('proposal_media_not_found', 404)
        return FileResponse(blobs.path(row['image_blob']), media_type=row['mime_type'],
                            headers={'Cache-Control': 'private, max-age=31536000, immutable', 'X-Content-Type-Options': 'nosniff'})


@app.post('/sources/{source_id}/climb-proposals/decisions/prepare')
async def prepare_proposal_decisions(source_id: UUID, request: Request):
    from .climb_proposal_review import prepare
    body = await request.json()
    with connect() as db:
        return prepare(db, request.headers['x-engine-actor'], str(source_id), body)


@app.post('/sources/{source_id}/climb-proposals/decisions/commit')
async def commit_proposal_decisions(source_id: UUID, request: Request):
    from .climb_proposal_review import commit
    body = await request.json()
    with connect() as db:
        return commit(db, request.headers['x-engine-actor'], str(source_id), body['requestId'], body.get('authorization'))


@app.post('/sources/{source_id}/climb-proposals/{proposal_id}/edits')
async def edit_proposal(source_id: UUID, proposal_id: UUID, request: Request):
    from .climb_proposal_review import edit
    body = await request.json()
    with connect() as db:
        return edit(db, request.headers['x-engine-actor'], str(source_id), str(proposal_id), body)


@app.get('/sources/{source_id}/review-document')
def review_document(source_id: UUID, documentId: UUID | None = None, language: str | None = None):
    with connect() as db:
        version=db.execute('SELECT id FROM versions WHERE source_id=%s AND '+('id=%s' if documentId else 'current'),
                           (source_id,documentId) if documentId else (source_id,)).fetchone()
        if not version:intake.fail('source_not_found',404)
        return views.guidebook_projection(db,version['id'],language)


@app.get('/sources/{source_id}/editions')
def source_editions(source_id: UUID, offset: int = 0, selected: UUID | None = None):
    with connect() as db:
        columns = """SELECT v.id,v.number,v.captured_at,v.current,
            ((s.kind='file' OR v.media_type='application/pdf') AND v.original_blob IS NOT NULL) AS original
            FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.source_id=%s"""
        rows = db.execute(columns + ' ORDER BY v.number DESC LIMIT 31 OFFSET %s', (source_id, max(0,offset))).fetchall()
        def present(row):
            return {'id':str(row['id']), 'number':row['number'], 'current':row['current'],
                    'capturedAt':views.iso(row['captured_at']), 'hasOriginal':row['original']}
        result = {'items':[present(row) for row in rows[:30]], 'hasMore':len(rows)>30}
        if selected and all(row['id'] != selected for row in rows[:30]):
            match = db.execute(columns+' AND v.id=%s', (source_id,selected)).fetchone()
            if match:
                result['selected'] = present(match)
        return result


def edition_file(row):
    from mimetypes import guess_extension
    if not row or not row['original_blob']:
        intake.fail('original_not_found', 404)
    extension = guess_extension(row['media_type'] or 'application/octet-stream') or '.bin'
    return FileResponse(blobs.path(row['original_blob']), media_type='application/octet-stream',
                        filename=f"source-{row['edition_id']}{extension}",
                        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@app.get('/sources/{source_id}/editions/{version_id}/original')
def source_original(source_id: UUID, version_id: UUID):
    with connect() as db:
        row = db.execute("""SELECT v.id AS edition_id,v.original_blob,v.media_type FROM versions v
            JOIN sources s ON s.id=v.source_id WHERE s.id=%s AND v.id=%s
            AND (s.kind='file' OR v.media_type='application/pdf')""",
                         (source_id,version_id)).fetchone()
    return edition_file(row)


def bibliography(db, source_id, *, lock=False):
    row = db.execute("""SELECT s.display_name,s.edition,v.id AS version_id,
        coalesce(v.publication_date,CASE WHEN v.number=1 THEN s.publication_date END) AS publication_date
        FROM sources s JOIN versions v ON v.source_id=s.id AND v.current
        WHERE s.id=%s""" + (' FOR UPDATE OF s,v' if lock else ''), (source_id,)).fetchone()
    if not row:
        intake.fail('source_not_found', 404)
    return {'displayName': row['display_name'], 'edition': row['edition'],
            'versionId': str(row['version_id']), 'publicationDate': row['publication_date']}


@app.get('/sources/{source_id}/bibliography')
def source_bibliography(source_id: UUID):
    with connect() as db:
        return bibliography(db, source_id)


@app.get('/sources/{source_id}/captured')
def captured(source_id: UUID, q: str = '', offset: int = 0, documentId: UUID | None = None, language: str | None = None, editions: bool = False):
    with connect() as db:
        version = db.execute('SELECT id,web_recipe FROM versions WHERE source_id=%s AND ' +
                             ('id=%s' if documentId else 'current'), (source_id, documentId) if documentId else (source_id,)).fetchone()
        if not version:
            if documentId:
                intake.fail('source_version_not_found', 404)
            return {'items': [], 'total': 0, **({'languages': []} if editions else {})}
        params = {'version': version['id'], 'raw': version['web_recipe'] is not None, 'q': q.strip()[:200],
                  'language': language, 'offset': max(0, offset)}
        where = """ FROM pages p LEFT JOIN captured_documents c ON c.id=p.id
            WHERE p.version_id=%(version)s AND (NOT %(raw)s OR c.id IS NOT NULL)
            AND (%(language)s::text IS NULL OR c.language=%(language)s)
            AND (%(q)s='' OR strpos(lower(p.text),lower(%(q)s))>0 OR strpos(lower(p.title),lower(%(q)s))>0)"""
        rows = db.execute("""SELECT p.id,p.number,p.title,p.url,p.sha256,p.image_blob,p.captured_at,
            substring(p.text FROM greatest(1,strpos(lower(p.text),lower(%(q)s))-240) FOR 16000) AS text""" +
            where + ' ORDER BY p.number,p.id LIMIT 30 OFFSET %(offset)s', params).fetchall()
        total = db.execute('SELECT count(*) AS n' + where, params).fetchone()['n']
        languages = db.execute('SELECT DISTINCT language FROM captured_documents WHERE version_id=%s ORDER BY language',
                               (version['id'],)).fetchall() if editions else []
        return {'items': [{'id': str(row['id']), 'pageNumber': row['number'], 'title': row['title'],
                           'text': row['text'], 'sourceUrl': row['url'], 'sha256': row['sha256'],
                           'imageUrl': f"/api/workspace/v1/pages/{row['id']}/image" if row['image_blob'] else None,
                           'capturedAt': views.iso(row['captured_at'])} for row in rows], 'total': total,
                **({'versionId': str(version['id']), 'languages': [r['language'] for r in languages]} if editions else {})}


@app.get('/sources/{source_id}/pdf-links')
def pdf_links(source_id: UUID):
    with connect() as db:
        rows = db.execute('SELECT * FROM discovered_pdfs WHERE source_id=%s ORDER BY discovered_at,id', (source_id,)).fetchall()
        return {'items': [{'id': str(row['id']), 'url': row['url'], 'label': row['label'], 'decision': row['decision'],
                           'sourceId': str(row['child_id']) if row['child_id'] else None, 'monitorMinutes': row['monitor_minutes'],
                           'referrers': db.execute('SELECT DISTINCT page_url AS url,label FROM pdf_referrers WHERE pdf_id=%s', (row['id'],)).fetchall()} for row in rows]}


@app.post('/pdf-links/{pdf_id}/decision')
async def choose_pdf(pdf_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        row = intake.choose_pdf(db, request.headers['x-engine-actor'], pdf_id, body['decision'], body.get('monitorMinutes'))
        return {'id': str(row['id']), 'decision': row['decision'], 'sourceId': str(row['child_id']) if row['child_id'] else None}


@app.get('/pages/{page_id}/image')
def image(page_id: UUID):
    with connect() as db:
        row = db.execute('SELECT image_blob FROM pages WHERE id=%s', (page_id,)).fetchone()
        if not row or not row['image_blob']:
            intake.fail('page_image_not_found', 404)
        return FileResponse(blobs.path(row['image_blob']), media_type='image/png', headers={'Cache-Control': 'private, max-age=31536000, immutable'})


@app.get('/pages/{page_id}/text')
def page_text(page_id: UUID, excerpt: bool = False, q: str = ''):
    from fastapi.responses import PlainTextResponse
    with connect() as db:
        if excerpt:
            row = db.execute("""SELECT substring(text FROM greatest(1,strpos(lower(text),lower(%s))-600) FOR 4000)
                AS text FROM pages WHERE id=%s""", (q[:200],page_id)).fetchone()
        else:
            row = db.execute('SELECT text FROM pages WHERE id=%s', (page_id,)).fetchone()
        if not row:
            intake.fail('page_not_found', 404)
    return PlainTextResponse(row['text'], headers={'Cache-Control': 'private, no-store',
                                                  'X-Content-Type-Options': 'nosniff'})


@app.get('/pages/{page_id}/original')
def captured_original(page_id: UUID):
    with connect() as db:
        row=db.execute("""SELECT p.*,v.original_blob,v.media_type,v.id AS edition_id,s.kind FROM pages p
            JOIN versions v ON v.id=p.version_id JOIN sources s ON s.id=v.source_id WHERE p.id=%s""",(page_id,)).fetchone()
        if not row:intake.fail('original_not_found',404)
        if row['kind']=='file' or row['media_type']=='application/pdf':
            return edition_file(row)
        refs=(row['web_evidence'] or {}).get('sourceBlocks',[])
        if refs:
            row=db.execute('SELECT blob,id FROM pages WHERE id=%s',(refs[0]['captureId'],)).fetchone()
        return FileResponse(blobs.path(row['blob']),media_type='text/plain',filename=f'captured-{row["id"]}.html',
            headers={'Cache-Control':'private, max-age=31536000, immutable','X-Content-Type-Options':'nosniff'})


@app.patch('/sources/{source_id}/label')
async def label(source_id: UUID, request: Request):
    body = await request.json()
    name = str(body['displayName']).strip()
    if not name or len(name) > 500:
        intake.fail('invalid_source_name', 400)
    publication=body.get('publicationDate')
    if publication is not None:
        import re
        from datetime import date
        if not isinstance(publication,str) or not re.fullmatch(r'\d{4}(?:-\d{2}(?:-\d{2})?)?',publication):
            intake.fail('invalid_publication_date',400)
        try:date.fromisoformat(publication+'-01-01' if len(publication)==4 else publication+'-01' if len(publication)==7 else publication)
        except ValueError:intake.fail('invalid_publication_date',400)
    with connect() as db:
        if 'expected' in body:
            before = bibliography(db, source_id, lock=True)
            if before != body['expected']:
                intake.fail('source_metadata_changed', 409)
            if (before['displayName'],before['edition'],before['publicationDate']) == (name,body.get('edition'),publication):
                return {'id': str(source_id)}
        if not db.execute('UPDATE sources SET display_name=%s,edition=%s,publication_date=CASE WHEN %s AND EXISTS(SELECT 1 FROM versions v WHERE v.source_id=sources.id AND v.current AND v.number=1) THEN %s ELSE publication_date END WHERE id=%s RETURNING id',
                          (name, body.get('edition'), 'publicationDate' in body, publication, source_id)).fetchone():
            intake.fail('source_not_found', 404)
        if 'publicationDate' in body:
            db.execute('UPDATE versions SET publication_date=%s WHERE source_id=%s AND current AND publication_date IS DISTINCT FROM %s',
                       (publication,source_id,publication))
        audit(db, request.headers['x-engine-actor'], 'source.label', source_id, {'displayName': name, **({'publicationDate':publication} if 'publicationDate' in body else {})})
        from .climb_assembly import request as request_assembly
        for version in db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source_id,)).fetchall():
            request_assembly(db,version['id'])
    return {'id': str(source_id)}


@app.put('/sources/{source_id}/auto-publish')
async def source_auto_publish(source_id: UUID, request: Request):
    body = await request.json()
    enabled = body['enabled']
    with connect() as db:
        row = db.execute("SELECT coalesce(auto_publish,kind='file') AS enabled,retired_at FROM sources WHERE id=%s FOR UPDATE", (source_id,)).fetchone()
        if not row:
            intake.fail('source_not_found', 404)
        if row['retired_at'] or ('expectedEnabled' in body and body['expectedEnabled'] != row['enabled']):
            intake.fail('source_review_setting_changed')
        if enabled == row['enabled']:
            return {'enabled': enabled}
        db.execute('UPDATE sources SET auto_publish=%s WHERE id=%s', (enabled, source_id))
        audit(db, request.headers['x-engine-actor'], 'source.auto_publish', source_id, {'enabled': bool(enabled)})
        return {'enabled': bool(enabled)}


@app.put('/sources/{source_id}/fact-visibility')
async def fact_visibility(source_id: UUID, request: Request):
    intake.fail('record_visibility_retired',410)


@app.post('/web-sources')
async def web_source(request: Request):
    body = await request.json()
    url = capture.normalized_url(body['startUrl'])
    scope = body.get('crawlConfig', {}).get('scope', 'website')
    interval = body.get('checkIntervalMinutes', 43200)
    if scope not in ('page', 'section', 'website') or type(interval) is not int or not 5 <= interval <= 525600:
        intake.fail('invalid_monitoring_options', 400)
    from .web_inventory import RECIPE, submitted_path, website_root
    classify = scope=='website' and submitted_path(url) and not capture.pdf_url(url)
    if capture.pdf_url(url):
        scope = 'page'
    elif scope == 'website' and not classify:
        url = website_root(url)
    with connect() as db:
        source = intake.accept(db, request.headers['x-engine-actor'], f'web:{url}:{scope}', 'web', body.get('displayName') or url,
                               url=url, scope=scope, monitoring=interval, web_recipe=RECIPE, reuse_page_pdf=classify)
    now = views.iso(source['created_at'])
    return {'webSource': {'id': str(source['id']), 'displayName': source['display_name'], 'startUrl': source['url'],
                          'normalizedUrl': source['url'], 'monitoringStatus': 'active', 'checkIntervalMinutes': interval,
                          'crawlConfig': {'scope': source['scope']}, 'sourceRights': body.get('sourceRights') or '',
                          'lastCheckedAt': None, 'nextCheckAt': now, 'createdAt': now, 'updatedAt': now}, 'check': None}


@app.get('/source-defaults')
def defaults():
    with connect() as db:
        row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    return row['configuration']['sourceDefaults'] if row else {'scope': 'website', 'checkIntervalMinutes': 43200}


@app.get('/settings')
def import_defaults():
    with connect() as db:
        row = db.execute("SELECT revision, configuration->'sourceDefaults' AS defaults FROM settings WHERE id=1").fetchone()
        if not row:
            intake.fail('provider_configuration_unavailable', 503)
        return {'revision': row['revision'], 'sourceDefaults': row['defaults']}


@app.get('/settings/providers')
def import_providers():
    from .import_settings import provider_settings
    with connect() as db:
        row = db.execute('SELECT revision,configuration FROM settings WHERE id=1').fetchone()
        if not row:
            intake.fail('provider_configuration_unavailable', 503)
        health = {str(a['connection_id']): a['state'] for a in db.execute('SELECT connection_id,state FROM connection_health')}
        from .provider_spend import snapshots
        from .provider_admission import limits
        from .model_policy import key as model_key
        from .import_settings import choices
        bank=choices(row['configuration']);profiles={}
        for plan in db.execute("SELECT task,task_profile,revision,statistics FROM model_routing_plans WHERE task_profile<>'legacy'"):
            profiles.setdefault(plan['task'],[]).append({'profile':plan['task_profile'],'revision':plan['revision'],
                'models':[{'choiceId':identifier,'cases':stats.get('cases',0),'sources':stats.get('sources',0),
                    'qualified':stats.get('qualified',False),'passed':stats.get('passed',0),'failed':stats.get('failed',0)}
                    for identifier,choice in bank.items() if (stats:=plan['statistics'].get(model_key(choice)))]})
        cooldowns={item['key'].removeprefix('provider:'):{'reason':item['reason'],'seconds':item['seconds']}
            for item in limits(db) if item['key'].startswith('provider:') and item.get('seconds',0)>0}
        return provider_settings(row['configuration'],health,row['revision'],
            budgets=snapshots(db,row['configuration']['connections']),cooldowns=cooldowns,profiles=profiles)


@app.put('/settings/providers/budget')
async def save_provider_budget(request: Request):
    from decimal import Decimal, InvalidOperation
    from .accounts import lookup
    from .provider_spend import bootstrap
    body=await request.json()
    try:
        if set(body)!={'expectedRevision','connectionId','monthlyLimit'} or isinstance(body['monthlyLimit'],bool): raise ValueError()
        amount=Decimal(str(body['monthlyLimit']))*1_000_000
        if not amount.is_finite() or amount!=amount.to_integral_value() or not 0<=amount<=1_000_000_000_000: raise ValueError()
    except (ValueError,TypeError,InvalidOperation): intake.fail('invalid_monthly_limit',400)
    with connect() as db:
        row=db.execute('SELECT revision,configuration FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if not row or row['revision']!=body['expectedRevision']: intake.fail('settings_revision_changed')
        account=lookup(row['configuration'],body['connectionId'])
        if account['access_type']!='api': intake.fail('api_account_required',400)
        ledger=bootstrap(db,account)
        changed=db.execute('''UPDATE provider_spend_accounts SET monthly_limit_microusd=%s,updated_at=now()
            WHERE account_key=%s AND monthly_limit_microusd<>%s RETURNING account_key''',(int(amount),ledger['account_key'],int(amount))).fetchone()
        if not changed: return {'revision':row['revision']}
        revision=row['revision']+1
        db.execute('UPDATE settings SET revision=%s,updated_at=now() WHERE id=1',(revision,))
        audit(db,request.headers['x-engine-actor'],'connection.monthly_budget',account['id'],{'monthlyLimitMicrousd':int(amount),'revision':revision})
        return {'revision':revision}


@app.put('/settings/providers/backups')
async def save_import_backups(request: Request):
    return await save_import_policy(request, routing=False)


@app.put('/settings/providers/routing')
async def save_import_routing(request: Request):
    return await save_import_policy(request, routing=True)


async def save_import_policy(request, *, routing):
    from .import_settings import change_backups, change_routing
    body = await request.json()
    with connect() as db:
        row = db.execute('SELECT revision,configuration FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if not row or row['revision'] != body.get('expectedRevision'):
            intake.fail('settings_revision_changed')
        configuration = row['configuration']
        try:
            if routing:
                changed = change_routing(configuration, body)
            else:
                changed = change_backups(configuration, body['task'], body['backups'])
        except (KeyError, TypeError, ValueError):
            intake.fail('invalid_task_configurations' if routing else 'invalid_backup_models', 400)
        if not changed:
            return {'revision': row['revision']}
        revision = row['revision'] + 1
        db.execute('UPDATE settings SET revision=%s,configuration=%s,updated_at=now() WHERE id=1', (revision, Jsonb(configuration)))
        audit(db, request.headers['x-engine-actor'], 'settings.routing', None, {'revision': revision, 'task': body['task']})
        return {'revision': revision}


@app.get('/processing-settings')
@app.get('/model-settings')
def model_settings(request: Request):
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        if not row:
            intake.fail('provider_configuration_unavailable', 503)
        result = row['configuration']['modelView'].copy()
        result['revision'] = row['revision']
        result['routing'] = row['configuration']['routing']
        result['sourceDefaults'] = row['configuration']['sourceDefaults']
        attempts = db.execute('''SELECT connection_id,state,usage,created_at,finished_at,error_code
            FROM agent_attempts ORDER BY created_at DESC LIMIT 10000''').fetchall()
        result['activity'] = account_activity(attempts)
        old_connections = {item['id']: item for item in result['connections']}
        account_health = {str(item['connection_id']):item for item in db.execute('SELECT * FROM connection_health').fetchall()}
        result['connections'] = []
        for account in row['configuration']['connections']:
            capabilities = account['capabilities'].copy()
            capabilities.pop('credentialGeneration',None)
            if capabilities.get('archivedAt'):
                capabilities['archivedAt'] = datetime.fromisoformat(capabilities['archivedAt']).isoformat()
            connection = old_connections.get(account['id'], {
                'id': account['id'], 'health': 'untested', 'lastCheckedAt': None, 'lastErrorCode': None,
                'providerStatus': {'state': 'unknown', 'source': 'observed', 'observedAt': None, 'usedPercent': None, 'resetAt': None, 'detail': None}}).copy()
            connection.update(name=account['name'], provider=account['provider'], accessType=account['access_type'], endpoint=account.get('endpoint'),
                enabled=account['enabled'], capabilities=capabilities, authenticationState='connected' if account.get('credential_file') else
                'disconnected' if account['capabilities'].get('archivedAt') else 'not_connected',
                credentialFingerprintSuffix=account['capabilities'].get('credentialFingerprintSuffix'),
                assignedRoutes=[task for task, policy in row['configuration']['routing']['tasks'].items() if any(choice and choice['provider']==account['provider']
                    and choice['accessType']==account['access_type'] for choice in [policy['primary'], *policy.get('fallbacks', [])])])
            calls = [call for call in attempts if str(call['connection_id']) == connection['id']]
            connection['activity'] = account_activity(calls)
            if calls:
                connection['lastCheckedAt'] = views.iso(calls[0]['finished_at'] or calls[0]['created_at'])
                connection['lastErrorCode'] = calls[0]['error_code']
                connection['health'] = 'ready' if calls[0]['state'] == 'succeeded' else 'waiting'
            health=account_health.get(account['id'])
            if health and health['state']!='available':
                connection['health']='error' if health['state']=='reauth_required' else 'waiting'
                connection['lastErrorCode']=health['reason'] or 'credential_verification_pending'
            result['connections'].append(connection)
        result['checks'] = [{'id': str(item['id']), 'connectionId': str(item['connection_id']), 'model': item['input']['model'],
            'reasoningSettings': item['input'].get('reasoningSettings', {}), 'needsVision': item['input'].get('needsVision', False),
            'state': item['state'], 'errorCode': item['error_code'], 'createdAt': views.iso(item['created_at'])}
            for item in db.execute("SELECT * FROM account_tasks WHERE kind='test' ORDER BY created_at DESC LIMIT 100").fetchall()]
        backup = db.execute("SELECT completed_at,completed_at>now()-interval '36 hours' AS fresh FROM engine_backups ORDER BY completed_at DESC LIMIT 1").fetchone()
        result['health'] = {**result['health'], 'paused': row['paused'], 'backupFresh': bool(backup and backup['fresh']), 'backupCompletedAt': views.iso(backup['completed_at']) if backup else None,
                            'activeCalls': sum(call['state'] == 'running' for call in attempts),
                            'pendingDeliveries': db.execute("SELECT count(*) AS n FROM climb_outbox WHERE state NOT IN ('delivered','superseded')").fetchone()['n'],
                            'waitingDeliveries': db.execute("SELECT count(*) AS n FROM climb_outbox WHERE state='waiting'").fetchone()['n']}
        if request.url.path == '/processing-settings':
            result.pop('routing', None)
            result.pop('checks', None)
        return result


@app.put('/task-routing')
@app.put('/source-defaults')
async def save_settings(request: Request):
    body = await request.json()
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if not row or row['revision'] != body['expectedRevision']:
            intake.fail('settings_revision_changed')
        key = 'routing' if request.url.path == '/task-routing' else 'sourceDefaults'
        configuration = row['configuration']
        if configuration[key] == body[key]:
            return {'revision': row['revision'], **({'checksQueued': False} if key == 'routing' else {})}
        configuration[key] = body[key]
        db.execute('UPDATE settings SET revision=revision+1,configuration=%s,updated_at=now() WHERE id=1', (Jsonb(configuration),))
        audit(db, request.headers['x-engine-actor'], 'settings.' + key, None, {'revision': row['revision'] + 1})
    return {'revision': row['revision'] + 1, **({'checksQueued': False} if key == 'routing' else {})}


@app.get('/model-results')
def model_results(task: str | None = None, accountId: str | None = None, model: str | None = None, offset: int = 0):
    with connect() as db:
        settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
        accounts = {item['id']: item['name'] for item in settings['configuration']['connections']} if settings else {}
        where = '(%s::text IS NULL OR task=%s) AND (%s::text IS NULL OR connection_id::text=%s) AND (%s::text IS NULL OR model=%s)'
        values = (task, task, accountId, accountId, model, model)
        rows = db.execute('SELECT * FROM agent_attempts WHERE ' + where + ' ORDER BY created_at DESC LIMIT 30 OFFSET %s',
                          (*values, max(0, offset))).fetchall()
        total = db.execute('SELECT count(*) AS n FROM agent_attempts WHERE ' + where, values).fetchone()['n']
    return {'asOf': views.iso(datetime.now(timezone.utc)), 'total': total,
            'items': [{'id': str(row['id']), 'task': row['task'], 'model': row['model'], 'provider': row['provider'],
                       'connectionId': str(row['connection_id']), 'accountName': accounts.get(str(row['connection_id']), 'Provider account'),
                       'reasoningSettings': row['reasoning_settings'], 'reasoningEffort': row['reasoning_settings'].get('reasoning.effort', 'model_default'),
                       'reasoningBudget': None, 'state': row['state'], 'errorCode': row['error_code'], 'createdAt': views.iso(row['created_at']),
                       'finishedAt': views.iso(row['finished_at']), 'configurationKey': str(row['settings_revision']),
                       'selection': {'settingsRevision': row['settings_revision']}, 'assessments': []} for row in rows]}


@app.get('/routing-preview')
def routing_preview():
    from .db import digest
    with connect() as db:
        row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
        if not row:
            return {'previews': []}
        config = row['configuration']
        from .connection_health import states
        cooldown = {item['key'] for item in db.execute('SELECT key FROM cooldowns WHERE until_at>now()').fetchall()}
        cooldown.update(item['key'] for item in states(db))
        from .model_learning import preview as learning_preview
        learned=learning_preview(db,config)
    previews = []
    for task, policy in config['routing']['tasks'].items():
        candidates, excluded = [], []
        from climbing_ingest_worker.task_routing import primary_count,access_checked
        learning=learned.get(task)
        choices=learning['ordering'] if learning else [policy['primary'], *policy.get('fallbacks', [])]
        for index, choice in enumerate(choices):
            position=max(0,index-primary_count(policy)+1)
            if not choice:
                continue
            from .model_policy import key as model_key
            statistics=learning['statistics'].get(model_key(choice),{}) if learning else {}
            for connection in config['connections']:
                if connection['provider'] != choice['provider'] or connection['access_type'] != choice['accessType']:
                    continue
                available = connection['enabled'] and bool(connection.get('credential_file')) and 'provider:' + connection['id'] not in cooldown
                candidates.append({'connectionId': connection['id'], 'provider': choice['provider'], 'model': choice['model'],
                    'accessType': choice['accessType'], 'endpoint': choice.get('endpoint'), 'reasoningSettings': choice.get('reasoningSettings', {}),
                    'accessChecked': access_checked(connection,choice['model'],choice.get('reasoningSettings',{}),True), 'available': available,
                    'preferred': connection['id'] in choice.get('accountPreferences', []) or connection['id'] == config['routing'].get('preferredAccountId'),
                    'basis': 'primary' if position == 0 else 'fallback', 'position': position,
                    'assessed': statistics.get('cases',0), 'passed': statistics.get('passed',0), 'failed': statistics.get('failed',0),
                    'reason': ('learned_task_order' if learning else 'configured_route') if available else 'provider_account_unavailable', 'configurationKey': model_key(choice)})
        candidates.sort(key=lambda item: item['accessType'] != 'subscription')
        previews.append({'task': task, 'asOf': views.iso(datetime.now(timezone.utc)), 'candidates': candidates, 'excluded': excluded,
                         **({'learning':{k:learning[k] for k in ('revision','policy')}} if learning else {}),
                         'candidateCount': len(candidates), 'excludedCount': 0, 'next': next((item for item in candidates if item['available'] and item['accessChecked']), None)})
    return {'previews': previews}


@app.post('/uploads')
async def create_upload(request: Request):
    body = await request.json()
    with connect() as db:
        return intake.create_upload(db, request.headers['x-engine-actor'], body)


@app.get('/uploads/{upload_id}')
def upload(upload_id: UUID, request: Request):
    with connect() as db:
        return intake.upload_status(intake.get_upload(db, request.headers['x-engine-actor'], upload_id))


@app.put('/uploads/{upload_id}/chunks/{offset}')
async def upload_chunk(upload_id: UUID, offset: int, request: Request):
    data = bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data) > 8388608:
            intake.fail('chunk_too_large', 413)
    with connect() as db:
        return intake.upload_chunk(db, request.headers['x-engine-actor'], upload_id, offset, data, request.headers.get('x-upload-sha256', ''))


@app.post('/uploads/{upload_id}/complete')
def finish_upload(upload_id: UUID, request: Request):
    with connect() as db:
        return intake.finish_upload(db, request.headers['x-engine-actor'], upload_id)


@app.post('/sources/{source_id}/decisions/prepare')
async def prepare_decisions(source_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        return review.prepare(db, request.headers['x-engine-actor'], str(source_id), body)


@app.post('/sources/{source_id}/decisions/commit')
async def commit_decisions(source_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        return review.commit(db, request.headers['x-engine-actor'], str(source_id), body['requestId'], body.get('authorization'))


@app.post('/approval-seal')
async def approval_seal(request: Request):
    body = await request.json()
    with connect() as db:
        return review.proof(db, body)


def _climb_seal(body):
    from .climb_assembly import proof
    from . import facility_assembly
    with connect() as db:
        try:
            # The owner asks the same producer seal route for climbs and facility contributions; the request names which.
            if isinstance(body, dict) and body.get('contract') == facility_assembly.SEAL_REQUEST:
                return facility_assembly.proof(db, body)
            return proof(db, body)
        except ValueError as error:
            raise HTTPException(409, {'error': str(error)}) from error


@app.post('/climb-seal')
async def climb_seal(request: Request):
    from starlette.concurrency import run_in_threadpool
    body = await request.json()
    # The proof reads the database and the owner snapshot; never on the event loop.
    return await run_in_threadpool(_climb_seal, body)


@app.get('/automation-control')
def automation():
    with connect() as db:
        row = db.execute('SELECT revision FROM settings WHERE id=1').fetchone()
    return {'state': 'suspended', 'revision': row['revision']}


@app.post('/automation-control')
async def change_automation(request: Request):
    body = await request.json()
    if body.get('action') == 'suspend':
        return automation()
    if body.get('action') == 'continue':
        return scheduler_retired()
    intake.fail('invalid_automation_action', 400)


@app.get('/sources/{source_id}/monitoring')
def monitoring(source_id: UUID):
    with connect() as db:
        row = db.execute('SELECT * FROM sources WHERE id=%s', (source_id,)).fetchone()
        if not row: intake.fail('source_not_found', 404)
        from .operation_modes import current
        mode = current(db)
    return {'url': row['url'], 'minutes': row['monitor_minutes'], 'scope': row['scope'], 'retired': row['retired_at'] is not None,
            'autoPublish': row['auto_publish'] if row['auto_publish'] is not None else row['kind'] == 'file', 'operationMode': mode}


@app.put('/sources/{source_id}/monitoring')
async def change_monitoring(source_id: UUID, request: Request):
    from .db import enqueue, uid
    body = await request.json(); minutes = body.get('minutes')
    if minutes is not None and (type(minutes) is not int or not 5 <= minutes <= 525600): intake.fail('invalid_monitor_interval', 400)
    with connect() as db:
        row = db.execute('SELECT * FROM sources WHERE id=%s FOR UPDATE', (source_id,)).fetchone()
        if not row or not row['url'] or row['retired_at']: intake.fail('source_not_monitored')
        if 'expectedMinutes' in body and row['monitor_minutes'] != body['expectedMinutes']:
            intake.fail('monitoring_schedule_changed')
        if row['monitor_minutes'] == minutes:
            return {'ok': True}
        key = None
        if minutes:
            number = db.execute('SELECT max(number)+1 AS n FROM versions WHERE source_id=%s', (source_id,)).fetchone()['n']
            key = f'monitor:{source_id}:{uid()}'
            enqueue(db, 'monitor', key, [str(source_id), number], delay=minutes * 60)
        db.execute('UPDATE sources SET monitor_minutes=%s,monitor_workflow_id=%s,next_check_at=CASE WHEN %s::int IS NULL THEN NULL ELSE now()+make_interval(mins=>%s) END WHERE id=%s',
                   (minutes, key, minutes, minutes, source_id))
        audit(db, request.headers['x-engine-actor'], 'source.monitoring', source_id, {'minutes': minutes})
    return {'ok': True}


@app.post('/sources/{source_id}/remove')
async def retire_source(source_id: UUID, request: Request):
    body = await request.json()
    if body.get('confirmSourceId') != str(source_id): intake.fail('source_confirmation_required', 400)
    with connect() as db:
        source = db.execute('SELECT retired_at FROM sources WHERE id=%s FOR UPDATE', (source_id,)).fetchone()
        if not source:
            intake.fail('source_not_found', 404)
        prior = db.execute('SELECT id FROM climb_withdrawal_requests WHERE source_id=%s', (source_id,)).fetchone()
        if source['retired_at'] and prior:
            return {'id': str(prior['id']), 'sourceId': str(source_id)}
        db.execute('UPDATE sources SET retired_at=coalesce(retired_at,now()),monitor_minutes=NULL,next_check_at=NULL WHERE id=%s', (source_id,))
        db.execute("UPDATE deliveries SET state='revoked',error_code='source_retired' WHERE version_id IN(SELECT id FROM versions WHERE source_id=%s) AND state<>'delivered'", (source_id,))
        db.execute('INSERT INTO climb_withdrawal_requests(source_id,id,actor_id,reason) VALUES(%s,%s,%s,%s) ON CONFLICT(source_id) DO NOTHING',
            (source_id,body['requestId'],request.headers['x-engine-actor'],'The source was retired by its reviewer'))
        from .climb_assembly import request as assemble_request
        for v in db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source_id,)).fetchall():assemble_request(db,v['id'])
        # A previously prepared source withdrawal keeps its original receipt.
        receipt = str(prior['id']) if prior else body['requestId']
        audit(db, request.headers['x-engine-actor'], 'source.retired', source_id, {'requestId': receipt})
    return {'id': receipt, 'sourceId': str(source_id)}

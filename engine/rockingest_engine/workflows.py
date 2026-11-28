from __future__ import annotations

import hashlib
import logging
import os
import time

from dbos import DBOS
from psycopg.types.json import Jsonb

from . import blobs, capture, extract, locations, semantics
from .db import connect, canonical, digest, uid, stable_id, add_unit, enqueue, schedule_next, audit


def pdf_link(db, source_id, version_id, url, label, referrer):
    pdf_id = stable_id(str(source_id), url)
    db.execute('''INSERT INTO discovered_pdfs(id,source_id,url,label) VALUES(%s,%s,%s,%s)
                  ON CONFLICT(source_id,url) DO NOTHING''', (pdf_id, source_id, url, label[:500]))
    db.execute('''INSERT INTO pdf_referrers(pdf_id,version_id,page_url,label) VALUES(%s,%s,%s,%s)
                  ON CONFLICT DO NOTHING''', (pdf_id, version_id, referrer, label[:500]))


def interpret_page(db, page):
    from .interpretation import enabled
    if enabled(db): return  # Source manifest owns interpretation, not layout.
    from .web_inventory import RECIPE as WEB_RECIPE
    web_version=db.execute('SELECT web_recipe FROM versions WHERE id=%s',(page['version_id'],)).fetchone()
    if web_version.get('web_recipe')==WEB_RECIPE and not db.execute('''SELECT 1 FROM review_document_pages p
        JOIN review_documents d ON d.id=p.document_id WHERE p.page_id=%s AND d.complete''',(page['id'],)).fetchone():
        return
    original = db.execute('SELECT kind,input FROM units WHERE id=%s', (page['unit_id'],)).fetchone()
    if page.get('container_page_id') or (original['kind']=='asset' and original['input'].get('componentOnly')):
        return
    if original['kind']=='capture' and not page.get('web_evidence'):
        return  # The HTML and its captured images must be rendered together first.
    version = db.execute('SELECT media_type,capture_closed FROM versions WHERE id=%s', (page['version_id'],)).fetchone()
    if version['media_type'] == 'application/pdf' and not version['capture_closed']:
        return  # Interpret only after the guide's context is available.
    context = []
    if version['media_type'] == 'application/pdf':
        text_size = db.execute('SELECT sum(length(text)) AS n FROM pages WHERE version_id=%s', (page['version_id'],)).fetchone()['n'] or 0
        context = db.execute('''SELECT p.* FROM pages p WHERE p.version_id=%s AND p.number<>%s
            AND (%s OR p.number=1 OR p.number BETWEEN %s AND %s) ORDER BY p.number''',
            (page['version_id'], page['number'], text_size <= 60000, page['number']-2, page['number']+1)).fetchall()
    if page.get('url') and page.get('image_blob'):
        original = db.execute('SELECT kind,input FROM units WHERE id=%s', (page['unit_id'],)).fetchone()
        referrer = original['input'].get('referrer')
        if referrer:
            context = db.execute('SELECT * FROM pages WHERE version_id=%s AND url=%s', (page['version_id'], referrer)).fetchall()
    context = [{**{k: str(p[k]) if k in ('id', 'version_id') else p[k]
                for k in ('id', 'version_id', 'number', 'text', 'title', 'url', 'sha256', 'image_blob')},
                **({'web_evidence': {'manifestSha256': p['web_evidence']['manifestSha256']},
                    'geometry': {'layers': [{'text': semantics.evidence_text(p)}]}} if p.get('web_evidence') else {})}
               for p in context]
    structure = ''
    web = page.get('web_evidence')
    if web:
        from .source_context import RECIPE as CONTEXT_RECIPE, website_context
        context = website_context(db, page)
    evidence_text=semantics.evidence_text(page)
    maximum = 6000 if len(evidence_text) > 9000 else 12000
    if original['kind'] in ('capture','document_page'):
        from bs4 import BeautifulSoup
        document = BeautifulSoup(blobs.read(web['normalizedHtmlSha256'] if web else page['blob']), 'html.parser')
        structure = '\n'.join(node.get_text(' | ', strip=True) for node in document.select('h1,h2,h3,h4,h5,h6,tr'))[:60000]
        if document.select_one('tr'):
            maximum = 2500  # Dense table rows produce more structured output than prose.
    from .empty_web_text import image_regions
    images = image_regions(page) if web else []
    segments = [] if images and not evidence_text.strip() else [
        (offset, text, None) for offset, text in extract.segments(evidence_text, maximum)]
    if web and not segments and not web['imageRegions']:
        segments=[(0,'',None)]  # Independently check an empty/link-only page too.
    if page.get('image_blob') and len(page['text'].strip()) < 120 and not page.get('web_evidence'):
        # Sparse native text often means a topo/map embedded as a raster image.
        # Bounded visual bands avoid truncating dense maps into a single output.
        segments = [(index, page['text'], dict(x=0, y=index/3, width=1, height=1/3)) for index in range(3)]
    overview = original['kind']!='capture' and __import__('re').search(r'(?im)^\s*(?:CLASSIC\s+PROBLEMS|PROBLEMAS\s+CL[ÁA]SSICOS)\b', page['text']) is not None
    obsolete = [str(f['id']) for f in db.execute('''SELECT f.id FROM facts f WHERE f.page_id=%s
        AND f.subject_kind IN ('problem','route','pitch') AND NOT f.superseded
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)''', (page['id'],)).fetchall()] if overview else []
    for offset, text, bounds in segments:
        add_unit(db, page['version_id'], 'extract', f"{semantics.RECIPE}:{page['id']}:{offset}" + (':'+web['manifestSha256'] if web else '') + (':overview-v1' if overview else ''),
                 {'pageId': str(page['id']), 'recipe': semantics.RECIPE, 'offset': offset, 'text': text,
                  'context': context, 'structure': structure, **({'visualBounds': bounds, 'visualDetail': True} if bounds else {}),
                  **({'evidenceScope': 'text', 'webEvidence': web['manifestSha256'], 'fullText': evidence_text,
                      **({'sourceContextRecipe': CONTEXT_RECIPE}
                         if version['capture_closed'] else {})} if web else {}),
                  **({'overviewPolicy': 'area-overview-v1', **({'targetIds': obsolete} if obsolete else {})} if overview else {})})
    if web:
        for index, image in images:
            bounds = image['boundingBox']
            add_unit(db, page['version_id'], 'extract', f"web-image:{page['id']}:{web['manifestSha256']}:{index}",
                     {'pageId': str(page['id']), 'recipe': semantics.RECIPE, 'text': '', 'context': context,
                      'structure': structure, 'visualBounds': bounds, 'visualDetail': True,
                      'evidenceScope': 'image', 'webEvidence': web['manifestSha256'], 'fullText': evidence_text,
                      **({'sourceContextRecipe': CONTEXT_RECIPE}
                         if version['capture_closed'] else {})})
    elif version['media_type']=='application/pdf':
        interpret_photos(db,page)
    db.execute('UPDATE pages SET interpretation_recipe=%s WHERE id=%s', (semantics.RECIPE, page['id']))


PHOTO_RECIPE = 'photo-topo-v2'


def interpret_photos(db,page):
    from .interpretation import enabled
    if enabled(db): return
    if len(page['text'].strip())<120:
        return  # Sparse map pages already have bounded visual interpretation.
    # Retrofitted pages may only have legacy extraction jobs without context.
    # Read captured guide pages directly, exactly as for a newly captured PDF.
    context=db.execute('''SELECT id,version_id,number,text,title,url,sha256,image_blob FROM pages
        WHERE version_id=%s AND number<>%s AND (number=1 OR number BETWEEN %s AND %s)
        ORDER BY number''',(page['version_id'],page['number'],page['number']-1,page['number']+1)).fetchall()
    context=[{k:str(v) if k in ('id','version_id') else v for k,v in p.items()} for p in context]
    for index,bounds in enumerate((page.get('geometry') or {}).get('imageRegions',[])):
        obsolete=[str(f['id']) for f in db.execute('''SELECT f.id FROM facts f JOIN units u ON u.id=f.unit_id
            WHERE f.page_id=%s AND u.input->>'evidenceScope'='photo'
            AND u.input->>'photoRecipe' IS DISTINCT FROM %s AND u.input->'visualBounds'=%s
            AND NOT f.superseded AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)''',
            (page['id'],PHOTO_RECIPE,Jsonb(bounds))).fetchall()]
        add_unit(db,page['version_id'],'extract',f"{PHOTO_RECIPE}:{page['id']}:{index}",
                 {'pageId':str(page['id']),'recipe':semantics.RECIPE,'text':'','context':context,
                  'visualBounds':bounds,'visualDetail':True,'evidenceScope':'photo','photoRecipe':PHOTO_RECIPE,
                  **({'targetIds':obsolete} if obsolete else {})})
        if obsolete:
            db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])',(obsolete,))
    # The replacement is durable before unfinished jobs lose eligibility.
    # attempt_unit checks this receipt again before committing provider output.
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE version_id=%s AND input->>'pageId'=%s AND input->>'evidenceScope'='photo'
        AND input->>'photoRecipe' IS DISTINCT FROM %s AND receipt IS NULL''',
        (Jsonb({'replacedByPhotoRecipe':PHOTO_RECIPE}),page['version_id'],str(page['id']),PHOTO_RECIPE))


def register_page(db, unit, result):
    page_id = stable_id(str(unit['id']), 'page')
    number = unit['input'].get('number') or db.execute('SELECT count(*)+1 AS n FROM pages WHERE version_id=%s',
                                                     (unit['version_id'],)).fetchone()['n']
    db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256,image_blob,width,height,geometry)
                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
               (page_id, unit['version_id'], unit['id'], number, result.get('url'), result.get('title', f'Page {number}'),
                result['text'], result['blob'], result.get('image_blob') or result['blob'], result.get('image_blob'), result.get('width'), result.get('height'),
                Jsonb(result['geometry']) if result.get('geometry') else None))
    if unit['kind']=='capture' and not result.get('inventoryBlob'):
        from .web_evidence import schedule
        schedule(db, db.execute('SELECT * FROM pages WHERE id=%s', (page_id,)).fetchone())
    elif unit['kind']=='asset' and (unit['input'].get('componentOnly') or unit['input'].get('referrer')):
        parent=db.execute('SELECT id FROM pages WHERE version_id=%s AND url=%s',
                          (unit['version_id'],unit['input'].get('referrer'))).fetchone()
        if parent:
            db.execute('UPDATE pages SET container_page_id=%s WHERE id=%s',(parent['id'],page_id))
    elif result.get('needs_transcription'):
        from .parser_visual import enabled as visual_enabled
        if visual_enabled(db):
            interpret_page(db, db.execute('SELECT * FROM pages WHERE id=%s', (page_id,)).fetchone())
        else:
            add_unit(db, unit['version_id'], 'transcribe', page_id, {'pageId': page_id})
    elif not result.get('blank') and (result['text'].strip() or result.get('image_blob')):
        interpret_page(db, db.execute('SELECT * FROM pages WHERE id=%s', (page_id,)).fetchone())
    return page_id


def established_text_identities(db, version_id, *, include_held=False):
    return db.execute('''SELECT e.key,e.kind,e.name,e.source_label AS label,e.identity_path AS path,e.citation
        FROM entities e WHERE e.version_id=%s AND EXISTS(
            SELECT 1 FROM facts f JOIN units u ON u.id=f.unit_id WHERE f.subject_key=e.key
            AND (f.ready OR %s) AND NOT f.superseded AND NOT f.removed
            AND coalesce(u.input->>'evidenceScope','') NOT IN ('photo','image') AND NOT (u.input ? 'visualBounds'))
        ORDER BY e.key''',(version_id,include_held)).fetchall()


def repair_visual_identities(db):
    """Recheck text and visual identities when source anchors change.

    Retain the historical audit action name; the recipe versions its wider scope.
    """
    import json
    from .image_scope import EDITABLE
    # A new visual fact carries its own complete identity evidence. Repeating an
    # unchanged name/parent/number as another review checkbox adds no claim.
    db.execute('''UPDATE facts f SET superseded=true FROM units u WHERE u.id=f.unit_id
        AND u.input ? 'visualBounds' AND f.field IN ('name','parent','source_label') AND NOT f.superseded
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
        AND EXISTS(SELECT 1 FROM facts original JOIN units origin ON origin.id=original.unit_id
            WHERE original.version_id=f.version_id AND original.subject_key=f.subject_key
            AND original.field=f.field AND original.value=f.value AND original.ready AND NOT original.superseded
            AND NOT (origin.input ? 'visualBounds'))''')
    # Filter completed checks BEFORE the batch limit. Otherwise the first thirty
    # historical versions permanently hide later work. The state includes the
    # actual text identities/citations, so a changed anchor makes checks eligible
    # again without rewriting any original receipt or recording idle scan ticks.
    versions=db.execute('''WITH anchors AS MATERIALIZED (
        SELECT v.id,(SELECT jsonb_agg(jsonb_build_array(e.key,e.kind,e.name,e.source_label,e.identity_path,e.citation) ORDER BY e.key)
            FROM entities e WHERE e.version_id=v.id AND EXISTS(
                SELECT 1 FROM facts f JOIN units origin ON origin.id=f.unit_id
                WHERE f.version_id=v.id AND f.subject_key=e.key AND f.ready AND NOT f.superseded AND NOT f.removed
                AND coalesce(origin.input->>'evidenceScope','') NOT IN ('photo','image') AND NOT (origin.input ? 'visualBounds'))) AS state
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.kind='verify' AND u.input ? 'candidateBlob'
            AND u.receipt->'assessment'->>'accepted'='true' AND EXISTS(
                SELECT 1 FROM facts f WHERE f.unit_id=u.id AND f.ready AND NOT f.superseded AND NOT f.removed)))
        SELECT a.id,md5(a.state::text) AS anchor_state FROM anchors a WHERE a.state IS NOT NULL
        AND EXISTS(SELECT 1 FROM units u WHERE u.version_id=a.id AND u.kind='verify' AND u.input ? 'candidateBlob'
            AND NOT (u.input ? 'feedbackId') AND u.receipt->'assessment'->>'accepted'='true'
            AND EXISTS(SELECT 1 FROM facts f WHERE f.unit_id=u.id AND f.ready AND NOT f.superseded AND NOT f.removed)
            AND NOT EXISTS(SELECT 1 FROM audit checked WHERE checked.action='visual_identity_checked'
                AND checked.resource_id=u.id AND checked.details->>'anchorState'=md5(a.state::text)
                AND checked.details->>'recipe'='source-identity-consistency-v2'))
        ORDER BY a.id LIMIT 30''').fetchall()
    for version in versions:
        established=established_text_identities(db,version['id'])
        if not established:
            continue
        anchor_hash=digest(established)
        units=db.execute('''SELECT u.* FROM units u WHERE u.version_id=%s AND u.kind='verify'
            AND u.input ? 'candidateBlob' AND NOT (u.input ? 'feedbackId')
            AND u.receipt->'assessment'->>'accepted'='true'
            AND EXISTS(SELECT 1 FROM facts f WHERE f.unit_id=u.id AND f.ready AND NOT f.superseded AND NOT f.removed)
            AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='visual_identity_checked' AND a.resource_id=u.id
                AND a.details->>'anchorState'=%s AND a.details->>'recipe'='source-identity-consistency-v2') ORDER BY u.ordinal LIMIT 30''',
            (version['id'],version['anchor_state'])).fetchall()
        for unit in units:
            page=db.execute('SELECT * FROM pages WHERE id=%s',(unit['input']['pageId'],)).fetchone()
            raw=json.loads(blobs.read(unit['input']['candidateBlob']))
            compiled=semantics.compile_graph(raw,page,str(unit['id']),unit['input'].get('context',[]))
            scope=semantics.identity_repair_scope(compiled,established)
            issues=scope['issues']
            targets=[]
            if issues:
                targets=[str(f['id']) for f in db.execute('''SELECT f.id FROM facts f WHERE f.unit_id=%s
                    AND f.ready AND NOT f.superseded AND NOT f.removed
                    AND (f.subject_key=ANY(%s::text[]) OR
                        (f.field IN ('parent','climb_reference') AND f.value->>'subjectKey'=ANY(%s::text[])))
                    AND '''+EDITABLE,
                    (unit['id'],scope['subjectKeys'],scope['subjectKeys'])).fetchall()]
                if targets:
                    db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])',(targets,))
                    schedule_repair(db,unit,{**unit['input'],'targetIds':targets,'repairRound':0,'repairCandidates':[]},issues)
                    schedule_next(db,unit['version_id'])
            audit(db,None,'visual_identity_checked',unit['id'],{'anchorsSha256':anchor_hash,
                'anchorState':version['anchor_state'],'issues':issues,'repairSubjects':scope['subjectKeys'],
                'repairTargets':targets,'recipe':'source-identity-consistency-v2'})


def perform(unit, source, version):
    kind, data = unit['kind'], unit['input']
    if kind == 'climb_approach_route':
        from .climb_approach_routing import perform as route_approach
        return route_approach(unit)
    if kind in ('climb_outline_read', 'climb_outline_verify'):
        from .guide_outline import perform as read_outline
        return read_outline(unit)
    if kind in ('climb_inventory_read', 'climb_inventory_verify'):
        from .climb_inventory import perform as read_inventory
        return read_inventory(unit)
    if kind in ('climb_access_assess', 'climb_access_verify'):
        from .climb_preparation import perform as assess_access
        return assess_access(unit)
    if kind == 'climb_topo_verify':
        from .climb_topos import perform as verify_topo
        return verify_topo(unit)
    if kind in ('climb_assess', 'climb_verify_absence', 'climb_photo_check'):
        from .climb_assessment import perform as assess_climb
        return assess_climb(unit)
    if kind == 'categorize_source':
        from .source_categorization import perform as categorize
        return categorize(unit)
    if kind in ('facility_read', 'facility_verify'):
        from .facility_reading import perform as read_facilities
        return read_facilities(unit)
    if kind == 'map_calibration' and data.get('stage') == 'facility_geocode':
        from .facility_reading import geocode
        return geocode(unit)
    if kind == 'map_calibration':
        from .place_positions import perform as calibrate
        with connect() as db: settings=db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        return calibrate(unit,settings)
    if kind in ('parser_observe','parser_verify_observation'):
        from .parser_component_feedback import perform as observe_component
        return observe_component(unit)
    if kind == 'parser_repair':
        from .parser_repair import perform as repair_parser
        return repair_parser(unit)
    from .interpretation import KINDS as INTERPRETATION_KINDS, perform as understand
    if kind in INTERPRETATION_KINDS:
        with connect() as db: settings=db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        return understand(unit,settings)
    if kind == 'seal_source':
        with connect() as db:
            rows = db.execute('SELECT id,url,sha256,blob,image_blob FROM pages WHERE version_id=%s ORDER BY number',
                              (unit['version_id'],)).fetchall()
            manifest = canonical(sorted([{'url': row['url'], 'sha256': row['sha256'], 'original': row['blob'],
                'image': row['image_blob']} for row in rows], key=lambda row: (row['url'] or '', row['sha256'])))
            hashes = [sha for row in rows for sha in (row['blob'], row['image_blob']) if sha]
            if version.get('web_recipe'):
                from .web_documents import source_manifest
                manifest, hashes = source_manifest(db, unit['version_id'], rows)
        # No open transaction or source lock during streaming/compression/fsync.
        return {'originalBlob': blobs.bundle(manifest, hashes)}
    if kind=='discover_web':
        if data.get('reuseUnitId'):
            with connect() as db:
                saved=db.execute('SELECT u.receipt,u.version_id FROM units u JOIN versions v ON v.id=u.version_id WHERE u.id=%s AND v.source_id=%s',
                                 (data['reuseUnitId'],source['id'])).fetchone()
                links=[r['input_key'] for r in db.execute("SELECT input_key FROM units WHERE version_id=%s AND kind='capture' ORDER BY ordinal",
                       (saved['version_id'],)).fetchall()] if saved else []
            if saved and saved['receipt'] is not None:
                # A receipt counts committed facts; it is not a perform result
                # containing fact objects. Replay only discovery evidence.
                return {'discoveryRecords':saved['receipt'].get('discoveryRecords',[]),
                        'links':links,'reusedUnitId':data['reuseUnitId']}
        from .web_documents import discover
        return discover(data['url'])
    if kind in ('plan_web','verify_web_plan','outline_web','verify_web_outline','render_document'):
        from .web_documents import perform_plan, perform_outline, render
        with connect() as db:
            handler=render if kind=='render_document' else perform_outline if kind in ('outline_web','verify_web_outline') else perform_plan
            return handler(db,unit)
    if kind in ('capture', 'download'):
        result = {'url':data['url'],'blob':data['reuseBlob'],'media':'text/html'} if data.get('reuseBlob') else capture.fetch(data['url'], pdf_consent=kind == 'download', image_only=kind == 'download' and capture.picture_url(data['url']))
        if 'data' in result:
            result['blob'] = blobs.put(result.pop('data'))
        if result.get('blob') and kind=='capture':
            if version.get('web_recipe'):
                from .web_documents import capture_page
                result=capture_page(result,prior_inventory=data.get('reuseInventoryBlob'))
            else:
                result.update(capture.html_page(blobs.read(result['blob']), result['url']))
        return result
    if kind == 'file':
        # A person's upload (not an attachment a website links to) is read with upload-scale archive limits.
        with connect() as db:
            scope = db.execute('SELECT scope FROM sources WHERE id=%s', (version['source_id'],)).fetchone()
        return capture.file_info(version['original_blob'], version['media_type'],
                                 upload=bool(scope) and scope['scope'] != 'attachment')
    if kind == 'page':
        return {'blob': version['original_blob'], **capture.render_page(version['original_blob'], version['media_type'], data['number'])}
    if kind == 'locate':
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (data['pageId'],)).fetchone()
            original = db.execute('SELECT * FROM units WHERE id=%s', (page['unit_id'],)).fetchone()
        return {'geometry': locations.backfill(page, original, version)}
    if kind == 'render_web':
        from .web_evidence import perform as construct
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (data['pageId'],)).fetchone()
            return construct(db, unit, page)
    if kind == 'image_regions':
        from contextlib import closing
        with connect() as db:
            page=db.execute('SELECT * FROM pages WHERE id=%s',(data['pageId'],)).fetchone()
        with capture.pdfium.PdfDocument(str(blobs.path(page['blob']))) as document:
            with closing(document[page['number']-1]) as pdf_page:
                return {'imageRegions':locations.image_regions(pdf_page)}
    if kind == 'asset':
        with connect() as db:
            from .web_reuse import saved_asset
            saved=saved_asset(db,unit['version_id'],data) if not data.get('reusePageId') else None
            if data.get('reusePageId'):
                saved=db.execute('''SELECT p.* FROM pages p JOIN units u ON u.id=p.unit_id JOIN versions v ON v.id=p.version_id
                    WHERE p.id=%s AND u.kind='asset' AND u.input_key=%s AND v.source_id=%s''',
                    (data['reusePageId'],data['url'],source['id'])).fetchone()
            if data.get('reusePageId') and (not saved or not saved['image_blob']):
                raise ValueError('capture_reuse_asset_mismatch')
        if saved:
            return {**{k:saved[k] for k in ('url','title','blob','image_blob','text','width','height','geometry')},
                    'reusedPageId':str(saved['id'])}
        if data.get('reuseBlob'):
            from PIL import Image
            with Image.open(blobs.path(data['reuseBlob'])) as image: media=Image.MIME[image.format]
            result={'blob':data['reuseBlob'],'media':media}
        else:
            if data.get('blob'):
                result = {'blob': data['blob'], 'media': data['media']}
            elif (data.get('url') or '').lower().startswith('data:'):
                # The image is in the page itself; one that decodes to no image settles instead of being fetched.
                result = capture.inline_image(data['url'])
                if result is None:
                    return {'skipped': 'invalid_inline_image', 'url': data['url']}
            else:
                result = capture.fetch(data['url'], image_only=True)
        if 'data' in result:
            result['blob'] = blobs.put(result.pop('data'))
        if 'blob' not in result:
            return result
        # A vector image (a site's logos and icons) is drawn, not photographed: it carries no climbing evidence a
        # raster reading could use, and decoding it as a raster failed every hour (gym sites, 2026-11-12). It settles.
        if (result.get('media') or '').split(';')[0].strip().lower() == 'image/svg+xml':
            return {'skipped': 'vector_image', 'url': data.get('url')}
        rendered = capture.render_page(result['blob'], result['media'], 1,
                                       recognize_text=not (data.get('componentOnly') or data.get('referrer')))
        return {**result, **rendered, 'title': data.get('title', 'Captured image'), 'url': data.get('url')}
    if kind in ('extract', 'correct', 'verify', 'transcribe'):
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (data['pageId'],)).fetchone()
            settings = db.execute('SELECT * FROM settings WHERE id=1').fetchone()
            established=established_text_identities(db,unit['version_id']) if kind in ('extract','correct','verify') and not (data.get('feedbackId') or data.get('identityAnchorCheck')) else []
        if settings is None:
            raise RuntimeError('provider_configuration_unavailable')
        if settings['paused']:
            raise RuntimeError('processing_paused')
        from .web_order import pending as order_pending
        with connect() as db:
            if order_pending(db,unit['version_id']):raise capture.CaptureError('guidebook_order_pending',30)
        if data.get('webEvidence') and data.get('evidenceScope') == 'image':
            with connect() as db:
                if db.execute('''SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL
                    AND input->>'pageId'=%s AND input->>'evidenceScope'='text' LIMIT 1''',
                    (unit['version_id'], data['pageId'])).fetchone():
                    raise RuntimeError('source_text_pending')
        if kind == 'transcribe':
            return extract.transcribe(unit, page, settings)
        semantics.check_evidence_binding(data, page)
        from .image_scope import validate as validate_image_scope
        if kind == 'verify':
            import json
            try:
                raw=json.loads(blobs.read(data['candidateBlob']))
                compiled=semantics.compile_graph(raw,page,str(unit['id']),
                    data.get('context',[]),overview=bool(data.get('overviewPolicy')))
                validate_image_scope(raw, data)
            except (ValueError,__import__('jsonschema').ValidationError) as error:
                return {'assessment':{'accepted':False,'issues':[str(error) if isinstance(error,ValueError) else 'extraction_schema_invalid']},
                        'check':'source_evidence_structure'}
            issues=semantics.identity_conflicts(compiled,established)
            if issues and not data.get('identityAnchors'):
                return {'assessment':{'accepted':False,'issues':issues},'check':'source_identity_consistency'}
            response = semantics.review(unit, page, settings)
            result = {'assessment': response['output'], 'provider': response['provider'],
                      'responseBlob': blobs.put(canonical(response['output'])),
                      'semanticReviewRecipe': semantics.REVIEW_RECIPE}
            if issues and response['output']['accepted']:
                # Keep the actual model response immutable. An accepting review
                # cannot silently bypass an unresolved identity difference.
                result.update(assessment={**response['output'],'accepted':False,
                    'issues':list(dict.fromkeys([*response['output'].get('issues',[]),*issues]))},
                    check='source_identity_consistency',nativeAssessmentAccepted=True)
            if data.get('visualBounds'):
                result['identityAnchorsSha256']=digest(established)
                from .visual_coverage import RECIPE as VISUAL_COVERAGE_RECIPE
                result['visualCoverageRecipe']=VISUAL_COVERAGE_RECIPE
            if result['assessment']['accepted']:
                result.update(compiled)
            return result
        preparation = {}
        if kind == 'correct' and not data.get('reviewObligations') and data.get('candidateBlob') and data.get('issues') and all(
                issue.startswith(('extraction_quote_not_in_evidence', 'extraction_context_page_missing')) for issue in data['issues']):
            import json
            try:
                semantics.compile_graph(json.loads(blobs.read(data['candidateBlob'])), page, str(unit['id']),
                    data.get('context', []), overview=bool(data.get('overviewPolicy')))
                return {'candidateBlob': data['candidateBlob'], 'evidenceRevalidated': True}
            except (ValueError, __import__('jsonschema').ValidationError) as error:
                # Retrieval may clear the missing-page error but reveal a
                # different evidence error. Give the correcting agent that
                # current diagnostic instead of asking it to fix a cleared one.
                issue = str(error) if isinstance(error, ValueError) else 'extraction_schema_invalid'
                data = {**data, 'issues': [issue]}
                unit = {**unit, 'input': data}
        if kind == 'correct' and data.get('visualBounds') and (not data.get('targetIds') or data.get('visualCoverageCheck')):
            import json
            previous = json.loads(blobs.read(data['candidateBlob']))
            try:
                scoped, removed = semantics.scope_visual_candidate(previous, page['number'], data['visualBounds'])
                if removed:
                    semantics.compile_graph(scoped, page, str(unit['id']), data.get('context', []))
                    scoped_blob = blobs.put(canonical(scoped))
                    from .recovery import citation_amendment
                    if not data.get('reviewObligations') and citation_amendment(data):
                        return {'candidateBlob': scoped_blob, 'scopeFilteredFacts': removed}
                    # Scoping clears sibling-owned claims, not semantic findings.
                    # Let the correcting agent address the remaining work before
                    # asking an independent reviewer to assess this child again.
                    preparation = {'scopedInputBlob': scoped_blob, 'scopeFilteredFacts': removed}
                    data = {**data, 'candidateBlob': scoped_blob}
                    unit = {**unit, 'input': data}
            except (ValueError, __import__('jsonschema').ValidationError):
                pass  # Invalid source claims still need the normal correction path.
        response = semantics.request(unit, page, settings)
        candidate = blobs.put(canonical(response['output']))
        amendment = {**preparation, **({'amendmentBlob': response['amendmentBlob']} if response.get('amendmentBlob') else {})}
        if response.get('amendmentError'):
            return {'candidateBlob': candidate, 'provider': response['provider'], **amendment,
                    'issues': [response['amendmentError']]}
        try:
            compiled=semantics.compile_graph(response['output'], page, str(unit['id']), data.get('context', []), overview=bool(data.get('overviewPolicy')))
            validate_image_scope(response['output'], data)
            issues=semantics.identity_conflicts(compiled,established)
            if issues:
                # An earlier interpretation can itself be wrong. Pin its cited
                # identities for independent arbitration instead of requiring
                # the correcting agent to copy a disputed interpretation.
                return {'candidateBlob':candidate,'provider':response['provider'],**amendment,
                        'identityConflicts':issues}
            if data.get('visualBounds') and (not data.get('targetIds') or data.get('visualCoverageCheck')):
                scoped, removed = semantics.scope_visual_candidate(response['output'], page['number'], data['visualBounds'])
                if removed:
                    semantics.compile_graph(scoped, page, str(unit['id']), data.get('context', []))
                    return {'candidateBlob': blobs.put(canonical(scoped)), 'provider': response['provider'], **amendment,
                            'scopeFilteredFacts': removed + preparation.get('scopeFilteredFacts', 0)}
        except (ValueError, __import__('jsonschema').ValidationError) as error:
            code = str(error) if isinstance(error, ValueError) else 'extraction_schema_invalid'
            return {'candidateBlob': candidate, 'provider': response['provider'], **amendment, 'issues': [code]}
        return {'candidateBlob': candidate, 'provider': response['provider'], **amendment}
    raise RuntimeError('unsupported_unit_kind')


SPLITTABLE_KINDS = ('extract', 'correct')


def split_visual_work(db, unit, reason, data=None):
    """Subdivide dense visual evidence without declaring the parent successful."""
    data = data or unit['input']
    bounds = data.get('visualBounds')
    depth = data.get('visualDepth', 0)
    if not bounds or depth >= 4 or (data.get('targetIds') and not data.get('visualCoverageCheck')):
        return False
    from .recovery import child_route_offset
    page = db.execute('SELECT width,height FROM pages WHERE id=%s', (data['pageId'],)).fetchone()
    axis, size = ('x', 'width') if bounds['width']*(page['width'] or 1000) >= bounds['height']*(page['height'] or 1000) else ('y', 'height')
    target_groups = None
    if data.get('visualCoverageCheck') and data.get('targetIds'):
        from .visual_coverage import partition_targets
        target_groups = partition_targets(db,data['targetIds'],axis,bounds[axis]+bounds[size]/2)
    children = []
    for index in range(2):
        region = {**bounds, size: bounds[size]/2, axis: bounds[axis]+index*bounds[size]/2}
        child = {**data, 'visualBounds': region, 'visualDepth': depth+1, 'visualDetail': True,
                 'repairRound': 0, 'repairCandidates': [], 'splitReason': reason,
                 'modelOffset': child_route_offset(unit, data, reason)}
        if target_groups is not None:
            child['targetIds'] = target_groups[index]
        children.append(add_unit(db, unit['version_id'], 'correct' if child.get('candidateBlob') else 'extract',
                                 f"visual:{unit['id']}:{index}", child))
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s''',
               (Jsonb({'splitVisualEvidence': True, 'reason': reason, 'childUnits': children}), unit['id']))
    return True


def split_text_work(db, unit, reason, data=None):
    from .recovery import text_children, child_route_offset
    data = data or unit['input']
    page = db.execute('SELECT * FROM pages WHERE id=%s', (data['pageId'],)).fetchone()
    children = text_children(data, semantics.evidence_text(page))
    if not children:
        return False
    identifiers = [add_unit(db, unit['version_id'], 'extract', f"text:{unit['id']}:{i}",
                           {**child, 'splitReason': reason,
                            'modelOffset': child_route_offset(unit, data, reason)}) for i, child in enumerate(children)]
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s''',
               (Jsonb({'splitTextEvidence': True, 'reason': reason, 'childUnits': identifiers}), unit['id']))
    return True


def schedule_repair(db, unit, data, issues):
    """Let other pages progress when an interpretation repeats or needs more work.

    Keep an incomplete durable unit and an automatic delayed retry, never a false
    success receipt or a reviewer-operated repair button.
    """
    round_number = data.get('repairRound', 0) + 1
    history = data.get('repairCandidates', [])
    candidate = data.get('candidateBlob')
    from .recovery import RECIPE
    issue_hash = digest(issues)
    repeated = candidate in history or issue_hash in data.get('repairIssueHashes', [])
    repair = {**data, 'issues': issues, 'repairRound': round_number,
              'repairCandidates': [*history, candidate][-4:], 'recoveryRecipe': RECIPE,
              'repairIssueHashes': [*data.get('repairIssueHashes', []), issue_hash][-4:],
              'repairMode': 'amend' if round_number % 3 != 1 and 'extraction_invalid_amendment' not in issues else 'rewrite'}
    if (repeated or round_number >= 3) and split_visual_work(db, unit, 'interpretation_not_verified', repair):
        return db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt']
    if (repeated or round_number >= 3) and split_text_work(db, unit, 'interpretation_not_verified', repair):
        return db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt']
    identifier = add_unit(db, unit['version_id'], 'correct', f"repair:{unit['id']}", repair)
    if repeated or round_number >= 3:
        # Interpretation retries change strategy/model and yield briefly to
        # other sources. Provider outages retain their separate backoff.
        delay = 30
        key = f'retry:{identifier}:0'
        db.execute("""UPDATE units SET workflow_id=%s,error_code='interpretation_not_verified',
            retry_at=now()+make_interval(secs=>%s) WHERE id=%s AND workflow_id IS NULL""", (key, delay, identifier))
        enqueue(db, 'retry', key, [identifier, 0], delay=delay)


def commit_result(db, unit, source, version, result):
    if unit['kind'] == 'climb_approach_route':
        from .climb_approach_routing import commit as commit_approach
        return commit_approach(db, unit, result)
    if unit['kind'] in ('climb_outline_read', 'climb_outline_verify'):
        from .guide_outline import commit as commit_outline
        return commit_outline(db, unit, result)
    if unit['kind'] in ('climb_inventory_read', 'climb_inventory_verify'):
        from .climb_inventory import commit as commit_inventory
        return commit_inventory(db, unit, result)
    if unit['kind'] in ('climb_access_assess', 'climb_access_verify'):
        from .climb_preparation import commit as commit_access
        return commit_access(db,unit,result)
    if unit['kind'] == 'climb_topo_verify':
        from .climb_topos import commit as commit_topo
        return commit_topo(db,unit,result)
    if unit['kind'] in ('climb_assess', 'climb_verify_absence', 'climb_photo_check'):
        from .climb_assessment import commit as commit_assessment
        return commit_assessment(db, unit, result)
    if unit['kind'] == 'categorize_source':
        from .source_categorization import commit as commit_categories
        commit_categories(db, unit, result)
        enqueue(db, 'advance_source', 'advance:'+str(unit['id'])+':'+str(unit['attempt']),
                [str(unit['version_id']), str(unit['id'])])
        return
    if unit['kind'] == 'map_calibration' and unit['input'].get('stage') == 'facility_geocode':
        from .facility_reading import commit_geocode
        commit_geocode(db, unit, result)
        return
    if unit['kind'] in ('facility_read', 'facility_verify'):
        from .facility_reading import commit as commit_facilities
        commit_facilities(db, unit, result)
        enqueue(db, 'advance_source', 'advance:'+str(unit['id'])+':'+str(unit['attempt']),
                [str(unit['version_id']), str(unit['id'])])
        return
    if unit['kind'] == 'map_calibration':
        from .place_positions import commit as commit_calibration
        return commit_calibration(db,unit,result)
    if unit['kind'] in ('parser_observe','parser_verify_observation'):
        from .parser_component_feedback import commit as commit_observation
        return commit_observation(db,unit,result)
    kind, version_id = unit['kind'], unit['version_id']
    if kind == 'parser_repair':
        from .parser_repair import commit as commit_parser
        receipt=commit_parser(db,unit,result)
        db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
                   (Jsonb(receipt),unit['id']))
        return
    from .interpretation import KINDS as INTERPRETATION_KINDS, commit as commit_interpretation
    if kind in INTERPRETATION_KINDS:
        commit_interpretation(db,unit,version,result)
        receipt={key:value for key,value in result.items() if key!='graph'}
        receipt['facts']=result.get('published',0)
        db.execute('''UPDATE units SET receipt=%s,completed_at=clock_timestamp(),error_code=NULL,retry_at=NULL
            WHERE id=%s''',(Jsonb(receipt),unit['id']))
        # Release this result promptly. Source-wide completion/reconciliation
        # runs durably on the control queue, outside the paid inference slot.
        enqueue(db,'advance_source','advance:'+str(unit['id'])+':'+str(unit['attempt']),[str(version_id),str(unit['id'])])
        return
    if kind=='verify':
        from .identity_quality import defer_incoming
        check=defer_incoming(db,unit,result)
        if check:
            result={k:v for k,v in result.items() if k not in ('entities','facts')}
            result['identityHeadingCheckPending']=check
    if kind == 'seal_source':
        db.execute("UPDATE versions SET sha256=%s,original_blob=%s,media_type='application/zip' WHERE id=%s",
                   (result['originalBlob'], result['originalBlob'], version_id))
    elif kind=='discover_web':
        for url in result['links']:
            if capture.in_scope(url,source['url'],source['scope']):
                if capture.pdf_url(url):pdf_link(db,source['id'],version_id,url,url,source['url'])
                else:add_unit(db,version_id,'capture',url,{'url':url,'referrer':source['url']})
    elif kind in ('plan_web','verify_web_plan','outline_web','verify_web_outline'):
        from .web_documents import commit_plan
        commit_plan(db,unit,result)
    elif kind=='render_document':
        from .web_documents import commit_render
        commit_render(db,unit,result)
    elif kind == 'capture':
        if result.get('pdf'):
            pdf_link(db, source['id'], version_id, result['pdf'], unit['input'].get('label', result['pdf']),
                     unit['input'].get('referrer', unit['input']['url']))
        elif result.get('blob'):
            duplicate=None
            if result.get('inventoryBlob'):
                from .web_documents import content_fingerprint
                duplicate=db.execute('''SELECT c.id FROM captured_documents c WHERE c.version_id=%s AND c.language=%s
                    AND c.metadata->>'url'=%s AND c.metadata->>'contentSha256'=%s LIMIT 1''',
                    (version_id,result['inventory']['language'],result['url'],content_fingerprint(result['inventory']))).fetchone()
            page_id=str(duplicate['id']) if duplicate else register_page(db, unit, result)
            if duplicate:result['aliasOfCaptureId']=page_id
            if result.get('inventoryBlob'):
                from .web_documents import register_capture
                register_capture(db,unit,page_id,result)
            for link in result['pdfs']:
                pdf_link(db, source['id'], version_id, link['url'], link['label'], link['referrer'])
            for url in result['links']:
                if capture.pdf_url(url):
                    pdf_link(db, source['id'], version_id, url, url, result['url'])
                elif capture.in_scope(url, source['url'], source['scope']):
                    if not db.execute('SELECT 1 FROM pages WHERE version_id=%s AND url=%s',(version_id,url)).fetchone():
                        add_unit(db, version_id, 'capture', url, {'url': url, 'referrer': result['url']})
            for asset in result.get('assets', []):
                if unit['input'].get('reuseAssetsFromVersion'):
                    from .web_reuse import saved_asset
                    saved=saved_asset(db,version_id,asset)
                    if not saved:saved=db.execute('''SELECT p.id FROM pages p JOIN units u ON u.id=p.unit_id JOIN versions v ON v.id=p.version_id
                        WHERE p.version_id=%s AND v.source_id=%s AND u.kind='asset' AND u.input_key=%s AND p.image_blob IS NOT NULL''',
                        (unit['input']['reuseAssetsFromVersion'],source['id'],asset['url'])).fetchone()
                    if saved:asset={**asset,'reusePageId':str(saved['id'])}
                add_unit(db, version_id, 'asset', asset['url'], {**asset, 'componentOnly': True})
            count = db.execute("SELECT count(*) AS n FROM units WHERE version_id=%s AND kind='capture'", (version_id,)).fetchone()['n']
            if count > 2000:
                raise RuntimeError('website_scope_limit')
    elif kind == 'download':
        media = capture.downloaded_media(result)
        if media:
            db.execute('UPDATE versions SET original_blob=%s,sha256=%s,media_type=%s WHERE id=%s',
                       (result['blob'], result['blob'], media, version_id))
            add_unit(db, version_id, 'file', 'original', {})
        else:
            # Served as a type no reader opens: the download settles saying so, never asked again every hour.
            # The document stays unread, its version has no original, and its parent's climbs are woken.
            result['refused'] = {'code': capture.UNSUPPORTED_DOWNLOAD, 'media': result.get('media')}
            audit(db, None, 'source.download_refused', source['id'], {'url': result.get('url'), 'versionId': str(version_id),
                  'code': capture.UNSUPPORTED_DOWNLOAD, 'media': result.get('media')})
            from .source_attachments import wake_parent
            wake_parent(db, source['id'])
    elif kind == 'file':
        if result['pages'] > 3000:
            raise RuntimeError('document_page_limit')
        for number in range(1, result['pages'] + 1):
            add_unit(db, version_id, 'page', str(number), {'number': number})
        for item in result.get('images', []):
            add_unit(db, version_id, 'asset', item['blob'], {**item, 'title': item['name']})
        from .intake import accept
        for item in result.get('members', []):
            accept(db, source['actor_id'], 'file:' + item['blob'], 'file', item['name'],
                   original=item['blob'], media=item['media'], parent=source['id'])
    elif kind == 'page':
        register_page(db, unit, result)
    elif kind == 'asset':
        if result.get('pdf'):
            pdf_link(db, source['id'], version_id, result['pdf'], unit['input'].get('title', result['pdf']),
                     unit['input'].get('referrer', source['url']))
        elif result.get('blob'):
            register_page(db, unit, result)
    elif kind == 'locate':
        db.execute('UPDATE pages SET geometry=%s WHERE id=%s AND geometry IS NULL',
                   (Jsonb(result['geometry']), unit['input']['pageId']))
    elif kind == 'render_web':
        from .web_evidence import commit as commit_web
        commit_web(db, unit, result)
    elif kind == 'image_regions':
        db.execute("UPDATE pages SET geometry=jsonb_set(coalesce(geometry,'{}'),'{imageRegions}',%s) WHERE id=%s",
                   (Jsonb(result['imageRegions']),unit['input']['pageId']))
        interpret_photos(db,db.execute('SELECT * FROM pages WHERE id=%s',(unit['input']['pageId'],)).fetchone())
    elif kind == 'transcribe':
        db.execute('UPDATE pages SET text=%s WHERE id=%s', (result['text'], unit['input']['pageId']))
        if result['text'].strip() or db.execute('SELECT image_blob FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()['image_blob']:
            interpret_page(db, db.execute('SELECT * FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone())
    elif kind in ('extract', 'correct'):
        data = {**unit['input'], 'recipe': semantics.RECIPE, 'candidateBlob': result['candidateBlob']}
        if result.get('issues'):
            result.update(schedule_repair(db, unit, data, result['issues']) or {})
        else:
            from .identity_feedback import attach
            data = attach(db, version_id, data)
            if result.get('identityConflicts'):
                data['identityConflicts'] = result['identityConflicts']
            add_unit(db, version_id, 'verify', str(unit['id']), data)
    elif kind == 'verify' and result.get('identityHeadingCheckPending'):
        pass  # Preserve the first assessment; its focused native check is pending.
    elif kind == 'verify':
        if result['assessment'].get('identityRechecks'):
            from .identity_feedback import schedule as schedule_identity_feedback
            result['identityAnchorRechecks'] = schedule_identity_feedback(db,unit,result['assessment'])
        if not result['assessment']['accepted']:
            from .review_feedback import carry
            repair_data = carry(unit['input'], result['assessment']) if result.get('responseBlob') else unit['input']
            result.update(schedule_repair(db, unit, repair_data, result['assessment']['issues']) or {})
        if 'facts' in result and unit['input'].get('targetIds'):
            # A failed repair must never remove the candidate it is repairing.
            db.execute('UPDATE facts SET superseded=true WHERE id=ANY(%s::uuid[])', (unit['input']['targetIds'],))
        for entity in result.get('entities', []):
            db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(key) DO UPDATE
                SET name=CASE WHEN length(excluded.name)>length(entities.name) THEN excluded.name ELSE entities.name END''',
                (entity['key'], version_id, entity['kind'], entity['name'], entity['label'], entity['parent_key'],
                 Jsonb(entity['path']), Jsonb(entity['citation'])))
        from .fact_evidence import reuse
        for fact in result.get('facts', []):
            if reuse(db, version, fact, unit['id']):
                continue
            if unit['input'].get('visualBounds') and fact['field'] in ('name','parent','source_label') and db.execute('''
                SELECT 1 FROM facts WHERE version_id=%s AND subject_key=%s AND field=%s AND value=%s
                AND ready AND NOT superseded LIMIT 1''',
                (version_id,fact['subject_key'],fact['field'],Jsonb(fact['value']))).fetchone():
                continue
            # Overlapping excerpts may produce the same supported fact. Keep one
            # copy; contradictory values stay visible as distinct evidence.
            if db.execute('SELECT 1 FROM facts WHERE version_id=%s AND fact_sha256=%s AND NOT superseded',
                          (version_id, fact['fact_sha256'])).fetchone():
                continue
            if unit['input'].get('webEvidence') and fact['field'] not in ('topo_line','map_position','visual_description'):
                same=db.execute('''SELECT f.id,EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id) AS reviewed
                    FROM facts f WHERE f.version_id=%s AND f.page_id=%s AND f.subject_key=%s
                    AND f.field=%s AND f.value=%s AND NOT f.superseded''',
                    (version_id,fact['page_id'],fact['subject_key'],fact['field'],Jsonb(fact['value']))).fetchall()
                if any(row['reviewed'] for row in same):
                    continue  # A derived presentation must not replace a human decision.
                db.execute('UPDATE facts SET superseded=true WHERE id=ANY(%s::uuid[])',([str(row['id']) for row in same],))
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                        field,value,citation,fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s) ON CONFLICT DO NOTHING''',
                       (fact['id'], version_id, fact['page_id'], unit['id'], fact['subject_key'], fact['subject_kind'],
                        fact['subject_name'], fact['field'], Jsonb(fact['value']), Jsonb(fact['citation']), fact['fact_sha256'],
                        fact['evidence_sha256'], fact['uncertain'], fact['verification_note'], semantics.RECIPE))
        if 'facts' in result and unit['input'].get('feedbackId'):
            db.execute("UPDATE feedback SET state='ready_for_review',summary='Source meaning, relationships and evidence checked; resulting facts are ready for review.' WHERE id=%s",
                       (unit['input']['feedbackId'],))
    receipt = {key: value for key, value in result.items() if key not in ('text', 'facts', 'entities', 'links', 'pdfs', 'split', 'assets', 'geometry','inventory','pages')}
    if unit['input'].get('resolvedContextPages'):
        receipt.update(resolvedContextPages=unit['input']['resolvedContextPages'],
                       resolvedContextSha256=unit['input']['resolvedContextSha256'])
    if result.get('geometry'):
        receipt['geometrySha256'] = digest(result['geometry'])
    if 'split' in result:
        receipt['repair'] = 'smaller-evidence-units'
    receipt['facts'] = result.get('published',len(result.get('facts', [])))
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
                  WHERE id=%s''', (Jsonb(receipt), unit['id']))
    schedule_next(db, version_id)
    current = db.execute('SELECT capture_closed,sha256 FROM versions WHERE id=%s', (version_id,)).fetchone()
    if current['capture_closed']:
        latest = db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone()
        from .versions import previous_identical
        same = previous_identical(db,latest)
        if same:
            db.execute('UPDATE versions SET current=false,complete_at=now(),reused_version_id=%s WHERE id=%s', (same['id'], version_id))
            db.execute('UPDATE versions SET current=true WHERE id=%s', (same['id'],))
            db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
                          WHERE version_id=%s AND receipt IS NULL''', (Jsonb({'unchangedVersionId': str(same['id'])}), version_id))
        elif latest['complete_at']:
            from .versions import reconcile
            reconcile(db, latest)


# A maintenance pass may hold a source's version lock for a while (its statements get
# two minutes); a worker handing off a unit waits it out in short steps instead of
# failing its workflow after one statement budget (2026-11-07).
VERSION_LOCK_STEP_SECONDS = 5
VERSION_LOCK_PATIENCE_SECONDS = 600


def lock_work_unit(db, unit_id):
    """Use source arbitration's version-before-unit order at every handoff."""
    source = db.execute('SELECT version_id FROM units WHERE id=%s', (unit_id,)).fetchone()
    if not source:
        return None
    import psycopg
    waited = 0
    while True:
        try:
            db.execute(f"SET LOCAL lock_timeout='{VERSION_LOCK_STEP_SECONDS}s'")
            db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (source['version_id'],))
            db.execute("SET LOCAL lock_timeout=0")
            break
        except psycopg.errors.LockNotAvailable:
            db.rollback()
            waited += VERSION_LOCK_STEP_SECONDS
            if waited >= VERSION_LOCK_PATIENCE_SECONDS:
                raise
            time.sleep(min(VERSION_LOCK_STEP_SECONDS, 5))
    return db.execute('SELECT * FROM units WHERE id=%s FOR UPDATE', (unit_id,)).fetchone()


@DBOS.step()
def attempt_unit(unit_id, attempt):
    with connect() as db:
        unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
        if unit['receipt'] is not None or unit['attempt'] != attempt:
            return {'alreadyCommitted': True}
        version = db.execute('SELECT * FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
        source = db.execute('SELECT * FROM sources WHERE id=%s', (version['source_id'],)).fetchone()
        if source['retired_at']:
            return {'retired': True}
    visual_review = unit['kind'] in ('climb_inventory_read', 'climb_inventory_verify') and unit['input_key'].startswith('visual-review:')
    try:
        from .inference_admission import admission,Deferred,AI_KINDS
        from .source_inference_order import blocked as source_order_blocked, admitted_at_dispatch
        from .source_context import bind_cited_context
        from .interpretation_context import attach as attach_interpretation_context
        from .place_positions import calls_a_model
        # Map work that calls no model (QR decoding) runs on the capture worker, outside every AI fence.
        ai = unit['kind'] in AI_KINDS and calls_a_model(unit)
        with connect() as db:
            if ai:
                if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
                    raise Deferred('administrative_pause')
                if not admitted_at_dispatch(db,unit) and source_order_blocked(db,unit):raise Deferred('inference_source_order')
            unit = bind_cited_context(db, unit)
            unit = attach_interpretation_context(db, unit)
        from .timing import execution
        from .interpretation import KINDS as INTERPRETATION_KINDS
        from contextlib import nullcontext
        scope=admission() if ai else nullcontext()
        with scope:
            with connect() as db:
                if ai and db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
                    raise Deferred('administrative_pause')
                if visual_review:
                    from . import inventory_visual_review
                    if not inventory_visual_review.ready(db, unit):
                        locked = lock_work_unit(db, unit_id)
                        if locked['receipt'] is None and locked['attempt'] == attempt:
                            inventory_visual_review.stop(db, locked, 'evidence_changed')
                        return {'visualReviewStopped': True}
            with execution(unit):
                result = perform(unit, source, version)
        # Simulate a death after durable blob creation and before the receipt.
        if os.environ.get('ENGINE_FAILPOINT') == 'before_receipt':
            os._exit(91)
        # Result publication is actual verification/correction work too. Keep
        # its heartbeat and elapsed time visible after the model has returned.
        with execution(unit) if unit['kind'] in INTERPRETATION_KINDS else nullcontext():
            with connect() as db:
                locked = lock_work_unit(db, unit_id)
                if locked['receipt'] is None and locked['attempt'] == attempt:
                    commit_result(db, unit, source, version, result)
                    # A capture of a guide's attachment that kept failing has now been read: the parent's climbs
                    # held beside it ("unreadable") are judged again, never left waiting for a wake that never comes.
                    from .source_attachments import capture_recovered
                    if not visual_review:
                        capture_recovered(db, locked, source)
        if os.environ.get('ENGINE_FAILPOINT') == 'after_receipt':
            os._exit(92)
        if unit['kind'].startswith('climb_'):
            from .climb_execution import hand_off
            hand_off(unit['version_id'])
        return {'committed': True}
    except Exception as error:
        # Record only an allowlisted code, never provider credentials or page text.
        code = str(getattr(error, 'code', getattr(error, 'error_code', str(error))))
        if not code or not code[0].isalpha() or len(code) > 100 or not all(c.isalnum() or c == '_' for c in code):
            code = 'processing_error'
        # A worker that cannot open stored evidence will not recover by retrying,
        # and the text of this error is not allowed through the check above.
        if isinstance(error, PermissionError):
            code = 'evidence_access_denied'
        if code in ('processing_error', 'evidence_access_denied'):
            logging.getLogger(__name__).warning('Unit %s (%s) attempt %s failed: %s',
                                                unit_id, unit['kind'], attempt, type(error).__name__)
        backoff = min(3600, 30 * 2 ** min(attempt, 7))
        # A website's own refusal (bot challenge, untrusted certificate, page gone) is asked again after a day;
        # every other hint stays within the hour.
        from .capture import EXTERNAL_RETRY_SECONDS, website_answer
        ceiling = EXTERNAL_RETRY_SECONDS if website_answer(code) else 3600
        delay = max(1, min(ceiling, int(getattr(error, 'retry_after', backoff))))
        # A short retry hint (an unparsable answer is tried again at once) is for one more try. The same failure
        # again is not chance: it waits like any repeated failure. One access reading made 3,056 Grok calls,
        # one every ~36 s, on 2026-11-09.
        # Waits for a provider slot or host capacity repeat their code by design and stay short.
        from .recovery import TECHNICAL_ERRORS
        # A website answering with the same failure again (a server error every five minutes) backs off the same way.
        if (code in TECHNICAL_ERRORS or website_answer(code)) and unit.get('error_code') == code:
            delay = max(delay, backoff)
        from .capture import blocked_retry
        blocked = blocked_retry(code, unit.get('error_code'), attempt)
        if blocked:
            delay = blocked
        from .recovery import execution_wait as _waiting
        if _waiting(code):
            # A unit still waiting for a provider slot asks again at 5, 10, 20, then
            # every 30 s (it was every 5 s, at attempt 486 for one calibration): a
            # slot frees every few minutes, so this costs at most half a minute.
            delay = max(delay, min(WAIT_RETRY_MAX_SECONDS, 5 * 2 ** min(attempt, 3)))
        with connect() as db:
            # A ticket already dispatched at suspension has spent its DBOS key. Leave
            # its next attempt for ordinary admission on resume, without preparing the
            # source while the operator is holding it. Only touch this exact attempt.
            if code == 'administrative_pause' and db.execute('''UPDATE units
                    SET attempt=attempt+1,workflow_id=NULL,retry_at=NULL,error_code='administrative_pause'
                    WHERE id=%s AND attempt=%s AND receipt IS NULL AND workflow_id IS NOT DISTINCT FROM %s
                    AND (SELECT paused FROM settings WHERE id=1) RETURNING id''',
                    (unit_id, attempt, unit['workflow_id'])).fetchone():
                return {'waiting': code}
            if code == 'provider_rate_limited' and unit['workflow_id'] == f'unit:{unit_id}:{attempt}':
                # An admission refusal produced no evidence. Park its own dispatch
                # without preparing the entire source while climbs need that lock.
                refused = db.execute('''SELECT id,attempt,error_code FROM units
                    WHERE id=%s AND attempt=%s AND workflow_id=%s AND receipt IS NULL
                    FOR UPDATE''', (unit_id, attempt, unit['workflow_id'])).fetchone()
                if not refused:
                    return {'alreadyCommitted': True}
                wait = _park_unpaid_retry(db, refused, 0, initial_refusal=True)
                if wait:
                    return {'waiting': code, 'retryAfter': wait}
                # Paid history or a usable route needs the ordinary failure handlers.
                db.commit()
            locked = lock_work_unit(db, unit_id)
            if locked['receipt'] is not None or locked['attempt'] != attempt:
                return {'alreadyCommitted': True}
            if locked['kind'] == 'map_calibration' and locked['input'].get('stage') == 'source_map_inventory':
                from .source_map_figures import failed as inventory_failed
                if inventory_failed(db, locked, code):
                    schedule_next(db, unit['version_id'])
                    return {'sourceMapInventoryFailed': code}
            if locked['kind'] == 'map_calibration' and locked['input'].get('stage') == 'coordinate_check':
                from .printed_coordinates import failed as coordinate_failed
                if coordinate_failed(db, locked, code):
                    schedule_next(db, unit['version_id'])
                    return {'coordinateCheckUnanswered': code}
            if locked['kind'] == 'climb_topo_verify':
                from .topo_unanswered import failed as topo_failed
                if topo_failed(db, locked, code):
                    schedule_next(db, unit['version_id'])
                    return {'topoVerificationUnanswered': code}
            if blocked:
                from .capture import CAPTURE_BLOCKED
                source = db.execute('SELECT s.id,s.display_name FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s',
                                    (locked['version_id'],)).fetchone()
                if source and not db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s AND details->>'unitId'=%s
                        AND details->>'reason'=%s LIMIT 1""", (source['id'], CAPTURE_BLOCKED, str(unit_id), code)).fetchone():
                    from .db import audit
                    audit(db, None, CAPTURE_BLOCKED, source['id'], {'unitId': str(unit_id), 'kind': locked['kind'], 'reason': code,
                          'attempt': attempt, 'probeSeconds': blocked, 'source': source['display_name'],
                          **({'details': error.details} if getattr(error, 'details', None) else {})})
            from .recovery import execution_wait
            if visual_review and not execution_wait(code):
                from .inventory_visual_review import stop
                stop(db, locked, code)
                return {'visualReviewStopped': True}
            if not execution_wait(code):
                db.execute('UPDATE units SET last_execution_error=%s WHERE id=%s', (code, unit_id))
                # An attachment that will keep failing no longer holds its parent's absences back.
                from .source_attachments import capture_failed
                capture_failed(db, locked, code)
            if locked['kind'] in ('parser_observe','parser_verify_observation'):
                from .parser_component_feedback import failed as observation_failed
                if observation_failed(db,locked,code):
                    return {'parserObservationFailed':code}
            if locked['kind']=='parser_repair':
                from .parser_repair import failed as parser_failed
                if parser_failed(db,locked,code):
                    return {'parserRepairFailed':code}
            from .interpretation import recover_technical_failure
            if recover_technical_failure(db,locked,code):
                schedule_next(db,unit['version_id'])
                return {'replanned':True}
            from .recovery import COMPLEXITY_ERRORS
            from .web_documents import recover_render
            if recover_render(db,locked,code):
                schedule_next(db,unit['version_id'])
                return {'subdivided':True}
            # Only page extraction is subdivided: its children are extraction too. Any other kind with a page (a map
            # calibration, a coordinate check) became two text extractions that the interpretation manifest retires at
            # once, so it closed with no reading and was never asked again (9 coordinate checks, 2026-11-21).
            splittable = code in COMPLEXITY_ERRORS and 'pageId' in locked['input'] and locked['kind'] in SPLITTABLE_KINDS
            if splittable and split_visual_work(db, locked, code):
                schedule_next(db, unit['version_id'])
                return {'subdivided': True}
            if splittable and split_text_work(db, locked, code):
                schedule_next(db, unit['version_id'])
                return {'subdivided': True}
            from .topo_cleanup_recovery import park_escalation, PARKED
            if park_escalation(db, locked, code):
                schedule_next(db, unit['version_id'])
                return {'waiting': PARKED}
            if code == 'approach_routing_recipe_retired':
                # Retired routing work (v1 trace evidence, the FOLLOW extension) is requested by no
                # assembly: it settles once, receipt-less and idle, instead of retrying hourly forever
                # (2 Cabo units at attempt 19-20, 2026-11-19). Nothing re-admits it: no requirement names it.
                db.execute('UPDATE units SET error_code=%s,workflow_id=NULL,retry_at=NULL WHERE id=%s', (code, unit_id))
                return {'retired': code}
            key = f'retry:{unit_id}:{attempt + 1}'
            db.execute('''UPDATE units SET attempt=attempt+1,workflow_id=%s,error_code=%s,
                          retry_at=now()+make_interval(secs=>%s) WHERE id=%s''', (key, code, delay, unit_id))
            enqueue(db, 'retry', key, [unit_id, attempt + 1], delay=delay)
            schedule_next(db, unit['version_id'])
        return {'waiting': code, 'retryAfter': delay}


@DBOS.workflow(name='unit', max_recovery_attempts=None)
def unit_workflow(unit_id: str, attempt: int):
    result = attempt_unit(unit_id, attempt)
    hand_over_interpretation_slot(unit_id)
    return result


def hand_over_interpretation_slot(unit_id):
    """Admit the next interpretation unit while this one's inference slot is still held.

    Interpretation runs on one of the two native slots, and its successor was admitted only by a later scheduling
    pass, and the lane share gave the freed slot to any waiting direct unit: the successor waited for the next call to end.
    On 2026-11-20 that cost a median 148 s per handover, 76 of 240 minutes, while the source's own linked documents
    (held climbs: 165 on Cabo) waited in the interpretation queue. Admitted here (interpretation_slots handover), the
    successor (DBOS priority 0) takes this slot as it frees, unless waiting direct work releases held climbs. A
    scheduling pass already running elsewhere, a host pause or any failure leaves it to the next pass, as before."""
    from .interpretation import KINDS
    try:
        with connect() as db:
            row = db.execute('SELECT kind FROM units WHERE id=%s', (unit_id,)).fetchone()
            if not row or row['kind'] not in KINDS:
                return
            from .interpretation_schedule import schedule
            schedule(db, handover=True)
    except Exception:
        logging.getLogger(__name__).exception('interpretation slot handover failed after %s', unit_id)


@DBOS.step(retries_allowed=True,interval_seconds=5,max_attempts=100000,backoff_rate=1)
def advance_source_once(version_id,unit_id):
    from .preparation_timings import observe
    with connect() as db, observe(version_id) as call:
        # All progress reconciliation takes the source lock before page locks.
        call(db.execute,'SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(version_id,))
        from .throughput import record_pages
        unit=db.execute('SELECT input,kind FROM units WHERE id=%s',(unit_id,)).fetchone()
        interpretation_id=unit['input'].get('interpretationId') if unit else None
        row=db.execute('SELECT page_ids FROM interpretation_units WHERE id=%s',
                       (interpretation_id,)).fetchone() if interpretation_id else None
        if row:call(record_pages,db,version_id,row['page_ids'])
        # Topo work still advances scheduling. The final verifier owns its
        # exact photo-preparation wake, and intermediate rounds owe no wake.
        if unit_id and (unit is None or unit['kind'] not in ('climb_topo_cleanup', 'climb_topo_verify')):
            from .climb_assembly import request
            call(request,db,version_id,unit_id=unit_id)
        call(schedule_next,db,version_id)


@DBOS.workflow(name='advance_source',max_recovery_attempts=None)
def advance_source_workflow(version_id:str,unit_id:str):
    advance_source_once(version_id,unit_id)


def _park_unpaid_retry(db, unit, quota_check, *, initial_refusal=False):
    from .account_health import unpaid_quota_wait
    delay = unpaid_quota_wait(db, unit, initial_refusal=initial_refusal, quota_check=quota_check)
    if not delay:
        return 0
    unit_id = str(unit['id'])
    attempt = unit['attempt'] + 1 if initial_refusal else unit['attempt']
    next_check = quota_check + 1
    key = f'retry:{unit_id}:{attempt}:quota:{next_check}'
    db.execute("""UPDATE units SET workflow_id=%s,attempt=%s,error_code='provider_rate_limited',
                  retry_at=now()+make_interval(secs=>%s) WHERE id=%s""", (key, attempt, delay, unit_id))
    # The ordinary control queue uses priority zero. Source advances and
    # maintenance must get their turn before a background availability check.
    enqueue(db, 'retry', key, [unit_id, attempt, next_check], delay=delay, priority=1)
    return delay


@DBOS.step()
def retry_once(unit_id, attempt, quota_check=0):
    retry = f'retry:{unit_id}:{attempt}'
    expected = f'{retry}:quota:{quota_check}' if quota_check else retry
    with connect() as db:
        # Older workers scheduled a delayed retry for a pause. It already owns the
        # next attempt number. Release only its exact ticket, keeping it ready on resume.
        if db.execute('''UPDATE units SET workflow_id=NULL,retry_at=NULL
                WHERE id=%s AND attempt=%s AND workflow_id=%s AND receipt IS NULL
                AND error_code='administrative_pause' AND (SELECT paused FROM settings WHERE id=1)
                RETURNING id''', (unit_id, attempt, expected)).fetchone():
            return
        # An ordinary retry from an older worker can be the first quota check.
        # A timer needs only its own unit to renew an unanswered admission.
        parked = db.execute('''SELECT id,attempt,error_code FROM units
            WHERE id=%s AND attempt=%s AND workflow_id=%s AND receipt IS NULL
            FOR UPDATE''', (unit_id, attempt, expected)).fetchone()
        if not parked or _park_unpaid_retry(db, parked, quota_check):
            return
        # Release the unit before taking the source lock. Revalidate the ticket
        # and route under the normal lock order before handing it to arbitration.
        db.commit()
        unit = lock_work_unit(db, unit_id)
        if not unit:
            return
        if unit['receipt'] is not None or unit['attempt'] != attempt or unit['workflow_id'] != expected:
            return
        if _park_unpaid_retry(db, unit, quota_check):
            return
        # Delayed retries return to source arbitration. They must not each
        # enter the resource queue and crowd out other sources when due.
        db.execute('UPDATE units SET workflow_id=NULL,retry_at=NULL,eligible_at=clock_timestamp() WHERE id=%s', (unit_id,))
        schedule_next(db, unit['version_id'])


@DBOS.workflow(name='retry', max_recovery_attempts=None)
def retry_workflow(unit_id: str, attempt: int, quota_check: int = 0):
    retry_once(unit_id, attempt, quota_check)


@DBOS.step(retries_allowed=True, interval_seconds=5, max_attempts=100000, backoff_rate=1)
def monitor_once(source_id, number):
    with connect() as db:
        if not db.execute('INSERT INTO control_receipts(workflow_id) VALUES(%s) ON CONFLICT DO NOTHING RETURNING workflow_id',
                          (DBOS.workflow_id,)).fetchone():
            return
        source = db.execute('SELECT * FROM sources WHERE id=%s FOR UPDATE', (source_id,)).fetchone()
        if not source or source['retired_at'] or not source['monitor_minutes']:
            return
        if source['monitor_workflow_id'] and source['monitor_workflow_id'] != DBOS.workflow_id:
            return
        current = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (source_id,)).fetchone()
        maximum = db.execute('SELECT max(number) AS n FROM versions WHERE source_id=%s', (source_id,)).fetchone()['n']
        number = max(number, maximum + 1)
        if current['complete_at']:
            version_id = stable_id(source_id, 'version', number)
            db.execute('UPDATE versions SET current=false WHERE source_id=%s AND current', (source_id,))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,%s)', (version_id, source_id, number))
            if source['kind']=='web' and current.get('web_recipe'):
                db.execute('UPDATE versions SET web_recipe=%s WHERE id=%s',(current['web_recipe'],version_id))
                if source['scope']=='website':add_unit(db,version_id,'discover_web',source['url'],{'url':source['url']})
            add_unit(db, version_id, 'capture' if source['kind'] == 'web' else 'download', source['url'], {'url': source['url']})
            schedule_next(db, version_id)
        next_number = number + 1 if current['complete_at'] else number
        key = 'monitor:' + stable_id(source_id, next_number, DBOS.workflow_id)
        # Delayed workflows hold no capture/extraction worker slot.
        enqueue(db, 'monitor', key, [source_id, next_number], delay=source['monitor_minutes'] * 60)
        db.execute('UPDATE sources SET next_check_at=now()+make_interval(mins=>%s),monitor_workflow_id=%s WHERE id=%s', (source['monitor_minutes'], key, source_id))


@DBOS.workflow(name='monitor', max_recovery_attempts=None)
def monitor_workflow(source_id: str, number: int):
    monitor_once(source_id, number)


def recover_interpretations(db):
    """Adopt existing failed work without manual retries or mutating its inputs."""
    from .recovery import RECIPE
    units = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.receipt IS NULL AND u.kind IN ('extract','correct','verify')
        AND u.error_code IN ('interpretation_not_verified','agent_timeout','provider_input_changed')
        AND u.input->>'recoveryRecipe' IS DISTINCT FROM %s
        AND NOT EXISTS(SELECT 1 FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id
            AND w.status='PENDING' AND w.name='unit')
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.attempt=u.attempt AND a.state='running')
        ORDER BY u.ordinal LIMIT 20 FOR UPDATE OF u SKIP LOCKED''', (RECIPE,)).fetchall()
    for unit in units:
        data = {**unit['input'], 'recoveryRecipe': RECIPE}
        quote_failure = data.get('issues') and all(issue.startswith('extraction_quote_not_in_evidence') for issue in data['issues'])
        if not quote_failure and split_text_work(db, unit, 'automatic_text_recovery', data):
            schedule_next(db, unit['version_id'])
            continue
        data['repairMode'] = 'amend' if data.get('candidateBlob') and not quote_failure else 'rewrite'
        child = add_unit(db, unit['version_id'], 'correct' if data.get('candidateBlob') else unit['kind'],
                         f"recovery:{unit['id']}:{RECIPE}", data)
        db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s''',
                   (Jsonb({'recoveryRecipe': RECIPE, 'childUnits': [child]}), unit['id']))
        schedule_next(db, unit['version_id'])


def recover_image_limits(db):
    """A larger image budget admits a bounded recheck of previously oversized assets.

    Keep the original unit inputs and old retry records. Advancing the attempt
    fences an obsolete delayed retry; later failures retain normal backoff.
    """
    rows=db.execute('''SELECT u.id,u.version_id,u.attempt FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.kind='asset' AND u.receipt IS NULL AND u.error_code='source_response_too_large'
        AND (u.workflow_id IS NULL OR u.workflow_id LIKE 'retry:%%')
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action='capture.limit_recheck' AND a.resource_id=u.id
            AND (a.details->>'maximumBytes')::bigint >= %s)
        ORDER BY u.ordinal LIMIT 8 FOR UPDATE OF u SKIP LOCKED''',(capture.MAX_IMAGE,)).fetchall()
    for unit in rows:
        db.execute('UPDATE units SET attempt=attempt+1,workflow_id=NULL,retry_at=NULL WHERE id=%s',(unit['id'],))
        audit(db,None,'capture.limit_recheck',unit['id'],{'maximumBytes':capture.MAX_IMAGE,'previousAttempt':unit['attempt']})
        schedule_next(db,unit['version_id'])


def legacy_interpretation_pages(db):
    """Upgrade older interpretations; guidebook arbitration owns fresh pages.

    Preparing those pages here too takes page locks before source arbitration,
    reversing the guidebook scheduler's order and allowing mutual deadlocks.
    """
    return db.execute('''SELECT p.* FROM pages p JOIN versions v ON v.id=p.version_id JOIN units capture ON capture.id=p.unit_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND p.container_page_id IS NULL AND (capture.kind<>'capture' OR p.web_evidence IS NOT NULL)
        AND (v.web_recipe IS NULL OR EXISTS(SELECT 1 FROM review_document_pages r WHERE r.page_id=p.id))
        AND (v.web_recipe IS NULL OR p.interpretation_recipe IS NOT NULL)
        AND NOT (s.kind='web' AND capture.kind='asset' AND capture.input ? 'referrer')
        AND (v.media_type IS DISTINCT FROM 'application/pdf' OR v.capture_closed)
        AND (p.text<>'' OR p.image_blob IS NOT NULL) AND
        (p.interpretation_recipe IS NULL OR NOT (p.interpretation_recipe=ANY(%s)) OR
         (p.interpretation_recipe<>%s AND ((p.image_blob IS NOT NULL AND length(p.text)<120 AND
           NOT EXISTS(SELECT 1 FROM facts f WHERE f.page_id=p.id AND f.ready AND NOT f.superseded)) OR
           EXISTS(SELECT 1 FROM units u WHERE u.version_id=p.version_id AND u.input->>'pageId'=p.id::text
             AND u.kind IN ('extract','correct','verify') AND u.receipt IS NULL))))
        ORDER BY p.number,p.captured_at LIMIT 20 FOR UPDATE OF p SKIP LOCKED''',
        (semantics.COMPATIBLE_RECIPES, semantics.RECIPE)).fetchall()


@DBOS.step(retries_allowed=False)
def deliver_source_topos():
    """Outside the maintenance transaction, so a slow RockDB holds nothing up."""
    from .climb_assets import stage_pending
    try:
        stage_pending()
    except Exception as error:
        print(f'climb assets retained for the next pass: {type(error).__name__}', flush=True)


SLOW_STEP_SECONDS = 2.0


def _maintenance_step(db, label, step, *args):
    """One maintenance duty at a time: a statement that times out or fails leaves the
    other duties of this pass to run, and is tried again on the next pass (2026-11-07).

    A step that takes SLOW_STEP_SECONDS or more logs its name and duration: on 2026-11-21 bursts of up to 105 sequential
    scans of decisions per 3 s came in ~10-minute waves that no sample could attribute (no per-step timing)."""
    import time
    started = time.monotonic()
    try:
        step(db, *args)
        db.commit()
        elapsed = time.monotonic() - started
        if elapsed >= SLOW_STEP_SECONDS:
            logging.getLogger(__name__).info('maintenance step %s took %.1f s', label, elapsed)
        return True
    except Exception as error:
        db.rollback()
        logging.getLogger(__name__).warning('maintenance step %s postponed: %s: %s', label, type(error).__name__, str(error).strip()[:200])
        return False


# Catalogue upkeep (positions, publishing, guide arrangement, book reading) re-derives every
# finished source on each pass. It runs again only once something it reads has changed, or at
# the latest after this many seconds. 2026-11-08: the pass took ~20 s every 25 s while every
# source sat in review, finding nothing: half of the engine's database time.
CATALOGUE_RECHECK_SECONDS = 300
# While sources are being read something changes on almost every pass; upkeep then runs at
# most this often, so positions, publishing and guides still follow within about a minute.
CATALOGUE_MIN_INTERVAL_SECONDS = 60
# Retry and progress bookkeeping that keeps changing while nothing catalogue upkeep reads does.
# The upkeep's own view of them is summarised directly in catalogue_token().
# version_token_changes (migration_069, 19f) only mirrors writes to tables counted here or deliberately excluded, and its
# prune deletes rows: counted, every churn write and every prune woke upkeep (sidecar-e7's 19f+h QA, 2026-11-22).
CATALOGUE_CHURN_TABLES = ('units', 'execution_spans', 'inference_workers', 'provider_admissions', 'versions',
                          'interpretation_runs', 'agent_attempts', 'audit', 'deliveries', 'settings', 'version_token_changes')
_catalogue_checked = None


def catalogue_token(db):
    """A few milliseconds' summary of what catalogue upkeep reads. Table write counters cover
    facts, entities, decisions, calibrations and the rest; a write reaches them within seconds,
    so a change is acted on at worst a pass late, never missed. The churning tables count
    only for what the upkeep looks at in them."""
    db.execute('SELECT pg_stat_clear_snapshot()')
    row = db.execute('''SELECT
        (SELECT concat_ws('/',count(*),coalesce(sum(n_tup_ins+n_tup_upd+n_tup_del),0)) FROM pg_stat_user_tables
            WHERE schemaname=current_schema() AND NOT relname=ANY(%s)) AS writes,
        (SELECT concat_ws('/',count(*),count(receipt),max(completed_at),count(*) FILTER(WHERE kind='map_calibration'
            AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now()))) FROM units) AS units,
        (SELECT md5(coalesce(string_agg(concat_ws(':',v.id,v.sha256,r.state),',' ORDER BY v.id),'')) FROM versions v
            LEFT JOIN interpretation_runs r ON r.version_id=v.id WHERE v.current) AS versions,
        (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE state NOT IN ('delivered','revoked')),
            count(*) FILTER(WHERE state='revoked')) FROM deliveries) AS deliveries,
        (SELECT md5(row_to_json(s)::text) FROM settings s WHERE id=1) AS settings''',
        (list(CATALOGUE_CHURN_TABLES),)).fetchone()
    return tuple(row.values())


def _dispatch_ready_calibrations(db):
    from .place_positions import dispatch_ready_calibrations
    paused = db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']
    if paused:
        return
    for row in db.execute('''SELECT DISTINCT version_id FROM units WHERE kind='map_calibration'
            AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())''').fetchall():
        dispatch_ready_calibrations(db, row['version_id'], paused)


def catalogue_upkeep(db):
    """Run catalogue upkeep when due; True when it ran."""
    global _catalogue_checked
    token = catalogue_token(db)
    db.commit()
    checked = _catalogue_checked
    if checked and checked[1] == token and time.monotonic() - checked[0] < CATALOGUE_RECHECK_SECONDS:
        return False
    if checked and time.monotonic() - checked[0] < CATALOGUE_MIN_INTERVAL_SECONDS:
        # Ready calibration retries are not held back by the interval.
        _maintenance_step(db, 'dispatch_ready_calibrations', _dispatch_ready_calibrations)
        return False
    from .place_positions import schedule as schedule_place_positions
    from .auto_publish import maintain as auto_publish
    from .source_guides import maintain as arrange_guides
    from .book_reading import maintain as read_books
    done = [_maintenance_step(db, 'schedule_place_positions', schedule_place_positions),
            _maintenance_step(db, 'auto_publish', auto_publish),
            _maintenance_step(db, 'arrange_guides', arrange_guides),
            # After areas are arranged, so a source's region goes above them.
            _maintenance_step(db, 'read_books', read_books)]
    # The token from before this pass: the pass's own writes bring one more pass, which then
    # finds nothing to write, and upkeep rests until something else changes.
    # A failed step clears the token, so the next due pass runs again whatever changed.
    _catalogue_checked = (time.monotonic(), token if all(done) else None)
    return True


# Maintenance statements walk whole versions; they get four times the interactive statement budget.
MAINTENANCE_STATEMENT_TIMEOUT_MS = 120000
WAIT_RETRY_MAX_SECONDS = 30


@DBOS.step(retries_allowed=True, interval_seconds=5, max_attempts=100000, backoff_rate=1)
def maintain_once():
    with connect(MAINTENANCE_STATEMENT_TIMEOUT_MS) as db:
        from .model_learning import maintain as learn_models
        _maintenance_step(db, 'learn_task_models', learn_models)
        from .provider_spend import maintain as reconcile_spending
        _maintenance_step(db, 'reconcile_provider_spending', reconcile_spending)
        from .accounts import backfill_identities, reconcile_connections, route_pending_tasks, maintain_catalogs
        route_pending_tasks(db)
        reconcile_connections(db)
        backfill_identities(db)
        _maintenance_step(db, 'refresh_model_catalogs', maintain_catalogs)
        from .account_health import schedule_quota_refresh
        schedule_quota_refresh(db)
        from .connection_health import keepalive
        keepalive(db)
        from .completion_policy import reopen_on_routing_change, reopen_technical_holds, reopen_validation_holds
        reopen_on_routing_change(db)
        try:
            with db.transaction():
                reopen_technical_holds(db)
        except Exception:
            logging.getLogger(__name__).exception('reopen_technical_holds failed; this pass continues')
        try:
            with db.transaction():
                reopen_validation_holds(db)
        except Exception:
            logging.getLogger(__name__).exception('reopen_validation_holds failed; this pass continues')
        from .notifications import maintain as maintain_notices
        maintain_notices(db)
        from .web_documents import upgrade
        upgrade(db)
        from .web_order import maintain as maintain_order
        maintain_order(db)
        from .interpretation import enabled
        if enabled(db):
            from .parser_visual import expire as expire_visual
            _maintenance_step(db, 'expire_visual', expire_visual)
            _maintenance_step(db, 'maintain_interpretations', maintain_interpretations)
            catalogue_upkeep(db)
            from .source_topos import maintain as scan_source_topos
            _maintenance_step(db, 'scan_source_topos', scan_source_topos)
            from .web_topos import maintain as queue_web_topos
            _maintenance_step(db, 'queue_web_topos', queue_web_topos)
            from .source_maps import maintain as plan_source_maps
            _maintenance_step(db, 'plan_source_maps', plan_source_maps)
            from .parser_repair import maintain as maintain_parser_repairs
            _maintenance_step(db, 'maintain_parser_repairs', maintain_parser_repairs)
            from .parser_component_feedback import maintain as maintain_observations
            _maintenance_step(db, 'maintain_observations', maintain_observations)
            _maintenance_step(db, 'recover_jobs', recover_jobs)
            from .facility_assembly import maintain as maintain_facilities
            _maintenance_step(db, 'maintain_facilities', maintain_facilities)
            from .source_categorization import maintain as maintain_categories
            _maintenance_step(db, 'maintain_categories', maintain_categories)
            enqueue(db, 'maintain', 'maintain:' + stable_id(DBOS.workflow_id), [], delay=5)
            return
        from .source_context import refresh
        refresh(db)
        recover_interpretations(db)
        recover_image_limits(db)
        from .empty_web_text import retire_pending as retire_empty_text
        retire_empty_text(db)
        repair_visual_identities(db)
        from .fact_evidence import reconcile as reconcile_evidence
        reconcile_evidence(db)
        from .identity_quality import schedule as schedule_identity_checks
        schedule_identity_checks(db)
        from .image_scope import schedule as schedule_image_checks
        schedule_image_checks(db)
        from .visual_coverage import schedule as schedule_visual_coverage_checks
        schedule_visual_coverage_checks(db)
        from .web_evidence import schedule as schedule_web
        web_pages=db.execute('''SELECT p.* FROM pages p JOIN units capture ON capture.id=p.unit_id
            JOIN versions v ON v.id=p.version_id JOIN sources s ON s.id=v.source_id
            WHERE v.current AND v.web_recipe IS NULL AND s.retired_at IS NULL AND capture.kind='capture' AND p.web_evidence IS NULL
            AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=p.version_id AND u.kind='render_web' AND u.input_key=p.id::text)
            ORDER BY p.number LIMIT 20 FOR UPDATE OF p SKIP LOCKED''').fetchall()
        for page in web_pages:
            schedule_web(db,page)
            schedule_next(db,page['version_id'])
        photos=db.execute('''SELECT p.id,p.version_id FROM pages p JOIN versions v ON v.id=p.version_id
            JOIN sources s ON s.id=v.source_id WHERE v.current AND v.capture_closed AND s.retired_at IS NULL
            AND v.media_type='application/pdf' AND NOT coalesce(p.geometry ? 'imageRegions',false)
            AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=p.version_id AND u.kind='image_regions' AND u.input_key=p.id::text)
            ORDER BY p.number LIMIT 30''').fetchall()
        for page in photos:
            add_unit(db,page['version_id'],'image_regions',str(page['id']),{'pageId':str(page['id'])})
            schedule_next(db,page['version_id'])
        photo_context=db.execute('''SELECT p.* FROM pages p JOIN versions v ON v.id=p.version_id
            JOIN sources s ON s.id=v.source_id WHERE v.current AND v.capture_closed AND s.retired_at IS NULL
            AND v.media_type='application/pdf' AND length(trim(p.text))>=120
            AND jsonb_array_length(coalesce(p.geometry->'imageRegions','[]'::jsonb))>0
            AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'pageId'=p.id::text AND u.input->>'photoRecipe'=%s)
            ORDER BY p.number LIMIT 30''',(PHOTO_RECIPE,)).fetchall()
        for page in photo_context:
            interpret_photos(db,page)
            schedule_next(db,page['version_id'])
        overviews=db.execute('''SELECT p.* FROM pages p JOIN versions v ON v.id=p.version_id
            JOIN sources s ON s.id=v.source_id WHERE v.current AND v.capture_closed AND s.retired_at IS NULL
            AND p.text ~* 'CLASSIC\\s+PROBLEMS|PROBLEMAS\\s+CL[ÁA]SSICOS'
            AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'pageId'=p.id::text AND u.input ? 'overviewPolicy')
            ORDER BY p.number LIMIT 10''').fetchall()
        for page in overviews:
            interpret_page(db,page)
            schedule_next(db,page['version_id'])
        # Replace the deficient flat recipe automatically. Keep its immutable
        # records/decisions, but never offer those candidates as review-ready.
        legacy = legacy_interpretation_pages(db)
        for page in legacy:
            db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
                WHERE version_id=%s AND input->>'pageId'=%s AND kind IN ('extract','correct','verify')
                AND input->>'recipe' IS DISTINCT FROM %s AND receipt IS NULL''',
                (Jsonb({'replacedByRecipe': semantics.RECIPE}), page['version_id'], str(page['id']), semantics.RECIPE))
            db.execute('''UPDATE facts SET superseded=true,ready=false WHERE page_id=%s
                AND NOT (recipe=ANY(%s)) AND recipe<>'reviewer-edit-v1' AND NOT removed''', (page['id'], semantics.COMPATIBLE_RECIPES))
            interpret_page(db, page)
        for version_id in {page['version_id'] for page in legacy}:
            schedule_next(db, version_id)
        visual_pending = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
            JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
            AND u.receipt IS NULL AND u.input ? 'visualBounds' AND NOT coalesce((u.input->>'visualDetail')::boolean,false)
            AND NOT (u.input ? 'targetIds') AND coalesce((u.input->>'visualDepth')::int,0)<4
            AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.attempt=u.attempt AND a.state='running')
            ORDER BY CASE WHEN u.kind IN ('correct','verify') THEN 0 ELSE 1 END,u.ordinal
            LIMIT 20 FOR UPDATE OF u SKIP LOCKED''').fetchall()
        for unit in visual_pending:
            if split_visual_work(db, unit, 'visual_detail_upgrade'):
                schedule_next(db, unit['version_id'])
        timed_out = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
            JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
            AND u.receipt IS NULL AND u.error_code='agent_timeout' AND u.retry_at IS NOT NULL
            AND u.input ? 'visualBounds' AND coalesce((u.input->>'visualDepth')::int,0)<4
            ORDER BY u.ordinal LIMIT 20 FOR UPDATE OF u SKIP LOCKED''').fetchall()
        for unit in timed_out:
            if split_visual_work(db, unit, 'agent_timeout'):
                schedule_next(db, unit['version_id'])
        # Upgrade earlier captures through the same durable, bounded capture
        # queue. Page bytes, fact hashes and human decisions remain unchanged.
        missing = db.execute('''SELECT p.id,p.version_id FROM pages p JOIN versions v ON v.id=p.version_id
            JOIN sources s ON s.id=v.source_id WHERE p.image_blob IS NOT NULL AND p.geometry IS NULL
            AND s.retired_at IS NULL AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=p.version_id
                AND u.kind='locate' AND u.input_key=p.id::text)
            ORDER BY EXISTS(SELECT 1 FROM facts f WHERE f.page_id=p.id) DESC,p.captured_at LIMIT 100''').fetchall()
        for page in missing:
            add_unit(db, page['version_id'], 'locate', str(page['id']), {'pageId': str(page['id'])})
        for version_id in {page['version_id'] for page in missing}:
            schedule_next(db, version_id)
        recover_jobs(db)
        enqueue(db, 'maintain', 'maintain:' + stable_id(DBOS.workflow_id), [], delay=30)


@DBOS.workflow(name='maintain', max_recovery_attempts=None)
def maintain_workflow():
    maintain_once()


# Consecutive recoveries of one unit within a day before it stops as worker_recovery_repeated.
RECOVERY_LIMIT = 8


def recover_jobs(db):
    # A one-call scope keeps provider attempt zero across capacity retries.
    # Compare the workflow generation admitted with that call, not its paid-call
    # counter, or upkeep marks a live native reader interrupted after any wait.
    db.execute("""UPDATE agent_attempts a SET state='failed',error_code='worker_interrupted',finished_at=now()
        FROM units u WHERE u.id=a.unit_id AND a.state='running'
        AND coalesce((SELECT r.unit_attempt_at_request FROM provider_admissions r
            WHERE r.work_id=u.id AND r.attempt=a.attempt),a.attempt)<u.attempt""")
    # Each unit's own workflow, looked up by its key (OFFSET 0 keeps the lookup per unit): joined on a status no DBOS
    # partial index covers, every recovery pass scanned all of dbos.workflow_status (859k rows, 259 MB, ~1.3 s) for the
    # ~140 unfinished units that carry a workflow at all (2026-11-20; 22 ms now, the same units).
    rows = db.execute('''SELECT u.*,w.status AS recovered_workflow_status FROM units u
        JOIN LATERAL (SELECT q.status,q.name FROM dbos.workflow_status q WHERE q.workflow_uuid=u.workflow_id OFFSET 0) w ON true
        JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE u.receipt IS NULL AND u.workflow_id IS NOT NULL AND v.current AND s.retired_at IS NULL
        AND (w.status IN ('ERROR','CANCELLED','MAX_RECOVERY_ATTEMPTS_EXCEEDED')
             OR w.status='SUCCESS' AND w.name IN ('unit','retry'))
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running')
        ORDER BY u.ordinal LIMIT 100 FOR UPDATE OF u SKIP LOCKED''').fetchall()
    for unit in rows:
        attempt = unit['attempt'] + 1
        key = f"retry:{unit['id']}:{attempt}"
        # A workflow that keeps ending without a receipt is not a lost worker: a Cabo
        # map_calibration (stage book) was re-run every ~1.6 min, 18 times, with no backoff
        # (2026-11-19). Repeated recoveries back off, and after RECOVERY_LIMIT in a row the
        # unit stops visibly instead of looping.
        repeated = db.execute('''SELECT count(*) n FROM audit WHERE resource_id=%s AND action='processing.workflow_recovered'
            AND created_at>now()-interval '1 day' ''', (unit['id'],)).fetchone()['n'] if unit['error_code'] == 'worker_recovery' else 0
        if repeated >= RECOVERY_LIMIT:
            db.execute("UPDATE units SET workflow_id=NULL,retry_at=NULL,error_code='worker_recovery_repeated' WHERE id=%s", (unit['id'],))
            audit(db, None, 'processing.workflow_recovery_stopped', unit['id'],
                  {'previousWorkflowId': unit['workflow_id'], 'recoveries': repeated, 'acceptedCoverage': False})
            continue
        delay = min(3600, 30 * 2 ** repeated)
        db.execute("UPDATE units SET attempt=%s,workflow_id=%s,error_code='worker_recovery',retry_at=now()+make_interval(secs=>%s) WHERE id=%s",
                   (attempt, key, delay, unit['id']))
        enqueue(db, 'retry', key, [str(unit['id']), attempt], delay=delay)
        audit(db, None, 'processing.workflow_recovered', unit['id'],
              {'previousWorkflowId': unit['workflow_id'], 'previousStatus': unit['recovered_workflow_status'],
               'previousAttempt': unit['attempt'], 'attempt': attempt, 'acceptedCoverage': False})
    deliveries = db.execute('''SELECT d.* FROM deliveries d LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=d.workflow_id
        WHERE d.state NOT IN ('delivered','revoked') AND (w.status IN ('ERROR','CANCELLED','MAX_RECOVERY_ATTEMPTS_EXCEEDED') OR w.workflow_uuid IS NULL)
        LIMIT 100 FOR UPDATE OF d SKIP LOCKED''').fetchall()
    for item in deliveries:
        attempt = item['attempt'] + 1
        key = f"deliver:{item['id']}:{attempt}"
        db.execute('UPDATE deliveries SET attempt=%s,workflow_id=%s WHERE id=%s', (attempt, key, item['id']))
        enqueue(db, 'deliver', key, [str(item['id']), attempt], queue='delivery', delay=30)


# Finished sources get their safety-net check less often: events still schedule them directly.
# Even then the check is only a cheap token comparison: a settled source is prepared again
# when something it depends on changed, or at the latest after SETTLED_FULL_RECHECK_SECONDS
# (2026-11-09: 16 settled sources each re-prepared every 10 min kept ~0.2 of a core busy).
SETTLED_RECHECK_SECONDS=600
SETTLED_FULL_RECHECK_SECONDS=6*3600
_settled_checked={}
_settled_tokens={}
# Active sources are prepared again on a pass only when something they depend on
# changed since their last preparation, or at the latest after this many seconds.
# Unit completions and review decisions schedule their source directly, so this
# loop is the safety net, not the trigger (2026-11-08: ~25 refresh modules for
# every active source every 5 s kept a database core busy finding nothing).
# The safety net itself re-prepared every unsettled source each minute, changed or not
# (2026-11-09: 9 waiting sources, most of the refresh chain's remaining 0.24 core). The
# only time-driven rule in the chain is block_orphaned's 10-minute grace, so the net
# runs at that pace; real changes still prepare a source on the next pass.
ACTIVE_RECHECK_SECONDS=600
_active_checked={}


def _version_tokens(db,version_ids):
    """The same retry-agnostic summary schedule_next uses, per version."""
    from .db import preparation_token
    return {version_id:preparation_token(db,version_id) for version_id in version_ids}


def maintain_interpretations(db):
    # Capture and document construction keep their existing durable workflow.
    # V2 owns every subsequent interpretation/recovery obligation.
    versions=db.execute("""SELECT v.id,v.complete_at IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.receipt IS NULL)
          AND NOT EXISTS(SELECT 1 FROM interpretation_units i WHERE i.version_id=v.id AND i.state NOT IN ('complete','excluded')) AS settled
        FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL ORDER BY v.captured_at""").fetchall()
    tokens=_version_tokens(db,[version['id'] for version in versions if not version['settled']])
    db.commit()
    for version in versions:
        if version['settled'] and time.monotonic()-_settled_checked.get(version['id'],-SETTLED_RECHECK_SECONDS)<SETTLED_RECHECK_SECONDS:
            continue
        if version['settled']:
            token=_version_tokens(db,[version['id']]).get(version['id'])
            db.commit()
            before=_settled_tokens.get(version['id'])
            if before and before[1]==token and time.monotonic()-before[0]<SETTLED_FULL_RECHECK_SECONDS:
                _settled_checked[version['id']]=time.monotonic()
                continue
        if not version['settled']:
            checked=_active_checked.get(version['id'])
            if checked and checked[1]==tokens.get(version['id']) and time.monotonic()-checked[0]<ACTIVE_RECHECK_SECONDS:
                continue
        schedule_next(db,version['id'])
        # Identity/contract changes may reopen another root's pages. Reconcile
        # every selected page after preparation, writing only actual changes.
        from .throughput import record_pages
        record_pages(db,version['id'])
        # One source at a time: a review must not wait on the whole pass.
        db.commit()
        if version['settled']:
            _settled_checked[version['id']]=time.monotonic()
            # Taken after this preparation's own writes, as for active sources.
            _settled_tokens[version['id']]=(time.monotonic(),_version_tokens(db,[version['id']]).get(version['id']))
            db.commit()
        else:
            # Taken after this preparation's own writes: the next pass skips it
            # unless something else changed. Concurrent changes schedule themselves.
            _active_checked[version['id']]=(time.monotonic(),_version_tokens(db,[version['id']]).get(version['id']))
            db.commit()

from __future__ import annotations

import hashlib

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

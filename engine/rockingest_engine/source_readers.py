"""Discover deterministic import work from archived source bytes and registered captures."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from psycopg.types.json import Jsonb

from . import blobs, capture, climb_assembly, operation_modes, source_appearances
from .db import connect, foreground_unit
from .delivery import source_copy
from .source_imports import submit, submit_current
from .web_inventory import RECIPE as WEBSITE


def json_member(archive, name, limit=capture.MAX_HTML):
    info=archive.getinfo(name)
    if info.file_size>limit:
        raise ValueError('capture_metadata_exceeds_bound')
    raw=archive.read(info)
    if name.startswith('sha256/') and hashlib.sha256(raw).hexdigest()!=name[7:]:
        raise ValueError('archive_member_digest_mismatch')
    return json.loads(raw)


def sections(archive, manifest, *, unread=None):
    from .web_sector_reading import cited, sector_identity, table_fields
    sectors,overviews={},set()
    catalogue=[]
    for doc in manifest['documents']:
        if doc.get('alias'):
            continue
        try:
            page=json_member(archive,'sha256/'+doc['inventory'])
            if page['url']!=doc['url'] or page['language']!=doc['language']:
                raise ValueError('capture_inventory_identity_mismatch')
            section=sector_identity(page)
        except (BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
            if unread is None:
                raise
            unread.append({'code':'frozen_website_inventory_unread','url':doc.get('url'),
                           'inventorySha256':doc.get('inventory'),'reason':str(error)[:160]})
            continue
        # The default-language edition and translations describe the same placement.
        if section:
            sectors.setdefault(section,[]).append(doc['url'])
            continue
        types=[set(b['headers']) for b in page['blocks'] if b['kind']=='row']
        if any({'#','Grade','Opened by'}<=cells and ('Name' in cells or 'Route Name' in cells) for cells in types):
            primary=next((v['url'] for v in page['alternates'] if v['language']=='x-default'),doc['url'])
            overviews.add(urlsplit(primary).path)
            if doc['url']==primary:
                for block in page['blocks']:
                    if block['kind']=='row':
                        cells=table_fields(block)
                        catalogue.append({'code':'overview_identity_unverified','source':cited(block,page),
                            'name':cells.get('Route Name',cells.get('Name')),'number':cells.get('#'),
                            'headings':block.get('headings',[])})
    return sectors,sorted(overviews),catalogue


def companion(db, sha, manifest):
    source_sha=manifest['sourceArchiveSha256']
    role={'rockingest.linked-map-capture.v1':'linkedMap','rockingest.cabo-gallery-supplement.v1':'gallery'}[manifest['schema']]
    parents=db.execute('SELECT id,source_id FROM versions WHERE sha256=%s AND current',(source_sha,)).fetchall()
    if not parents:
        return 'blocked',{'reason':'companion_source_missing','sourceSha256':source_sha,'retryOn':'source_capture'}
    for parent in parents:
        data={'role':role,'sha256':sha,'sourceSha256':source_sha}
        if role=='linkedMap':
            data['section']=manifest['sectorPage']
        foreground_unit(db,parent['id'],'source_capture_companion',sha,data)
        submit_current(db,parent['source_id'])
    return 'completed',{'attachedTo':[str(p['id']) for p in parents]}


def sector_component(db, archive, sha, manifest, uploader):
    from . import website_sector_overview as overview

    from . import website_linked_pdf_supplement as linked_pdf

    authored = manifest['schema']==overview.SCHEMA
    system = manifest['schema']==linked_pdf.SYSTEM_SCHEMA
    linked = manifest['schema'] in (linked_pdf.SCHEMA,linked_pdf.SYSTEM_SCHEMA)
    key, label = ((linked_pdf.ROLE,linked_pdf.LABEL) if linked else
                  ('sectorOverviewSupplement','sector_overview') if authored else ('linkedMapTopoSupplement','linked_map_topo'))
    source_sha = manifest.get('sourceArchiveSha256')
    section = manifest.get('section' if authored or linked else 'sectorPage')
    if not overview.digest(source_sha) or not overview.https_url(section) or not uploader:
        raise ValueError(label+'_supplement_identity_invalid')
    if system:
        if not linked_pdf.explicit_system_scope(manifest):
            raise ValueError('linked_pitch_supplement_system_parent_scope_invalid')
        # Exact source+edition keys; no generic NULL actor or archive scan.
        parents=db.execute("""SELECT v.id,v.source_id,v.sha256,v.original_blob,s.actor_id,s.kind,s.scope,s.url
            FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.id=%s AND v.source_id=%s AND v.sha256=%s AND v.original_blob=%s
              AND v.current AND v.media_type='application/zip' AND s.retired_at IS NULL FOR SHARE OF v,s""",
            (manifest['parentEditionId'],manifest['parentSourceId'],source_sha,source_sha)).fetchall()
        if len(parents)!=1 or not linked_pdf.ownerless_website_parent(parents[0],manifest):
            return 'blocked',{'reason':'linked_pitch_supplement_system_parent_scope_invalid','retryOn':'source_capture'}
        from . import system_submitter
        if str(uploader)!=system_submitter.principal():
            raise ValueError('linked_pitch_supplement_platform_principal_mismatch')
    else:
        parents = db.execute("""SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.sha256=%s AND v.original_blob=%s AND v.current AND v.media_type='application/zip'
              AND s.actor_id=%s AND s.retired_at IS NULL ORDER BY v.id LIMIT 2 FOR SHARE OF v,s""",
            (source_sha,source_sha,uploader)).fetchall()
    if not parents:
        return 'blocked', {'reason':'companion_source_missing','sourceSha256':source_sha,'retryOn':'source_capture'}
    if len(parents)!=1:
        return 'blocked', {'reason':label+'_parent_scope_ambiguous','retryOn':'source_capture'}
    version = parents[0]['id']
    step = 'website:' + section
    # Match the ordinary submit lock. Recheck under it so late evidence and a
    # competing refresh cannot replace each other's scoped input.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(version)+step,))
    previous = db.execute("""SELECT input_key,receipt FROM units WHERE version_id=%s AND input->>'section'=%s AND
        (kind='source_sector_capture_component' AND input->>'role'=%s
         OR kind='source_capture_companion' AND input->>'role'='linkedMapTopo' AND %s)
        ORDER BY input_key LIMIT 2""",(version,section,key,not authored and not linked)).fetchall()
    if conflicts := [item['input_key'] for item in previous if item['input_key']!=sha]:
        return 'blocked',{'reason':label+'_supplement_conflict','previousSha256':conflicts[0],
                          'submittedSha256':sha,'retryOn':'source_capture'}
    jobs = db.execute("""SELECT id,input,state,due_at FROM source_import_runs
        WHERE version_id=%s AND input->>'step'=%s AND state<>'superseded'
        ORDER BY updated_at DESC,id LIMIT 2""", (version, step)).fetchall()
    if len(jobs)>1:
        return 'waiting', {'reason':label+'_awaiting_unique_sector_work','retryOn':'service_recovery'}
    job = jobs[0] if jobs else None
    if job and (job['input'].get('sha256')!=source_sha or job['input'].get('section')!=section):
        raise ValueError(label+'_sector_job_identity_mismatch')
    if job and job['input'].get(key)==sha and previous:
        if system:
            linked_pdf.verify_system_authorization(parents[0],manifest,sha,((previous[0] or {}).get('receipt') or {}).get('systemCaptureAuthorization'))
        return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id'])}
    if job and (job['state'] in ('ready','running','waiting') or job['state']=='blocked' and job['due_at']
                or job['input'].get('readerApproval')):
        return 'waiting', {'reason':label+'_awaiting_sector_settlement','retryOn':'service_recovery'}
    with ZipFile(blobs.path(source_sha)) as original:
        source = json_member(original,'manifest.json')
        if source.get('recipe')!=WEBSITE:
            raise ValueError(label+'_parent_archive_unsupported')
        captured_sectors, _, _ = sections(original,source)
        if section not in captured_sectors:
            return 'blocked', {'reason':label+'_sector_not_in_archive','retryOn':'source_capture'}
        if not job:
            return 'waiting', {'reason':label+'_awaiting_sector_discovery','retryOn':'service_recovery'}
        if linked:
            try:
                linked_pdf.verify_pack(blobs.path(sha),sha)
                documents=linked_pdf.select_documents(archive,manifest,original,source,captured_sectors[section],source_sha,section)
            except (BadZipFile,KeyError,OSError,TypeError,ValueError) as error:
                detail=str(error)
                return 'blocked', {'reason':detail if detail.startswith('linked_pitch_supplement_') else 'linked_pitch_supplement_invalid',
                                   'retryOn':'source_or_reader_change'}
            if not documents:
                return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id']),'unchanged':True}
            registered={'inputs':{key:sha},'linkedPitchDocuments':documents}
            if system:
                registered['systemCaptureAuthorization']=linked_pdf.issue_system_authorization(parents[0],manifest,sha,uploader)
        elif authored:
            urls = set(captured_sectors[section])
            documents = [doc for doc in source['documents'] if doc['url'] in urls]
            images = overview.read_supplement(archive, manifest, original, documents, source_sha, sha)
            existing = [i for capture_row in source.get('sectorOverviews',[]) if capture_row.get('section')==section
                        for i in capture_row.get('images',[])]
            if existing and (len(existing)!=1 or existing[0]['sha256']!=images[0]['sha256']):
                return 'blocked', {'reason':'sector_overview_frozen_original_conflict',
                                   'previousSha256':existing[0]['sha256'],'submittedSha256':images[0]['sha256'],
                                   'retryOn':'source_capture'}
            if existing:
                return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id']),
                                     'unchanged':True}
            registered = {'inputs':{key:sha},'sectorOverviewImages':images}
        else:
            from .website_map_capture import frozen_companions

            try:
                frozen = frozen_companions(original, source, source_sha, captured_sectors, topo_supplements={section:sha})
                product = frozen[section]
            except (BadZipFile,KeyError,OSError,TypeError,ValueError) as error:
                detail = str(error)
                reason = detail if detail.startswith('linked_map_topo_') else 'linked_map_topo_invalid_supplement'
                return 'blocked',{'reason':reason,'retryOn':'source_or_reader_change'}
            if previous and all(job['input'].get(k)==v for k,v in product.items()):
                return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id']),
                                     'unchanged':True}
            registered = {'inputs':{key:sha,**product}}
    unit = foreground_unit(db,version,'source_sector_capture_component',sha,
                           {'section':section,'sourceArchiveSha256':source_sha,'supplementSha256':sha,'role':key})
    saved = db.execute("""UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL""",
                       (Jsonb(registered),unit))
    if not saved.rowcount and db.execute("SELECT receipt FROM units WHERE id=%s",(unit,)).fetchone()['receipt']!=registered:
        raise ValueError(label+'_supplement_receipt_conflict')
    inputs = {k:v for k,v in job['input'].items() if k not in ('step','reader','sha256')}
    inputs.setdefault('sectorPages',sorted(captured_sectors[section]))
    if not authored and not linked:
        inputs.pop('linkedMapHold',None)
    inputs.update(registered['inputs'])
    changed = submit(db,version,step,**inputs)
    return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':changed}


def captured_sector_overview(row, data):
    from . import website_sector_overview as overview

    empty = ([], [])
    section, sha = data['section'], row['sha256']
    if supplement := data.get('sectorOverviewSupplement'):
        with connect() as db:
            record = db.execute("""SELECT receipt FROM units WHERE version_id=%s AND input_key=%s
                AND kind='source_sector_capture_component' AND input->>'role'='sectorOverviewSupplement' AND input->>'section'=%s
                AND input->>'sourceArchiveSha256'=%s""", (row['id'],supplement,section,sha)).fetchone()
        items = ((record or {}).get('receipt') or {}).get('sectorOverviewImages')
        if (not items or any((item.get('sourceArchiveSha256'),item.get('section'),item.get('supplementSha256'))
                            != (sha,section,supplement) for item in items)):
            raise ValueError('sector_overview_receipt_stale_or_missing')
        for item in items:
            if overview.image_metadata(blobs.read(item['sha256']))['sha256']!=item['sha256']:
                raise ValueError('sector_overview_storage_digest_mismatch')
        return items, []
    if not data.get('sectorOverviewCaptured'):
        return empty
    with ZipFile(blobs.path(sha)) as source:
        manifest = json_member(source,'manifest.json')
        matching = [r for r in manifest.get('sectorOverviews',[]) if r.get('section') in (section,None)]
        if len(matching)!=1:
            raise ValueError('sector_overview_capture_scope_invalid')
        record, = matching
        if record.get('code'):
            return [], [{**record,'section':section}]
        urls = set(data.get('sectorPages') or data['sectorOverviewPageUrls'])
        documents = [doc for doc in manifest['documents'] if doc['url'] in urls]
        placement = next((p for p in overview.placements(documents,
            lambda key, limit: overview.retained_member(source,key,limit)) if p['section']==section), None)
        return overview.verify(record.get('images'),placement,source,sha), record.get('captureAttempts',[])


def section_companions(archive, manifest, urls, companions):
    """A gallery supplement has to match every named placement on one sector."""
    from rockingest_engine.web_gallery import media_slug
    result={url:{} for url in urls}
    for item in companions:
        role=item['role']
        if role in ('linkedMap','linkedMapTopo'):
            matches=[item['section']] if item['section'] in result else []
        else:
            with ZipFile(blobs.path(item['sha256'])) as extra:
                captures=json_member(extra,'manifest.json')
            # Some frozen inventories precede gallery extraction. Re-read the
            # captured HTML to match its publisher gallery, never a reference file.
            from read_sector_website import captured
            matches=[]
            wanted={(img['slot'],img['slug']) for img in captures['images']}
            if not wanted or any(media_slug(img['url'])!=img['slug'] for img in captures['images']):
                raise ValueError('invalid_gallery_capture')
            for record in manifest['documents']:
                if record['url'] not in result or record.get('alias'):
                    continue
                page=captured(archive,record)
                keys={(b['galleryItem']['index']+1,b['galleryItem']['slug']) for b in page['blocks'] if 'galleryItem' in b}
                if wanted<=keys:
                    matches.append(record['url'])
        if len(matches)!=1 or role in result[matches[0]]:
            raise ValueError('companion_capture_placement_ambiguous')
        result[matches[0]][role]=item['sha256']
    return result


def run(job):
    with connect() as db:
        row=db.execute('''SELECT v.*,s.kind,s.url,s.scope,s.actor_id FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.id=%s AND v.current AND s.retired_at IS NULL''',(job['version_id'],)).fetchone()
        if not row:
            return 'blocked',{'reason':'edition_retired','retryOn':'new_edition'}
        if operation_modes.current(db)!='automatic':
            return 'blocked',{'reason':'automatic_import_not_enabled','retryOn':'operation_mode_change'}
    data=job['input']
    sha=row['sha256']
    if not sha:
        from .source_web_capture import seal
        return seal(row)
    path=blobs.path(sha)
    if data['sha256']!=sha:
        return 'blocked',{'reason':'source_basis_changed','retryOn':'new_edition'}
    if data['step'].startswith('publication:'):
        snapshot=climb_assembly.snapshot(str(row['source_id']))
        with connect() as db:
            climb_assembly.reconcile_inventory(db,row,snapshot,publication_job=job.get('id'))
            progress=source_appearances.report(db,row['source_id'],row['id'],section=data['section'],limit=0)
        counts={key:progress[key] for key in ('identified','received','allViewsChecked','unresolvedSourceReadings')}
        documentary=progress.get('documentaryMedia')
        if documentary:
            counts['documentaryMedia']=documentary
        if counts['identified'] and counts['identified']==counts['allViewsChecked'] and not counts['unresolvedSourceReadings']:
            if documentary and documentary['pending']:
                return 'blocked',{**counts,'reason':'documentary_receiver_media_pending','retryOn':'publication_comparison'}
            if documentary and documentary['sourceUnresolved']:
                return 'blocked',{**counts,'reason':'documentary_source_media_unresolved','retryOn':'source_or_reader_change'}
            return 'completed',counts
        return 'blocked',{**counts,'reason':'publication_comparison_required','retryOn':'publication_comparison'}
    if data['step']=='pdf_publication':
        from .source_pdf_reader import publication
        return publication(row,job)
    if data['step']=='discover':
        if row['media_type']=='application/pdf':
            with connect() as db:
                submit(db,row['id'],'numbered_pdf')
            return 'completed',{'reader':'numbered_pdf'}
        if row['media_type']!='application/zip':
            return 'blocked',{'reason':'unsupported_source_format','mediaType':row['media_type'],'retryOn':'reader_change'}
        from .website_map_capture import frozen_companions
        from .website_map_topo import SUPPLEMENT
        with ZipFile(path) as archive:
            from .website_sector_overview import SCHEMA as SECTOR_OVERVIEW
            manifest=json_member(archive,'manifest.json')
            from .website_linked_pdf_supplement import SCHEMA as LINKED_PDF,SYSTEM_SCHEMA as SYSTEM_LINKED_PDF
            if manifest.get('schema') in (SECTOR_OVERVIEW,SUPPLEMENT,LINKED_PDF,SYSTEM_LINKED_PDF):
                with connect() as db:
                    return sector_component(db,archive,sha,manifest,row['actor_id'])
            if manifest.get('schema') in ('rockingest.linked-map-capture.v1','rockingest.cabo-gallery-supplement.v1'):
                with connect() as db:
                    return companion(db,sha,manifest)
            if manifest.get('recipe')!=WEBSITE:
                return 'blocked',{'reason':'unsupported_archive_layout','retryOn':'reader_change'}
            unread=[]
            sectors,overviews,catalogue=sections(archive,manifest,unread=unread if row.get('capture_closed') is False else None)
            urls=sorted(sectors)
            captured_overviews=manifest.get('sectorOverviews',[])
            if not isinstance(captured_overviews,list) or any(
                    not isinstance(item,dict) or item.get('section') not in {*urls,None} for item in captured_overviews):
                raise ValueError('sector_overview_capture_scope_invalid')
            overview_sectors={item.get('section') for item in captured_overviews}
            companions=section_companions(archive,manifest,urls,data.get('companions',[]))
            topo_supplements={section:values.pop('linkedMapTopo') for section,values in companions.items()
                              if 'linkedMapTopo' in values}
            for section, frozen in frozen_companions(archive,manifest,sha,sectors,topo_supplements=topo_supplements).items():
                hold = frozen.get('linkedMapHold')
                if hold and hold['code']=='linked_map_acquisition_failed' and 'linkedMap' in companions[section]:
                    continue
                companions[section].pop('linkedMap',None)
                companions[section].update(frozen)
        with connect() as db:
            if catalogue:
                source_appearances.inventory(db,row['id'],'Catalogue overview',[],catalogue,basis=job['basis'],stage=0)
            # A capture can arrive before its parent. Wake that exact immutable
            # input as soon as its parent is registered.
            db.execute("""UPDATE source_import_runs SET state='ready',due_at=now(),attempts=0,updated_at=now()
                WHERE state='blocked' AND outcome->>'reason'='companion_source_missing'
                AND outcome->>'sourceSha256'=%s""",(sha,))
            for url in sorted(urls,key=lambda url:(not companions[url],url)):
                if url in overview_sectors or None in overview_sectors:
                    companions[url]['sectorOverviewCaptured'] = True
                submit(db,row['id'],'website:'+url,section=url,sectorPages=sorted(sectors[url]),
                       overviews=overviews,**companions[url])
        return ('completed' if urls else 'blocked'),{'sections':urls,'overviews':overviews,
                **({'captureHolds':unread} if unread else {}),
                **({} if urls else {'reason':'unsupported_website_layout','retryOn':'reader_change'})}
    map_hold=data.get('linkedMapHold')
    if map_hold and not any(page['url']==data['section'] for page in map_hold['pages']):
        return 'blocked',{'reason':map_hold['code'],'linkedMapHold':map_hold,'retryOn':'source_or_reader_change'}
    staging=blobs.root()/'staging'
    staging.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging,prefix='reader-') as directory:
        out=Path(directory)
        args=SimpleNamespace(source_id=str(row['source_id']),version_id=str(row['id']),sha256=sha)
        if data['step']=='numbered_pdf':
            from .source_pdf_reader import read
            return read(row,args,path,out,reader_basis=job['basis'])
        from foreground_website_rows import run as website_reader
        from .website_sector_capture import FrozenPageError
        with connect() as db:
            retained=db.execute('SELECT receipt FROM source_copy_receipts WHERE version_id=%s',(row['id'],)).fetchone()
        receipt=retained['receipt'] if retained else source_copy(row)
        if receipt is None:
            return 'waiting',{'reason':'archive_copy_advancing','advanced':True}
        args.copy_receipt=out/'copy.json'
        args.copy_receipt.write_text(json.dumps(receipt))
        args.output=out/'result.json'
        args.sector_url=data['section']
        args.scheduled_receipt_recovery=True
        args.receipt_recovery_cursor=(job.get('outcome') or {}).get('receiptRecovery')
        args.marked_cliff_placement=data.get('markedCliffPlacement')
        # Optional private qualification-only delivery cut. It cannot alter the source or assessment.
        args.reader_first_release=None
        target=os.environ.get('ROCKINGEST_QUALIFICATION_DELIVERY_TARGET')
        if target and os.environ.get('ROCKINGEST_QUALIFICATION_SOURCE_EDITION')==str(row['id']):
            from uuid import UUID
            args.reader_first_release={'climbId':str(UUID(target)), 'section':data['section']}
        args.sector_page_urls=data.get('sectorPages')
        args.overview_path=data['overviews']
        args.gallery_supplement_sha256=data.get('gallery')
        args.gallery_supplement=blobs.path(data['gallery']) if data.get('gallery') else None
        args.linked_map=blobs.path(data['linkedMap']) if data.get('linkedMap') else None
        args.linked_map_capture=data.get('linkedMapCapture')
        args.linked_map_hold=data.get('linkedMapHold')
        args.linked_pitch_supplement=None
        if supplement:=data.get('linkedPitchSupplement'):
            from .website_linked_pdf_supplement import ROLE,SYSTEM_SCHEMA,select_documents,verify_pack,verify_system_authorization
            with connect() as db:
                record=db.execute("""SELECT receipt FROM units WHERE version_id=%s AND input_key=%s
                    AND kind='source_sector_capture_component' AND input->>'role'=%s AND input->>'section'=%s
                    AND input->>'sourceArchiveSha256'=%s""",(row['id'],supplement,ROLE,data['section'],sha)).fetchone()
            selected=((record or {}).get('receipt') or {}).get('linkedPitchDocuments')
            verify_pack(blobs.path(supplement),supplement)
            with ZipFile(blobs.path(supplement)) as extra, ZipFile(blobs.path(sha)) as original:
                frozen=json_member(original,'manifest.json');pack=json_member(extra,'manifest.json')
                sectors,_,_=sections(original,frozen)
                if not selected or select_documents(extra,pack,original,frozen,sectors[data['section']],sha,data['section'])!=selected:
                    raise ValueError('linked_pitch_supplement_receipt_stale_or_missing')
                proof=((record or {}).get('receipt') or {}).get('systemCaptureAuthorization')
                if pack.get('schema')==SYSTEM_SCHEMA:
                    verify_system_authorization(row,pack,supplement,proof)
                elif proof:
                    raise ValueError('linked_pitch_supplement_system_authorization_unexpected')
            args.linked_pitch_supplement=(supplement,blobs.path(supplement),selected)

        args.sector_overview_images,args.sector_overview_holds=[],[]
        args.load_sector_overview=lambda: captured_sector_overview(row,data)
        args.source_settings=args.gallery_readings=args.photo_audit_dir=None
        try:
            result=website_reader(args)
        except FrozenPageError as error:
            return 'blocked', {'reason':str(error),'captureHolds':[error.details],'retryOn':'source_or_reader_change'}
        if continuation:=result.get('receiptRecoveryContinuation'):
            return 'waiting', {'reason':'website_receipt_lookup_advancing','advanced':True,
                               'receiptRecovery':continuation,
                               'recoveredReceipts':len(result['outbox']['receipts']),
                               'receiptHolds':result['outbox']['refusals']}
        overview = ({'sectorOverview':{'images':args.sector_overview_images,'holds':args.sector_overview_holds}}
                    if args.sector_overview_images or args.sector_overview_holds else {})
        holds=[item for item in result['nativeAssemblies'] if item['errors']]
        scope_holds = result.get('sectorCapture', {}).get('holds', [])
        capture_progress = {'captureHoldCount':len(scope_holds),'captureHolds':scope_holds[:32]} if scope_holds else {}
        incomplete_pages = result.get('sectorCapture', {}).get('unreadablePages', [])
        refusals=result['outbox']['refusals']
        transient=any(f.get('retryOn')=='service_recovery' for f in refusals)
        owner_refusals=[r['ownerRefusal'] for r in refusals if r.get('ownerRefusal')]
        with connect() as db:
            progress=source_appearances.report(db,row['source_id'],row['id'],section=data['section'],limit=0)
            if incomplete_pages:
                return 'blocked',{'reason':'sector_capture_page_evidence_incomplete','unreadablePages':incomplete_pages,
                                  'identified':progress['identified'],'received':progress['received'],
                                  'observedCatalogueRows':result['observedCatalogueRows'],**capture_progress,
                                  **({'ownerDeliveryRefusals':owner_refusals} if owner_refusals else {}),
                                  'retryOn':'source_or_reader_change'}
            if (not holds and not refusals and progress['identified'] and progress['identified']==progress['received']
                    and not progress['unresolvedSourceReadings']):
                submit(db,row['id'],'publication:'+data['section'],section=data['section'],assemblyBasis=job['basis'])
                return 'completed',{'received':progress['received'],'publication':'awaiting_comparison',**overview,**capture_progress}
        disconnected=next((f['disconnectedPeer'] for f in refusals if f.get('disconnectedPeer')),None)
        map_hold=result.get('linkedMapHold')
        return ('waiting' if transient else 'blocked'),{'reason':'delivery_service_unavailable' if transient else
                (map_hold['code'] if map_hold else 'source_requirements_outstanding'),
                'identified':progress['identified'],'received':progress['received'],
                'heldAssemblies':len(holds),'refusals':refusals,**overview,**capture_progress,
                **({'ownerDeliveryRefusals':owner_refusals} if owner_refusals else {}),
                **({'linkedMapHold':map_hold} if map_hold else {}),
                **({'disconnectedPeer':disconnected} if disconnected else {}),
                'retryOn':'service_recovery' if transient else 'source_or_reader_change'}

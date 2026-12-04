"""Discover deterministic import work from archived source bytes and registered captures."""
import hashlib
import json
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


def sections(archive, manifest):
    from .web_sector_reading import cited, sector_identity, table_fields
    sectors,overviews={},set()
    catalogue=[]
    for doc in manifest['documents']:
        if doc.get('alias'):
            continue
        page=json_member(archive,'sha256/'+doc['inventory'])
        if page['url']!=doc['url'] or page['language']!=doc['language']:
            raise ValueError('capture_inventory_identity_mismatch')
        # The default-language edition and translations describe the same placement.
        if section:=sector_identity(page):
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
    from .website_map_topo import SHA256, SUPPLEMENT

    source_sha=manifest['sourceArchiveSha256']
    role={'rockingest.linked-map-capture.v1':'linkedMap','rockingest.cabo-gallery-supplement.v1':'gallery',
          SUPPLEMENT:'linkedMapTopo'}[manifest['schema']]
    if role=='linkedMapTopo' and (not isinstance(source_sha,str) or not SHA256.fullmatch(source_sha) or
            not isinstance(manifest.get('sectorPage'),str) or len(manifest['sectorPage'])>4096):
        return 'blocked',{'reason':'linked_map_topo_invalid_receipt','retryOn':'source_or_reader_change'}
    parents=db.execute('SELECT id,source_id FROM versions WHERE sha256=%s AND current',(source_sha,)).fetchall()
    if not parents:
        return 'blocked',{'reason':'companion_source_missing','sourceSha256':source_sha,'retryOn':'source_capture'}
    if role=='linkedMapTopo':
        section = manifest['sectorPage']
        for parent in parents:
            collision = db.execute("""SELECT 1 FROM units WHERE version_id=%s AND kind='source_capture_companion'
                AND input->>'role'='linkedMapTopo' AND input->>'section'=%s AND input_key<>%s LIMIT 1""",
                (parent['id'],section,sha)).fetchone()
            if collision:
                return 'blocked',{'reason':'linked_map_topo_supplement_conflicting_capture','retryOn':'source_or_reader_change'}
        from .website_map_capture import frozen_companions
        try:
            with ZipFile(blobs.path(source_sha)) as archive:
                original = json_member(archive,'manifest.json')
                sectors,_,_ = sections(archive,original)
                # Admit against the parent's actual frozen map and page links
                # before attaching a unit to the active website import.
                frozen_companions(archive,original,source_sha,sectors,topo_supplements={section:sha})
        except (BadZipFile,KeyError,OSError,TypeError,ValueError) as error:
            detail = str(error)
            reason = detail if detail.startswith('linked_map_topo_') else 'linked_map_topo_invalid_supplement'
            return 'blocked',{'reason':reason,'retryOn':'source_or_reader_change'}
    for parent in parents:
        data={'role':role,'sha256':sha,'sourceSha256':source_sha}
        if role in ('linkedMap','linkedMapTopo'):
            data['section']=manifest['sectorPage']
        foreground_unit(db,parent['id'],'source_capture_companion',sha,data)
        submit_current(db,parent['source_id'])
    return 'completed',{'attachedTo':[str(p['id']) for p in parents]}


def sector_overview_companion(db, archive, sha, manifest, uploader):
    from . import website_sector_overview as overview

    source_sha = manifest.get('sourceArchiveSha256')
    section = manifest.get('section')
    if not overview.digest(source_sha) or not overview.https_url(section) or not uploader:
        raise ValueError('sector_overview_supplement_identity_invalid')
    parents = db.execute("""SELECT v.id,s.actor_id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.sha256=%s AND v.original_blob=%s AND v.current AND v.media_type='application/zip'
          AND s.retired_at IS NULL ORDER BY v.id LIMIT 2""", (source_sha, source_sha)).fetchall()
    if not parents:
        return 'blocked', {'reason':'companion_source_missing','sourceSha256':source_sha,'retryOn':'source_capture'}
    if len(parents)!=1 or parents[0]['actor_id']!=uploader:
        return 'blocked', {'reason':'sector_overview_parent_scope_unavailable','retryOn':'source_capture'}
    version = parents[0]['id']
    step = 'website:' + section
    jobs = db.execute("""SELECT id,input,state,due_at FROM source_import_runs
        WHERE version_id=%s AND input->>'step'=%s AND state<>'superseded'
        ORDER BY updated_at DESC,id LIMIT 2""", (version, step)).fetchall()
    if not jobs:
        # Discovery can follow the detached upload. Never enqueue an invented sector.
        with ZipFile(blobs.path(source_sha)) as original:
            source = json_member(original,'manifest.json')
            captured_sectors, _, _ = sections(original,source)
        if section not in captured_sectors:
            return 'blocked',{'reason':'sector_overview_sector_not_in_archive','retryOn':'source_capture'}
        return 'waiting', {'reason':'sector_overview_awaiting_sector_discovery','retryOn':'service_recovery'}
    if len(jobs)!=1:
        return 'waiting', {'reason':'sector_overview_awaiting_unique_sector_work','retryOn':'service_recovery'}
    job, = jobs
    if job['input'].get('sha256')!=source_sha or job['input'].get('section')!=section:
        raise ValueError('sector_overview_sector_job_identity_mismatch')
    if job['input'].get('sectorOverviewSupplement') == sha:
        return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id'])}
    if former := job['input'].get('sectorOverviewSupplement'):
        return 'blocked', {'reason':'sector_overview_supplement_conflict','previousSha256':former,
                           'submittedSha256':sha,'retryOn':'source_capture'}
    if (job['state'] in ('ready','running','waiting') or job['state']=='blocked' and job['due_at']
            or job['input'].get('readerApproval')):
        return 'waiting', {'reason':'sector_overview_awaiting_sector_settlement','retryOn':'service_recovery'}
    with ZipFile(blobs.path(source_sha)) as original:
        source = json_member(original,'manifest.json')
        if source.get('recipe')!=WEBSITE:
            raise ValueError('sector_overview_parent_archive_unsupported')
        captured_sectors, _, _ = sections(original,source)
        urls = set(captured_sectors.get(section,()))
        documents = [doc for doc in source['documents'] if doc['url'] in urls]
        receipts = overview.read_supplement(archive, manifest, original, documents, source_sha, sha)
        existing = [i for capture_row in source.get('sectorOverviews',[]) if capture_row.get('section')==section
                    for i in capture_row.get('images',[])]
        if existing:
            if len(existing)!=1 or existing[0]['sha256']!=receipts[0]['sha256']:
                return 'blocked', {'reason':'sector_overview_frozen_original_conflict',
                                   'previousSha256':existing[0]['sha256'],'submittedSha256':receipts[0]['sha256'],
                                   'retryOn':'source_capture'}
            return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':str(job['id']),
                                 'unchanged':True}
    unit = foreground_unit(db,version,'source_sector_overview_companion',sha,
                           {'section':section,'sourceArchiveSha256':source_sha,'supplementSha256':sha})
    registered = {'sectorOverviewImages':receipts}
    saved = db.execute("""UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL""",
                       (Jsonb(registered),unit))
    if not saved.rowcount and db.execute("SELECT receipt FROM units WHERE id=%s",(unit,)).fetchone()['receipt']!=registered:
        raise ValueError('sector_overview_supplement_receipt_conflict')
    inputs = {k:v for k,v in job['input'].items() if k not in ('step','reader','sha256')}
    changed = submit(db,version,step,**inputs,sectorOverviewSupplement=sha)
    return 'completed', {'attachedTo':[str(version)],'sector':section,'sectorJobId':changed}


def captured_sector_overview(row, data):
    from . import website_sector_overview as overview

    empty = ([], [])
    section, sha = data['section'], row['sha256']
    if supplement := data.get('sectorOverviewSupplement'):
        with connect() as db:
            record = db.execute("""SELECT receipt FROM units WHERE version_id=%s AND input_key=%s
                AND kind='source_sector_overview_companion' AND input->>'section'=%s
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
        urls = set(data['sectorOverviewPageUrls'])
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
            if manifest.get('schema') == SECTOR_OVERVIEW:
                with connect() as db:
                    return sector_overview_companion(db,archive,sha,manifest,row['actor_id'])
            if manifest.get('schema') in ('rockingest.linked-map-capture.v1','rockingest.cabo-gallery-supplement.v1',SUPPLEMENT):
                with connect() as db:
                    return companion(db,sha,manifest)
            if manifest.get('recipe')!=WEBSITE:
                return 'blocked',{'reason':'unsupported_archive_layout','retryOn':'reader_change'}
            sectors,overviews,catalogue=sections(archive,manifest)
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
            supplemental = db.execute("""SELECT input FROM units WHERE version_id=%s
                AND kind='source_sector_overview_companion' ORDER BY input_key""",(row['id'],)).fetchall()
            for item in supplemental:
                proof = item['input']
                if proof['section'] in companions:
                    companions[proof['section']]['sectorOverviewSupplement'] = proof['supplementSha256']
            for url in sorted(urls,key=lambda url:(not companions[url],url)):
                if url in overview_sectors or None in overview_sectors:
                    companions[url]['sectorOverviewCaptured'] = True
                    companions[url]['sectorOverviewPageUrls'] = sorted(sectors[url])
                submit(db,row['id'],'website:'+url,section=url,overviews=overviews,**companions[url])
        return ('completed' if urls else 'blocked'),{'sections':urls,'overviews':overviews,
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
        with connect() as db:
            retained=db.execute('SELECT receipt FROM source_copy_receipts WHERE version_id=%s',(row['id'],)).fetchone()
        receipt=retained['receipt'] if retained else source_copy(row)
        if receipt is None:
            return 'waiting',{'reason':'archive_copy_advancing','advanced':True}
        args.copy_receipt=out/'copy.json'
        args.copy_receipt.write_text(json.dumps(receipt))
        args.output=out/'result.json'
        args.sector_url=data['section']
        args.overview_path=data['overviews']
        args.gallery_supplement_sha256=data.get('gallery')
        args.gallery_supplement=blobs.path(data['gallery']) if data.get('gallery') else None
        args.linked_map=blobs.path(data['linkedMap']) if data.get('linkedMap') else None
        args.linked_map_capture=data.get('linkedMapCapture')
        args.linked_map_hold=data.get('linkedMapHold')
        args.sector_overview_images,args.sector_overview_holds=captured_sector_overview(row,data)
        args.source_settings=args.gallery_readings=args.photo_audit_dir=None
        result=website_reader(args)
        overview = ({'sectorOverview':{'images':args.sector_overview_images,'holds':args.sector_overview_holds}}
                    if args.sector_overview_images or args.sector_overview_holds else {})
        holds=[item for item in result['nativeAssemblies'] if item['errors']]
        refusals=result['outbox']['refusals']
        transient=any(f.get('retryOn')=='service_recovery' for f in refusals)
        with connect() as db:
            progress=source_appearances.report(db,row['source_id'],row['id'],section=data['section'],limit=0)
            if (not holds and not refusals and progress['identified'] and progress['identified']==progress['received']
                    and not progress['unresolvedSourceReadings']):
                submit(db,row['id'],'publication:'+data['section'],section=data['section'],assemblyBasis=job['basis'])
                return 'completed',{'received':progress['received'],'publication':'awaiting_comparison',**overview}
        disconnected=next((f['disconnectedPeer'] for f in refusals if f.get('disconnectedPeer')),None)
        map_hold=result.get('linkedMapHold')
        return ('waiting' if transient else 'blocked'),{'reason':'delivery_service_unavailable' if transient else
                (map_hold['code'] if map_hold else 'source_requirements_outstanding'),
                'identified':progress['identified'],'received':progress['received'],
                'heldAssemblies':len(holds),'refusals':refusals,**overview,
                **({'linkedMapHold':map_hold} if map_hold else {}),
                **({'disconnectedPeer':disconnected} if disconnected else {}),
                'retryOn':'service_recovery' if transient else 'source_or_reader_change'}

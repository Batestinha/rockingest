"""Discover deterministic import work from archived source bytes and registered captures."""
import hashlib
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from zipfile import ZipFile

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
    from .web_sector_reading import cited, table_fields
    sectors,overviews={},set()
    catalogue=[]
    for doc in manifest['documents']:
        if doc.get('alias'):
            continue
        page=json_member(archive,'sha256/'+doc['inventory'])
        if page['url']!=doc['url'] or page['language']!=doc['language']:
            raise ValueError('capture_inventory_identity_mismatch')
        # The default-language edition and translations describe the same placement.
        primary=next((v['url'] for v in page['alternates'] if v['language']=='x-default'),doc['url'])
        types=[set(b['headers']) for b in page['blocks'] if b['kind']=='row']
        if any({'#','Sub Sector','Route Name','Grade'}<=cells for cells in types):
            sectors.setdefault(primary,[]).append(doc['url'])
        elif any({'#','Grade','Opened by'}<=cells and ('Name' in cells or 'Route Name' in cells) for cells in types):
            overviews.add(urlsplit(primary).path)
            if doc['url']==primary:
                for block in page['blocks']:
                    if block['kind']=='row':
                        cells=table_fields(block)
                        catalogue.append({'code':'overview_identity_unverified','source':cited(block,page),
                            'name':cells.get('Route Name',cells.get('Name')),'number':cells.get('#'),
                            'headings':block.get('headings',[])})
    return sorted(sectors),sorted(overviews),catalogue


def companion(db, sha, manifest):
    source_sha=manifest['sourceArchiveSha256']
    if manifest['schema']=='rockingest.linked-map-capture.v1':
        role='linkedMap'
    else:
        role='gallery'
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


def section_companions(archive, manifest, urls, companions):
    """A gallery supplement has to match every named placement on one sector."""
    from rockingest_engine.web_gallery import media_slug
    result={url:{} for url in urls}
    for item in companions:
        role=item['role']
        if role=='linkedMap':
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
        row=db.execute('''SELECT v.*,s.kind,s.url,s.scope FROM versions v JOIN sources s ON s.id=v.source_id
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
            climb_assembly.reconcile_inventory(db,row,snapshot)
            progress=source_appearances.report(db,row['source_id'],row['id'],section=data['section'],limit=0)
        counts={key:progress[key] for key in ('identified','received','allViewsChecked','unresolvedSourceReadings')}
        if counts['identified'] and counts['identified']==counts['allViewsChecked'] and not counts['unresolvedSourceReadings']:
            return 'completed',counts
        return 'blocked',{**counts,'reason':'publication_comparison_required','retryOn':'publication_comparison'}
    if data['step']=='pdf_publication':
        from foreground_boulder_guide import owner_outcomes
        previous=job.get('outcome') or {}
        deadline=previous.get('deadlineUnix',time.time()+48*3600)
        if time.time()>=deadline:
            return 'blocked',{**previous,'reason':'receiver_publication_deadline','retryOn':'publication_change'}
        etag,snapshot=climb_assembly.changed_snapshot(str(row['source_id']),previous.get('etag'))
        if snapshot is None:
            return 'waiting',{**previous,'advanced':False}
        outcome=owner_outcomes(snapshot,row['id'],sha)
        with connect() as db:
            climb_assembly.reconcile_inventory(db,row,snapshot)
        ids={v['id'] for v in snapshot['imports']}
        if ids==set(data['expectedClimbIds']) and not outcome['awaitingVerification']:
            with connect() as db:
                submit(db,row['id'],'publication:numbered PDF',section='numbered PDF')
            return 'completed',{**outcome,'publication':'awaiting_comparison'}
        old_ids=previous.get('pendingClimbIds')
        return 'waiting',{**outcome,'advanced':old_ids is not None and set(outcome['pendingClimbIds'])<set(old_ids),
                          'reason':'receiver_publication_pending','retryAfterSeconds':60,'retryOn':'publication_change',
                          'etag':etag,'deadlineUnix':deadline}
    if data['step']=='discover':
        if row['media_type']=='application/pdf':
            with connect() as db:
                submit(db,row['id'],'numbered_pdf')
            return 'completed',{'reader':'numbered_pdf'}
        if row['media_type']!='application/zip':
            return 'blocked',{'reason':'unsupported_source_format','mediaType':row['media_type'],'retryOn':'reader_change'}
        with ZipFile(path) as archive:
            manifest=json_member(archive,'manifest.json')
            if manifest.get('schema') in ('rockingest.linked-map-capture.v1','rockingest.cabo-gallery-supplement.v1'):
                with connect() as db:
                    return companion(db,sha,manifest)
            if manifest.get('recipe')!=WEBSITE:
                return 'blocked',{'reason':'unsupported_archive_layout','retryOn':'reader_change'}
            urls,overviews,catalogue=sections(archive,manifest)
            companions=section_companions(archive,manifest,urls,data.get('companions',[]))
        with connect() as db:
            if catalogue:
                source_appearances.inventory(db,row['id'],'Catalogue overview',[],catalogue,basis=job['basis'],stage=0)
            # A capture can arrive before its parent. Wake that exact immutable
            # input as soon as its parent is registered.
            db.execute("""UPDATE source_import_runs SET state='ready',due_at=now(),attempts=0,updated_at=now()
                WHERE state='blocked' AND outcome->>'reason'='companion_source_missing'
                AND outcome->>'sourceSha256'=%s""",(sha,))
            for url in sorted(urls,key=lambda url:(not companions[url],url)):
                submit(db,row['id'],'website:'+url,section=url,overviews=overviews,**companions[url])
        return ('completed' if urls else 'blocked'),{'sections':urls,'overviews':overviews,
                **({} if urls else {'reason':'unsupported_website_layout','retryOn':'reader_change'})}
    staging=blobs.root()/'staging'
    staging.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging,prefix='reader-') as directory:
        out=Path(directory)
        args=SimpleNamespace(source_id=str(row['source_id']),version_id=str(row['id']),sha256=sha)
        if data['step']=='numbered_pdf':
            from foreground_boulder_guide import run as pdf_reader
            args.pdf=path
            args.output=out/'result'
            args.deliver_climb=None
            args.publication_timeout=0
            result=pdf_reader(args)
            artifacts={}
            for name in ('run.json','source-reading.json','owner-before.json','owner-after.json'):
                path=args.output/name
                if path.is_file():
                    with path.open('rb') as stream:
                        artifacts[name]=blobs.put_stream(stream,64*1024**2)
            if result.get('awaitingPublicationIds'):
                with connect() as db:
                    submit(db,row['id'],'pdf_publication',expectedClimbIds=result['awaitingPublicationIds'])
                return 'completed',{'readerStatus':'delivered_to_owner','publication':'pdf_publication','artifacts':artifacts}
            if result['status']=='delivered':
                with connect() as db:
                    submit(db,row['id'],'publication:numbered PDF',section='numbered PDF')
                return 'completed',{'readerStatus':'delivered','publication':'awaiting_comparison','artifacts':artifacts}
            error=result.get('error') or result.get('readbackError') or {}
            if (error.get('type')=='OwnerUnavailable' or (error.get('reason')=='climb_identity_unavailable'
                    and str(error.get('detail') or '').startswith('http_5'))):
                return 'waiting',{'reason':error,'retryOn':'service_recovery','artifacts':artifacts,
                                  'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'}
            if error.get('type') in ('ConnectError','ReadTimeout','OperationalError') or error.get('reason')=='source archival has not finished':
                return 'waiting',{'reason':error,'retryOn':'service_recovery','artifacts':artifacts}
            refusals=result.get('delivery',{}).get('refusals',[])
            retrying=any(r.get('retryOn')=='service_recovery' for r in refusals)
            return ('waiting' if retrying else 'blocked'),{
                'reason':error.get('reason') or ('delivery_service_unavailable' if retrying else 'source_requirements_outstanding'),
                'readerStatus':result['status'],'errors':error,
                'assembly':result.get('assembly'),'owner':result.get('owner'),'refusals':refusals,
                'artifacts':artifacts,'retryOn':'service_recovery' if retrying else 'source_reader_or_publication_change'}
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
        args.source_settings=args.gallery_readings=args.photo_audit_dir=None
        result=website_reader(args)
        holds=[item for item in result['nativeAssemblies'] if item['errors']]
        refusals=result['outbox']['refusals']
        transient=any(f.get('retryOn')=='service_recovery' for f in refusals)
        with connect() as db:
            progress=source_appearances.report(db,row['source_id'],row['id'],section=data['section'],limit=0)
            if (not holds and not refusals and progress['identified'] and progress['identified']==progress['received']
                    and not progress['unresolvedSourceReadings']):
                submit(db,row['id'],'publication:'+data['section'],section=data['section'],assemblyBasis=job['basis'])
                return 'completed',{'received':progress['received'],'publication':'awaiting_comparison'}
        disconnected=next((f['disconnectedPeer'] for f in refusals if f.get('disconnectedPeer')),None)
        return ('waiting' if transient else 'blocked'),{'reason':'delivery_service_unavailable' if transient else
                'source_requirements_outstanding','identified':progress['identified'],'received':progress['received'],
                'heldAssemblies':len(holds),'refusals':refusals,
                **({'disconnectedPeer':disconnected} if disconnected else {}),
                'retryOn':'service_recovery' if transient else 'source_or_reader_change'}

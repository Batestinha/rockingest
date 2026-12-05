"""Small source-only foreground for additional, non-authoritative observations.

No source facts, model calls, approvals, Catalog preparation, delivery or receipt
reconciliation are invoked. A settled inventory is retained as its old reader
generation; an additional observation is separately provenance-bound. The
ordinary full foreground still uses website_related_surfaces.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit
from psycopg.types.json import Jsonb
from zipfile import ZipFile

from rockingest_engine import blobs, guide_capture_coverage as capture, web_inventory
from rockingest_engine.db import connect,digest,foreground_unit
from rockingest_engine.website_sector_capture import frozen_page
from rockingest_engine.source_imports import module_revision,SHARED_MODULES,WEB_MODULES,WORKER_LOCK,check_lane
from rockingest_engine.web_sector_reading import published_rows,read_sector
from read_website_photos import inspect_original
from website_related_surfaces import (
    RECIPE, MAX_TARGET_ROUTES, MAX_PHOTO, decode, observations, target_scope,
    trace_geometry,
)
from website_facts_checkpoint import load as load_checkpoint, KIND as CHECKPOINT

FIELD='relatedPhotographicSurfaceEvidence'
READER='website-related-surface-inventory-extension-v1'


def selected(db,version,section):
    return db.execute("""SELECT v.id,v.source_id,v.sha256,v.capture_closed,u.id AS inventory_id,u.input,u.input_key,u.ordinal
         FROM versions v JOIN source_import_sections s ON s.version_id=v.id
           JOIN units u ON u.id=s.inventory_id AND u.version_id=v.id AND u.kind='source_entry_inventory'
         WHERE v.id=%s AND v.current AND v.media_type='application/zip' AND v.original_blob=v.sha256
           AND s.section=%s""",(version,section)).fetchone()


def current_job(db,version,section):
    rows=db.execute("""SELECT id,basis,input,state,due_at,attempts FROM source_import_runs WHERE version_id=%s AND input->>'step'=%s
       AND state<>'superseded' ORDER BY updated_at DESC LIMIT 2""",(version,'website:'+section)).fetchall()
    if len(rows)!=1:raise ValueError('related_surface_current_source_job_unsettled')
    row=rows[0]
    # A separately admitted and never-dispatched successor can remain ready
    # while this observation reopens its immutable source inputs. It is not
    # being executed, approved, completed or made compatible by the extension.
    if (not (row['state'] in ('completed','blocked') and row['due_at'] is None or
             row['state']=='ready' and row['attempts']==0) or
            digest({k:v for k,v in row['input'].items() if k!='readerApproval'})!=row['basis']):
        raise ValueError('related_surface_current_source_job_unsettled')
    return rows[0]


def read_page(archive,record,closed):
    if not closed:
        value,data=frozen_page(archive,record)
        if value.get('frozenCaptureHolds') or not value.get('frozenCatalogueUsable'):
            raise ValueError('related_surface_frozen_page_incomplete')
        value['datasetRows']=published_rows(data)
        return value
    _,prior=capture.document(archive,record)
    coverage=prior.get('coverage',{})
    if not coverage.get('complete') or not coverage.get('browser',{}).get('complete'):
        raise ValueError('related_surface_frozen_page_incomplete')
    original=prior['originalSha256']
    capture.member_bytes(archive,'sha256/'+original,capture.MAX_SOURCE_HTML)
    sha=prior.get('assembledHtmlSha256') or original
    if coverage['browser'].get('required') and not prior.get('assembledHtmlSha256'):
        raise ValueError('related_surface_frozen_page_incomplete')
    raw=capture.member_bytes(archive,'sha256/'+sha,capture.MAX_SOURCE_HTML)
    page=web_inventory.inventory(raw,record['url'],original_sha=original,browser=coverage['browser'])
    page['originalSha256']=original
    if prior.get('assembledHtmlSha256'):page['assembledHtmlSha256']=prior['assembledHtmlSha256']
    page['datasetRows']=capture.publisher_rows(archive,prior,record)
    return page


def held(inventory):
    found={}
    for row in inventory['entries']:
        if row.get('rock') or 'physical_rock_unresolved' not in row.get('assemblyErrors',()):
            continue
        for view in row.get('appearances',()):
            if (view.get('visibility')=='visible' and view.get('trace')=='verified' and
                    view.get('traceRequirementId') and view.get('number')==row.get('number')):
                key=view['traceRequirementId']
                if key in found:raise ValueError('related_surface_duplicate_trace_scope')
                found[key]=row,view
    if len(found)>MAX_TARGET_ROUTES:raise ValueError('related_surface_held_scope_limit')
    return found


def traces(db,version,keys):
    return {str(row['id']):row for row in db.execute(
        """SELECT id,input,receipt,state FROM climb_requirements WHERE version_id=%s
        AND kind='source_appearance_trace' AND id=ANY(%s::uuid[])""",(version,sorted(keys))).fetchall()}


def proof_fingerprint(proofs):
    return digest([{**row,'id':str(row['id'])} for _,row in sorted(proofs.items())])


def strip(inventory):
    revised=deepcopy(inventory)
    for row in revised['entries']:
        for view in row.get('appearances',()):
            view.pop(FIELD,None)
    return revised


def bounded_update(before,after,bindings):
    if strip(before)!=strip(after):raise ValueError('related_surface_foreground_changed_prior_projection')
    for row in after['entries']:
        for view in row.get('appearances',()):
            if FIELD in view and view.get('traceRequirementId') not in bindings:
                raise ValueError('related_surface_foreground_changed_unrelated_view')


def exact_original(archive,manifest,view,doc):
    gallery=[block['galleryItem'] for block in doc['blocks'] if
             block.get('galleryItem',{}).get('index')==view['slot']-1]
    if len(gallery)!=1:raise ValueError('related_surface_current_gallery_ambiguous')
    gallery=gallery[0]
    urls={gallery.get('assetUrl'),gallery.get('declaredUrl')}-{None}
    roster=[record for record in manifest['originals'] if record.get('image') and record.get('url') in urls]
    if {record.get('original') for record in roster}!={view['originalSha256']}:
        raise ValueError('related_surface_exact_archive_original_unavailable')
    raw=capture.member_bytes(archive,'sha256/'+view['originalSha256'],MAX_PHOTO)
    return gallery,roster[0],raw


def refresh(version,section,expected_inventory,expected_job,*,apply=False,expected_observation_traces=None):
    with connect() as db:
        if apply:check_lane(db)
        head=selected(db,version,section);job=current_job(db,version,section)
        if not head or str(head['inventory_id'])!=expected_inventory or str(job['id'])!=expected_job:
            raise ValueError('related_surface_expected_scope_changed')
        old=head['input']
        if old.get('stage')!=3 or old.get('section')!=section or digest(old)!=head['input_key'] or not old.get('sourceEvidenceBasis'):
            raise ValueError('related_surface_settled_inventory_unavailable')
        targets=held(old)
        if not targets:raise ValueError('related_surface_no_held_verified_trace')
        proofs=traces(db,version,targets)
        if set(proofs)!=set(targets):raise ValueError('related_surface_verified_trace_scope_changed')
        trace_sha=proof_fingerprint(proofs)
        checkpoint_rows=db.execute("""SELECT input FROM units WHERE version_id=%s AND kind=%s
             AND input->>'section'=%s AND input->>'readerBasis'=%s AND input->>'sourceEvidenceBasis'=%s
             AND receipt IS NOT NULL ORDER BY ordinal DESC LIMIT 2""",
             (version,CHECKPOINT,section,old['basis'],old['sourceEvidenceBasis'])).fetchall()
        if len(checkpoint_rows)>1:raise ValueError('related_surface_checkpoint_ambiguous')
        checkpoint=load_checkpoint(db,checkpoint_rows[0]['input']) if checkpoint_rows else None
    # Exact job source input, not a hand-supplied archive or new fetched URL.
    inputs=job['input']
    if inputs.get('section')!=section or inputs.get('sha256')!=head['sha256']:
        raise ValueError('related_surface_source_job_changed')
    revised=deepcopy(old);target=urlsplit(section)
    slots={view['slot']:view for _,view in targets.values()}
    with ZipFile(blobs.path(head['sha256'])) as archive:
        manifest_bytes=capture.member_bytes(archive,'manifest.json',capture.MAX_MANIFEST)
        manifest=json.loads(manifest_bytes)
        urls=set(inputs.get('sectorPages') or [section, target._replace(path='/en'+target.path).geturl()])
        overview_paths={alias for path in inputs.get('overviews',()) for alias in (path,'/en'+path)}
        sector_docs=[];overviews=[]
        for record in manifest['documents']:
            if record.get('alias'):continue
            url=urlsplit(record['url'])
            if record['url'] in urls:sector_docs.append(read_page(archive,record,head['capture_closed']))
            elif url.netloc==target.netloc and url.path in overview_paths:
                # The original peer API independently reopens the archived
                # overview representation. Keep its exact block citations.
                _,overview=capture.document(archive,record)
                capture.member_bytes(archive,'sha256/'+overview['originalSha256'],capture.MAX_SOURCE_HTML)
                overviews.append(overview)
        if len(sector_docs)!=2 or {d['url'] for d in sector_docs}!=urls or not overviews:
            raise ValueError('related_surface_frozen_page_roster_unavailable')
        primary=next(d for d in sector_docs if d['url']==section)
        catalogue=read_sector(sector_docs,overviews)
        frames={};plates={}
        for slot,view in slots.items():
            gallery,original,raw=exact_original(archive,manifest,view,primary)
            frames[slot]=decode(raw)
            if frames[slot] is None:raise ValueError('related_surface_primary_frame_invalid')
            if checkpoint:
                plate=checkpoint['plates'].get(slot)
                if not plate or plate.get('gallery')!=gallery or plate.get('original',{}).get('original')!=view['originalSha256']:
                    raise ValueError('related_surface_current_plate_checkpoint_mismatch')
                plates[slot]=plate
            else:
                single={entry['label'] for entry in catalogue['tableClimbs'] if entry.get('table') and
                      all(r['fields']['Type'].strip().casefold()=='single' for r in entry['table']) and
                      any(link['slot']==slot for link in entry['legends'])}
                result=inspect_original(raw,view['originalSha256'],gallery,single_pitch_labels=single)
                reading={**result,'originalSha256':view['originalSha256'],'slot':slot}
                plates[slot]={'gallery':gallery,'original':original,'reading':reading}
        if not all(trace_geometry(row,view,plates[view['slot']]['reading'],proofs[key]) and
                   target_scope(row,view,plates[view['slot']],sector_docs) for key,(row,view) in targets.items()):
            raise ValueError('related_surface_original_trace_or_caption_changed')
        scan=observations(archive,revised['entries'],plates,overviews,sector_docs,manifest['originals'],
                          frames.__getitem__,trace_proofs=proofs)
    if not scan or not scan.get('complete'):
        raise ValueError('related_surface_complete_observation_scan_unavailable')
    bounded_update(old,revised,targets)
    report={'contract':READER,'sourceId':str(head['source_id']),'editionId':version,'originalSha256':head['sha256'],
            'section':section,'observationModuleRevision':module_revision(SHARED_MODULES+WEB_MODULES),
            'observationReaderSha256':sha256(Path(__file__).read_bytes()).hexdigest(),'oldReaderBasis':old['basis'],
            'sourceEvidenceBasis':old['sourceEvidenceBasis'],'priorInventoryId':expected_inventory,
            'priorInventoryKey':head['input_key'],'sourceJobId':expected_job,'sourceJobBasis':job['basis'],
            'sourceJobState':job['state'],'sourceJobAttempts':job['attempts'],'sourceJobModified':False,
            'archiveManifestSha256':sha256(manifest_bytes).hexdigest(),'traceProofRosterSha256':trace_sha,
            'completeScan':scan,'priorProjectionSha256':digest(strip(old)),
            'observations':{key:view.get(FIELD) for key,(_,view) in held(revised).items()},
            'readingMode':'retained_verified_checkpoint' if checkpoint else 'reopened_original_targeted_reader',
            'changed':old!=revised,'published':False}
    if expected_observation_traces is not None and {key for key,value in report["observations"].items() if value}!=set(expected_observation_traces):
        report.update(refusal="related_surface_independent_observation_roster_changed")
        return report
    if not apply or old==revised:return report
    # Only mutate the additional observation inventory, atomically after rechecking
    # all prerequisites. No approval or owner-visible facts are published here.
    with connect() as db:
        check_lane(db)
        if not db.execute('SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked',(WORKER_LOCK,)).fetchone()['locked']:
            raise ValueError('related_surface_ordinary_reader_active')
        db.execute('SELECT 1 FROM versions WHERE id=%s AND current FOR SHARE',(version,))
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(version+'website:'+section,))
        db.execute('SELECT inventory_id FROM source_import_sections WHERE version_id=%s AND section=%s FOR UPDATE',
                   (version,section))
        live=selected(db,version,section)
        latest=current_job(db,version,section)
        if (not live or str(live['inventory_id'])!=expected_inventory or live['input_key']!=head['input_key']
                or latest!=job or proof_fingerprint(traces(db,version,targets))!=trace_sha):
            raise ValueError('related_surface_current_scope_changed_before_publish')
        # Explicitly retain the former reader/source evidence bases; this new
        # provenance belongs to the extension only, not to those prior rows.
        identifier=foreground_unit(db,version,'source_entry_inventory',digest(revised),revised)
        incoming=db.execute('SELECT input,input_key,ordinal FROM units WHERE version_id=%s AND id=%s AND kind=%s',
                            (version,identifier,'source_entry_inventory')).fetchone()
        if (not incoming or incoming['ordinal']<=live['ordinal'] or
                incoming['input']!=revised or incoming['input_key']!=digest(revised)):
            raise ValueError('related_surface_inventory_prior_unit_not_current')
        extension={**report,'currentInventoryId':identifier,'currentInventoryKey':digest(revised),'published':True}
        proof=foreground_unit(db,version,'website_related_surface_extension',digest(extension),extension)
        receipt={'scopeSha256':digest(extension),'priorInventoryId':expected_inventory,'currentInventoryId':identifier}
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',(Jsonb(receipt),proof))
        if db.execute('SELECT receipt FROM units WHERE id=%s',(proof,)).fetchone()['receipt']!=receipt:
            raise ValueError('related_surface_extension_receipt_changed')
        result=db.execute('UPDATE source_import_sections SET inventory_id=%s,updated_at=now() WHERE version_id=%s AND section=%s AND inventory_id=%s',
                          (identifier,version,section,expected_inventory))
        if result.rowcount!=1:raise ValueError('related_surface_inventory_pointer_changed')
        report.update(extensionUnitId=proof,currentInventoryId=identifier,currentInventoryKey=digest(revised),published=True)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edition',required=True);parser.add_argument('--section',required=True)
    parser.add_argument('--inventory',required=True);parser.add_argument('--source-job',required=True)
    parser.add_argument('--expected-observation-trace',action='append')
    parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    import cv2
    cv2.setNumThreads(1)
    print(json.dumps(refresh(args.edition,args.section,args.inventory,args.source_job,apply=args.apply,expected_observation_traces=args.expected_observation_trace),
                     ensure_ascii=False,sort_keys=True))

if __name__=='__main__':main()

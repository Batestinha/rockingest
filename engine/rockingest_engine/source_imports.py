"""Drive the deterministic readers from normal intake in the isolated qualification lane."""
from contextlib import closing
from datetime import datetime, timezone
import logging
import os
import re
import time
from urllib.parse import urlsplit
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .db import audit, connect, database_url, digest, stable_id


READER = 'numbered-guide-readers-v1'
MAX_ATTEMPTS = 4
WORKER_LOCK = 'rockingest-deterministic-reader'
PEER_ORIGINS = ('ROCKINGEST_SYSTEM_SUBMITTER_ORIGIN','ROCKDB_APPROVED_DELIVERY_ORIGIN','ROCKDB_SOURCE_COPY_ORIGIN')
FAILURE_FIELDS = ('firstFailure', 'latestFailure')
APPROVAL_CURRENT = """(NOT (j.input ? 'readerApproval') OR j.attempts>0 OR j.outcome IS NOT NULL OR j.state='running'
    OR (%s AND j.input#>>'{readerApproval,sha256}'=%s AND j.input#>>'{readerApproval,candidateCommit}'=%s
      AND extract(epoch FROM now()) >= (j.input#>>'{readerApproval,notBefore}')::bigint
      AND extract(epoch FROM now()) < (j.input#>>'{readerApproval,expiresAt}')::bigint
      AND EXISTS (SELECT 1 FROM source_import_sections approved WHERE approved.version_id=j.version_id
        AND approved.section=j.input#>>'{readerApproval,section}'
        AND approved.inventory_id::text=j.input#>>'{readerApproval,inventoryId}')))"""


SHARED_MODULES=('rockingest_engine.source_readers','rockingest_engine.source_appearances','rockingest_engine.climb_publication',
    'rockingest_engine.climb_assembly','rockingest_engine.climb_assets','rockingest_engine.climb_topos',
    'rockingest_engine.climb_assessment','rockingest_engine.climb_omission_evidence','rockingest_engine.climb_preparation',
    'foreground_delivery','foreground_verified_text','foreground_media','numbered_photo_lines','dashed_line_graph')
PDF_MODULES=('rockingest_engine.source_pdf_reader','rockingest_engine.climb_pdf_resume','foreground_boulder_guide','numbered_boulder_pdf',
    'lettered_boulder_pdf','lettered_pdf_absence','shared_route_sections','numbered_guide_map','rockingest_engine.pdf_map_ocr','foreground_context','foreground_pdf_inventory','source_route_graph')
WEB_MODULES=('read_website_photos','numbered_web_photo','solid_web_lines','website_photo_sources','website_composite_panels','website_composite_strokes',
    'website_pitch_topo','website_repeated_pitches','website_pitch_views','website_single_pitch','website_panorama','website_swatch_numbers','website_station_symbols','website_station_forks',
    'website_printed_grades','website_clean_photo','website_historical_photo','website_rock_faces','foreground_website_rows','read_sector_website',
    'website_entry_inventory','rockingest_engine.website_photo_stability','website_inventory_progress','website_facts_checkpoint','website_fact_photo_io','website_pre_facts_checkpoint','website_pending_appearance','website_gallery_cache','website_gallery_generation','website_storage_equivalence','website_effective_grades','rockingest_engine.roped_grades','website_illustrations','website_linked_map','website_pitch_records','website_unlocated',
    'website_unnamed','website_plate_evidence','website_ascending_stations','website_station_contact','website_station_branches','website_station_spans','website_grade_intervals','website_aid_stations','website_graded_joins','website_boulder_exits','website_description_sheets','website_documentary_photos','rockingest_engine.climb_assets','rockingest_engine.climb_topos','rockingest_engine.documentary_publication',
    'website_repeated_boulders','website_project_exits','rockingest_engine.project_grades',
    'website_embedded_legend','rockingest_engine.website_historical_photo_presence','rockingest_engine.source_appearance_media','website_overlaid_key','website_side_legend','website_scan_traces','website_pitch_variants','website_named_exit','website_disc_occlusion','website_arrow_stations',
    'website_decimal_boulders','website_cross_view_wall','website_wall_paint',
    'website_sheet_annotations','website_observed_rocks','website_related_surfaces','website_hardware_routes','rockingest_engine.web_sector_reading','rockingest_engine.source_web_capture',
    'rockingest_engine.website_map_capture','rockingest_engine.website_map_topo','rockingest_engine.source_map_links',
    'rockingest_engine.website_sector_overview','rockingest_engine.website_sector_capture','rockingest_engine.website_sector_image_evidence',
    'rockingest_engine.website_pitch_capture','rockingest_engine.website_linked_pdf_supplement','website_linked_history','website_linked_pitches','website_linked_pitch_traces',
    'website_authored_cliff','website_legend_association','rockingest_engine.guide_legend_cliff',
    'rockingest_engine.website_catalog_frames','rockingest_engine.reader_first_release','rockingest_engine.reader_pending_assessments','rockingest_engine.reader_local_cliff_pending','rockingest_engine.reader_delivery','rockingest_engine.reader_delivery_capabilities',
    'rockingest_engine.guide_cliff_admission','rockingest_engine.reader_cliff_offer',
    'climbing_ingest_worker.numbered_topo','climbing_ingest_worker.topo_extraction','climbing_ingest_worker.evidence')


@lru_cache(maxsize=2)
def reader_revision(media_type):
    from .climb_assembly import BUNDLE
    from hashlib import file_digest
    with BUNDLE.open('rb') as stream:
        compiler=file_digest(stream,'sha256').hexdigest()
    specific=PDF_MODULES if media_type=='application/pdf' else WEB_MODULES
    return digest([compiler,module_revision(SHARED_MODULES+specific)])


@lru_cache(maxsize=8)
def module_revision(modules, reviewed_hashes=()):
    from hashlib import sha256
    from importlib.metadata import PackageNotFoundError, version
    from shutil import which
    import subprocess
    import sys
    # A release commit can change only the other reader or the UI. Bind the
    # installed libraries, recipe and actual code that can change this result.
    packages=['numpy','scipy','Pillow','opencv-python-headless','opencv-python']
    commands=[('tesseract','--version')]
    if 'foreground_boulder_guide' in modules:
        packages.extend(['pypdfium2','PyMuPDF'])
    if 'foreground_boulder_guide' in modules or 'website_linked_pitches' in modules:
        commands.append(('pdftotext','-v'))
    libraries={}
    for package in packages:
        try:
            libraries[package]=version(package)
        except PackageNotFoundError:
            continue
    for executable,flag in commands:
        if which(executable):
            output=subprocess.run([executable,flag],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=5,check=True)
            libraries[executable]=sha256(output.stdout).hexdigest()
    # A narrowly reviewed reader generation migration can reconstruct the
    # previous full code tuple without importing historical code. This is not
    # supplied by source data or requests. Every default call is unchanged.
    overrides = dict(reviewed_hashes)
    if len(overrides) != len(reviewed_hashes) or not set(overrides) <= set(modules):
        raise ValueError('invalid_reviewed_reader_module_manifest')
    if any(not isinstance(value,str) or len(value)!=64 or
           any(c not in '0123456789abcdef' for c in value) for value in overrides.values()):
        raise ValueError('invalid_reviewed_reader_module_digest')
    return digest([READER,sys.version,libraries,[(module,overrides.get(module) or
                sha256(Path(find_spec(module).origin).read_bytes()).hexdigest()) for module in modules]])


def enabled():
    return os.environ.get('ROCKINGEST_DETERMINISTIC_IMPORTS') == 'qualification'


def check_lane(db):
    if not enabled() or db.execute("SELECT current_setting('rockingest.qualification',true) lane").fetchone()['lane'] != 'foreground':
        raise RuntimeError('deterministic_imports_require_qualification_database')


def scoped_components(db, version, source_sha, inputs):
    components=db.execute("""SELECT input,receipt FROM units WHERE version_id=%s AND kind='source_sector_capture_component'
        AND input->>'section'=%s AND input->>'sourceArchiveSha256'=%s AND receipt IS NOT NULL
        ORDER BY input_key LIMIT 4""",(version,inputs['section'],source_sha)).fetchall()
    roles={item['input']['role'] for item in components}
    if len(components)>3 or len(roles)!=len(components) or roles-{'linkedMapTopoSupplement','sectorOverviewSupplement','linkedPitchSupplement'}:
        raise ValueError('conflicting_scoped_sector_capture_components')
    for item in components:
        if item['input']['role']=='linkedMapTopoSupplement':
            inputs.pop('linkedMapHold',None)
        inputs.update(item['receipt']['inputs'])


def submit(db, version, step='discover', *, approval=None, **inputs):
    row=db.execute('SELECT id,sha256,source_id,media_type FROM versions WHERE id=%s AND current FOR SHARE',(version,)).fetchone()
    if not row:
        raise ValueError('current_source_version_required')
    media='application/pdf' if row['media_type']=='application/pdf' else 'application/zip'
    # Lock before reading newly registered source components so a concurrent
    # discovery refresh cannot submit a stale copy of this sector's inputs.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(version)+step,))
    if step.startswith('website:') and inputs.get('section')==step[len('website:'):]:
        scoped_components(db,version,row['sha256'],inputs)
    data={'step':step,'reader':reader_revision(media),'sha256':row['sha256'],**inputs}
    basis=digest(data)
    key=stable_id(version,'source-import',basis)
    # A byte-identical intake is a retry of the existing source input, even
    # when the service now contains a different reader.
    if approval is None:
        retained=db.execute("""SELECT id FROM source_import_runs
            WHERE version_id=%s AND input->>'step'=%s AND state<>'superseded'
              AND input - 'reader' - 'readerApproval'=%s
            ORDER BY (state='running') DESC,updated_at DESC,id LIMIT 1""",
            (version,step,Jsonb({k:v for k,v in data.items() if k!='reader'}))).fetchone()
        if retained:
            return str(retained['id'])
    else:
        data['readerApproval']=approval
    db.execute("""UPDATE source_import_runs SET state='superseded',due_at=NULL,updated_at=now()
        WHERE version_id=%s AND input->>'step'=%s AND basis<>%s AND state<>'superseded'
          AND (input->>'sha256' IS DISTINCT FROM %s OR
               state NOT IN ('running','waiting') AND NOT (state='blocked' AND due_at IS NOT NULL))""",
        (version,step,basis,row['sha256']))
    db.execute("""INSERT INTO source_import_runs(id,version_id,basis,state,input,due_at)
        VALUES(%s,%s,%s,'ready',%s,now()) ON CONFLICT(id) DO UPDATE SET state='ready',due_at=now(),attempts=0,
          outcome=source_import_runs.outcome - %s::text[],
          updated_at=now() WHERE source_import_runs.state='superseded'""",(key,version,basis,Jsonb(data),list(FAILURE_FIELDS)))
    db.execute("SELECT pg_notify('rockingest_source_import','') WHERE EXISTS (SELECT 1 FROM source_import_runs WHERE id=%s AND state='ready')",(key,))
    return key


def submit_current(db, source_id):
    check_lane(db)
    row=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source_id,)).fetchone()
    if row:
        companions=db.execute("""SELECT input FROM units WHERE version_id=%s AND kind='source_capture_companion'
            ORDER BY input_key""",(row['id'],)).fetchall()
        return submit(db,row['id'],companions=[c['input'] for c in companions])


def admit_reader_update(db, *, authorized=None):
    """Release matching code alone changes no previously admitted source inputs."""
    from . import scoped_reader_updates as scoped

    authorized=authorized or scoped.approval()
    if not authorized:
        return []
    sha,permit=authorized
    if scoped.frozen() or not scoped.allowed_window(permit['notBefore'],permit['expiresAt'],int(time.time())):
        return [{'reason':'reader_approval_outside_window_or_frozen'}]
    check_lane(db)
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked",(WORKER_LOCK,)).fetchone()['locked']:
        return [{'reason':'reader_approval_worker_active'}]
    if not db.execute('SELECT 1 FROM settings WHERE id=1 AND NOT paused FOR SHARE').fetchone():
        return [{'reason':'reader_approval_worker_paused'}]
    results=[]
    for selected in permit['scopes']:
        try:
            with db.transaction():
                job=scoped.scoped_job(db,selected,sha,permit,reader_revision,submit)
            results.append({'scope':selected['scope'],'jobId':job})
        except scoped.Refused as error:
            results.append({'scope':selected['scope'],'reason':str(error)})
        except (KeyError,TypeError):
            results.append({'scope':selected['scope'],'reason':'reader_approval_current_ledger_invalid'})
    return results


def reader_compatibility(db,version=None):
    """Bounded diagnostic for queued or in-flight work awaiting its installed reader."""
    if not enabled():
        return []
    readers=installed_readers()
    rows=db.execute("""SELECT j.id,j.state,j.input->>'step' AS step,j.input->>'section' AS section,
              j.input->>'reader' AS reader,
              j.input->>'reader' IS NOT DISTINCT FROM CASE WHEN v.media_type='application/pdf' THEN %s ELSE %s END
                AS compatible FROM source_import_runs j JOIN versions v ON v.id=j.version_id
        JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND (%s::uuid IS NULL OR v.id=%s)
          AND j.state IN ('ready','waiting','running') AND (
          j.input->>'step' NOT LIKE 'owner_documentary:%%' AND j.input->>'reader' IS DISTINCT FROM CASE WHEN v.media_type='application/pdf' THEN %s ELSE %s END
          OR NOT """+APPROVAL_CURRENT+""")
        ORDER BY (j.state='running') DESC,j.id LIMIT 32""",
        (*readers,version,version,*readers,*approval_settings())).fetchall()
    result=[]
    for row in rows:
        if row.pop('compatible'):
            reason='reader_approval_no_longer_current'
        else:
            reason='compatible_reader_not_installed' if row['reader'] else 'reader_identity_missing'
        result.append({**row,'id':str(row['id']),'reason':reason})
    return result


def installed_readers():
    return reader_revision('application/pdf'),reader_revision('application/zip')


def approval_settings():
    from . import scoped_reader_updates as scoped

    return (not scoped.frozen() and bool(os.environ.get(scoped.APPROVAL_FILE)),
            os.environ.get(scoped.APPROVAL_SHA),os.environ.get('ROCKINGEST_ENGINE_REVISION'))


def failure(error):
    from .capture import CaptureError
    from .climb_assembly import OwnerUnavailable
    if isinstance(error,CaptureError):
        transient=error.code in ('website_rate_limited','website_unavailable','capture_response_deadline') or error.code.startswith('website_http_5')
        outcome={'reason':error.code,'retryOn':'service_recovery' if transient else 'source_capture',
                 'retryAfterSeconds':error.retry_after}
        if error.code=='source_response_too_large' and 'limitBytes' in (error.details or {}):
            outcome['limitBytes']=error.details['limitBytes']
        return ('waiting' if transient else 'blocked'),outcome
    if str(error)=='climb_identity_unavailable' and str(getattr(error,'detail','')).startswith('http_5'):
        return 'waiting',{'reason':str(error),'detail':error.detail,'retryOn':'service_recovery',
                          'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'}
    if isinstance(error,(OwnerUnavailable,httpx.TransportError,psycopg.OperationalError,TimeoutError)) or (
            isinstance(error,RuntimeError) and str(error) in ('delivery_service_unavailable','source archival has not finished')):
        result={'reason':str(error)[:350] or type(error).__name__,'retryOn':'service_recovery'}
        if isinstance(error,OwnerUnavailable):
            result['detail']=getattr(error,'detail',None)
            result['disconnectedPeer']='ROCKDB_APPROVED_DELIVERY_ORIGIN'
        if isinstance(error,httpx.ConnectError) and getattr(error,'_request',None) is not None:
            peer=urlsplit(str(error.request.url))
            for name in PEER_ORIGINS:
                configured=urlsplit(os.environ.get(name,''))
                if (peer.scheme,peer.netloc)==(configured.scheme,configured.netloc):
                    result['disconnectedPeer']=name
                    break
        return 'waiting',result
    return 'blocked',{'reason':str(error)[:350],'retryOn':'source_or_reader_change'}


def failure_observation(outcome, attempt, exception_type=None):
    """Keep only short labels and the address of the already sealed run artifact."""
    reason = outcome.get('reason')
    error = reason if isinstance(reason, dict) else outcome.get('errors')
    if not isinstance(error, dict):
        error = {}
    artifacts = outcome.get('artifacts')
    observation = {'attempt':attempt, 'observedAt':datetime.now(timezone.utc).isoformat()}
    for candidate in (error.get('reason'), reason):
        if isinstance(candidate, str) and (re.fullmatch(r'[a-z][a-z0-9_]{0,119}', candidate)
                or candidate == 'source archival has not finished'):
            observation['reason'] = candidate
            break
    observation.setdefault('reason', 'source_import_failed')
    for key, candidate, pattern in (
            ('phase', error.get('phase') or outcome.get('phase'), r'[a-zA-Z0-9_ -]{1,96}'),
            ('type', error.get('type') or exception_type, r'[A-Za-z_][A-Za-z0-9_]{0,79}'),
            ('detail', error.get('detail') or outcome.get('detail'), r'http_[1-5][0-9]{2}'),
            ('runArtifactSha256', artifacts.get('run.json') if isinstance(artifacts, dict) else None, r'[a-f0-9]{64}')):
        if isinstance(candidate, str) and re.fullmatch(pattern, candidate):
            observation[key] = candidate
    if outcome.get('disconnectedPeer') in PEER_ORIGINS:
        observation['disconnectedPeer'] = outcome['disconnectedPeer']
    return observation


def keep_failures(previous, outcome, observed=None, *, resolved=False):
    result = {key:value for key,value in outcome.items() if key not in FAILURE_FIELDS}
    if not resolved:
        result.update({key:previous[key] for key in FAILURE_FIELDS if key in previous})
        if observed is not None:
            result.setdefault('firstFailure', observed)
            result['latestFailure'] = observed
    return result


def transport_restored(peer,source_id):
    """An authenticated TLS connection can recover while its original reader job stays parked."""
    origin=os.environ.get(peer) if peer in PEER_ORIGINS else None
    if not origin:
        return False
    verify=os.environ.get('ROCKINGEST_SYSTEM_SUBMITTER_CA_FILE',True) if peer=='ROCKINGEST_SYSTEM_SUBMITTER_ORIGIN' else True
    try:
        with httpx.Client(timeout=5,verify=verify,follow_redirects=False) as client:
            if peer=='ROCKDB_APPROVED_DELIVERY_ORIGIN':
                from .delivery import token
                headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}
                with client.stream('GET',origin.rstrip('/')+'/v1/climbing/sources/'+str(source_id)+'/assembly-snapshot',
                                   headers=headers) as reply:
                    return reply.is_success
            return client.head(origin.rstrip('/')+'/health').status_code<500
    except httpx.TransportError:
        return False


def once(execute=None):
    from .climb_assembly import AssemblerTimeout
    from .guide_literal_offer import STEP as MARKED_STEP
    from .reader_cliff_offer import STEP as MARKED_CLIFF_STEP
    from .pdf_map_ocr import GuideMapOcrTimeout
    from .source_readers import run as read
    with closing(psycopg.connect(database_url(),autocommit=True,row_factory=dict_row)) as guard:
        check_lane(guard)
        # A session lock dies with the worker. Other workers can never post concurrently
        # for a crashed worker's row, even when its HTTP result was already committed.
        if not guard.execute("SELECT pg_try_advisory_lock(hashtext(%s)) owned",(WORKER_LOCK,)).fetchone()['owned']:
            return False
        with connect() as db:
            # A qualification of one sector still uses normal URL and companion
            # intake. Leave other sections available for an unscoped worker.
            section=os.environ.get('ROCKINGEST_QUALIFICATION_SECTION')
            edition_scope=os.environ.get('ROCKINGEST_QUALIFICATION_SOURCE_EDITION')
            row=db.execute("""SELECT j.*,v.source_id FROM source_import_runs j JOIN versions v ON v.id=j.version_id
                JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
                AND NOT (SELECT paused FROM settings WHERE id=1)
                AND (j.input->>'step' LIKE 'owner_documentary:%%' OR j.input->>'reader'=CASE WHEN v.media_type='application/pdf' THEN %s ELSE %s END)
                AND """+APPROVAL_CURRENT+"""
                AND (%s::text IS NULL OR v.id::text=%s)
                AND (NOT j.input ? 'readerFirstAssessmentRecheck' OR j.attempts>0 OR
                     EXISTS (SELECT 1 FROM source_import_sections cut WHERE cut.version_id=j.version_id
                         AND cut.section=j.input->>'section'
                         AND cut.inventory_id::text=j.input#>>'{readerFirstAssessmentRecheck,inventoryId}'))
                AND (j.state<>'ready' OR NOT EXISTS (
                    SELECT 1 FROM source_import_runs begun
                    WHERE begun.version_id=j.version_id AND begun.id<>j.id
                      AND begun.input->>'step'=j.input->>'step' AND begun.input->>'sha256' IS NOT DISTINCT FROM j.input->>'sha256'
                      AND (begun.state IN ('running','waiting') OR begun.state='blocked' AND begun.due_at IS NOT NULL)))
                AND (%s::text IS NULL OR j.input->>'step'='discover' OR j.input->>'section'=%s) AND
                (j.state='running' OR (j.state IN ('ready','waiting') AND j.due_at<=now()) OR
                 (j.state='blocked' AND j.outcome ? 'disconnectedPeer' AND j.due_at<=now()))
                ORDER BY (j.state='running') DESC,(j.input->>'step'='discover') DESC,
                (SELECT max(previous.updated_at) FROM source_import_runs previous
                 WHERE previous.version_id=j.version_id AND previous.attempts>0 AND previous.state<>'superseded'
                 AND previous.input->>'step'<>'discover') ASC NULLS FIRST,
                (j.input ? 'gallery' OR j.input ? 'linkedMap') DESC,j.due_at,j.id
                LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",(*installed_readers(),*approval_settings(),edition_scope,edition_scope,section,section)).fetchone()
            if not row:
                return False
            if row['state']=='blocked':
                restored=transport_restored(row['outcome']['disconnectedPeer'],row['source_id'])
                db.execute("""UPDATE source_import_runs SET state=CASE WHEN %s THEN 'ready' ELSE 'blocked' END,
                    due_at=CASE WHEN %s THEN now() ELSE now()+interval '5 minutes' END,
                    attempts=CASE WHEN %s THEN 0 ELSE attempts END WHERE id=%s""",
                    (restored,restored,restored,row['id']))
                return True
            previous=row['outcome'] or {}
            if row['state']=='running':
                exhausted=row['attempts']>=MAX_ATTEMPTS
                reason={'reason':'worker_exited_repeatedly' if exhausted else 'worker_exited'}
                observed=failure_observation(reason,row['attempts'])
                if exhausted:
                    outcome=keep_failures(previous,{**reason,'retryBudgetExhausted':True,
                                                    'retryOn':'source_or_reader_change'},observed)
                    db.execute("""UPDATE source_import_runs SET state='blocked',updated_at=now(),outcome=%s
                        WHERE id=%s""",(Jsonb(outcome),row['id']))
                    return True
                previous=keep_failures(previous,previous,observed)
            db.execute("""UPDATE source_import_runs SET state='running',due_at=NULL,attempts=attempts+1,
                updated_at=now(),outcome=coalesce(%s,outcome) WHERE id=%s""",
                (Jsonb(previous) if row['state']=='running' else None,row['id']))
        attempts=row['attempts']+1
        exception_type=None
        try:
            step=row['input']['step']
            if execute is None and step.startswith(MARKED_STEP):
                from .guide_marked_delivery import process
                execute=process
            if execute is None and step.startswith(MARKED_CLIFF_STEP):
                from .guide_cliff_admission import process
                execute=process
            if execute is None and step.startswith('owner_documentary:'):
                from .owner_documentary_recovery import process
                execute=process
            state,outcome=(execute or read)(row)
            if state not in ('completed','blocked','waiting'):
                raise ValueError('invalid_import_outcome')
            if step=='numbered_pdf' or step.startswith(MARKED_STEP):
                from . import guide_marked_reconciliation
                if guide_marked_reconciliation.enabled():
                    with connect() as db:
                        if holds:=guide_marked_reconciliation.record(db,row['version_id']):
                            outcome={**outcome,'markedReadingReviewHolds':holds}
        except Exception as error:
            state,outcome=failure(error)
            exception_type=type(error).__name__
            logging.getLogger(__name__).exception('Source reader %s for %s',state,row['id'])
        retry_on=outcome.get('retryOn')
        errors=outcome.get('errors')
        pdf_failure=(row['input']['step']=='numbered_pdf' and state=='waiting' and retry_on=='service_recovery'
                     and not outcome.get('advanced') and isinstance(errors,dict))
        assembler_timeout=pdf_failure and errors.get('code')==AssemblerTimeout.code
        map_ocr_timeout=pdf_failure and GuideMapOcrTimeout.recoverable(errors)
        failed=(state=='waiting' and retry_on=='service_recovery' and not outcome.get('advanced')
                or state=='blocked' and retry_on not in ('publication_comparison','operation_mode_change','new_edition'))
        observed=failure_observation(outcome,attempts,exception_type) if failed else None
        if assembler_timeout:
            observed.update(operation=errors['operation'],timeoutSeconds=errors['timeoutSeconds'])
        if map_ocr_timeout:
            observed.update(optical=errors['optical'],mapImage=errors['mapImage'])
        outcome=keep_failures(previous,outcome,observed,resolved=state=='completed')
        publication_watch=(row['input']['step']=='pdf_publication' and outcome.get('reason')=='receiver_publication_pending')
        capability_watch=row['input']['step'].startswith('owner_documentary:') and retry_on=='owner_capability_change'
        if state=='waiting' and attempts>=MAX_ATTEMPTS and not outcome.get('advanced') and not publication_watch and not capability_watch:
            state='blocked'
            outcome={**outcome,'retryBudgetExhausted':True}
            if assembler_timeout or map_ocr_timeout:
                outcome['retryOn']='source_or_reader_change'
        probe_later=state=='blocked' and bool(outcome.get('disconnectedPeer'))
        with connect() as db:
            saved=db.execute("""UPDATE source_import_runs SET state=%s,outcome=%s,
                attempts=CASE WHEN %s THEN 0 ELSE attempts END,
                due_at=CASE WHEN %s='waiting' THEN now()+make_interval(secs=>%s)
                            WHEN %s THEN now()+interval '5 minutes' END,updated_at=now()
                WHERE id=%s AND state='running'""",
                (state,Jsonb(outcome),bool(outcome.get('advanced')),state,
                 max(min(300,10*2**min(attempts,5)),min(86400,outcome.get('retryAfterSeconds',0))),probe_later,row['id']))
            if (assembler_timeout or map_ocr_timeout) and saved.rowcount:
                # The current outcome is replaced when the retry succeeds.
                # Keep the timed-out attempt and its sealed report address.
                action='source_import.assembler_timeout' if assembler_timeout else 'source_import.guide_map_ocr_timeout'
                audit(db,None,action,row['id'],{
                    **({'sourceId':str(row['source_id']),'originalSha256':row['input']['sha256']} if map_ocr_timeout else {}),
                    **observed,'state':state,'retryOn':outcome['retryOn'],'versionId':str(row['version_id'])})
        return True


def serve():
    # LISTEN wakes on intake after commit. The timeout covers scheduled retries and
    # dropped notifications after a reconnect, without rescanning the source catalogue.
    while True:
        try:
            from . import scoped_reader_updates as scoped

            with closing(psycopg.connect(database_url(),autocommit=True,row_factory=dict_row)) as listener:
                check_lane(listener)
                listener.execute('LISTEN rockingest_source_import')
                with connect() as db:
                    for parked in reader_compatibility(db):
                        logging.getLogger(__name__).warning('Source reader compatibility hold %s',parked)
                    if os.environ.get('ENGINE_GUIDE_MARKED_GRANT_FILE'):
                        from .guide_marked_delivery import admit_legacy_receipt_recovery

                        admit_legacy_receipt_recovery(db)
                from . import reader_first_release as external_release
                approved=scoped.approval()
                next_release_recheck=0
                next_admission=0
                previous_admission=None
                while True:
                    if time.monotonic()>=next_release_recheck:
                        with connect() as db:
                            released=external_release.admit(db)
                        if released:
                            logging.getLogger(__name__).info('Reader-first release reconsidered %s',released)
                        next_release_recheck=time.monotonic()+60
                    if approved and time.monotonic()>=next_admission:
                        with connect() as db:
                            pending=admit_reader_update(db,authorized=approved)
                        if pending!=previous_admission:
                            for admission in pending:
                                if 'reason' in admission:
                                    logging.getLogger(__name__).warning('Scoped reader admission held %s',admission)
                        previous_admission=pending
                        next_admission=time.monotonic()+30
                        if not any(item.get('reason') in ('reader_approval_worker_active','reader_approval_worker_paused',
                                'reader_approval_exact_scope_has_unsettled_or_newer_work') for item in pending):
                            approved=None
                    if not once():
                        for _ in listener.notifies(timeout=30,stop_after=1):
                            break
        except psycopg.OperationalError:
            logging.getLogger(__name__).exception('Source worker lost its database connection')
            time.sleep(10)


if __name__ == '__main__':
    serve()

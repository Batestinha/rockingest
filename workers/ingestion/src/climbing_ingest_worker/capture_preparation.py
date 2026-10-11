"""Capture lease, durable promotion and resumable received-PDF deletion."""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import shutil
import sys
import time
import tempfile
import uuid

from .capture_cleanup import (RECIPE, PDF_SYNTAX_REPAIR_VERSION,
                              PDF_TEXT_LAYER_VALIDATION_VERSION, TEXT_LAYER_ASSEMBLY_VERSION,
                              OFFLINE_FAILURE_DIAGNOSTICS_VERSION, run_offline)
from .capture_formats import DOCX, PreparationError, extract_archive, signature
from .evidence import file_sha256
from .workflow import claim as workflow_claim, peek as workflow_peek, transition


class PreparationAllocationYield(Exception):
    """The original allocation ended; retain its committed page checkpoints."""


def publish(source: Path, target: Path, digest: str):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if file_sha256(source) != digest:
        raise PreparationError('prepared_hash_mismatch')
    source.chmod(0o400)
    with source.open('rb') as handle:
        os.fsync(handle.fileno())
    try:
        os.link(source, target)
    except FileExistsError:
        pass
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle, source.open('rb') as received:
            temporary = Path(handle.name)
            try:
                shutil.copyfileobj(received, handle, 1024*1024)
                handle.flush()
                os.fsync(handle.fileno())
                temporary.chmod(0o400)
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                temporary.unlink(missing_ok=True)
    if target.is_symlink() or file_sha256(target) != digest:
        raise PreparationError('stored_source_hash_mismatch')
    descriptor = os.open(target.parent, os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def next_preparation(db):
    task = workflow_peek(db, 'rockingest-preparation', 'foreground', kind='capture.prepare')
    return task['input']['jobId'] if task else None


def next_input_deletion(db):
    with db.connect() as conn:
        row = conn.execute("""SELECT c.id FROM source_captures c WHERE deletion_state='pending'
            AND EXISTS(SELECT 1 FROM processing_generations g WHERE g.final_source_document_id=c.source_document_id
              AND g.state IN('final','needs_review') AND (SELECT count(*) FROM source_finalization_checkpoints f
                WHERE f.generation_id=g.id AND f.passed)=4)
            ORDER BY c.created_at,c.id LIMIT 1""").fetchone()
        return str(row['id']) if row else None


def delete_replaced_inputs(db, storage_dir: Path):
    with db.connect() as conn:
        rows = conn.execute("SELECT id FROM source_captures WHERE deletion_state='pending' ORDER BY created_at LIMIT 20").fetchall()
    for item in rows:
        with db.connect() as conn, conn.transaction():
            capture = conn.execute("SELECT * FROM source_captures WHERE id=%s AND deletion_state='pending' FOR UPDATE SKIP LOCKED", [item['id']]).fetchone()
            if not capture:
                continue
            receipt = conn.execute("""SELECT r.*,d.storage_path,d.sha256 FROM source_cleanup_receipts r
                JOIN source_documents d ON d.id=r.source_document_id WHERE r.capture_id=%s ORDER BY r.created_at DESC LIMIT 1""", [capture['id']]).fetchone()
            source = Path(receipt['storage_path']) if receipt else None
            received = Path(capture['received_path'])
            if (not receipt or receipt['input_sha256'] == receipt['output_sha256'] or not source or not source.is_file()
                    or file_sha256(source) != receipt['output_sha256'] or received == source
                    or not received.resolve().is_relative_to((storage_dir/'captures').resolve()) or received.is_symlink()):
                raise PreparationError('input_deletion_precondition_failed')
            active = conn.execute("SELECT 1 FROM capture_preparation_jobs WHERE capture_id=%s AND state IN ('queued','running')", [capture['id']]).fetchone()
            used = conn.execute('SELECT 1 FROM source_documents WHERE storage_path=%s', [str(received)]).fetchone()
            finalized = conn.execute("""SELECT 1 FROM processing_generations g JOIN source_versions v
                ON v.workspace_document_id=g.workspace_document_id AND v.source_document_id=g.final_source_document_id
                WHERE g.final_source_document_id=%s AND g.state IN('final','needs_review')
                  AND (SELECT count(*) FROM source_finalization_checkpoints f WHERE f.generation_id=g.id AND f.passed)=4""",
                [receipt['source_document_id']]).fetchone()
            if active or used or not finalized:
                continue
            # Missing bytes after a crash mean deletion succeeded before its
            # receipt committed. The validated promoted source remains usable.
            if received.exists() and file_sha256(received) != capture['input_sha256']:
                raise PreparationError('received_hash_mismatch')
            received.unlink(missing_ok=True)
            descriptor = os.open(received.parent, os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            conn.execute("""UPDATE source_captures SET deletion_state='deleted',updated_at=now(),
                deletion_receipt=jsonb_build_object('inputSha256',input_sha256,'cleanupReceiptId',%s::text,
                'deletedAt',now(),'policy','replaced-pdf-v1') WHERE id=%s""", [str(receipt['id']), capture['id']])


def process_preparation(db, job_id: str, storage_dir: Path, *, quantum_seconds: int = 780,
                        hard_deadline: float | None = None):
    with db.connect() as conn:
        binding = conn.execute('SELECT workflow_task_id FROM capture_preparation_jobs WHERE id=%s', [job_id]).fetchone()
    if not binding or not binding['workflow_task_id']:
        return None  # historical records are evidence, not another runnable queue
    with workflow_claim(db, 'rockingest-preparation', 'foreground', task_id=str(binding['workflow_task_id']),
                        lease_seconds=min(900, quantum_seconds + 180)) as claim:
        if claim:
            return _process_preparation(db, job_id, storage_dir, quantum_seconds=quantum_seconds,
                                        hard_deadline=hard_deadline, claim=claim)


def _process_preparation(db, job_id: str, storage_dir: Path, *, quantum_seconds: int,
                         hard_deadline: float | None, claim):
    from psycopg.types.json import Jsonb
    # Domain status is an output projection. The workflow owns selection,
    # attempts, recovery timing and the fenced claim.
    token, lease_seconds = claim.token, claim.lease_seconds
    with db.connect() as conn, conn.transaction():
        claim.require(conn)
        job = conn.execute(f"""UPDATE capture_preparation_jobs j SET state='running',lease_token=%s,last_dispatched_at=now(),
            checkpoint=(checkpoint-'resumeAfterInterruption')||jsonb_build_object('syntaxRepairVersion','{PDF_SYNTAX_REPAIR_VERSION}',
              'textLayerValidationVersion','{PDF_TEXT_LAYER_VALIDATION_VERSION}',
              'textLayerAssemblyVersion','{TEXT_LAYER_ASSEMBLY_VERSION}',
              'failureDiagnosticsVersion','{OFFLINE_FAILURE_DIAGNOSTICS_VERSION}',
              'leaseProtocol','workflow-v1'),
            lease_expires_at=now()+make_interval(secs=>%s),completed_at=NULL,error_code=NULL
            WHERE id=%s AND state NOT IN ('succeeded','cancelled') RETURNING *""", [token, lease_seconds, job_id]).fetchone()
        if not job:
            raise PreparationError('preparation_workflow_projection_conflict')
        capture = conn.execute("UPDATE source_captures SET state='preparing',updated_at=now() WHERE id=%s RETURNING *", [job['capture_id']]).fetchone()
    source = Path(capture['received_path'])
    def checkpoint(phase, data, *, durable=True):
        with db.connect() as conn, conn.transaction():
            claim.heartbeat(conn)
            result = conn.execute("""UPDATE capture_preparation_jobs SET phase=%s,checkpoint=%s,
                lease_expires_at=now()+make_interval(secs=>%s) WHERE id=%s AND state='running' AND lease_token=%s
                  """,
                [phase, Jsonb({**{k: v for k, v in data.items() if k != 'regionSet'},
                    'syntaxRepairVersion': PDF_SYNTAX_REPAIR_VERSION,
                    'textLayerValidationVersion': PDF_TEXT_LAYER_VALIDATION_VERSION,
                    'textLayerAssemblyVersion': TEXT_LAYER_ASSEMBLY_VERSION,
                    'failureDiagnosticsVersion': OFFLINE_FAILURE_DIAGNOSTICS_VERSION,
                    'leaseProtocol': 'workflow-v1'}), lease_seconds, job_id, token])
            if result.rowcount != 1:
                raise PreparationError('capture_lease_lost')
            if durable and not data.get('reused'):
                conn.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
                    VALUES ('capture',%s,%s,'completed',%s)""", [capture['id'], phase, Jsonb({
                    'inputSha256': capture['input_sha256'], 'recipeVersion': RECIPE, **data})])
                # A deterministic unit identity avoids crediting replayed OCR
                # pages or periodic heartbeats as new work.
                import hashlib
                evidence = {'inputSha256': capture['input_sha256'], 'recipeVersion': RECIPE, 'phase': phase, **data}
                key = phase + ':' + hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
                claim.checkpoint(conn, key, evidence)

    def prepare_offline(scratch):
        with db.connect() as conn:
            saved = conn.execute("""SELECT DISTINCT ON (evidence->>'completedPages') evidence FROM processing_checkpoints
                WHERE resource_type='capture' AND resource_id=%s AND phase='cleaning_existing_ocr'
                AND evidence->>'inputSha256'=%s AND evidence->>'recipeVersion'=%s
                ORDER BY evidence->>'completedPages',created_at DESC""", [capture['id'],capture['input_sha256'],RECIPE]).fetchall()
        for row in saved:
            data = row['evidence']
            if isinstance(data.get('completedPages'), int) and data.get('regionSet'):
                (scratch / f"regions-{data['completedPages']}.json").write_text(json.dumps(data['regionSet']))
        (scratch / 'request.json').write_text(json.dumps({'source': str(source), 'mediaType': capture['media_type'],
                                                       'quantumSeconds': quantum_seconds}))
        position, last_heartbeat = 0, time.monotonic()
        phase, data = 'inspection', {}
        def progress():
            nonlocal position, last_heartbeat, phase, data
            events = scratch / 'progress.ndjson'
            if events.exists():
                with events.open() as handle:
                    handle.seek(position)
                    while True:
                        line = handle.readline(4 * 1024 * 1024)
                        if not line:
                            break
                        if not line.endswith('\n'):
                            if len(line) >= 4 * 1024 * 1024:
                                raise PreparationError('preparation_checkpoint_limit')
                            break
                        event = json.loads(line)
                        phase, data = event['phase'], event['data']
                        checkpoint(phase, data)
                        position = handle.tell()
                        last_heartbeat = time.monotonic()
            if time.monotonic() - last_heartbeat > 15:
                checkpoint(phase, data, durable=False)
                last_heartbeat = time.monotonic()
                size = sum(item.stat().st_size for item in scratch.rglob('*') if item.is_file())
                if size > 10_000_000_000:
                    raise PreparationError('preparation_scratch_limit')
        budget = {} if hard_deadline is None else {'timeout': min(660, hard_deadline - time.monotonic())}
        if budget and budget['timeout'] <= 0:
            raise PreparationAllocationYield
        try:
            run_offline([sys.executable, '-m', 'climbing_ingest_worker.capture_process'],
                        scratch=scratch, progress=progress, **budget)
        except PreparationError as error:
            if error.code == 'preparation_timeout' and hard_deadline is not None and time.monotonic() >= hard_deadline:
                # run_offline has reaped the complete child process group.
                # Import any final fsynced page before discarding its scratch.
                progress()
                raise PreparationAllocationYield from error
            raise
        result = scratch / 'result.json'
        if not result.is_file() or result.stat().st_size > 32 * 1024 * 1024:
            raise PreparationError('preparation_result_limit')
        return json.loads(result.read_text())
    try:
        if source.is_symlink() or not source.resolve().is_relative_to((storage_dir/'captures').resolve()) or file_sha256(source) != capture['input_sha256']:
            raise PreparationError('received_hash_mismatch')
        with tempfile.TemporaryDirectory(prefix='capture-') as temporary:
            scratch = Path(temporary)
            result = prepare_offline(scratch)
            if result.get('yielded'):
                with db.connect() as conn, conn.transaction():
                    require_lease(conn, job_id, token)
                    conn.execute("""UPDATE capture_preparation_jobs SET state='queued',lease_token=NULL,
                        lease_expires_at=NULL,error_code=NULL WHERE id=%s AND lease_token=%s""", [job_id,token])
                    claim.defer(conn, 'quantum_complete')
                return 'progressed'
            media = capture['media_type']
            if media == 'application/zip':
                entries = result['entries']
                for entry in entries:
                    entry['path'] = Path(entry['path'])
                children = []
                for entry in entries:
                    if not entry['mediaType']:
                        children.append((entry, None, None))
                        continue
                    child = str(uuid.uuid4())
                    target = storage_dir/'captures'/child/'received'
                    publish(entry['path'], target, entry['sha256'])
                    children.append((entry, child, target))
                with db.connect() as conn, conn.transaction():
                    require_lease(conn, job_id, token)
                    for entry, child, target in children:
                        if child:
                            child_workspace = conn.execute('INSERT INTO workspace_documents DEFAULT VALUES RETURNING id').fetchone()['id']
                            conn.execute("""INSERT INTO source_captures(id,batch_id,owner_user_id,parent_capture_id,filename,
                                media_type,input_sha256,size_bytes,received_path,origin,content_hint,workspace_document_id)
                                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                                [child,capture['batch_id'],capture['owner_user_id'],capture['id'],entry['name'],entry['mediaType'],
                                 entry['sha256'],entry['sizeBytes'],str(target),Jsonb({'archiveSha256':capture['input_sha256'],'entryPath':entry['name']}),capture['content_hint'],child_workspace])
                            generation = conn.execute("""INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_capture_id)
                                VALUES(%s,1,'provisional',%s) RETURNING id""",[child_workspace,child]).fetchone()
                            conn.execute("UPDATE source_captures SET processing_generation_id=%s WHERE id=%s",[generation['id'],child])
                            conn.execute('INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version) VALUES (%s,1,%s)',[child,RECIPE])
                        conn.execute("""INSERT INTO archive_entries(archive_capture_id,normalized_path,entry_sha256,size_bytes,capture_id,skipped_reason)
                            VALUES (%s,%s,%s,%s,%s,%s)""",[capture['id'],entry['name'],entry['sha256'],entry['sizeBytes'],child,None if child else 'unsupported_format'])
                    conn.execute("UPDATE source_captures SET state='expanded',updated_at=now() WHERE id=%s",[capture['id']])
                    conn.execute("""UPDATE processing_generations SET state='superseded',blockers='["archive_expanded_into_child_generations"]'::jsonb
                        WHERE id=%s AND state='provisional'""",[capture['processing_generation_id']])
                    conn.execute("UPDATE capture_preparation_jobs SET state='succeeded',phase='archive_expanded',completed_at=now() WHERE id=%s",[job_id])
                    transition(conn, 'seal', runId=claim.task['run_id'], evidence={'archiveCaptureId': str(capture['id'])})
                    claim.finish(conn, {'captureId': str(capture['id']), 'archiveEntries': len(entries), 'inputSha256': capture['input_sha256']})
                return 'completed'
            prepared = Path(result['prepared'])
            media, conversion, evidence = result['mediaType'], result['conversion'], result['evidence']
            if prepared != source and (prepared.is_symlink() or not prepared.resolve().is_relative_to(scratch.resolve())):
                raise PreparationError('preparation_output_path')
            digest = file_sha256(prepared)
            target = storage_dir/'originals'/f'{digest}.source'
            checkpoint('promotion', {})
            publish(prepared, target, digest)
            with db.connect() as conn, conn.transaction():
                require_lease(conn, job_id, token)
                document = conn.execute("""INSERT INTO source_documents(original_filename,media_type,sha256,storage_path,source_rights,status,source_kind,metadata)
                    VALUES (%s,%s,%s,%s,'personal_use','queued','file_upload',%s)
                    ON CONFLICT(sha256) WHERE source_kind='file_upload' DO NOTHING RETURNING id""",
                    [capture['filename'],media,digest,str(target),Jsonb({'sizeBytes':target.stat().st_size})]).fetchone()
                created = document is not None
                if not document:
                    document = conn.execute("SELECT * FROM source_documents WHERE sha256=%s AND source_kind='file_upload' FOR UPDATE", [digest]).fetchone()
                    if not document or document['metadata'].get('originalDeletedAt'):
                        raise PreparationError('existing_source_unavailable')
                    existing_path = Path(document['storage_path'])
                    if (existing_path.is_symlink() or
                            not existing_path.resolve().is_relative_to((storage_dir/'originals').resolve())):
                        raise PreparationError('existing_source_unavailable')
                    if not existing_path.exists():
                        # A prior failed run can leave a document row after its
                        # original disappears. The newly verified capture has
                        # the same SHA, so restore the original immutable path.
                        publish(target, existing_path, digest)
                    elif not existing_path.is_file() or file_sha256(existing_path) != digest:
                        raise PreparationError('existing_source_unavailable')
                document_id = str(document['id'])
                stack = evidence.get('ocrStack')
                stack_sha = stack.get('sha256') if isinstance(stack, dict) else None
                if stack_sha:
                    conn.execute("""INSERT INTO ocr_stack_manifests(sha256,manifest) VALUES(%s,%s)
                        ON CONFLICT(sha256) DO NOTHING""", [stack_sha, Jsonb(stack)])
                receipt = conn.execute("""INSERT INTO source_cleanup_receipts(capture_id,job_id,source_document_id,input_sha256,output_sha256,
                    recipe_version,tool_versions,page_mapping,validation,conversion,ocr_stack_sha256,final_extraction)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    [capture['id'],job_id,document_id,capture['input_sha256'],digest,RECIPE,Jsonb(evidence['toolVersions']),
                     Jsonb(evidence['pageMapping']),Jsonb({**evidence['validation'],'issues':evidence['issues']}),Jsonb(conversion) if conversion else None,
                     stack_sha,Jsonb(evidence.get('finalExtraction')) if evidence.get('finalExtraction') else None]).fetchone()
                workspace_id = capture['workspace_document_id']
                if not workspace_id:
                    prior = conn.execute('SELECT workspace_document_id FROM source_versions WHERE source_document_id=%s ORDER BY created_at LIMIT 1',[document_id]).fetchone()
                    workspace_id = prior['workspace_document_id'] if prior else conn.execute('INSERT INTO workspace_documents DEFAULT VALUES RETURNING id').fetchone()['id']
                conn.execute('SELECT id FROM workspace_documents WHERE id=%s FOR UPDATE',[workspace_id])
                predecessor = conn.execute('SELECT id FROM source_versions WHERE workspace_document_id=%s ORDER BY created_at DESC,id DESC LIMIT 1',[workspace_id]).fetchone()
                input_document = capture.get('origin', {}).get('predecessorDocumentId') or document_id
                generation = conn.execute("""SELECT * FROM processing_generations WHERE id=%s AND workspace_document_id=%s FOR UPDATE""",
                    [capture.get('processing_generation_id'),workspace_id]).fetchone()
                if generation:
                    if generation['state'] != 'provisional':
                        raise PreparationError('processing_generation_not_provisional')
                    generation = conn.execute("""UPDATE processing_generations SET state='finalizing',ocr_stack_sha256=%s
                        WHERE id=%s RETURNING *""",[stack_sha,generation['id']]).fetchone()
                else:
                    # Compatibility for captures queued before generation 044.
                    generation = conn.execute("""INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id,input_capture_id,ocr_stack_sha256)
                        SELECT %s,COALESCE(max(ordinal),0)+1,'finalizing',%s,%s,%s FROM processing_generations WHERE workspace_document_id=%s
                        RETURNING *""", [workspace_id,input_document,capture['id'],stack_sha,workspace_id]).fetchone()
                version = conn.execute("""INSERT INTO source_versions(workspace_document_id,source_document_id,predecessor_id,cleanup_receipt_id,generation_id,revision_role)
                    VALUES (%s,%s,%s,%s,%s,'final') ON CONFLICT(workspace_document_id,source_document_id) DO NOTHING RETURNING id""",
                    [workspace_id,document_id,predecessor['id'] if predecessor else None,receipt['id'],generation['id']]).fetchone()
                if not version:
                    version = conn.execute("""SELECT id FROM source_versions WHERE workspace_document_id=%s AND source_document_id=%s""",
                        [workspace_id,document_id]).fetchone()
                conn.execute("""INSERT INTO processing_generation_revisions(generation_id,source_version_id,role)
                    VALUES(%s,%s,'final')""", [generation['id'],version['id']])
                checkpoints = [
                    ('assembly', {'recipeVersion': RECIPE, 'outputSha256': digest, 'ocrStackSha256': stack_sha}),
                    ('source_validation', evidence['validation']),
                    ('final_extraction', evidence.get('finalExtraction') or {'freshOcr': False, 'unchangedNativeSource': True}),
                    ('publication', {'sourceDocumentId': document_id, 'sourceVersionId': str(version['id']), 'atomicTransaction': True}),
                ]
                for phase, checkpoint_evidence in checkpoints:
                    conn.execute("""INSERT INTO source_finalization_checkpoints(generation_id,phase,source_sha256,evidence,passed)
                        VALUES(%s,%s,%s,%s,true)""", [generation['id'],phase,digest,Jsonb(checkpoint_evidence)])
                final_state = 'needs_review' if evidence['issues'] else 'final'
                conn.execute("""UPDATE processing_generations SET state=%s,final_source_document_id=%s,finalized_at=now()
                    WHERE id=%s""", [final_state,document_id,generation['id']])
                deletion = 'retained'
                conn.execute("""UPDATE source_captures SET state='promoted',source_document_id=%s,workspace_document_id=%s,
                    deletion_state=%s,updated_at=now() WHERE id=%s""",[document_id,workspace_id,deletion,capture['id']])
                conn.execute("UPDATE capture_preparation_jobs SET state='succeeded',phase='promoted',completed_at=now() WHERE id=%s",[job_id])
                active = conn.execute("""SELECT id,workflow_run_id FROM ingestion_runs WHERE source_document_id=%s
                    AND status IN ('queued','processing') LIMIT 1""", [document_id]).fetchone()
                if active:
                    if not active['workflow_run_id']:
                        raise PreparationError('historical_ingestion_requires_cutover')
                    if str(active['workflow_run_id']) != claim.task['run_id']:
                        transition(conn, 'child', runId=claim.task['run_id'], childId=str(active['workflow_run_id']))
                else:
                    # A new workflow must process even an existing original.
                    # Old 'processed' flags are not a proof of this run's work.
                    conn.execute("UPDATE source_documents SET status='queued',updated_at=now() WHERE id=%s", [document_id])
                    conn.execute("""INSERT INTO ingestion_runs(source_document_id,status,parser_plan,service_class,workflow_run_id)
                        VALUES (%s,'queued',%s,'foreground',%s)""",[document_id,
                        Jsonb({'strategy':'deterministic_then_codex','cleanupReceiptId':str(receipt['id'])}),claim.task['run_id']])
                transition(conn, 'seal', runId=claim.task['run_id'], evidence={'captureId': str(capture['id']), 'sourceDocumentId': document_id})
                claim.finish(conn, {'cleanupReceiptId': str(receipt['id']), 'sourceDocumentId': document_id, 'outputSha256': digest})
        delete_replaced_inputs(db, storage_dir)
        return 'completed'
    except PreparationAllocationYield:
        with db.connect() as conn, conn.transaction():
            claim.require(conn)
            conn.execute("""UPDATE capture_preparation_jobs SET state='queued',lease_token=NULL,
                lease_expires_at=NULL,error_code=NULL WHERE id=%s AND lease_token=%s AND state='running'""",
                [job_id,token])
            claim.defer(conn, 'quantum_complete')
        return 'progressed' if claim.progressed else 'deferred'
    except KeyboardInterrupt:
        # SIGTERM from the pressure guard is resumable. Completed OCR pages
        # have already committed; release this lease immediately. The shared
        # workflow queue retains this source and rotates it with other captures.
        with db.connect() as conn, conn.transaction():
            claim.require(conn)
            conn.execute("""UPDATE capture_preparation_jobs SET state='queued',lease_token=NULL,
                lease_expires_at=NULL,checkpoint=checkpoint||'{"resumeAfterInterruption":true}'::jsonb
                WHERE id=%s AND lease_token=%s AND state='running'""", [job_id,token])
            claim.defer(conn, 'worker_interrupted')
        raise
    except Exception as error:
        code = error.code if isinstance(error, PreparationError) else 'preparation_storage_full' if isinstance(error,OSError) and error.errno==errno.ENOSPC else 'preparation_failed'
        with db.connect() as conn, conn.transaction():
            claim.require(conn)
            updated = conn.execute("""UPDATE capture_preparation_jobs SET state='failed',error_code=%s,completed_at=now()
                WHERE id=%s AND lease_token=%s AND state='running'
                RETURNING capture_id""",[code,job_id,token]).fetchone()
            if updated:
                conn.execute("UPDATE source_captures SET state='failed',updated_at=now() WHERE id=%s",[capture['id']])
                if isinstance(error, PreparationError) and error.diagnostics:
                    conn.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
                        VALUES('capture',%s,'preparation_failure','failed',%s)""", [capture['id'], Jsonb({
                        'jobId': job_id, 'inputSha256': capture['input_sha256'], 'recipeVersion': RECIPE,
                        'errorCode': code, 'diagnostics': error.diagnostics})])
                claim.defer(conn, code, state='defective', classification='defective', retry_seconds=300)
        raise


def require_lease(conn, job_id, token):
    job = conn.execute('SELECT workflow_task_id FROM capture_preparation_jobs WHERE id=%s', [job_id]).fetchone()
    if not job or not job['workflow_task_id']:
        raise PreparationError('capture_lease_lost')
    transition(conn, 'assert', taskId=str(job['workflow_task_id']), token=token)
    if not conn.execute("""SELECT id FROM capture_preparation_jobs WHERE id=%s AND state='running'
        AND lease_token=%s FOR UPDATE""",[job_id,token]).fetchone():
        raise PreparationError('capture_lease_lost')

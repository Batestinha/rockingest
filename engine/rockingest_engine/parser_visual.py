"""Durable, source-bound requests to the separate offline visual executor."""
import json
import math
import re
from pathlib import Path
import time

from psycopg.types.json import Jsonb
from climbing_ingest_worker.component_contract import INPUT_SCHEMA, OUTPUT_SCHEMA, validate_input
from climbing_ingest_worker.component_registry import COMPONENTS

from . import blobs
from .db import add_unit, audit, canonical, digest, stable_id


def available():
    path = Path('/app/parser-visual-runtime.json')
    if not path.is_file():
        return None
    value = json.loads(path.read_bytes())
    if value.get('schemaVersion') != 'parser-visual-runtime.v1':
        raise ValueError('parser_visual_runtime_invalid')
    return value


def enabled(db):
    row = db.execute('SELECT parser_improvement_enabled,parser_visual_enabled FROM settings WHERE id=1').fetchone()
    return row['parser_improvement_enabled'] and row['parser_visual_enabled']


def native_blocks(page, media_type, capture_kind):
    # Capture stores native glyphs first for PDF pages. Image/asset layers can
    # contain earlier OCR and must not corroborate another OCR recipe as native
    # source text. Unknown/legacy provenance remains unavailable.
    if media_type != 'application/pdf' or capture_kind != 'page':
        return []
    result = []
    for layer in (page.get('geometry') or {}).get('layers', [])[:1]:
        for span in layer.get('spans', [])[:4096]:
            result.append({'text': layer['text'][span['start']:span['end']], 'boundingBox': span['box']})
    return result


def prepare(db, row, packet, *, retrospective=False):
    if not enabled(db) or 'reconciliation' in packet:
        return {'pending': False, 'records': []}
    from .parser_candidates import parser_identity
    identity = parser_identity()
    release = db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchone()
    if not available() or not release or release['code_sha256'] != identity['codeSha256']:
        raise ValueError('parser_visual_release_not_commissioned')
    version = db.execute('SELECT source_id,media_type FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
    source = version['source_id']
    pending, records, seen, failures = False, [], set(), []
    for anchor in packet['anchors']:
        if anchor['id'] not in packet['targets'] or anchor['kind'] != 'image' or anchor['imageSha256'] in seen:
            continue
        seen.add(anchor['imageSha256'])
        page = db.execute('SELECT p.*,u.kind captured_by FROM pages p JOIN units u ON u.id=p.unit_id WHERE p.id=%s',
                          (anchor['pageId'],)).fetchone()
        # Native interpretation may view a derived resolution. Deterministic
        # work always binds the original immutable rendered page and its grid.
        if not page or not page['image_blob'] or not page['width'] or not page['height']:
            raise ValueError('parser_visual_page_binding')
        w, h = page['width'], page['height']
        evidence = {'sourceDocumentId': str(source), 'versionId': str(row['version_id']), 'sourcePageId': str(page['id']),
            'sourcePageNumber': page['number'],
            'sourceSha256': page['blob'], 'imageSha256': page['image_blob'], 'cropSha256': page['image_blob'],
            'sourcePixelBox': [0, 0, w, h], 'sourceWidth': w, 'sourceHeight': h,
            'transform': [1, 0, 0, 0, 1, 0], 'anchorId': anchor['id']}
        native = native_blocks(page, version['media_type'], page['captured_by'])
        value = {'schemaVersion': 'parser-visual-page.v1', 'evidence': evidence, 'nativeBlocks': native}
        request_blob = blobs.put(canonical(value))
        identifier = stable_id('parser-visual-run-v1', row['id'], release['id'], request_blob)
        unit_id = add_unit(db, row['version_id'], 'parser_components', identifier,
                          {'rootId': str(row['id']), 'visualRunId': identifier, 'inputBlob': request_blob, 'lane': 'advance'})
        db.execute('''INSERT INTO parser_visual_runs(id,interpretation_id,version_id,page_id,unit_id,release_id,input_blob,measurement_mode)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (identifier, row['id'], row['version_id'], page['id'], unit_id, release['id'], request_blob,
             'retrospective' if retrospective else 'forward'))
        saved = db.execute('SELECT * FROM parser_visual_runs WHERE id=%s', (identifier,)).fetchone()
        if saved['state'] in ('queued', 'running'):
            pending = True
        elif saved['output_blob']:
            result = json.loads(blobs.read(saved['output_blob']))
            if saved['error_code']:failures.append({'component': 'pipeline', 'error': saved['error_code']})
            for snapshot in result.get('snapshots', []):
                output = snapshot['output']
                if output.get('error'):failures.append({'component': output['component'], 'error': output['error']})
                if output['component'] in ('ocr_recipe', 'native_text_admission', 'topo_label_extraction', 'ocr_region_classification'):
                    continue  # These views share the same recorded OCR/segmentation.
                for item in output['records']:
                    compact = {k: v for k, v in item.items() if k in ('regionId', 'role', 'boundingBox', 'admittedText',
                        'rowIndex', 'columnIndex', 'text', 'kind', 'label', 'displayLabel', 'geometry', 'polylines',
                        'coordinates', 'subjectId', 'candidateId', 'value', 'criterion', 'numerator', 'denominator', 'uncertainty')}
                    record = {'component': snapshot['request']['component'], 'anchorId': anchor['id'],
                              'inputSha256': output['inputSha256'], 'observation': compact}
                    if compact and len(canonical(records+[record])) <= 12000:
                        records.append(record)
                if output['component'] == 'ocr_text' and not output.get('error'):
                    for candidate in output.get('downstream', []):
                        record = {'component': 'visual_text_candidates', 'anchorId': anchor['id'],
                            'entityType': candidate['entity_type'], 'name': candidate['display_name'],
                            'values': candidate['raw_payload'], 'citations': candidate['source_citations']}
                        if len(canonical(records+[record])) <= 12000:
                            records.insert(0, record)
    result = {'pending': pending, 'records': records, 'failures': failures, 'authority': 'unverified_visual_candidates'}
    while records and len(canonical(result)) > 12000:
        records.pop()
    return result


def claim(db, args):
    if not enabled(db) or db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'] and not args.get('whilePaused'):
        return None
    db.execute("SELECT pg_advisory_xact_lock(hashtext('parser-visual-executor'))")
    if db.execute("SELECT 1 FROM parser_visual_runs WHERE state='running' AND lease_until>now()").fetchone():
        return None
    # A forward run gates a root's interpretation; callers may ask for only
    # those so a long repair job cannot hold new roots back.
    row = db.execute('''SELECT r.*,p.image_id,p.code_sha256,p.parser_version FROM parser_visual_runs r
        JOIN parser_releases p ON p.id=r.release_id WHERE r.state IN ('queued','running')
        AND (r.lease_until IS NULL OR r.lease_until<=now()) AND (NOT %s OR r.measurement_mode='forward')
        ORDER BY r.created_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED''', (bool(args.get('forwardOnly')),)).fetchone()
    if not row:
        return None
    db.execute("UPDATE parser_visual_runs SET state='running',lease_owner=%s,lease_until=now()+interval '20 minutes' WHERE id=%s",
               (args['owner'], row['id']))
    return {'runId': str(row['id']), 'owner': args['owner'], 'image': row['image_id'],
            'input': json.loads(blobs.read(row['input_blob'])), 'inputBlob': row['input_blob']}


def complete(db, args):
    row = db.execute('''SELECT r.*,p.code_sha256,p.parser_version FROM parser_visual_runs r JOIN parser_releases p ON p.id=r.release_id
        WHERE r.id=%s FOR UPDATE OF r''', (args['runId'],)).fetchone()
    if not row or row['state'] != 'running' or row['lease_owner'] != args['owner']:
        raise ValueError('parser_visual_stale_lease')
    if not db.execute('SELECT lease_until>now() ok FROM parser_visual_runs WHERE id=%s', (row['id'],)).fetchone()['ok']:
        raise ValueError('parser_visual_stale_lease')
    value = json.loads(blobs.read(row['input_blob']))
    result = args['output']
    if (not isinstance(result, dict) or result.get('schemaVersion') != 'parser-visual-pipeline.v1'
            or len(canonical(result)) > 64*1024*1024 or len(result.get('snapshots', [])) > 32):
        raise ValueError('parser_visual_output_invalid')
    seen = set()
    for snapshot in result.get('snapshots', []):
        request, output = validate_input(snapshot['request']), snapshot['output']
        if (request['evidence'] != value['evidence'] or output.get('evidence') != value['evidence']
                or output.get('inputSha256') != digest(request) or output.get('component') != request['component']
                or output.get('schemaVersion') != OUTPUT_SCHEMA or not isinstance(output.get('records'), list)
                or len(output['records']) > 4096 or any(not isinstance(r, dict) for r in output['records'])
                or len(canonical(output)) > 8*1024*1024 or digest(request) in seen
                or output.get('error') and not re.fullmatch(r'parser_[A-Za-z_]{1,90}', str(output['error']))):
            raise ValueError('parser_visual_output_binding')
        seen.add(digest(request))
        seconds = output.get('seconds', 0)
        if type(seconds) not in (float, int) or not math.isfinite(seconds) or not 0 <= seconds <= 900:
            raise ValueError('parser_visual_duration_invalid')
        input_blob, output_blob = blobs.put(canonical(request)), blobs.put(canonical(output))
        identifier = stable_id('parser-component-extraction-v2', row['interpretation_id'], row['code_sha256'], input_blob)
        db.execute('''INSERT INTO parser_extractions(id,interpretation_id,version_id,parser_version,parser_code_sha256,
            input_blob,output_blob,candidate_count,component,measurement_mode,deterministic_seconds) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING''', (identifier, row['interpretation_id'], row['version_id'], row['parser_version'],
            row['code_sha256'], input_blob, output_blob, len(output['records']), request['component'], row['measurement_mode'], seconds))
        if value.get('contextReceipt') and not output.get('error'):
            from .parser_component_feedback import queue
            context = db.execute("SELECT * FROM parser_component_observations WHERE id=%s AND state='verified'",
                                 (value['contextReceipt'],)).fetchone()
            if not context: raise ValueError('parser_component_context_receipt_required')
            extraction = db.execute('SELECT * FROM parser_extractions WHERE id=%s', (identifier,)).fetchone()
            queue(db, extraction, {'revision_id': context['revision_id']})
    sha = blobs.put(canonical(result))
    error = result.get('error')
    if error and not re.fullmatch(r'parser_[A-Za-z_]{1,90}', str(error)):
        raise ValueError('parser_visual_error_invalid')
    state = 'failed' if error else 'complete'
    db.execute('''UPDATE parser_visual_runs SET state=%s,output_blob=%s,error_code=%s,completed_at=now(),
        lease_owner=NULL,lease_until=NULL WHERE id=%s''', (state, sha, error, row['id']))
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=%s WHERE id=%s',
               (Jsonb({'visualResultBlob': sha, 'state': state}), error, row['unit_id']))
    audit(db, None, 'parser.visual_extracted', row['id'], {'state': state, 'outputBlob': sha,
        'components': len(result.get('snapshots', [])), 'measurementMode': row['measurement_mode']})
    root = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (row['interpretation_id'],)).fetchone()
    if root['revision_id']:
        from .interpretation import graph_for, check_status, findings
        from . import knowledge
        from .parser_feedback import observe
        packet = json.loads(blobs.read(root['evidence_blob']))
        graph = graph_for(db, root)
        _, checks = check_status(db, root, graph, packet)
        blocked = {f['target'] for f in findings(db, root['id'])} | {f['target'] for f in knowledge.validate(graph, packet)}
        observe(db, root, graph, packet, checks, blocked)
    return {'state': state, 'outputBlob': sha}


def expire(db):
    # No working consumer must not make fact review require a manual technical start.
    settings = db.execute('SELECT paused,parser_improvement_enabled,parser_visual_enabled FROM settings WHERE id=1').fetchone()
    if settings['paused'] or not settings['parser_improvement_enabled'] or not settings['parser_visual_enabled']:
        db.execute("""UPDATE parser_visual_runs SET executor_wait_started_at=NULL
            WHERE state IN ('queued','running') AND executor_wait_started_at IS NOT NULL""")
        return
    db.execute("""UPDATE parser_visual_runs SET executor_wait_started_at=now()
        WHERE state IN ('queued','running') AND executor_wait_started_at IS NULL""")
    rows = db.execute("""SELECT * FROM parser_visual_runs WHERE state IN ('queued','running')
        AND executor_wait_started_at<now()-interval '20 minutes' AND (lease_until IS NULL OR lease_until<now())
        ORDER BY created_at LIMIT 10 FOR UPDATE SKIP LOCKED""").fetchall()
    for row in rows:
        db.execute("UPDATE parser_visual_runs SET state='failed',error_code='parser_visual_executor_unavailable',completed_at=now() WHERE id=%s", (row['id'],))
        db.execute("UPDATE units SET receipt=%s,completed_at=now(),error_code='parser_visual_executor_unavailable' WHERE id=%s",
                   (Jsonb({'visualFallback': True, 'acceptedCoverage': False}), row['unit_id']))


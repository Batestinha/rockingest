"""Durable bounded OCR retry and map-alignment jobs in the ingestion worker."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

from . import workflow
from .evidence import file_sha256, pixel_box, validate_artifact_size, validate_bbox
from .georeference import fit_affine, geographic_geometry
from .ocr_regions import admit_region, run_recipe
from .parser_version import DETERMINISTIC_PARSER_VERSION


def next_computation(db: Any, *, ocr_only: bool = False) -> tuple[str, str] | None:
    kinds=('ocr_retry',) if ocr_only else ('ocr_retry','affine_georeference')
    for kind in kinds:
        task=workflow.peek(db,'rockingest-evidence','background',kind='page.'+kind)
        if task:return kind,task['input']['jobId']
    return None


def requeue_interrupted_computations(db: Any) -> None:
    with db.connect() as conn:
        workflow.transition(conn,'reconcile')


def process_computation(db: Any, kind: str, job_id: str, *, storage_dir: Path) -> dict[str, Any]:
    table={'ocr_retry':'ocr_retry_jobs','affine_georeference':'evidence_computation_jobs'}.get(kind)
    if not table:raise ValueError('Unsupported bounded evidence computation')
    with db.connect() as conn:
        task=conn.execute(f'SELECT workflow_task_id FROM {table} WHERE id=%s',[job_id]).fetchone()
    if not task or task['workflow_task_id'] is None:return {'state':'not_queued'}
    with workflow.claim(db,'rockingest-evidence','background',task_id=str(task['workflow_task_id']),lease_seconds=900) as owned:
        if owned is None:return {'state':'not_queued'}
        binding=workflow.bind_claim(owned)
        try:
            with db.connect() as conn:
                owned.require(conn)
                if kind=='ocr_retry':
                    resolved=conn.execute('SELECT adjudication_id FROM workflow_resolved_ocr_retries WHERE job_id=%s',[job_id]).fetchone()
                    if resolved:
                        conn.execute("""UPDATE quality_attempts attempt SET state='cancelled',completed_at=now()
                            FROM ocr_retry_jobs job WHERE job.id=%s AND attempt.id=job.quality_attempt_id
                            AND attempt.state='testing'""",[job_id])
                        owned.finish(conn,{'jobId':job_id,'resolvedByAdjudication':str(resolved['adjudication_id'])})
                        return {'state':'succeeded','resolvedByAdjudication':str(resolved['adjudication_id'])}
                job=conn.execute(f"""UPDATE {table} SET state='running',attempt_count=attempt_count+1,
                    started_at=now(),error_code=NULL WHERE id=%s RETURNING *""",[job_id]).fetchone()
            try:
                return (_ocr_retry(db,dict(job),storage_dir=storage_dir,owned=owned) if kind=='ocr_retry'
                        else _affine(db,dict(job),owned=owned))
            except Exception as error:
                code='evidence_computation_invalid' if isinstance(error,ValueError) else 'evidence_computation_failed'
                with db.connect() as conn:
                    owned.require(conn)
                    conn.execute(f"UPDATE {table} SET state='queued',error_code=%s WHERE id=%s",[code,job_id])
                    owned.defer(conn,code,state='defective',classification='defective',retry_seconds=300)
                raise
        finally:
            workflow.unbind_claim(binding)


def _insert_result(conn: Any, *, run_id: str, page_id: str | None, kind: str, payload: dict[str, Any]) -> str:
    from psycopg.types.json import Jsonb

    validate_artifact_size(payload)
    row = conn.execute("""INSERT INTO extraction_artifacts (ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
        VALUES (%s,%s,%s,'bounded-evidence-computation',%s,%s) RETURNING id""",
        [run_id, page_id, kind, DETERMINISTIC_PARSER_VERSION, Jsonb(payload)]).fetchone()
    return str(row["id"])


def retry_crop(image: Any, region: dict[str, Any], expected_sha256: str) -> Any:
    # Normalized coordinates can round an integer edge outward on replay. The
    # original integer crop and transform are the immutable pixel identity.
    pixels = region.get('sourcePixelBox')
    if pixels is None:
        pixels = pixel_box(region['boundingBox'], image.width, image.height)
    if (not isinstance(pixels, (list, tuple)) or len(pixels) != 4
            or any(type(value) is not int for value in pixels)
            or not 0 <= pixels[0] < pixels[2] <= image.width
            or not 0 <= pixels[1] < pixels[3] <= image.height):
        raise ValueError('OCR retry requires bounded integer source pixels')
    box = validate_bbox(region['boundingBox'])
    coordinates = [box['x'] * image.width, box['y'] * image.height,
                   (box['x'] + box['width']) * image.width, (box['y'] + box['height']) * image.height]
    padding = [coordinates[0] - pixels[0], coordinates[1] - pixels[1],
               pixels[2] - coordinates[2], pixels[3] - coordinates[3]]
    if any(not -1e-6 <= value <= 1 + 1e-6 for value in padding):
        raise ValueError('OCR retry locator differs from its exact source crop')
    if region.get('sourceToCrop', [1, 0, -pixels[0], 0, 1, -pixels[1]]) != [1, 0, -pixels[0], 0, 1, -pixels[1]]:
        raise ValueError('OCR retry transform differs from its exact source crop')
    crop = image.crop(pixels)
    buffer = io.BytesIO()
    crop.save(buffer, format='PNG')
    if hashlib.sha256(buffer.getvalue()).hexdigest() != expected_sha256:
        raise ValueError('OCR retry source crop digest changed')
    return crop


def _ocr_retry(db: Any, job: dict[str, Any], *, storage_dir: Path, owned: workflow.Claim) -> dict[str, Any]:
    from PIL import Image
    from psycopg.types.json import Jsonb

    with db.connect() as conn:
        row = conn.execute("""SELECT o.*,p.image_storage_path,q.id AS quality_attempt_id,q.generation_id AS quality_generation_id,q.state AS quality_attempt_state,
            q.effective_fingerprint,q.effective_input,g.ocr_stack_sha256,receipt.id AS improvement_receipt_id,
            receipt.state AS improvement_receipt_state,receipt.generation_id AS receipt_generation_id,
            receipt.effective_recipe AS receipt_effective_recipe,receipt.deployment_identity AS receipt_deployment_identity FROM ocr_adjudications o
            JOIN source_pages p ON p.id=o.source_page_id
            JOIN quality_attempts q ON q.id=%s AND q.source_page_id=o.source_page_id AND q.region_id=o.region_id
            JOIN processing_generations g ON g.id=q.generation_id
            LEFT JOIN ocr_improvement_receipts receipt ON receipt.id=%s
            WHERE o.id=%s AND o.action='retry_with_recipe'""",
            [job.get("quality_attempt_id"),job.get("improvement_receipt_id"),job["adjudication_id"]]).fetchone()
    if row is None:
        raise ValueError("OCR retry lost its immutable action binding")
    path = Path(row["image_storage_path"])
    if not path.resolve().is_relative_to(storage_dir.resolve()) or path.is_symlink():
        raise ValueError("OCR retry source is outside immutable storage")
    region = dict(row["payload"])
    if not 1 <= int(row["retry_attempt"]) <= 2:
        raise ValueError("OCR retry exceeds two-attempt policy")
    from .ocr_quality import attempt_fingerprint
    fingerprint, effective = attempt_fingerprint(crop_sha256=row["crop_sha256"], recipe=region["adjudication"]["recipe"],
        source_page_id=str(row["source_page_id"]), region_id=row["region_id"], ocr_stack_sha256=row["ocr_stack_sha256"])
    if row["quality_attempt_state"] != "testing" or fingerprint != row["effective_fingerprint"] or effective != row["effective_input"]:
        raise ValueError("stale_or_changed_quality_attempt")
    if job.get("improvement_receipt_id") and (row["improvement_receipt_id"] != job["improvement_receipt_id"]
            or (row["improvement_receipt_state"] != "deployed" and not (row["improvement_receipt_state"] == "tested"
                and row["receipt_deployment_identity"].get("reuse") == "available_recipe"))
            or row["receipt_generation_id"] != row["quality_generation_id"]
            or row["receipt_effective_recipe"] != effective["effectiveRecipe"]):
        raise ValueError("stale_or_changed_improvement_receipt")
    with Image.open(path) as image:
        crop = retry_crop(image, region, row['crop_sha256'])
        hypothesis = run_recipe(crop, region["adjudication"]["recipe"])
        region["hypotheses"] = [*region["hypotheses"], hypothesis]
        if region.get("role") == "table":
            from .rendered_tables import recover_region_table
            region = recover_region_table(crop, region, page_width=image.width, page_height=image.height, refresh=True)
    region = admit_region(region)
    payload = {"schemaVersion": "ocr_region_retry_v1", "sourceDocumentId": str(row["source_document_id"]),
               "sourcePageId": str(row["source_page_id"]), "adjudicationId": str(row["id"]), "region": region}
    with db.connect() as conn:
        with conn.transaction():
            owned.require(conn)
            artifact_id = _insert_result(conn, run_id=str(row["ingestion_run_id"]), page_id=str(row["source_page_id"]), kind="ocr_region_retry_v1", payload=payload)
            conn.execute("UPDATE ocr_retry_jobs SET state='succeeded',artifact_id=%s,completed_at=now() WHERE id=%s AND state='running'", [artifact_id, job["id"]])
            conn.execute("""UPDATE quality_attempts SET state=%s,completed_at=now() WHERE id=%s AND state='testing'""",
                ["passed" if region.get("admittedText") else "failed",row["quality_attempt_id"]])
            pending = conn.execute("""SELECT 1 FROM ocr_retry_jobs j JOIN ocr_adjudications o ON o.id=j.adjudication_id
                WHERE o.ingestion_run_id=%s AND o.source_page_id=%s AND j.state IN ('queued','running') LIMIT 1""", [row["ingestion_run_id"], row["source_page_id"]]).fetchone()
            if pending is None:
                conn.execute("""INSERT INTO codex_jobs (workload,resource_type,resource_id,input_json)
                    VALUES ('runtime_review','source_page',%s,%s)
                    ON CONFLICT (workload,resource_type,resource_id) WHERE state IN ('queued','running','rate_limited') DO NOTHING""",
                    [row["source_page_id"], Jsonb({"ingestionRunId": str(row["ingestion_run_id"]), "sourceDocumentId": str(row["source_document_id"]), "ocrRetry": True, "includeImage": True})])
            owned.finish(conn,{"jobId":str(job["id"]),"artifactId":artifact_id})
    return {"state": "succeeded", "artifactId": artifact_id}


def _affine(db: Any, job: dict[str, Any], *, owned: workflow.Claim) -> dict[str, Any]:
    request = job["request_json"]
    with db.connect() as conn:
        enabled = conn.execute("SELECT value_json FROM runtime_settings WHERE key='extraction.georeferencingEnabled'").fetchone()
        if enabled is None or enabled["value_json"] is not True:
            raise ValueError("georeferencing_not_enabled")
        asset = conn.execute("SELECT * FROM source_asset_evidence WHERE source_asset_id=%s", [request.get("assetId")]).fetchone()
        subject = conn.execute("""SELECT payload_json FROM review_subject_revisions WHERE subject_id=%s AND revision=%s""", [job["subject_id"], job["expected_revision"]]).fetchone()
        latest = conn.execute("SELECT max(revision) AS revision FROM review_subject_revisions WHERE subject_id=%s", [job["subject_id"]]).fetchone()
    if asset is None or subject is None or int(latest["revision"]) != int(job["expected_revision"]):
        raise ValueError("stale_revision")
    source_payload = subject["payload_json"]
    if source_payload.get("schemaVersion") != "rockingest-access-map.v1":
        raise ValueError("Georeferencing must bind a source access-map revision")
    # Resolve the map's asset subject server-side; arbitrary asset IDs cannot
    # reuse another map's source pixels or claim a different raster size.
    with db.connect() as conn:
        asset_subject = conn.execute("""SELECT r.payload_json FROM review_subject_stamps s
            JOIN review_subject_revisions r ON r.subject_id=s.subject_id AND r.revision=s.revision
            WHERE s.id=%s AND s.subject_id=%s AND s.decision='approve'
              AND s.sequence=(SELECT max(sequence) FROM review_subject_stamps WHERE subject_id=s.subject_id)
              AND s.revision=(SELECT max(revision) FROM review_subject_revisions WHERE subject_id=s.subject_id)""",
            [source_payload.get("assetStampId"), source_payload.get("assetSubjectId")]).fetchone()
    if asset_subject is None or asset_subject["payload_json"].get("assetId") != str(request.get("assetId")):
        raise ValueError("Georeferencing asset does not match the map's stamped raster")
    raw_anchors = request.get("anchors")
    if not isinstance(raw_anchors, list):
        raise ValueError("Georeferencing anchors must be an array")
    anchors = [{**anchor, "reviewerUserId": str(job["requested_by_user_id"])} for anchor in raw_anchors]
    alignment = fit_affine(anchors, width=asset["width"], height=asset["height"], source_precision_meters=request.get("sourcePrecisionMeters"))
    geographic_features = []
    if not alignment["issues"]:
        for feature in source_payload.get("features", []):
            if feature.get("disposition") == "rejected":
                continue
            geometry = geographic_geometry(feature["imageGeometry"], {**alignment, "state": "georeference_accepted"}, width=asset["width"], height=asset["height"])
            geographic_features.append({"featureId": feature["id"], "geometry": geometry, "uncertaintyMeters": alignment["uncertaintyMeters"]})
    payload = {"schemaVersion": "affine_georeference_v1", "sourceDocumentId": str(asset["source_document_id"]),
               "sourcePageId": str(asset["source_page_id"]) if asset["source_page_id"] else None,
               "subjectId": str(job["subject_id"]), "expectedRevision": int(job["expected_revision"]),
               "assetId": str(request["assetId"]), "computationJobId": str(job["id"]),
               "georeferencing": alignment, "geographicFeatures": geographic_features}
    with db.connect() as conn:
        with conn.transaction():
            # A newer review revision during computation cannot be approved
            # using an otherwise numerically valid old result.
            owned.require(conn)
            artifact_id = _insert_result(conn, run_id=str(asset["ingestion_run_id"]), page_id=str(asset["source_page_id"]) if asset["source_page_id"] else None, kind="affine_georeference_v1", payload=payload)
            conn.execute("UPDATE evidence_computation_jobs SET state='succeeded',artifact_id=%s,completed_at=now() WHERE id=%s AND state='running'", [artifact_id, job["id"]])
            owned.finish(conn,{"jobId":str(job["id"]),"artifactId":artifact_id})
    return {"state": "succeeded", "artifactId": artifact_id, "georeferencing": alignment}

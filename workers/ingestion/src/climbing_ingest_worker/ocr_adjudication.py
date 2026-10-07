"""Persist source-bound OCR actions and emit candidates only after adjudication."""
from __future__ import annotations

from dataclasses import replace
import re
from typing import Any, Mapping

from .candidates import extract_candidates
from .evidence import validate_artifact_size
from .ocr_regions import apply_action, parser_gap_for_action, validate_action, admitted_region_tables
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .parsers import PageArtifact


def load_region_set(conn: Any, *, ingestion_run_id: str, source_page_id: str, artifact: Mapping[str, Any]) -> dict[str, Any] | None:
    original = artifact.get("ocrRegionSet")
    if not isinstance(original, dict):
        return None
    result = {**original, "regions": [dict(r) for r in original["regions"]]}
    prior = conn.execute(
        """SELECT DISTINCT ON(region_id) region_id,payload FROM ocr_adjudications
           WHERE ingestion_run_id=%s AND source_page_id=%s ORDER BY region_id,sequence DESC""",
        [ingestion_run_id, source_page_id],
    ).fetchall()
    prior_by_id = {row["region_id"]: row["payload"] for row in prior}
    result["regions"] = [dict(prior_by_id.get(region["regionId"], region)) for region in result["regions"]]
    retry_rows = conn.execute(
        """SELECT artifact.payload FROM extraction_artifacts artifact
           JOIN ocr_retry_jobs job ON job.artifact_id=artifact.id
           JOIN ocr_improvement_receipts receipt ON receipt.quality_attempt_id=job.quality_attempt_id
             AND (receipt.state='deployed' OR (receipt.state='tested' AND receipt.deployment_identity->>'reuse'='available_recipe'))
           WHERE artifact.ingestion_run_id=%s AND artifact.source_page_id=%s
             AND artifact.artifact_type='ocr_region_retry_v1' ORDER BY artifact.created_at,artifact.id""",
        [ingestion_run_id, source_page_id],
    ).fetchall()
    region_index = {r["regionId"]: i for i, r in enumerate(result["regions"])}
    for retry in retry_rows:
        region = retry["payload"].get("region")
        if isinstance(region, dict) and region.get("regionId") in region_index:
            current = result["regions"][region_index[region["regionId"]]]
            if current.get("adjudication", {}).get("action") == "retry_with_recipe" and region.get("retryCount", 0) == current.get("retryCount", 0):
                result["regions"][region_index[region["regionId"]]] = dict(region)
    return result


def page_after_adjudication(page: PageArtifact, regions: list[dict[str, Any]]) -> PageArtifact:
    text_regions = [r for r in regions if r.get("ordinaryProse")]
    blocks = [{"kind": "adjudicated_region_text", "regionId": r["regionId"], "text": r["admittedText"],
               "boundingBox": r.get("textProvenance", {}).get("boundingBox", r["boundingBox"]),
               "admissionBasis": r["admissionBasis"], "textProvenance": r.get("textProvenance")}
              for r in text_regions if r["role"] == "text"]
    tables = admitted_region_tables(regions)
    return replace(page, text_content="\n".join(r["admittedText"] for r in text_regions),
                   artifact={**page.artifact, "textBlocks": blocks, "tables": tables, "ocrAdjudicationsComplete": True,
                             "ocrRegionSet": {**page.artifact["ocrRegionSet"], "regions": regions}})


def _mark_visual_fields(value: Any, provenance: Mapping[str, Any], transcript: str) -> Any:
    if isinstance(value, dict):
        result = {k: _mark_visual_fields(v, provenance, transcript) for k, v in value.items()}
        if "value" in result and "citation" in result:
            citation = result["citation"]
            source_text = citation.get("sourceText", "").strip() if isinstance(citation, dict) else ""
            lines = [line.strip() for line in transcript.splitlines() if line.strip()]
            if source_text and any(line in source_text or (len(source_text) >= 3 and source_text in line) for line in lines):
                result["evidenceOrigin"] = dict(provenance)
        return result
    if isinstance(value, list):
        return [_mark_visual_fields(v, provenance, transcript) for v in value]
    return value


def persist_page_adjudication(db: Any, *, job: Any, source_page_id: str, runtime_review_id: str, actions: list[dict[str, Any]], visual_readings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from psycopg.types.json import Jsonb
    from .llm import with_deterministic_provenance

    with db.connect() as conn:
        with conn.transaction():
            page_row = conn.execute(
                """SELECT * FROM source_pages WHERE id=%s AND ingestion_run_id=%s AND source_document_id=%s FOR UPDATE""",
                [source_page_id, job.run_id, job.source_document_id],
            ).fetchone()
            if page_row is None:
                raise ValueError("OCR review source does not belong to the ingestion run")
            region_set = load_region_set(conn, ingestion_run_id=job.run_id, source_page_id=source_page_id, artifact=page_row["artifact"])
            if region_set is None:
                if actions:
                    raise ValueError("OCR actions require a region-grounded page")
                return {"retryCount": 0, "candidateCount": 0}
            by_id = {r["regionId"]: r for r in region_set["regions"]}
            actions = [validate_action(a) for a in actions]
            if len(actions) != len(by_id) or {a["regionId"] for a in actions} != set(by_id):
                raise ValueError("Every source OCR region requires exactly one action")
            previous = conn.execute(
                """SELECT DISTINCT ON(region_id) region_id,sequence,retry_attempt FROM ocr_adjudications
                   WHERE ingestion_run_id=%s AND source_page_id=%s ORDER BY region_id,sequence DESC""",
                [job.run_id, source_page_id],
            ).fetchall()
            revisions = {r["region_id"]: r for r in previous}
            # A second runtime review cannot retroactively rewrite previously
            # extracted page candidates. New parser runs make new page evidence.
            existing = conn.execute(
                """SELECT id FROM extraction_artifacts WHERE ingestion_run_id=%s AND source_page_id=%s
                   AND artifact_type='ocr_adjudicated_page_v1' LIMIT 1""", [job.run_id, source_page_id],
            ).fetchone()
            if existing:
                prior = conn.execute("""SELECT DISTINCT ON(region_id) region_id,payload FROM ocr_adjudications
                    WHERE ingestion_run_id=%s AND source_page_id=%s ORDER BY region_id,sequence DESC""", [job.run_id, source_page_id]).fetchall()
                recorded = {row["region_id"]: {k: v for k, v in row["payload"]["adjudication"].items() if k != "runtimeReviewId"} for row in prior}
                if recorded == {action["regionId"]: action for action in actions}:
                    return {"retryCount": 0, "candidateCount": 0, "replayed": True}
                raise ValueError("OCR page already adjudicated; start a superseding extraction run")
            results = []
            gaps = []
            retries = 0
            for action in actions:
                region = by_id[action["regionId"]]
                previous_state = revisions.get(action["regionId"], {})
                result = apply_action(region, action, runtime_review_id=runtime_review_id, previous_retry_count=int(previous_state.get("retry_attempt", 0)))
                sequence = int(previous_state.get("sequence", 0)) + 1
                inserted = conn.execute(
                    """INSERT INTO ocr_adjudications (ingestion_run_id,source_document_id,source_page_id,region_id,
                       runtime_review_id,sequence,action,retry_attempt,crop_sha256,payload)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    [job.run_id, job.source_document_id, source_page_id, action["regionId"], runtime_review_id,
                     sequence, action["action"], result["retryCount"], action["cropSha256"], Jsonb(result)],
                ).fetchone()
                if action["action"] == "retry_with_recipe":
                    from .ocr_quality import attempt_fingerprint
                    generation = conn.execute("""SELECT g.id,g.ocr_stack_sha256 FROM processing_generations g
                        JOIN source_versions v ON v.workspace_document_id=g.workspace_document_id
                        WHERE v.source_document_id=%s AND g.state IN('final','needs_review','provisional','testing_improvement')
                        ORDER BY g.ordinal DESC LIMIT 1""", [job.source_document_id]).fetchone()
                    if not generation:
                        raise ValueError("OCR quality retry requires a processing generation")
                    fingerprint, effective = attempt_fingerprint(crop_sha256=action["cropSha256"], recipe=action["recipe"],
                        source_page_id=source_page_id, region_id=action["regionId"], ocr_stack_sha256=generation["ocr_stack_sha256"])
                    attempt = conn.execute("""INSERT INTO quality_attempts(generation_id,source_page_id,region_id,ordinal,
                        effective_fingerprint,effective_input,state) VALUES(%s,%s,%s,%s,%s,%s,'testing')
                        ON CONFLICT DO NOTHING RETURNING id""", [generation["id"],source_page_id,action["regionId"],result["retryCount"],
                        fingerprint,Jsonb(effective)]).fetchone()
                    if not attempt:
                        raise ValueError("duplicate_or_stale_quality_attempt")
                    conn.execute("INSERT INTO ocr_retry_jobs (adjudication_id,quality_attempt_id) VALUES (%s,%s)",
                        [inserted["id"],attempt["id"]])
                    retries += 1
                gap = parser_gap_for_action(region, result)
                if gap:
                    from .component_evaluation import component_fixture
                    gap["componentFixture"] = component_fixture(gap, region, source_document_id=job.source_document_id,
                        source_page_id=source_page_id, image_storage_path=page_row["image_storage_path"])
                    gaps.append(gap)
                results.append(result)
            for gap in gaps:
                feedback = conn.execute(
                    """INSERT INTO deterministic_feedback_items (review_id,component,problem,suggested_rule,evidence_text,severity,status)
                       VALUES (%s,%s,%s,%s,%s,%s,'pending') RETURNING id""",
                    [runtime_review_id, gap["component"], gap["problem"], gap["suggestedRule"], gap["evidenceText"], gap["severity"]],
                ).fetchone()
                normalize_gap = lambda text: re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()[:90].strip() or "unspecified"
                gap_key = ":".join(["feedback", gap["component"], normalize_gap(gap["problem"]), normalize_gap(gap["suggestedRule"])])
                cluster = conn.execute("""INSERT INTO parser_gap_clusters
                    (component,gap_key,summary,parser_version,severity,first_seen_at,last_seen_at)
                    VALUES (%s,%s,%s,%s,%s,now(),now()) ON CONFLICT (parser_version,gap_key)
                    DO UPDATE SET last_seen_at=now() RETURNING id""",
                    [gap["component"], gap_key, f"{gap['problem']}: {gap['suggestedRule']}"[:240], DETERMINISTIC_PARSER_VERSION, gap["severity"]]).fetchone()
                conn.execute("""INSERT INTO parser_gap_evidence
                    (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,parser_version,
                     component,gap_key,human_status,severity,finding_type,evidence_text,problem,suggested_rule,suggested_value_json)
                    VALUES (%s,'deterministic_feedback',%s,%s,%s,%s,%s,%s,%s,'pending',%s,%s,%s,%s,%s,%s)""",
                    [cluster["id"], feedback["id"], job.source_document_id, source_page_id, runtime_review_id,
                     DETERMINISTIC_PARSER_VERSION, gap["component"], gap_key, gap["severity"], gap["findingType"],
                     gap["evidenceText"], gap["problem"], gap["suggestedRule"], Jsonb({"componentFixture": gap["componentFixture"]})])
                # The normal parser-gap review/cluster lifecycle owns acceptance
                # and eligibility. Machine examples remain visibly pending.
                conn.execute(
                    """INSERT INTO extraction_artifacts (ingestion_run_id,source_page_id,artifact_type,extractor_name,
                       extractor_version,payload) VALUES (%s,%s,'parser_gap_example_v1','ocr-adjudication',%s,%s)""",
                    [job.run_id, source_page_id, DETERMINISTIC_PARSER_VERSION,
                     Jsonb({**gap, "sourceDocumentId": job.source_document_id, "sourcePageId": source_page_id,
                            "runtimeReviewId": runtime_review_id, "feedbackId": str(feedback["id"])})],
                )
            if retries:
                if visual_readings:
                    raise ValueError("Visual readings cannot be finalized while targeted OCR is pending")
                return {"retryCount": retries, "candidateCount": 0}
            from .visual_observations import bound_visual_readings
            visual_items = bound_visual_readings(visual_readings or [], {"regions": results},
                source_document_id=job.source_document_id, source_page_id=source_page_id,
                runtime_review_id=runtime_review_id, extraction_version=DETERMINISTIC_PARSER_VERSION)
            if visual_items:
                visual_payload = {"schemaVersion": "visual_readings_v1", "sourceDocumentId": job.source_document_id,
                    "sourcePageId": source_page_id, "runtimeReviewId": runtime_review_id, "items": visual_items}
                validate_artifact_size(visual_payload)
                conn.execute("""INSERT INTO extraction_artifacts (ingestion_run_id,source_page_id,artifact_type,extractor_name,
                    extractor_version,payload) VALUES (%s,%s,'visual_readings_v1','codex-visual-review',%s,%s)""",
                    [job.run_id, source_page_id, DETERMINISTIC_PARSER_VERSION, Jsonb(visual_payload)])
            original = PageArtifact(page_number=page_row["page_number"], width=page_row["width"], height=page_row["height"],
                image_storage_path=page_row["image_storage_path"], text_content=page_row["text_content"], artifact=page_row["artifact"], source_page_id=source_page_id)
            page = page_after_adjudication(original, results)
            payload = {"schemaVersion": "ocr_adjudicated_page_v1", "sourceDocumentId": job.source_document_id,
                       "sourcePageId": source_page_id, "runtimeReviewId": runtime_review_id,
                       "textContent": page.text_content, "artifact": page.artifact}
            validate_artifact_size(payload)
            conn.execute(
                """INSERT INTO extraction_artifacts (ingestion_run_id,source_page_id,artifact_type,extractor_name,
                   extractor_version,payload) VALUES (%s,%s,'ocr_adjudicated_page_v1','ocr-adjudication',%s,%s)""",
                [job.run_id, source_page_id, DETERMINISTIC_PARSER_VERSION, Jsonb(payload)],
            )
            candidates = extract_candidates(job, page)
            for candidate in candidates:
                candidate = with_deterministic_provenance(candidate, page)
                visual = [r for r in results if r.get("textProvenance") and r.get("ordinaryProse")]
                # Candidate citations identify the contributing source text.
                # Preserve per-field origin for fields from a novel transcript.
                for region in visual:
                    evidence_text = " ".join(str(c.get("sourceText", "")) for c in candidate.get("source_citations", []))
                    if any(line.strip() and line.strip() in evidence_text for line in region["admittedText"].splitlines()):
                        candidate["raw_payload"] = _mark_visual_fields(candidate["raw_payload"], region["textProvenance"], region["admittedText"])
                        candidate["normalized_payload"]["textProvenance"] = region["textProvenance"]
                conn.execute(
                    """INSERT INTO candidate_entities (ingestion_run_id,source_document_id,source_page_id,entity_type,
                       display_name,raw_payload,normalized_payload,source_citations,confidence)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [job.run_id, job.source_document_id, source_page_id, candidate["entity_type"], candidate["display_name"],
                     Jsonb(candidate["raw_payload"]), Jsonb(candidate["normalized_payload"]), Jsonb(candidate["source_citations"]), candidate["confidence"]],
                )
            return {"retryCount": 0, "candidateCount": len(candidates)}

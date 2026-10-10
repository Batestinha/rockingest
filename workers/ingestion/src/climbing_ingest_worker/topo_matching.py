"""Read current source identities and write immutable, proposed topo matches."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from typing import Any
from uuid import UUID

from .evidence import canonical_json, validate_artifact_size
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .topo_extraction import match_topo_labels

MAX_SOURCE_CANDIDATES = 20000
MAX_TOPO_BATCH = 25


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")
    return value.strip() if isinstance(value, str) and value.strip() else None


def source_identity(payload: dict[str, Any], explicit: dict[str, Any] | None = None) -> dict[str, Any]:
    """Same source evidence fallback as reconciliation; no grade or filename."""
    declared = explicit or payload.get("sourceIdentity") or payload.get("identityContext")
    if isinstance(declared, dict) and isinstance(declared.get("hierarchy"), list) and isinstance(declared.get("hierarchyCertain"), bool):
        return {**declared}
    hierarchy = [{"kind": kind, "name": name} for field, kind in (
        ("areaName", "area"), ("cragName", "crag"), ("sectorName", "sector"), ("wallName", "wall"), ("routeName", "route"))
        if (name := _text(payload.get(field)))]
    label = _text(payload.get("sourceLabel"))
    return {"hierarchy": hierarchy, "hierarchyCertain": bool(hierarchy), **({"sourceLabel": label} if label else {})}


def _candidates(conn: Any, *, source_document_id: str, run_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    count = conn.execute("SELECT count(*) AS n FROM candidate_entities WHERE ingestion_run_id=%s", [run_id]).fetchone()["n"]
    if count > MAX_SOURCE_CANDIDATES:
        raise ValueError("Source-local matching exceeds 20000 candidates; review smaller source sections")
    index = conn.execute("SELECT to_regclass('public.reconciliation_candidate_match_inputs') AS table_name").fetchone()["table_name"]
    indexed_join = """LEFT JOIN current_reconciliation_source_inputs current_input ON current_input.ingestion_run_id=c.ingestion_run_id
        LEFT JOIN reconciliation_candidate_match_inputs indexed ON indexed.candidate_id=c.id
          AND indexed.source_input_sha256=current_input.input_sha256 AND indexed.current_generation"""
    rows = conn.execute("""SELECT c.id,c.source_page_id,c.entity_type,c.display_name,c.raw_payload,c.normalized_payload,c.updated_at,
        identity.identity_json, """ + ("indexed.identity_json AS indexed_identity," if index else "NULL AS indexed_identity,") + """
        membership.cluster_id,stamp.id AS cluster_stamp_id,stamp.revision AS cluster_revision
        FROM candidate_entities c
        LEFT JOIN LATERAL (SELECT identity_json FROM candidate_identity_contexts WHERE candidate_id=c.id ORDER BY revision DESC LIMIT 1) identity ON true
        """ + (indexed_join if index else "") + """
        LEFT JOIN current_reconciliation_memberships membership ON membership.candidate_id=c.id
        LEFT JOIN LATERAL (SELECT s.* FROM review_subject_stamps s
          WHERE s.subject_id=membership.cluster_id
            AND s.sequence=(SELECT max(sequence) FROM review_subject_stamps WHERE subject_id=s.subject_id)
            AND s.revision=(SELECT max(revision) FROM review_subject_revisions WHERE subject_id=s.subject_id)
            AND s.decision='approve' LIMIT 1) stamp ON true
        WHERE c.ingestion_run_id=%s ORDER BY c.id""", [run_id])
    candidates, memberships = [], {}
    for row in rows:
        payload = {**row["raw_payload"], **row["normalized_payload"]}
        indexed = row["indexed_identity"] or {}
        identity = source_identity(payload, row["identity_json"] or indexed.get("identity"))
        candidate = {"id": str(row["id"]), "sourceDocumentId": source_document_id,
            "sourcePageId": str(row["source_page_id"]) if row["source_page_id"] else None, "entityType": row["entity_type"],
            "name": _text(payload.get("name")) or str(row["display_name"] or ""), "sourceLocalIdentity": identity,
            "updatedAt": str(row["updated_at"])}
        candidates.append(candidate)
        if row["cluster_stamp_id"]:
            memberships[candidate["id"]] = {"clusterId": str(row["cluster_id"]), "clusterRevision": int(row["cluster_revision"]), "clusterStampId": str(row["cluster_stamp_id"])}
    return candidates, memberships


def _page_hierarchy(payload: dict[str, Any], candidates: list[dict[str, Any]], page_id: str | None) -> list[Any]:
    declared = source_identity(payload)
    if declared["hierarchyCertain"] and declared["hierarchy"]:
        return declared["hierarchy"]
    contexts = {}
    for candidate in candidates:
        identity = candidate["sourceLocalIdentity"]
        if candidate["sourcePageId"] == page_id and identity.get("hierarchyCertain") and identity.get("hierarchy"):
            contexts[canonical_json(identity["hierarchy"])] = identity["hierarchy"]
    # Multiple independent panels/contexts on one page need explicit panel
    # context; selecting the nearest route or using the filename is forbidden.
    return next(iter(contexts.values())) if len(contexts) == 1 else []


def match_run_topos(db: Any, run_id: str, *, after_artifact_id: str | None = None, owned=None) -> dict[str, Any]:
    from psycopg.types.json import Jsonb

    UUID(run_id)
    if after_artifact_id:
        UUID(after_artifact_id)
    with db.connect() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            if owned is not None:
                owned.require(conn)
            run = conn.execute("""SELECT source_document_id FROM ingestion_runs WHERE id=%s AND status='completed'
                AND rockingest_page_adjudications_complete(id)""", [run_id]).fetchone()
            if run is None:
                raise ValueError("Topo matching must wait for final page OCR adjudication")
            document_id = str(run["source_document_id"])
            candidates, memberships = _candidates(conn, source_document_id=document_id, run_id=run_id)
            source_input = hashlib.sha256(canonical_json({"candidates": candidates, "memberships": memberships})).hexdigest()
            source_state = None
            if conn.execute("SELECT to_regclass('public.current_reconciliation_source_inputs') AS view_name").fetchone()["view_name"]:
                state = conn.execute("""SELECT input_sha256 FROM current_reconciliation_source_inputs
                    WHERE source_document_id=%s AND ingestion_run_id=%s""", [document_id, run_id]).fetchone()
                source_state = state["input_sha256"] if state else None
            artifacts = conn.execute("""SELECT a.id,a.payload,a.source_page_id,p.artifact AS page_artifact
                FROM extraction_artifacts a LEFT JOIN source_pages p ON p.id=a.source_page_id
                WHERE a.ingestion_run_id=%s AND a.artifact_type='topo_hypothesis_v1'
                  AND (%s::uuid IS NULL OR a.id>%s::uuid) ORDER BY a.id LIMIT %s""",
                [run_id, after_artifact_id, after_artifact_id, MAX_TOPO_BATCH + 1]).fetchall()
            more = len(artifacts) > MAX_TOPO_BATCH
            written = []
            for artifact in artifacts[:MAX_TOPO_BATCH]:
                payload = artifact["payload"]
                page_id = str(artifact["source_page_id"]) if artifact["source_page_id"] else None
                matches = match_topo_labels(payload.get("features", []), candidates, source_document_id=document_id,
                    hierarchy=_page_hierarchy({**(artifact["page_artifact"] or {}), **payload}, candidates, page_id), memberships=memberships)
                result = {"schemaVersion": "topo_match_hypothesis_v1", "sourceDocumentId": document_id,
                    "sourcePageId": page_id, "ingestionRunId": run_id, "assetId": payload["assetId"],
                    "topoArtifactId": str(artifact["id"]), "sourceInputSha256": source_input,
                    "sourceStateSha256": source_state, "matches": matches}
                validate_artifact_size(result)
                existing = conn.execute("""SELECT id FROM extraction_artifacts WHERE ingestion_run_id=%s
                    AND artifact_type='topo_match_hypothesis_v1' AND payload->>'topoArtifactId'=%s
                    AND payload->>'sourceInputSha256'=%s AND payload->>'sourceStateSha256' IS NOT DISTINCT FROM %s LIMIT 1""",
                    [run_id, str(artifact["id"]), source_input, source_state]).fetchone()
                if existing:
                    written.append(str(existing["id"]))
                    continue
                inserted = conn.execute("""INSERT INTO extraction_artifacts
                    (ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
                    VALUES (%s,%s,'topo_match_hypothesis_v1','source-local-topo-matcher',%s,%s) RETURNING id""",
                    [run_id, page_id, DETERMINISTIC_PARSER_VERSION, Jsonb(result)]).fetchone()
                written.append(str(inserted["id"]))
            result={"artifactIds":written,"more":more,
                    "afterArtifactId":str(artifacts[MAX_TOPO_BATCH-1]["id"]) if more else None}
            if owned is not None:
                from psycopg.types.json import Jsonb
                job_id=owned.task['input']['jobId']
                if more:
                    conn.execute("""UPDATE codex_jobs SET state='queued',input_json=input_json||%s,
                        started_at=NULL,updated_at=now() WHERE id=%s AND workflow_task_id=%s""",
                        [Jsonb({'afterArtifactId':result['afterArtifactId']}),job_id,owned.id])
                    owned.checkpoint(conn,'topo:'+result['afterArtifactId'],result)
                    owned.defer(conn,'topo_matching_checkpoint')
                else:
                    conn.execute("""UPDATE codex_jobs SET state='succeeded',finished_at=now(),updated_at=now()
                        WHERE id=%s AND workflow_task_id=%s""",[job_id,owned.id])
                    owned.finish(conn,{'jobId':job_id,**result})
    return result


def main() -> None:
    from .db import Database

    parser = argparse.ArgumentParser(description="Bounded source-local topo matching under the existing worker controller")
    parser.add_argument("--ingestion-run-id", required=True, type=lambda value: str(UUID(value)))
    parser.add_argument("--after-artifact-id", type=lambda value: str(UUID(value)))
    args = parser.parse_args()
    # This CLI runs under the candidate controller, whose work-job identity is
    # deliberately outside the ingestion worker's stage allowlist. It needs
    # only the existing runtime database connection, not ingestion-loop config.
    database = Database(os.environ['DATABASE_URL'])
    import sys
    from .workflow import Claim
    envelope=json.loads(sys.stdin.read(4096))
    with database.connect() as conn:
        task=conn.execute('SELECT to_jsonb(t) AS task FROM workflow_tasks t WHERE id=%s',[str(UUID(envelope['taskId']))]).fetchone()['task']
        if task['claim_token']!=str(UUID(envelope['token'])) or task['kind']!='codex.targeted_repair' or task['input'].get('resourceId')!=args.ingestion_run_id:
            raise RuntimeError('topo_matching_claim_binding_invalid')
        owned=Claim(task,900)
        owned.require(conn)
    print(json.dumps(match_run_topos(database,args.ingestion_run_id,after_artifact_id=args.after_artifact_id,owned=owned)))


if __name__ == "__main__":
    main()

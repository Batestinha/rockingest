"""Read-only Astra comparison on one exact page of a sealed QA topo job.

Run only in the isolated automation container after its Sol queue finishes.
The receipt is candidate evidence and does not register a model pass or approve
any revision. It uses the same directed prompt and staged source bytes as Sol.
"""
from __future__ import annotations

import json
import os
import sys

import psycopg
from psycopg.rows import dict_row

from climbing_ingest_worker.codex_environment import (
    codex_child_process_config,
    disposable_codex_directory,
    prepare_codex_workspace,
)
from climbing_ingest_worker.codex_jobs import sanitized_error_code
from climbing_ingest_worker.codex_review import _run_codex_exec_locked
from climbing_ingest_worker.topo_record_jobs import (
    _prompt,
    _staged_page,
    canonical,
    parse_output,
    pass_timeout_seconds,
    sha256,
)

SOURCE_SHA256 = "c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3"


def main() -> None:
    job_id = os.environ["QA_TOPO_JOB_ID"]
    page_number = int(os.environ["QA_TOPO_ASTRA_PAGE_NUMBER"])
    kind = os.environ["QA_TOPO_ASTRA_KIND"]
    if kind not in ("extraction", "source_census") or not 1 <= page_number <= 121:
        raise ValueError("Invalid QA Astra comparison target")
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            job = connection.execute("SELECT * FROM topo_record_jobs WHERE id=%s", [job_id]).fetchone()
    if not job or job["source_sha256"] != SOURCE_SHA256 or job["total_pages"] != 121:
        raise ValueError("QA Astra comparison is not bound to the sealed Cabo source")
    if job["state"] != "succeeded" or job["discrepancy_retry_count"] != 1:
        raise ValueError("Finish the one Sol directed retry cycle before comparing Astra")
    page = next(item for item in job["input_json"]["pages"] if item["pageNumber"] == page_number)
    assignments = [item for item in job["input_json"]["retryPlan"]
                   if item["pageId"] == page["id"] and item["kind"] == kind]
    if len(assignments) != 1:
        raise ValueError("Astra comparison target has no exact source-directed Sol assignment")
    page = {**page, "retryKind": kind, "retryIssues": assignments[0]["issues"]}
    with disposable_codex_directory(prefix="qa-astra-source-") as workspace:
        image_name, raw_name, staged_regions = _staged_page(page, workspace)
        prompt = _prompt("discrepancy_retry", page, image_name, raw_name, staged_regions)
        prepare_codex_workspace(workspace, codex_child_process_config(), writable=False)
        answer = _run_codex_exec_locked(
            prompt,
            timeout_seconds=pass_timeout_seconds(),
            cwd=workspace,
            run_id=f"qa-cabo-astra-{job_id}-page-{page_number}-{kind}",
            model_override="gpt-6-astra",
            reasoning_effort="high",
        )
    result = parse_output(answer, kind)
    payload = {"schemaVersion": 1, "pageId": page["id"],
               "sourceEvidenceSha256": job["source_evidence_sha256"],
               "sourceSha256": job["source_sha256"], "runSha256": job["run_sha256"],
               "inventorySha256": job["inventory_sha256"], "imageSha256": page["imageSha256"],
               "result": result}
    print(json.dumps({"schemaVersion": "rockingest.qa-astra-source-comparison.v1",
                      "status": "candidate-only", "jobId": job_id, "pageNumber": page_number,
                      "comparisonKind": kind, "model": "gpt-6-astra", "reasoningEffort": "high",
                      "rawSha256": page.get("rawSha256"), "promptSha256": sha256(prompt.encode()),
                      "stagedAssetSha256s": [item["sha256"] for item in staged_regions],
                      "outputSha256": sha256(canonical(payload)), "output": payload},
                     ensure_ascii=False, sort_keys=True), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        message = str(error).casefold()
        code = sanitized_error_code(error)
        if "model" in message and any(marker in message for marker in
                                      ("not supported", "not available", "does not exist", "not found")):
            code = "astra_model_unavailable"
        print(json.dumps({"schemaVersion": "rockingest.qa-astra-source-comparison.v1",
                          "status": "failed", "errorCode": code}), flush=True)
        sys.exit(1)

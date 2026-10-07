"""One read-only image canary through the native commissioned controller.

Run only in an isolated QA reviewer container. Never log CLI errors, cache
contents or authentication values. Temporary credentials use the native helper.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import unicodedata

import psycopg
from psycopg.rows import dict_row

from climbing_ingest_worker.codex_environment import (
    CANONICAL_CODEX_AUTH_FILE, codex_child_process_config,
    copy_storage_file_into_workspace, disposable_codex_directory,
    prepare_codex_workspace, validate_codex_auth_file,
)
from climbing_ingest_worker.codex_review import (
    _codex_exec_failure_flags, _run_codex_exec_locked, runtime_review_preflight,
)


def main():
    assert os.environ.get("TOPO_QA_DISPOSABLE") == "1"
    assert os.environ.get("QA_ISOLATED_STACK") == "1"
    receipt = {"schemaVersion": "rockingest.subscription-image-canary.v1",
               "checkedAt": datetime.now(timezone.utc).isoformat(),
               "qaOnly": True, "databaseWrites": False, "modelCalls": 0,
               "model": "gpt-5.6-sol", "reasoningEffort": "high",
               "sourceDocumentId": os.environ["QA_CANARY_DOCUMENT_ID"]}
    try:
        runtime_review_preflight()
        auth = validate_codex_auth_file(CANONICAL_CODEX_AUTH_FILE)
        fingerprint = hashlib.sha256(auth.account_id.encode()).hexdigest()
        assert fingerprint == os.environ["QA_PRODUCTION_ACCOUNT_SHA256"]
        receipt["accountRawSha256"] = fingerprint
        with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as connection:
            page = connection.execute("""SELECT p.id,p.image_storage_path,d.sha256
                FROM source_pages p JOIN source_documents d ON d.id=p.source_document_id
                JOIN ingestion_runs r ON r.id=p.ingestion_run_id
                WHERE d.id=%s AND p.page_number=1 AND r.status='completed'
                ORDER BY r.created_at DESC LIMIT 1""", [receipt["sourceDocumentId"]]).fetchone()
        assert page and page["sha256"] == os.environ["QA_CANARY_SOURCE_SHA256"]
        receipt.update(sourceSha256=page["sha256"], sourcePageId=str(page["id"]))
        with disposable_codex_directory(prefix="subscription-image-canary-") as workspace:
            image = workspace / "source-page-1.png"
            copy_storage_file_into_workspace(Path(os.environ["STORAGE_DIR"]),
                Path(page["image_storage_path"]), image, max_bytes=64 * 1024 * 1024)
            with image.open("rb") as handle:
                receipt["imageSha256"] = hashlib.file_digest(handle, "sha256").hexdigest()
            schema = workspace / "output-schema.json"
            schema.write_text(json.dumps({"type": "object", "additionalProperties": False,
                "properties": {"visibleTitle": {"type": "string"},
                    "inspectedAttachedImage": {"type": "boolean"}},
                "required": ["visibleTitle", "inspectedAttachedImage"]}))
            prepare_codex_workspace(workspace, codex_child_process_config(), writable=False)
            receipt["modelCalls"] = 1
            text = _run_codex_exec_locked(
                "Inspect the attached original source page image. Transcribe its visible main title. "
                "Return only the requested JSON. Set inspectedAttachedImage true only after inspecting "
                "the attached image. No external lookup or filesystem search is needed.",
                timeout_seconds=300, cwd=workspace, run_id="subscription-image-canary",
                model_override="gpt-5.6-sol", reasoning_effort="high",
                output_schema=schema, images=(image,))
        result = json.loads(text)
        assert set(result) == {"visibleTitle", "inspectedAttachedImage"}
        assert result["inspectedAttachedImage"] is True
        title = unicodedata.normalize("NFKD", result["visibleTitle"]).encode("ascii", "ignore").decode().casefold()
        assert "baia" in title and "mexilhoeiro" in title
        receipt.update(status="passed", visibleTitle=result["visibleTitle"], imageInputVerified=True)
    except Exception as error:
        receipt.update(status="failed", errorType=type(error).__name__,
                       failureFlags=_codex_exec_failure_flags(error))
    output = Path(os.environ.get("QA_CANARY_OUTPUT", "/results/subscription-canary.json"))
    with output.open("x") as handle:
        json.dump(receipt, handle, indent=2)
        handle.write("\n")
    os.chmod(output, 0o644)
    print(json.dumps({"status": receipt["status"], "model": receipt["model"],
                      "failureFlags": receipt.get("failureFlags")}))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

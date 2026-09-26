"""Leased, source-bound Sol passes for the separate topo record workflow."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Any
from zipfile import ZipFile

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .codex_environment import (codex_child_process_config, copy_storage_file_into_workspace,
                                disposable_codex_directory, prepare_codex_workspace)
from .codex_jobs import retry_delay_seconds, sanitized_error_code
from .codex_review import _run_codex_exec_locked
from .heavy_job import heavy_job_lease

MODEL = "gpt-5.6-sol"
EFFORT = "high"
MAX_FILE_BYTES = 64 * 1024 * 1024
LEASE_SECONDS = 900


def pass_timeout_seconds() -> int:
    """Leave time to checkpoint before the host's 780 second work quantum."""
    try:
        quantum = int(os.environ.get("TOPOMARE_WORK_QUANTUM_SECONDS", "780"))
    except ValueError as error:
        raise ValueError("Invalid topo work quantum") from error
    if quantum < 120 or quantum > 780:
        raise ValueError("Topo work quantum is outside the supported host range")
    return min(690, quantum - 90)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _bounded_json(value: Any, depth: int = 0) -> None:
    if depth > 20:
        raise ValueError("Topo model output nesting exceeds the bound")
    if isinstance(value, float) or isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        raise ValueError("Topo model output contains a floating-point or unsafe integer value")
    if isinstance(value, str) and len(value) > 100_000:
        raise ValueError("Topo model output string exceeds the bound")
    if isinstance(value, list):
        if len(value) > 5000:
            raise ValueError("Topo model output array exceeds the bound")
        for item in value:
            _bounded_json(item, depth + 1)
    if isinstance(value, dict):
        if len(value) > 500:
            raise ValueError("Topo model output object exceeds the bound")
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Topo model output object key is invalid")
            _bounded_json(item, depth + 1)


def parse_output(text: str, kind: str) -> dict[str, Any]:
    # A fenced response or extra prose is malformed output, not a successful pass.
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Topo model output repeats a JSON key")
            value[key] = item
        return value

    value = json.loads(text, object_pairs_hook=unique_object)
    _bounded_json(value)
    if not isinstance(value, dict) or set(value) != ({"observations", "imageRegions"} if kind != "source_census"
                                                 else {"rows", "headings", "notes", "imageRegions"}):
        raise ValueError("Topo model pass has missing or unexpected top-level fields")
    collection = value["observations"] if kind != "source_census" else value["rows"]
    if not isinstance(collection, list) or len(collection) > 2000:
        raise ValueError("Topo model pass has an invalid route collection")
    if not isinstance(value["imageRegions"], list) or len(value["imageRegions"]) > 500:
        raise ValueError("Topo model pass has an invalid image assessment collection")
    if kind == "source_census" and (not isinstance(value["headings"], list) or len(value["headings"]) > 500):
        raise ValueError("Topo source census has invalid headings")
    if kind == "source_census" and (not isinstance(value["notes"], list) or len(value["notes"]) > 500):
        raise ValueError("Topo source census has invalid notes")
    for entry in collection:
        if not isinstance(entry, dict) or set(entry) != ({"sourceUnitKey", "kind", "fields"} if kind != "source_census"
                                                    else {"ordinal", "fields"}):
            raise ValueError("Topo model route entry has an invalid shape")
        if not isinstance(entry["fields"], dict):
            raise ValueError("Topo model fields must be an object")
        if kind == "source_census":
            if type(entry["ordinal"]) is not int or not 0 <= entry["ordinal"] < 2000:
                raise ValueError("Topo census ordinals must be bounded nonnegative integers")
            if entry["fields"].get("routeKind") not in ("sport_route", "boulder_problem", "multipitch_route"):
                raise ValueError("Topo census row must state a route kind")
            columns = entry["fields"].get("sourceColumns")
            if columns is not None and (not isinstance(columns, list) or any(
                not isinstance(column, dict) or not {"columnIndex", "header", "rawValue"} <= set(column)
                or set(column) - {"columnIndex", "header", "rawValue", "domPath"}
                or type(column["columnIndex"]) is not int or column["columnIndex"] < 0
                or not isinstance(column["header"], str) or not isinstance(column["rawValue"], str)
                or "domPath" in column and not isinstance(column["domPath"], str)
                for column in columns)):
                raise ValueError("Topo census printed columns have an invalid shape")
        elif (not isinstance(entry["sourceUnitKey"], str) or
              not re.fullmatch(r"[a-f0-9]{64}", entry["sourceUnitKey"]) or
              entry["kind"] not in ("area", "sector", "sport_route", "boulder_problem",
                                    "multipitch_route", "access_note", "safety_note", "image_label")):
            raise ValueError("Topo extraction observation has an invalid source key or record kind")
    if kind == "source_census":
        if any(not isinstance(heading, str) for heading in value["headings"]):
            raise ValueError("Topo census headings must be strings")
        if any(not isinstance(note, dict) or set(note) != {"heading", "text"} or
               not isinstance(note["heading"], str) or not isinstance(note["text"], str)
               for note in value["notes"]):
            raise ValueError("Topo census notes have an invalid shape")
    for region in value["imageRegions"]:
        if not isinstance(region, dict) or set(region) != {"regionKey", "decision", "labels"}:
            raise ValueError("Topo image assessment has an invalid shape")
        if (not isinstance(region["regionKey"], str) or not region["regionKey"] or
            region["decision"] not in ("cited_labels", "no_route_labels", "unresolved") or
            not isinstance(region["labels"], list) or
            any(not isinstance(label, str) or not label for label in region["labels"])):
            raise ValueError("Topo image assessment decision or labels are invalid")
        if region["decision"] == "cited_labels" and not region["labels"]:
            raise ValueError("A cited-label image assessment needs labels")
    return value


def _stage_archive_evidence(page: dict[str, Any], workspace: Path, root: Path,
                            *, include_raw_html: bool) -> tuple[str | None, list[dict[str, str]]]:
    regions = [region for region in page.get("imageRegions", []) if region.get("archiveStoragePath")]
    raw_entry = page.get("rawArchiveStoragePath") if include_raw_html else None
    if not regions and not raw_entry:
        return None, []
    source_path = Path(page["sourceStoragePath"])
    if not source_path.is_absolute():
        source_path = root / source_path
    root_real = root.resolve(strict=True)
    if root_real != Path(os.path.abspath(root)):
        raise ValueError("Storage root must be canonical for topo asset staging")
    descriptor = os.open(source_path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    staged: list[dict[str, str]] = []
    raw_name: str | None = None
    total_bytes = 0
    staged_by_sha: dict[str, str] = {}
    try:
        source_stat = os.fstat(descriptor)
        real_path = Path(f"/proc/self/fd/{descriptor}").resolve(strict=True)
        if (not stat.S_ISREG(source_stat.st_mode) or real_path != Path(os.path.abspath(source_path)) or
            not real_path.is_relative_to(root_real)):
            raise ValueError("Topo source archive escaped immutable storage")
        with os.fdopen(descriptor, "rb", closefd=False) as source, ZipFile(source) as archive:
            if raw_entry:
                raw_digest = page.get("rawSha256")
                if (not isinstance(raw_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", raw_digest) or
                    raw_entry != f"blobs/sha256/{raw_digest[:2]}/{raw_digest}"):
                    raise ValueError("Topo raw HTML has an invalid archive binding")
                raw_info = archive.getinfo(raw_entry)
                if raw_info.file_size < 1 or raw_info.file_size > MAX_FILE_BYTES:
                    raise ValueError("Topo raw HTML exceeds the staging bound")
                raw_target = workspace / "source.html"
                with archive.open(raw_info) as content, raw_target.open("xb") as output:
                    raw_hash = hashlib.sha256()
                    written = 0
                    while chunk := content.read(1024 * 1024):
                        written += len(chunk)
                        if written > raw_info.file_size:
                            raise ValueError("Topo raw HTML expanded beyond archive metadata")
                        raw_hash.update(chunk)
                        output.write(chunk)
                if written != raw_info.file_size or raw_hash.hexdigest() != raw_digest:
                    raise ValueError("Topo raw HTML differs from captured source")
                raw_name = raw_target.name
            for index, region in enumerate(regions):
                digest = region.get("sha256")
                entry = region.get("archiveStoragePath")
                if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest) or
                    entry != f"blobs/sha256/{digest[:2]}/{digest}"):
                    raise ValueError("Topo image region has an invalid archive binding")
                if digest in staged_by_sha:
                    staged.append({"regionKey": str(region["regionKey"]),
                                   "imagePath": staged_by_sha[digest], "sha256": digest})
                    continue
                info = archive.getinfo(entry)
                if info.file_size < 16 or info.file_size > 32 * 1024 * 1024:
                    raise ValueError("Topo image region exceeds the bounded image size")
                total_bytes += info.file_size
                if total_bytes > 96 * 1024 * 1024:
                    raise ValueError("Topo page image regions exceed the staging budget")
                media_type = region.get("mediaType")
                extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
                             "image/gif": ".gif", "image/avif": ".avif"}.get(media_type, ".image")
                target = workspace / f"region-{index:03d}{extension}"
                with archive.open(info) as content, target.open("xb") as output:
                    hash_value = hashlib.sha256()
                    written = 0
                    while chunk := content.read(1024 * 1024):
                        written += len(chunk)
                        if written > info.file_size:
                            raise ValueError("Topo image region expanded beyond archive metadata")
                        hash_value.update(chunk)
                        output.write(chunk)
                if written != info.file_size or hash_value.hexdigest() != digest:
                    raise ValueError("Topo image region differs from captured source")
                staged.append({"regionKey": str(region["regionKey"]), "imagePath": target.name,
                               "sha256": digest})
                staged_by_sha[digest] = target.name
    finally:
        os.close(descriptor)
    return raw_name, staged


def _staged_page(page: dict[str, Any], workspace: Path) -> tuple[str, str | None, list[dict[str, str]]]:
    root = Path(os.environ["STORAGE_DIR"])
    image_path = Path(page["imageStoragePath"])
    if not image_path.is_absolute():
        image_path = root / image_path
    image = workspace / ("page" + (image_path.suffix or ".png"))
    copy_storage_file_into_workspace(root, image_path, image, max_bytes=MAX_FILE_BYTES)
    if sha256(image.read_bytes()) != page["imageSha256"]:
        raise ValueError("Staged page image differs from queued source image")
    raw_path = page.get("rawStoragePath")
    archive_raw_name, staged_regions = _stage_archive_evidence(
        page, workspace, root, include_raw_html=not bool(raw_path))
    if raw_path:
        raw_source = Path(raw_path)
        if not raw_source.is_absolute():
            raw_source = root / raw_source
        raw = workspace / ("source" + (raw_source.suffix or ".html"))
        copy_storage_file_into_workspace(root, raw_source, raw, max_bytes=MAX_FILE_BYTES)
        if sha256(raw.read_bytes()) != page["rawSha256"]:
            raise ValueError("Staged original source differs from queued source bytes")
        return image.name, raw.name, staged_regions
    if archive_raw_name:
        return image.name, archive_raw_name, staged_regions
    source_path = page.get("sourceStoragePath")
    if source_path and page.get("sourceMediaType") == "application/pdf":
        original = Path(source_path)
        if not original.is_absolute():
            original = root / original
        target = workspace / "original.pdf"
        copy_storage_file_into_workspace(root, original, target, max_bytes=MAX_FILE_BYTES)
        if sha256(target.read_bytes()) != page.get("sourceSha256"):
            raise ValueError("Staged PDF differs from queued original source bytes")
    layout = page.get("layoutText") or ""
    if not isinstance(layout, str) or len(layout) > 2_000_000:
        raise ValueError("Page layout text is missing or exceeds the staging bound")
    (workspace / "layout.txt").write_text(layout, encoding="utf-8")
    return image.name, "layout.txt", staged_regions


def _prompt(kind: str, page: dict[str, Any], image_name: str, raw_name: str | None,
            staged_regions: list[dict[str, str]]) -> str:
    instruction = (
        "Extract every printed route, place, note and warning on this page. Inspect the page image and every "
        "staged region image at full resolution. Use only those images and "
        "layout/DOM. For each printed route row, place heading, access note and safety note emit "
        "{sourceUnitKey,kind,fields} using the supplied source unit key. Do not emit generic text or image "
        "regions as records; assess image regions separately. Preserve printed strings "
        "including blank cells and repeated numbers. Do not invent routes from bare diagram numbers. "
        "Return exactly JSON {observations:[...],imageRegions:[{regionKey,decision,labels}]} with no prose."
        if kind != "source_census" else
        "Independently enumerate every printed route row and place/section heading (HTML h1–h3) "
        "directly from the original page and image. Lower heading levels on this site contain prose. "
        "Inspect every staged region image at full resolution before assessing its labels. "
        "Do not use any extraction result or route inventory. Keep duplicate rows, exact column text, blank cells, "
        "parent headings, route types, warnings, translations and first ascents. Number rows from zero in reading "
        "order. Each web row fields object must include sourceColumns as an ordered array of "
        "{columnIndex,header,rawValue,domPath?}; each PDF row fields object must include every printed "
        "label, name, grade, sectorName, description, firstAscent, sitStart, classification and safetyWarnings. "
        "For printed EXPO! keep that spelling in description and use EXPO in safetyWarnings. "
        "For each row include routeKind and every visible field, including exact blank cells. Include all "
        "access and safety notes as {heading,text} and all printed headings in reading order. "
        "Assess each image region as cited_labels, no_route_labels, or unresolved. A bare diagram number is "
        "not a route. Return exactly JSON {rows:[{ordinal,fields}],headings:[...],notes:[{heading,text}],"
        "imageRegions:[{regionKey,decision,labels}]} with no prose."
    )
    context = {"pageNumber": page["pageNumber"], "sourceUrl": page.get("sourceUrl"),
               "imagePath": image_name, "sourcePath": raw_name,
               "imageRegions": page.get("imageRegions") or [{"regionKey": "page"}],
               "stagedRegionImages": staged_regions,
               "units": page.get("units", []) if kind != "source_census" else None,
               "discrepancies": page.get("retryIssues", []) if kind == "discrepancy_retry" else None}
    return instruction + "\n" + json.dumps(context, ensure_ascii=False, separators=(",", ":"))


def _claim(conn: psycopg.Connection) -> dict[str, Any] | None:
    with conn.transaction():
        row = conn.execute("""SELECT * FROM topo_record_jobs
            WHERE (state='queued' AND next_retry_at<=now()) OR
                  (state='running' AND lease_expires_at<now())
            ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1""").fetchone()
        if row is None:
            return None
        if row["attempt_count"] >= 4:
            conn.execute("UPDATE topo_record_jobs SET state='failed',error_code='attempt_limit',updated_at=now() WHERE id=%s", [row["id"]])
            return None
        conn.execute("""UPDATE topo_record_jobs SET state='running',attempt_count=attempt_count+1,
            lease_expires_at=now()+(%s * interval '1 second'),error_code=NULL,updated_at=now() WHERE id=%s""", [LEASE_SECONDS, row["id"]])
        return row


def _page_pass(conn: psycopg.Connection, job: dict[str, Any], page: dict[str, Any], kind: str) -> None:
    prior = conn.execute("""SELECT 1 FROM topo_model_passes WHERE job_id=%s AND source_page_id=%s
        AND pass_kind=%s AND pass_number=1""", [job["id"], page["id"], kind]).fetchone()
    if prior:
        return
    with disposable_codex_directory(prefix="codex-topo-page-") as workspace:
        image_name, raw_name, staged_regions = _staged_page(page, workspace)
        prompt = _prompt(kind, page, image_name, raw_name, staged_regions)
        prepare_codex_workspace(workspace, codex_child_process_config(), writable=False)
        text = _run_codex_exec_locked(prompt, timeout_seconds=pass_timeout_seconds(), cwd=workspace,
                                      run_id=str(job["id"]), model_override=MODEL,
                                      reasoning_effort=EFFORT)
    output = parse_output(text, kind)
    payload = {"schemaVersion": 1, "pageId": page["id"],
               "sourceEvidenceSha256": job["source_evidence_sha256"],
               "sourceSha256": job["source_sha256"], "runSha256": job["run_sha256"],
               "inventorySha256": job["inventory_sha256"],
               "imageSha256": page["imageSha256"], "result": output}
    with conn.transaction():
        conn.execute("""INSERT INTO topo_model_passes(job_id,source_page_id,pass_kind,
            source_evidence_sha256,source_sha256,run_sha256,inventory_sha256,image_sha256,
            raw_sha256,model,reasoning_effort,
            prompt_sha256,output_json,output_sha256)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [job["id"], page["id"], kind, job["source_evidence_sha256"], job["source_sha256"],
             job["run_sha256"],job["inventory_sha256"],
             page["imageSha256"], page.get("rawSha256"), MODEL, EFFORT, sha256(prompt.encode()),
             Jsonb(payload), sha256(canonical(payload))])
        conn.execute("""UPDATE topo_record_jobs SET lease_expires_at=now()+(%s * interval '1 second'),
            updated_at=now() WHERE id=%s AND state='running'""", [LEASE_SECONDS, job["id"]])


def run_once(database_url: str) -> bool:
    with psycopg.connect(database_url, row_factory=dict_row, autocommit=True) as conn:
        pending = conn.execute("""SELECT id FROM topo_record_jobs WHERE
            (state='queued' AND next_retry_at<=now()) OR
            (state='running' AND lease_expires_at<now())
            ORDER BY created_at,id LIMIT 1""").fetchone()
        if pending is None:
            return False
        with heavy_job_lease(database_url, workload="topo_records", run_id=str(pending["id"])) as acquired:
            if not acquired:
                return False
            job = _claim(conn)
            if job is None:
                return False
            try:
                todo = []
                for original_page in job["input_json"]["pages"]:
                    retry_issues = [item for item in job["input_json"].get("retryIssues", [])
                                    if item.get("pageId") == original_page["id"]]
                    if job["discrepancy_retry_count"] and not retry_issues:
                        continue
                    page = {**original_page, "retryIssues": retry_issues}
                    kinds = (("discrepancy_retry",) if job["discrepancy_retry_count"] else
                             ("extraction", "source_census"))
                    missing = [kind for kind in kinds if not conn.execute("""SELECT 1 FROM topo_model_passes
                        WHERE job_id=%s AND source_page_id=%s AND pass_kind=%s AND pass_number=1""",
                        [job["id"], page["id"], kind]).fetchone()]
                    if missing:
                        todo.append((page, missing))
                if todo:
                    page, kinds = todo[0]
                    _page_pass(conn, job, page, kinds[0])
                with conn.transaction():
                    conn.execute("""UPDATE topo_record_jobs SET completed_pages=(SELECT count(DISTINCT source_page_id)
                        FROM topo_model_passes WHERE job_id=%s AND pass_kind='source_census'),updated_at=now()
                        WHERE id=%s""", [job["id"], job["id"]])
                remaining = sum(len(kinds) for _, kinds in todo) - (1 if todo else 0)
                with conn.transaction():
                    conn.execute("""UPDATE topo_record_jobs SET state=%s,attempt_count=0,
                        lease_expires_at=NULL,next_retry_at=now(),updated_at=now()
                        WHERE id=%s AND state='running'""",
                        ["queued" if remaining else "passes_complete", job["id"]])
            except Exception as error:
                code = sanitized_error_code(error)
                if isinstance(error, (ValueError, json.JSONDecodeError)):
                    code = "malformed_topo_pass"
                delay = retry_delay_seconds(error, int(job["attempt_count"]) + 1)
                with conn.transaction():
                    conn.execute("""UPDATE topo_record_jobs SET state=CASE WHEN attempt_count>=4 THEN 'failed'
                        ELSE 'queued' END,next_retry_at=now()+(%s * interval '1 second'),
                        lease_expires_at=NULL,error_code=%s,updated_at=now() WHERE id=%s""",
                        [delay, code, job["id"]])
                print(f"Topo job {job['id']} deferred: {code}", file=sys.stderr)
        return True


def main() -> None:
    database_url = os.environ["DATABASE_URL"]
    if len(sys.argv) > 1 and sys.argv[1] == "once":
        run_once(database_url)
        return
    while True:
        if not run_once(database_url):
            time.sleep(10)


if __name__ == "__main__":
    main()

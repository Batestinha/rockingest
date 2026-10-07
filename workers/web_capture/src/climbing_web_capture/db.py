from __future__ import annotations

import json
import hashlib
import os
import shutil
import uuid
from urllib.parse import urlsplit, unquote
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .models import (
    WEB_SNAPSHOT_MEDIA_TYPE,
    WEB_SNAPSHOT_SCHEMA_VERSION,
    CaptureResult,
    CapturedPage,
    CheckJob,
    PreviousPage,
)

if TYPE_CHECKING:
    import psycopg


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _json_array(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return []


def _jsonb(value: Any) -> Any:
    # Psycopg deliberately requires an explicit JSON adapter for Python
    # mappings; passing a dict directly to a `%s` placeholder is unsupported.
    from psycopg.types.json import Jsonb

    return Jsonb(value)


class WebCaptureDatabase:
    def __init__(
        self,
        database_url: str,
        *,
        lease_duration_seconds: int = 600,
        max_check_attempts: int = 3,
        storage_dir: Path | None = None,
    ):
        self.database_url = database_url
        self.storage_dir = storage_dir.resolve() if storage_dir else None
        self.lease_duration_seconds = max(30, int(lease_duration_seconds))
        self.max_check_attempts = max(1, int(max_check_attempts))

    def connect(self) -> psycopg.Connection[dict[str, Any]]:
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.database_url, row_factory=dict_row)

    def enqueue_due_checks(self) -> int:
        with self.connect() as connection:
            # Continue the exact failed observation after its bounded cooldown,
            # preserving pinned settings and already captured checkpoint bytes.
            recovered = connection.execute(
                """
                UPDATE web_source_checks check_row
                SET status='queued', attempt_count=0, completed_at=NULL,
                    error_message=NULL, updated_at=now()
                FROM web_sources source
                WHERE source.id=check_row.web_source_id
                  AND source.monitoring_status='active'
                  AND rockingest_automation_allowed()
                  AND check_row.status='failed'
                  AND check_row.completed_at<=now()-interval '24 hours'
                  AND NOT EXISTS(SELECT 1 FROM web_source_checks newer
                    WHERE newer.web_source_id=source.id
                      AND ((newer.created_at,newer.id)>(check_row.created_at,check_row.id)
                        OR newer.status IN('queued','processing')))
                """
            )
            result = connection.execute(
                """
                INSERT INTO web_source_checks (
                  web_source_id,
                  trigger_kind,
                  status,
                  settings_snapshot_json
                )
                SELECT
                  source.id,
                  'scheduled',
                  'queued',
                  jsonb_build_object(
                    'startUrl', source.start_url,
                    'normalizedUrl', source.normalized_url,
                    'crawlConfig', source.crawl_config_json,
                    'sourceRights', source.source_rights
                  )
                FROM web_sources source
                WHERE source.monitoring_status = 'active'
                  AND rockingest_automation_allowed()
                  AND source.next_check_at IS NOT NULL
                  AND source.next_check_at <= now()
                  AND NOT EXISTS (
                    SELECT 1
                    FROM web_source_checks existing
                    WHERE existing.web_source_id = source.id
                      AND existing.status IN ('queued', 'processing')
                  )
                ON CONFLICT DO NOTHING
                """
            )
            return int(recovered.rowcount or 0) + int(result.rowcount or 0)

    def next_runnable_check_id(self, service_class: str = "background") -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT check_row.id::text AS check_id
                  FROM web_source_checks check_row
                  JOIN web_sources source ON source.id = check_row.web_source_id
                 WHERE (
                     check_row.status = 'queued'
                     OR (
                       check_row.status = 'processing'
                       AND (check_row.lease_expires_at IS NULL OR check_row.lease_expires_at <= now())
                       AND check_row.attempt_count < %s
                     )
                   )
                   AND source.monitoring_status <> 'archived'
                   AND rockingest_automation_allowed()
                   AND (source.monitoring_status = 'active' OR check_row.trigger_kind = 'manual')
                   AND ((%s = 'foreground' AND check_row.trigger_kind IN ('initial', 'manual'))
                     OR (%s = 'background' AND check_row.trigger_kind = 'scheduled'))
                 ORDER BY CASE WHEN check_row.status = 'processing' THEN 0 ELSE 1 END,
                          check_row.requested_at ASC,
                          check_row.created_at ASC
                 LIMIT 1
                """,
                [self.max_check_attempts, service_class, service_class],
            ).fetchone()
            return str(row["check_id"]) if row else None

    def _retire_unrecoverable_checks(self, connection: Any) -> None:
        connection.execute(
            """
            WITH retired AS (
              UPDATE web_source_checks check_row
              SET status = CASE
                    WHEN source.monitoring_status = 'archived'
                      OR (source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual')
                      THEN 'cancelled'
                    ELSE 'failed'
                  END,
                  error_message = CASE
                    WHEN source.monitoring_status = 'archived'
                      OR (source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual')
                      THEN 'Capture check was cancelled because monitoring is inactive.'
                    ELSE 'Capture worker lease expired after the maximum attempt count.'
                  END,
                  result_summary_json = jsonb_build_object(
                    'changed', false,
                    'error', CASE
                      WHEN source.monitoring_status = 'archived'
                        OR (source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual')
                        THEN 'monitoring_inactive'
                      ELSE 'attempt_limit_exhausted'
                    END,
                    'attemptCount', check_row.attempt_count
                  ),
                  completed_at = now(),
                  lease_token = NULL,
                  lease_expires_at = NULL,
                  heartbeat_at = NULL,
                  updated_at = now()
              FROM web_sources source
              WHERE source.id = check_row.web_source_id
                AND (
                  (
                    check_row.status = 'queued'
                    AND (
                      source.monitoring_status = 'archived'
                      OR (source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual')
                    )
                  )
                  OR (
                    check_row.status = 'processing'
                    AND (check_row.lease_expires_at IS NULL OR check_row.lease_expires_at <= now())
                    AND (
                      source.monitoring_status = 'archived'
                      OR (source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual')
                      OR check_row.attempt_count >= %s
                    )
                  )
                )
              RETURNING check_row.web_source_id, check_row.status
            )
            UPDATE web_sources source
            SET next_check_at = CASE
                  WHEN retired.status = 'failed' AND source.monitoring_status = 'active'
                    THEN now() + make_interval(mins => LEAST(source.check_interval_minutes,1440))
                  ELSE NULL
                END,
                updated_at = now()
            FROM retired
            WHERE source.id = retired.web_source_id
            """,
            [self.max_check_attempts],
        )

    def claim_next_check(self, service_class: str = "background") -> CheckJob | None:
        with self.connect() as connection:
            with connection.transaction():
                self._retire_unrecoverable_checks(connection)
                row = connection.execute(
                    """
                    WITH next_check AS (
                      SELECT check_row.id
                      FROM web_source_checks check_row
                      JOIN web_sources source ON source.id = check_row.web_source_id
                      WHERE (
                          check_row.status = 'queued'
                          OR (
                            check_row.status = 'processing'
                            AND (check_row.lease_expires_at IS NULL OR check_row.lease_expires_at <= now())
                            AND check_row.attempt_count < %s
                          )
                        )
                        AND source.monitoring_status <> 'archived'
                        AND rockingest_automation_allowed()
                        AND (source.monitoring_status = 'active' OR check_row.trigger_kind = 'manual')
                        AND ((%s = 'foreground' AND check_row.trigger_kind IN ('initial', 'manual'))
                          OR (%s = 'background' AND check_row.trigger_kind = 'scheduled'))
                      ORDER BY
                        CASE WHEN check_row.status = 'processing' THEN 0 ELSE 1 END,
                        check_row.requested_at ASC,
                        check_row.created_at ASC
                      FOR UPDATE OF check_row SKIP LOCKED
                      LIMIT 1
                    )
                    UPDATE web_source_checks check_row
                    SET status = 'processing',
                        started_at = now(),
                        completed_at = NULL,
                        error_message = NULL,
                        attempt_count = check_row.attempt_count + 1,
                        lease_token = uuid_generate_v4(),
                        lease_expires_at = now() + make_interval(secs => %s),
                        heartbeat_at = now(),
                        updated_at = now()
                    FROM next_check, web_sources source
                    WHERE check_row.id = next_check.id
                      AND source.id = check_row.web_source_id
                    RETURNING
                      check_row.id::text AS check_id,
                      check_row.trigger_kind,
                      check_row.settings_snapshot_json,
                      check_row.lease_token::text AS lease_token,
                      check_row.attempt_count,
                      source.id::text AS source_id,
                      source.display_name,
                      source.start_url,
                      source.normalized_url,
                      source.crawl_config_json,
                      source.source_rights,
                      source.check_interval_minutes
                    """,
                    [self.max_check_attempts, service_class, service_class, self.lease_duration_seconds],
                ).fetchone()
                if row is None:
                    return None

        settings = _json_object(row.get("settings_snapshot_json"))
        settings_crawl = settings.get("crawlConfig")
        crawl_config = (
            _json_object(settings_crawl)
            if settings_crawl is not None
            else _json_object(row.get("crawl_config_json"))
        )
        return CheckJob(
            check_id=str(row["check_id"]),
            source_id=str(row["source_id"]),
            display_name=str(row["display_name"]),
            start_url=str(settings.get("startUrl") or row["start_url"]),
            normalized_url=str(settings.get("normalizedUrl") or row["normalized_url"]),
            trigger_kind=str(row["trigger_kind"]),
            crawl_config=crawl_config,
            source_rights=str(settings.get("sourceRights") or row["source_rights"] or "unknown"),
            check_interval_minutes=int(row["check_interval_minutes"]),
            lease_token=str(row["lease_token"]),
            attempt_count=int(row["attempt_count"]),
        )

    def heartbeat_check(self, job: CheckJob) -> bool:
        with self.connect() as connection:
            updated = connection.execute(
                """
                UPDATE web_source_checks
                SET heartbeat_at = now(),
                    lease_expires_at = now() + make_interval(secs => %s),
                    updated_at = now()
                WHERE id = %s
                  AND status = 'processing'
                  AND lease_token = %s
                  AND rockingest_automation_allowed()
                  AND EXISTS (
                    SELECT 1 FROM web_sources source
                    WHERE source.id = web_source_checks.web_source_id
                      AND (source.monitoring_status = 'active' OR web_source_checks.trigger_kind = 'manual')
                  )
                """,
                [self.lease_duration_seconds, job.check_id, job.lease_token],
            )
            return bool(updated.rowcount)

    def load_checkpoint(self,job:CheckJob):
        from .checkpoint import settings_digest
        with self.connect() as connection:
            row=connection.execute('SELECT settings_sha256,checkpoint_json FROM web_capture_checkpoints WHERE check_id=%s',[job.check_id]).fetchone()
        if not row:return None
        if row['settings_sha256']!=settings_digest(job):return None
        return row['checkpoint_json']

    def save_checkpoint(self,job:CheckJob,value):
        from .checkpoint import settings_digest
        from .storage import canonical_json_bytes
        if len(canonical_json_bytes(value))>64*1024*1024:raise ValueError('Capture checkpoint exceeds bounded progress size')
        with self.connect() as connection:
            with connection.transaction():
                self._lock_owned_check(connection,job)
                connection.execute('''INSERT INTO web_capture_checkpoints(check_id,settings_sha256,checkpoint_json)
                    VALUES(%s,%s,%s) ON CONFLICT(check_id) DO UPDATE SET settings_sha256=EXCLUDED.settings_sha256,
                      checkpoint_json=EXCLUDED.checkpoint_json,updated_at=now()''',
                    [job.check_id,settings_digest(job),_jsonb(value)])

    def defer_continuation(self,job:CheckJob):
        with self.connect() as connection:
            connection.execute('''UPDATE web_source_checks SET status='queued',attempt_count=GREATEST(0,attempt_count-1),
                lease_token=NULL,lease_expires_at=NULL,heartbeat_at=NULL,error_message=NULL,updated_at=now()
                WHERE id=%s AND status='processing' AND lease_token=%s''',[job.check_id,job.lease_token])

    def previous_snapshot_pages(self, source_id: str) -> tuple[str | None, list[PreviousPage]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                WITH latest_snapshot AS (
                  SELECT snapshot.id
                  FROM web_snapshots snapshot
                  WHERE snapshot.web_source_id = %s
                  ORDER BY
                    (snapshot.status = 'completed') DESC,
                    snapshot.captured_at DESC,
                    snapshot.created_at DESC
                  LIMIT 1
                )
                SELECT
                  latest.id::text AS snapshot_id,
                  version.id::text AS page_version_id,
                  version.requested_url,
                  version.normalized_url,
                  version.final_url,
                  version.canonical_url,
                  version.title,
                  version.media_type,
                  version.http_status,
                  version.content_sha256,
                  version.content_storage_path,
                  version.semantic_sha256,
                  version.relevant_asset_sha256s,
                  version.change_fingerprint_sha256,
                  version.response_headers_json,
                  version.capture_metadata_json,
                  CASE
                    WHEN lower(COALESCE(version.capture_metadata_json->>'safetySensitive', '')) IN ('true', '1')
                      THEN true
                    WHEN version.capture_metadata_json ? 'safetySensitive'
                      THEN false
                    ELSE COALESCE((
                      SELECT bool_or(change.safety_sensitive)
                      FROM web_source_changes change
                      WHERE change.current_page_version_id = version.id
                    ), false)
                  END AS safety_sensitive
                FROM latest_snapshot latest
                JOIN web_snapshot_pages snapshot_page ON snapshot_page.web_snapshot_id = latest.id
                JOIN web_page_versions version ON version.id = snapshot_page.web_page_version_id
                ORDER BY snapshot_page.page_number ASC
                """,
                [source_id],
            ).fetchall()
        if not rows:
            return None, []
        snapshot_id = str(rows[0]["snapshot_id"])
        pages = [
            PreviousPage(
                page_version_id=str(row["page_version_id"]),
                requested_url=str(row["requested_url"]),
                normalized_url=str(row["normalized_url"]),
                final_url=str(row["final_url"]),
                canonical_url=str(row["canonical_url"]) if row.get("canonical_url") else None,
                title=str(row["title"]) if row.get("title") else None,
                media_type=str(row["media_type"]),
                http_status=int(row["http_status"]),
                content_sha256=str(row["content_sha256"]),
                content_storage_path=Path(str(row["content_storage_path"])),
                semantic_sha256_value=str(row["semantic_sha256"]),
                relevant_asset_sha256s=[str(value) for value in _json_array(row.get("relevant_asset_sha256s"))],
                change_fingerprint_sha256=str(row["change_fingerprint_sha256"]),
                response_headers=_json_object(row.get("response_headers_json")),
                capture_metadata=_json_object(row.get("capture_metadata_json")),
                safety_sensitive=bool(row.get("safety_sensitive")),
            )
            for row in rows
        ]
        return snapshot_id, pages

    def complete_unchanged(self, job: CheckJob, result: CaptureResult) -> dict[str, str]:
        if result.changed:
            raise ValueError("complete_unchanged requires an unchanged capture result.")
        self._require_manifest(result)
        archived = False
        snapshot_id: str | None = None
        with self.connect() as connection:
            with connection.transaction():
                if self._lock_owned_check(connection, job) == "archived":
                    self._cancel_archived_check(connection, job)
                    archived = True
                else:
                    snapshot_id, _page_version_ids = self._insert_snapshot_observation(
                        connection,
                        job,
                        result,
                    )
                    summary = {
                        "changed": False,
                        "snapshotId": snapshot_id,
                        "pageCount": len(result.pages),
                        "changeCount": 0,
                        "snapshotSha256": result.snapshot_sha256,
                        "semanticSha256": result.semantic_sha256,
                        "status": result.status,
                        "warningCount": len(result.warnings),
                        "warnings": result.warnings,
                    }
                    self._complete_check(connection, job, summary)
        if archived:
            raise RuntimeError(f"Web source {job.source_id} was archived while capture was running.")
        if snapshot_id is None:
            raise RuntimeError("Could not retain unchanged web snapshot observation.")
        return {"snapshotId": snapshot_id}

    @staticmethod
    def _require_manifest(result: CaptureResult) -> None:
        if not result.manifest_sha256 or not result.manifest_storage_path:
            raise ValueError("Capture manifest must be finalized before database finalization.")

    @classmethod
    def _require_archive(cls, result: CaptureResult) -> None:
        cls._require_manifest(result)
        if not result.archive_sha256 or not result.archive_storage_path:
            raise ValueError("Changed capture archive must be finalized before database finalization.")

    @staticmethod
    def _lock_owned_check(connection: Any, job: CheckJob) -> str:
        row = connection.execute(
            """
            SELECT source.monitoring_status
            FROM web_source_checks check_row
            JOIN web_sources source ON source.id = check_row.web_source_id
            WHERE check_row.id = %s
              AND check_row.status = 'processing'
              AND check_row.lease_token = %s
            FOR UPDATE OF check_row, source
            """,
            [job.check_id, job.lease_token],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Web source check {job.check_id} lease is no longer owned by this worker.")
        return str(row["monitoring_status"])

    @staticmethod
    def _cancel_archived_check(connection: Any, job: CheckJob) -> None:
        connection.execute(
            """
            UPDATE web_source_checks
            SET status = 'cancelled',
                error_message = 'Capture result was discarded because the web source was archived.',
                result_summary_json = jsonb_build_object(
                  'changed', false,
                  'error', 'source_archived'
                ),
                completed_at = now(),
                lease_token = NULL,
                lease_expires_at = NULL,
                heartbeat_at = NULL,
                updated_at = now()
            WHERE id = %s
              AND status = 'processing'
              AND lease_token = %s
            """,
            [job.check_id, job.lease_token],
        )
        connection.execute(
            """
            UPDATE web_sources
            SET next_check_at = NULL,
                updated_at = now()
            WHERE id = %s
              AND monitoring_status = 'archived'
            """,
            [job.source_id],
        )

    def _insert_snapshot_observation(
        self,
        connection: Any,
        job: CheckJob,
        result: CaptureResult,
    ) -> tuple[str, dict[str, str]]:
        page_version_ids: dict[str, str] = {}
        for page in result.pages:
            page_version_id = self._insert_page_version(connection, job, page)
            page.page_version_id = page_version_id
            page_version_ids[page.normalized_url] = page_version_id

        snapshot_row = connection.execute(
            """
            INSERT INTO web_snapshots (
              web_source_id,
              web_source_check_id,
              status,
              manifest_sha256,
              manifest_storage_path,
              archive_sha256,
              archive_storage_path,
              page_count,
              change_count,
              captured_at,
              metadata_json
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id::text
            """,
            [
                job.source_id,
                job.check_id,
                result.status,
                result.manifest_sha256,
                str(result.manifest_storage_path),
                result.archive_sha256,
                str(result.archive_storage_path) if result.archive_storage_path else None,
                len(result.pages),
                len(result.changes),
                result.retrieved_at,
                _jsonb({
                    "schemaVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
                    "sourceUrl": result.source_url,
                    "canonicalUrl": result.canonical_url,
                    "snapshotSha256": result.snapshot_sha256,
                    "semanticSha256": result.semantic_sha256,
                    "archiveSha256": result.archive_sha256,
                    "archiveStoragePath": (
                        str(result.archive_storage_path) if result.archive_storage_path else None
                    ),
                    "warningCount": len(result.warnings),
                }),
            ],
        ).fetchone()
        if snapshot_row is None:
            raise RuntimeError("Could not create web snapshot observation.")
        snapshot_id = str(snapshot_row["id"])

        for page_number, page in enumerate(result.pages, start=1):
            connection.execute(
                """
                INSERT INTO web_snapshot_pages (
                  web_snapshot_id,
                  web_page_version_id,
                  page_number,
                  page_key,
                  source_url,
                  source_title,
                  metadata_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    snapshot_id,
                    page_version_ids[page.normalized_url],
                    page_number,
                    page.page_key,
                    page.final_url,
                    page.title,
                    _jsonb({
                        "requestedUrl": page.requested_url,
                        "normalizedUrl": page.normalized_url,
                        "canonicalUrl": page.canonical_url,
                        "locale": page.locale,
                        "hreflang": page.hreflang,
                        "semanticSha256": page.semantic_sha256,
                        "changeFingerprintSha256": page.change_fingerprint_sha256,
                        "safetySensitive": page.safety_sensitive,
                    }),
                ],
            )
        return snapshot_id, page_version_ids

    def _queue_pdf_attachments(self, connection, job, result, snapshot_id):
        from .attachment_relevance import assess_pdf_attachments
        assess_pdf_attachments(result.pages)
        attachments = [(page, asset) for page in result.pages for asset in page.relevant_assets
                       if asset.media_type == 'application/pdf']
        if not attachments:
            return
        if self.storage_dir is None:
            raise ValueError('PDF attachment capture requires the configured storage boundary')
        groups = {}
        for page, asset in attachments:
            assessment = next(item for item in page.attachment_assessments
                              if item['url'] == asset.url and item['sha256'] == asset.sha256)
            groups.setdefault(asset.sha256, []).append((page, asset, assessment))
        for digest_value, occurrences in groups.items():
            accepted = [item for item in occurrences if item[2]['decision'] == 'ingest']
            capture_id = None
            if accepted:
                page, asset, assessment = accepted[0]
                capture_id = self._admit_pdf_attachment(connection, job, result, snapshot_id,
                    page, asset, assessment, [item[2] for item in occurrences])
            # One immutable receipt keeps every discovery URL, including skipped
            # references and aliases of an already ingested content hash.
            connection.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
                VALUES('web_source',%s,'pdf_attachment_admission','completed',%s)""", [job.source_id,_jsonb({
                    'webSnapshotId':snapshot_id,'archiveSha256':result.archive_sha256,'sha256':digest_value,
                    'captureId':capture_id,'occurrences':[item[2] for item in occurrences]})])

    def _admit_pdf_attachment(self, connection, job, result, snapshot_id, page, asset, assessment, occurrences):
        source = Path(asset.storage_path)
        if source.is_symlink() or not source.resolve().is_relative_to(self.storage_dir / 'web-capture'):
            raise ValueError('Attachment escaped immutable snapshot storage')
        digest = hashlib.sha256()
        size = 0
        with source.open('rb') as handle:
            while block := handle.read(1024 * 1024):
                size += len(block)
                if size > min(asset.size_bytes, 10_000_000_000):
                    raise ValueError('Attachment exceeds its bounded snapshot bytes')
                digest.update(block)
        if digest.hexdigest() != asset.sha256 or size != asset.size_bytes:
            raise ValueError('Attachment snapshot hash changed')
        # finalize_changed holds the parent web-source row lock, so aliases
        # and subsequent snapshots cannot race to create duplicate children.
        existing = connection.execute("""SELECT id FROM source_captures
            WHERE input_sha256=%s AND origin->>'kind'='web_attachment' AND origin->>'webSourceId'=%s
            ORDER BY (state='promoted') DESC,created_at,id LIMIT 1""",[asset.sha256,job.source_id]).fetchone()
        if existing:
            return str(existing['id'])
        capture_id = str(uuid.uuid4())
        target = self.storage_dir / 'captures' / capture_id / 'received'
        target.parent.mkdir(parents=True, mode=0o700)
        digest = hashlib.sha256()
        with source.open('rb') as handle, target.open('xb') as output:
            size = 0
            while block := handle.read(1024 * 1024):
                size += len(block)
                if size > min(asset.size_bytes, 10_000_000_000):
                    raise ValueError('Attachment exceeds its bounded snapshot bytes')
                digest.update(block); output.write(block)
            output.flush(); os.fsync(output.fileno())
        if digest.hexdigest() != asset.sha256 or size != asset.size_bytes:
            raise ValueError('Attachment snapshot hash changed')
        target.chmod(0o400)
        directory = os.open(target.parent, os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
        filename = unquote(Path(urlsplit(asset.final_url).path).name)[:240] or 'attachment.pdf'
        if not filename.lower().endswith('.pdf'): filename += '.pdf'
        workspace_id = str(uuid.uuid4())
        connection.execute("INSERT INTO workspace_documents(id) VALUES(%s)",[workspace_id])
        connection.execute("""INSERT INTO source_captures(id,workspace_document_id,filename,media_type,input_sha256,size_bytes,received_path,origin)
            VALUES(%s,%s,%s,'application/pdf',%s,%s,%s,%s)""", [capture_id,workspace_id,filename,asset.sha256,size,str(target),_jsonb({
                'kind':'web_attachment','webSourceId':job.source_id,'webSnapshotId':snapshot_id,
                'archiveSha256':result.archive_sha256,'sourceUrl':asset.url,'pageUrl':page.normalized_url,
                'admission':assessment,'occurrences':occurrences})])
        generation=connection.execute("""INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_capture_id)
            VALUES(%s,1,'provisional',%s) RETURNING id""",[workspace_id,capture_id]).fetchone()
        connection.execute("UPDATE source_captures SET processing_generation_id=%s WHERE id=%s",[generation['id'],capture_id])
        connection.execute("""INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version)
            VALUES(%s,1,'capture-cleanup-v2')""", [capture_id])
        return capture_id

    def finalize_changed(
        self,
        job: CheckJob,
        result: CaptureResult,
        previous_snapshot_id: str | None,
        *,
        queue_pdf_attachments: bool = True,
    ) -> dict[str, str]:
        if not result.changed:
            raise ValueError("finalize_changed requires at least one source change.")
        self._require_archive(result)

        archived = False
        snapshot_id: str | None = None
        source_document_id: str | None = None
        ingestion_run_id: str | None = None
        with self.connect() as connection:
            with connection.transaction():
                if self._lock_owned_check(connection, job) == "archived":
                    self._cancel_archived_check(connection, job)
                    archived = True
                else:
                    snapshot_id, page_version_ids = self._insert_snapshot_observation(
                        connection,
                        job,
                        result,
                    )

                    document_row = connection.execute(
                        """
                        INSERT INTO source_documents (
                          original_filename,
                          media_type,
                          sha256,
                          storage_path,
                          source_rights,
                          status,
                          metadata,
                          source_kind,
                          captured_at
                        )
                        VALUES (%s, %s, %s, %s, %s, 'queued', %s, 'web_snapshot', %s)
                        RETURNING id::text
                        """,
                        [
                            self._snapshot_filename(result.canonical_url, result.retrieved_at),
                            WEB_SNAPSHOT_MEDIA_TYPE,
                            result.archive_sha256,
                            str(result.archive_storage_path),
                            job.source_rights,
                            _jsonb({
                                "webSourceId": job.source_id,
                                "webSourceCheckId": job.check_id,
                                "webSnapshotId": snapshot_id,
                                "schemaVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
                                "manifestSha256": result.manifest_sha256,
                                "manifestStoragePath": str(result.manifest_storage_path),
                                "snapshotSha256": result.snapshot_sha256,
                                "semanticSha256": result.semantic_sha256,
                                "sourceUrl": result.source_url,
                                "canonicalUrl": result.canonical_url,
                                "pageCount": len(result.pages),
                                "sizeBytes": Path(str(result.archive_storage_path)).stat().st_size,
                            }),
                            result.retrieved_at,
                        ],
                    ).fetchone()
                    if document_row is None:
                        raise RuntimeError("Could not create web snapshot source document.")
                    source_document_id = str(document_row["id"])
                    connection.execute(
                        "UPDATE web_snapshots SET source_document_id = %s WHERE id = %s",
                        [source_document_id, snapshot_id],
                    )

                    connection.execute("INSERT INTO workspace_documents(id) VALUES(%s) ON CONFLICT DO NOTHING",[job.source_id])
                    previous = connection.execute("""SELECT source_document_id,captured_at FROM web_snapshots
                      WHERE web_source_id=%s AND source_document_id IS NOT NULL AND id<>%s
                      ORDER BY captured_at DESC,id DESC LIMIT 1""",[job.source_id,snapshot_id]).fetchone()
                    if previous:
                        connection.execute("""INSERT INTO source_versions(workspace_document_id,source_document_id,created_at)
                          VALUES(%s,%s,%s) ON CONFLICT(workspace_document_id,source_document_id) DO NOTHING""",
                          [job.source_id,previous['source_document_id'],previous['captured_at']])
                    connection.execute("""INSERT INTO source_versions(workspace_document_id,source_document_id,predecessor_id)
                      VALUES(%s,%s,(SELECT id FROM source_versions WHERE workspace_document_id=%s AND source_document_id=%s ORDER BY created_at DESC,id DESC LIMIT 1)) ON CONFLICT(workspace_document_id,source_document_id) DO NOTHING""",
                      [job.source_id,source_document_id,job.source_id,previous['source_document_id'] if previous else None])
                    if queue_pdf_attachments:
                        self._queue_pdf_attachments(connection,job,result,snapshot_id)

                    for change in result.changes:
                        current_page_version_id = page_version_ids.get(str(change["normalizedUrl"]))
                        connection.execute(
                            """
                            INSERT INTO web_source_changes (
                              web_source_id,
                              web_source_check_id,
                              previous_snapshot_id,
                              current_snapshot_id,
                              normalized_url,
                              change_type,
                              previous_page_version_id,
                              current_page_version_id,
                              change_summary_json,
                              risk_class,
                              review_status,
                              safety_sensitive
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s)
                            """,
                            [
                                job.source_id,
                                job.check_id,
                                previous_snapshot_id,
                                snapshot_id,
                                change["normalizedUrl"],
                                change["changeType"],
                                change.get("previousPageVersionId"),
                                current_page_version_id,
                                _jsonb(change),
                                change.get("riskClass", "low"),
                                bool(change.get("safetySensitive")),
                            ],
                        )

                    run_row = connection.execute(
                        """
                        INSERT INTO ingestion_runs (source_document_id, status, parser_plan, service_class)
                        VALUES (%s, 'queued', %s, %s)
                        RETURNING id::text
                        """,
                        [
                            source_document_id,
                            _jsonb({
                                "strategy": "web_snapshot",
                                "sourceKind": "web_snapshot",
                                "schemaVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
                                "webSourceId": job.source_id,
                                "webSnapshotId": snapshot_id,
                            }),
                            "foreground" if job.trigger_kind in {"initial", "manual"} else "background",
                        ],
                    ).fetchone()
                    if run_row is None:
                        raise RuntimeError("Could not queue web snapshot ingestion run.")
                    ingestion_run_id = str(run_row["id"])
                    summary = {
                        "changed": True,
                        "snapshotId": snapshot_id,
                        "sourceDocumentId": source_document_id,
                        "ingestionRunId": ingestion_run_id,
                        "pageCount": len(result.pages),
                        "changeCount": len(result.changes),
                        "semanticSha256": result.semantic_sha256,
                        "status": result.status,
                        "warningCount": len(result.warnings),
                        "warnings": result.warnings,
                    }
                    self._complete_check(connection, job, summary)
        if archived:
            raise RuntimeError(f"Web source {job.source_id} was archived while capture was running.")
        if snapshot_id is None or source_document_id is None or ingestion_run_id is None:
            raise RuntimeError("Could not finalize changed web snapshot ingestion.")
        return {
            "snapshotId": snapshot_id,
            "sourceDocumentId": source_document_id,
            "ingestionRunId": ingestion_run_id,
        }

    def fail_check(self, job: CheckJob, error: Exception) -> None:
        message = str(error).strip() or type(error).__name__
        if len(message) > 4000:
            message = message[:3997] + "..."
        with self.connect() as connection:
            with connection.transaction():
                updated = connection.execute(
                    """
                    UPDATE web_source_checks
                    SET status = 'failed',
                        error_message = %s,
                        result_summary_json = %s,
                        completed_at = now(),
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL,
                        updated_at = now()
                    WHERE id = %s
                      AND status = 'processing'
                      AND lease_token = %s
                    RETURNING web_source_id
                    """,
                    [
                        message,
                        _jsonb({"changed": False, "error": message}),
                        job.check_id,
                        job.lease_token,
                    ],
                ).fetchone()
                if updated is None:
                    return
                connection.execute(
                    """
                    UPDATE web_sources
                    SET next_check_at = CASE
                          WHEN monitoring_status = 'active'
                            THEN now() + make_interval(mins => LEAST(check_interval_minutes,1440))
                          ELSE NULL
                        END,
                        updated_at = now()
                    WHERE id = %s
                    """,
                    [job.source_id],
                )

    @staticmethod
    def _insert_page_version(connection: Any, job: CheckJob, page: CapturedPage) -> str:
        capture_metadata = {
            "visualRenderer":"captured-html-print-v1",
            "renderer": "http-ssr",
            "normalizedHtmlSha256": page.normalized_sha256,
            "normalizedHtmlStoragePath": str(page.normalized_storage_path),
            "normalizedHtmlSizeBytes": page.normalized_size_bytes,
            "semanticSha256": page.semantic_sha256,
            "changeFingerprintSha256": page.change_fingerprint_sha256,
            "locale": page.locale,
            "hreflang": page.hreflang,
            "textBlockCount": len(page.text_blocks),
            "tableCount": len(page.tables),
            "nextLinks": page.next_links,
            "assetLinks": page.asset_links,
            "attachmentAssessments": page.attachment_assessments,
            "safetySensitive": page.safety_sensitive,
            "relevantAssets": [
                {
                    "kind": asset.kind,
                    "url": asset.url,
                    "finalUrl": asset.final_url,
                    "mediaType": asset.media_type,
                    "sha256": asset.sha256,
                    "storagePath": str(asset.storage_path),
                    "sizeBytes": asset.size_bytes,
                    "retrievalMethod": asset.retrieval_method,
                    "sourceStatusCode": asset.source_status_code,
                }
                for asset in page.relevant_assets
            ],
        }
        row = connection.execute(
            """
            WITH inserted AS (
              INSERT INTO web_page_versions (
                web_source_id,
                requested_url,
                normalized_url,
                final_url,
                canonical_url,
                title,
                media_type,
                http_status,
                content_sha256,
                content_storage_path,
                screenshot_sha256,
                screenshot_storage_path,
                semantic_sha256,
                relevant_asset_sha256s,
                change_fingerprint_sha256,
                response_headers_json,
                capture_metadata_json,
                captured_at
              )
              VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
              ON CONFLICT (
                web_source_id,
                normalized_url,
                content_sha256,
                change_fingerprint_sha256,
                screenshot_sha256
              ) DO NOTHING
              RETURNING id, screenshot_sha256, screenshot_storage_path
            )
            SELECT id::text, screenshot_sha256, screenshot_storage_path FROM inserted
            UNION ALL
            SELECT existing.id::text, existing.screenshot_sha256, existing.screenshot_storage_path
            FROM web_page_versions existing
            WHERE existing.web_source_id = %s
              AND existing.normalized_url = %s
              AND existing.content_sha256 = %s
              AND existing.change_fingerprint_sha256 = %s
              AND existing.screenshot_sha256 IS NOT DISTINCT FROM %s
            LIMIT 1
            """,
            [
                job.source_id,
                page.requested_url,
                page.normalized_url,
                page.final_url,
                page.canonical_url,
                page.title,
                page.media_type,
                page.http_status,
                page.raw_sha256,
                str(page.raw_storage_path),
                page.screenshot_sha256,
                str(page.screenshot_storage_path) if page.screenshot_storage_path else None,
                page.semantic_sha256,
                page.relevant_asset_sha256s,
                page.change_fingerprint_sha256,
                _jsonb(page.response_headers),
                _jsonb(capture_metadata),
                page.captured_at,
                job.source_id,
                page.normalized_url,
                page.raw_sha256,
                page.change_fingerprint_sha256,
                page.screenshot_sha256,
            ],
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Could not persist page version for {page.normalized_url}.")
        if page.screenshot_sha256 is not None and (
            row["screenshot_sha256"] != page.screenshot_sha256
            or row["screenshot_storage_path"] != str(page.screenshot_storage_path)
        ):
            raise RuntimeError(f"Existing page version has different image evidence for {page.normalized_url}.")
        return str(row["id"])

    @staticmethod
    def _snapshot_filename(canonical_url: str, captured_at: datetime) -> str:
        hostname = (canonical_url.split("//", 1)[-1].split("/", 1)[0] or "website").split(":", 1)[0]
        safe_hostname = re.sub(r"[^a-zA-Z0-9.-]+", "-", hostname).strip(".-") or "website"
        timestamp = captured_at.strftime("%Y%m%dT%H%M%SZ")
        return f"{safe_hostname}-{timestamp}-web-snapshot.zip"

    @staticmethod
    def _complete_check(connection: Any, job: CheckJob, summary: dict[str, Any]) -> None:
        updated = connection.execute(
            """
            UPDATE web_source_checks
            SET status = 'completed',
                result_summary_json = %s,
                error_message = NULL,
                completed_at = now(),
                lease_token = NULL,
                lease_expires_at = NULL,
                heartbeat_at = NULL,
                updated_at = now()
            WHERE id = %s
              AND status = 'processing'
              AND lease_token = %s
            """,
            [_jsonb(summary), job.check_id, job.lease_token],
        )
        if not updated.rowcount:
            raise RuntimeError(f"Web source check {job.check_id} is no longer processing.")
        connection.execute(
            """
            UPDATE web_sources
            SET last_checked_at = now(),
                next_check_at = CASE
                  WHEN monitoring_status = 'active'
                    THEN now() + make_interval(mins => CASE WHEN %s='partial' THEN LEAST(check_interval_minutes,15) ELSE check_interval_minutes END)
                  ELSE NULL
                END,
                updated_at = now()
            WHERE id = %s
            """,
            [summary.get('status','completed'),job.source_id],
        )

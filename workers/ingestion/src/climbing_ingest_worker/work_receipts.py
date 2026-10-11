"""Append-only, input-bound checkpoints for bounded ingestion stages."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from .evidence import canonical_json
from .source_verification import source_file_identity, assert_source_file_identity


class WorkQuantumYield(Exception):
    def __init__(self, stage: str):
        super().__init__("Durable processing stage reached its work quantum")
        self.stage = stage


class WorkReceipts:
    def __init__(self, db: Any, job: Any, *, deadline: float | None = None, hard_deadline: float | None = None):
        self.db, self.job, self.deadline = db, job, deadline
        self.hard_deadline = hard_deadline if hard_deadline is not None else deadline

    def phase(self, stage: str, key: Any) -> str:
        return stage + ":" + hashlib.sha256(canonical_json(key)).hexdigest()

    def read(self, stage: str, key: Any) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute("""SELECT evidence FROM processing_checkpoints
                WHERE resource_type='ingestion' AND resource_id=%s AND phase=%s AND state='verified'
                ORDER BY created_at DESC,id DESC LIMIT 1""", [self.job.run_id, self.phase(stage, key)]).fetchone()
        value = row['evidence'] if row else None
        if not isinstance(value, dict) or value.get('sourceSha256') != self.job.source_sha256:
            return None
        return value.get('result')

    def write(self, stage: str, key: Any, result: dict, *, progress_key: str | None = None) -> None:
        from psycopg.types.json import Jsonb
        evidence = {'schemaVersion': 'rockingest.work-receipt.v1',
                    'sourceSha256': self.job.source_sha256, 'stage': stage, 'result': result}
        with self.db.connect() as conn, conn.transaction():
            inserted = conn.execute("""INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
                SELECT 'ingestion',r.id,%s,'verified',%s FROM ingestion_runs r
                JOIN source_documents d ON d.id=r.source_document_id
                WHERE r.id=%s AND r.source_document_id=%s AND r.status='processing'
                  AND d.sha256=%s AND rockingest_cycle_allowed(r.id)""",
                [self.phase(stage, key), Jsonb(evidence), self.job.run_id,
                 self.job.source_document_id, self.job.source_sha256])
            if inserted.rowcount != 1:
                raise RuntimeError('Processing checkpoint lost its active immutable source')
            owned=getattr(self.db,'_workflow_claim',None)
            if owned is None:
                raise RuntimeError('Processing checkpoint requires its extraction workflow owner')
            # A resumable computation keeps one latest-state lookup but gives
            # each committed offset its own idempotent workflow receipt.
            owned.checkpoint(conn,'work:'+self.phase(stage,key)+(':'+progress_key if progress_key else ''),evidence)

    def yield_if_due(self, stage: str) -> None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise WorkQuantumYield(stage)


class VerifiedWebEntries(dict):
    """Reuse entry hashes only while the exact containing archive is unchanged."""
    def __init__(self, receipts: WorkReceipts, path: Path):
        super().__init__()
        self.receipts, self.path = receipts, path
        self.identity = source_file_identity(path)

    def get(self, key, default=None):
        if key in self:
            return super().get(key, default)
        saved = self.receipts.read('web_entry_verified', key)
        assert_source_file_identity(self.path, self.identity)
        if saved and saved.get('archiveIdentity') == self.identity:
            value = (saved['sha256'], saved['sizeBytes'])
            super().__setitem__(key, value)
            return value
        return default

    def __setitem__(self, key, value):
        assert_source_file_identity(self.path, self.identity)
        self.receipts.write('web_entry_verified', key, {'archiveIdentity': self.identity,
            'sha256': value[0], 'sizeBytes': value[1]})
        super().__setitem__(key, value)
        self.receipts.yield_if_due('web_entry_verified')

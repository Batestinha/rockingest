"""Automatic, display-only coordinates for already sealed HTML captures.

The retained page is the durable work item. Append-only result/failure artifacts
provide completion and bounded retry receipts; the existing capture advisory
lease serializes execution. No source bytes or human decisions are rewritten.
"""
from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from .visual_evidence import LOCATION_RECIPE, render_bytes

FAILURE_RECIPE = LOCATION_RECIPE + '-failure'
PENDING_SQL = """
    SELECT p.*,failures.attempts,failures.last_at FROM source_pages p
    LEFT JOIN LATERAL(SELECT count(*) AS attempts,max(created_at) AS last_at FROM extraction_artifacts a
      WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1-failure'
        AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
        AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256') failures ON true
    WHERE p.artifact->'webSnapshot'->'visualEvidence'->>'renderer'='captured-html-print-v1'
      AND p.artifact->'webSnapshot'->'visualEvidence'->'locations'->>'version' IS DISTINCT FROM 'captured-html-print-locations-v1'
      AND rockingest_automation_allowed() AND rockingest_cycle_allowed(p.ingestion_run_id)
      AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a WHERE a.source_page_id=p.id
        AND a.artifact_type='captured-html-print-locations-v1'
        AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
        AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256')
      AND failures.attempts<3 AND (failures.last_at IS NULL OR failures.last_at<=now()-interval '5 minutes')
"""


class VisualLocationWorker:
    def __init__(self, database, store):
        self.database, self.store = database, store

    def next_runnable(self):
        with self.database.connect() as conn:
            row = conn.execute(PENDING_SQL + ' ORDER BY p.created_at,p.id LIMIT 1').fetchone()
            return str(row['id']) if row else None

    def _blob(self, digest):
        if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('invalid_source_blob_hash')
        path = self.store.root/'blobs'/'sha256'/digest[:2]/digest
        if path.is_symlink() or not path.resolve().is_relative_to(self.store.root):
            raise ValueError('invalid_source_blob_path')
        return path

    def derive(self, web):
        normalized = web['normalizedHtml']
        page = SimpleNamespace(normalized_sha256=normalized['sha256'],
            normalized_storage_path=self._blob(normalized['sha256']), relevant_assets=[
                SimpleNamespace(media_type=a['mediaType'], size_bytes=a['sizeBytes'],
                    storage_path=self._blob(a['sha256']), sha256=a['sha256'], url=a['url'], final_url=a['finalUrl'])
                for a in web.get('relevantAssets', [])])
        png, locations = render_bytes(page)
        if hashlib.sha256(png).hexdigest() != web['visualEvidence']['sha256']:
            raise ValueError('retained_render_hash_mismatch')
        return locations

    def process(self, page_id):
        with self.database.connect() as conn:
            page = conn.execute(PENDING_SQL + ' AND p.id=%s', [page_id]).fetchone()
        if not page:
            return False
        web = page['artifact']['webSnapshot']
        payload = {'imageSha256': web['visualEvidence']['sha256'],
                   'normalizedHtmlSha256': web['normalizedHtml']['sha256']}
        artifact_type = LOCATION_RECIPE
        try:
            payload['locations'] = self.derive(web)
        except (ValueError, OSError, KeyError) as error:
            artifact_type = FAILURE_RECIPE
            payload['errorCode'] = 'retained_render_hash_mismatch' if str(error) == 'retained_render_hash_mismatch' else 'source_location_render_failed'
            payload['attempt'] = page['attempts'] + 1
        with self.database.connect() as conn:
            conn.execute("""INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,
                extractor_name,extractor_version,payload) VALUES(%s,%s,%s,'captured-html-print',%s,%s)""",
                [page['ingestion_run_id'],page['id'],artifact_type,LOCATION_RECIPE,Jsonb(payload)])
        if artifact_type == FAILURE_RECIPE:
            raise RuntimeError(payload['errorCode'])
        return True

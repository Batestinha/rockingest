"""Automatic, display-only coordinates for already sealed HTML captures.

The shared workflow owns scheduling and claims. Result and failure artifacts
retain the derivation evidence. No source bytes or human decisions are rewritten.
"""
from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from .visual_evidence import LOCATION_RECIPE, render_bytes

FAILURE_RECIPE = LOCATION_RECIPE + '-failure'
from climbing_ingest_worker import workflow



class VisualLocationWorker:
    def __init__(self, database, store):
        self.database, self.store = database, store

    def next_runnable(self):
        task=workflow.peek(self.database,'rockingest-capture','background',kind='page.visual_locations')
        return task['id'] if task else None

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

    def process(self, task_id):
        with workflow.claim(self.database,'rockingest-capture','background',task_id=task_id,
                            kind='page.visual_locations',lease_seconds=600) as owned:
            if owned is None:
                return False
            with self.database.connect() as conn:
                page=conn.execute('SELECT * FROM source_pages WHERE id=%s',[owned.task['input']['sourcePageId']]).fetchone()
            web=page['artifact']['webSnapshot']
            payload={'imageSha256':web['visualEvidence']['sha256'],
                     'normalizedHtmlSha256':web['normalizedHtml']['sha256']}
            artifact_type=LOCATION_RECIPE
            try:
                payload['locations']=self.derive(web)
            except (ValueError,OSError,KeyError) as error:
                artifact_type=FAILURE_RECIPE
                payload['errorCode']='retained_render_hash_mismatch' if str(error)=='retained_render_hash_mismatch' else 'source_location_render_failed'
                payload['attempt']=owned.task['attempt']
            with self.database.connect() as conn:
                owned.require(conn)
                artifact=conn.execute("""INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,
                    extractor_name,extractor_version,payload) VALUES(%s,%s,%s,'captured-html-print',%s,%s) RETURNING id""",
                    [page['ingestion_run_id'],page['id'],artifact_type,LOCATION_RECIPE,Jsonb(payload)]).fetchone()
                if artifact_type==FAILURE_RECIPE:
                    owned.defer(conn,payload['errorCode'],state='defective',classification='defective',retry_seconds=300)
                    self.database.last_outcome='failed'
                else:
                    owned.finish(conn,{'artifactId':str(artifact['id']),**payload})
                    self.database.last_outcome='progressed'
            if artifact_type==FAILURE_RECIPE:
                raise RuntimeError(payload['errorCode'])
            return True

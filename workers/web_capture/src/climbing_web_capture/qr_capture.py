"""Finite, source-bound QR link capture through the existing URL policy."""
from __future__ import annotations

from typing import Any
from uuid import uuid4
from urllib.parse import urlsplit

from climbing_ingest_worker.map_extraction import parse_map_payload

from .fetcher import FetchError, ResponseTooLargeError, SafeHttpFetcher
from .storage import ContentAddressedStore, canonical_json_bytes
from .url_safety import UnsafeUrlError, UrlPolicy

CAPTURE_VERSION = "qr-map-capture-v1"
SHORT_HOSTS = frozenset({"maps.app.goo.gl","goo.gl","g.co"})
MAP_HOSTS = SHORT_HOSTS | frozenset({"google.com","www.google.com","maps.google.com","google.pt","www.google.pt","maps.google.pt","maps.apple.com","openstreetmap.org","www.openstreetmap.org"})
LEASE_SECONDS = 600
MAX_ATTEMPTS = 3


def capture_link(request: dict[str, Any], *, config: Any, store: ContentAddressedStore,
                 client: Any = None, resolver: Any = None) -> dict[str, Any]:
    url=request["request_json"]["requestedUrl"]
    parsed=parse_map_payload(url)
    if parsed.get("status")!="capture_required" or urlsplit(url).hostname not in SHORT_HOSTS:
        raise ValueError("QR capture only accepts recognized, decoded short map links")
    options={"resolver":resolver} if resolver is not None else {}
    policy=UrlPolicy.for_start_url(url,MAP_HOSTS,**options)
    responses=[]
    result=None
    failure=None
    try:
        with SafeHttpFetcher(policy=policy,user_agent=config.user_agent,max_response_bytes=8*1024*1024,
            max_redirects=5,minimum_request_interval_seconds=.25,connect_timeout_seconds=10,
            read_timeout_seconds=30,write_timeout_seconds=10,pool_timeout_seconds=10,client=client,
            max_fetch_seconds=300,retain_cookies=False) as fetcher:
            result=fetcher.fetch(url,response_observer=responses.append)
        if not 200<=result.status_code<300:
            failure={"code":"http_response_error","retryable":result.status_code==429 or result.status_code>=500}
    except (UnsafeUrlError,ResponseTooLargeError) as error:
        failure={"code":"unsafe_destination" if isinstance(error,UnsafeUrlError) else "response_too_large","retryable":False}
    except FetchError:
        failure={"code":"bounded_fetch_failed","retryable":True}
    body=store.put_blob(result.content) if result else None
    manifest={"schemaVersion":"rockingest-qr-capture-evidence.v1","captureVersion":CAPTURE_VERSION,
        "requestId":str(request["id"]),"attemptNumber":request["attempt_count"],"request":request["request_json"],
        "responses":responses,"redirectChain":list(result.redirect_chain) if result else [r["url"] for r in responses],
        "finalUrl":result.final_url if result else None,
        "responseSha256":body.sha256 if body else None,"responseStoragePath":str(body.storage_path) if body else None,
        "responseBytes":body.size_bytes if body else 0,"failure":failure,
        "policy":{"allowedHosts":sorted(MAP_HOSTS),"maxRedirects":5,"maxResponseBytes":8*1024*1024,"maxFetchSeconds":300,
                  "networkPolicy":"existing-public-dns-and-connected-peer-validation","browserCredentials":False,"cookies":False}}
    if len(canonical_json_bytes(manifest))>262144:
        raise ValueError("QR redirect evidence exceeds bounded manifest size")
    stored=store.put_manifest(manifest)
    return {"manifest":manifest,"manifestSha256":stored.sha256,"manifestStoragePath":str(stored.storage_path),
            "location":parse_map_payload(result.final_url) if result and not failure else None,"failure":failure}


class QrCaptureWorker:
    def __init__(self,database:Any,config:Any,store:ContentAddressedStore):
        self.database,self.config,self.store=database,config,store

    def next_runnable(self) -> str | None:
        with self.database.connect() as conn:
            with conn.transaction():
                # Append one visible failed attempt for interrupted work before
                # scheduling its finite backoff. SKIP LOCKED avoids live claims.
                expired=conn.execute("""SELECT * FROM qr_capture_requests WHERE state='running' AND lease_expires_at<=now()
                    ORDER BY lease_expires_at,id LIMIT 32 FOR UPDATE SKIP LOCKED""").fetchall()
                for row in expired:
                    conn.execute("""INSERT INTO qr_capture_attempts(request_id,attempt_number,state,capture_json,error_code)
                        VALUES(%s,%s,'failed','{"schemaVersion":"rockingest-qr-capture-evidence.v1","failure":"lease_expired"}','lease_expired')
                        ON CONFLICT(request_id,attempt_number) DO NOTHING""",[row["id"],row["attempt_count"]])
                    conn.execute("""UPDATE qr_capture_requests SET state=%s,claim_token=NULL,lease_expires_at=NULL,
                        available_at=now()+interval '60 seconds',error_code='lease_expired',updated_at=now() WHERE id=%s""",
                        ["failed" if row["attempt_count"]>=MAX_ATTEMPTS else "queued",row["id"]])
                row=conn.execute("""SELECT id FROM qr_capture_requests WHERE state='queued' AND available_at<=now()
                    AND attempt_count<3 AND rockingest_page_adjudications_complete(ingestion_run_id)
                    ORDER BY created_at,id LIMIT 1""").fetchone()
                return str(row["id"]) if row else None

    def claim(self,request_id:str) -> dict[str,Any] | None:
        with self.database.connect() as conn:
            row=conn.execute("""UPDATE qr_capture_requests SET state='running',attempt_count=attempt_count+1,
                claim_token=%s,lease_expires_at=now()+interval '600 seconds',updated_at=now()
                WHERE id=%s AND state='queued' AND available_at<=now() AND attempt_count<3
                AND rockingest_page_adjudications_complete(ingestion_run_id) RETURNING *""",[str(uuid4()),request_id]).fetchone()
            return dict(row) if row else None

    def finish(self,request:dict[str,Any],result:dict[str,Any]) -> str | None:
        from psycopg.types.json import Jsonb
        attempt_id=str(uuid4())
        with self.database.connect() as conn:
            with conn.transaction():
                current=conn.execute("""SELECT id FROM qr_capture_requests WHERE id=%s AND state='running' AND claim_token=%s
                    AND lease_expires_at>now() FOR UPDATE""",[request["id"],request["claim_token"]]).fetchone()
                if current is None:
                    raise RuntimeError("QR capture lease lost; immutable result cannot be attributed to this claim")
                manifest=result["manifest"]
                failure=result["failure"]
                # Every retained file is enumerated by the existing backup and
                # restore boundary through extraction_artifacts.storage_path.
                if manifest.get("responseStoragePath"):
                    conn.execute("""INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,storage_path,payload)
                        VALUES(%s,%s,'qr_capture_response_v1','bounded-qr-capture',%s,%s,%s)""",
                        [request["ingestion_run_id"],request["source_page_id"],CAPTURE_VERSION,manifest["responseStoragePath"],Jsonb({
                            "requestId":str(request["id"]),"attemptId":attempt_id,"sha256":manifest["responseSha256"],"byteSize":manifest["responseBytes"]})])
                artifact_id=str(uuid4())
                capture={"requestId":str(request["id"]),"attemptId":attempt_id,"manifestSha256":result["manifestSha256"],
                    "responseSha256":manifest.get("responseSha256"),"redirectChain":manifest["redirectChain"],"finalUrl":manifest.get("finalUrl")}
                items=[{"kind":"coordinate","sourceText":manifest["finalUrl"],"rawPayload":manifest["finalUrl"],
                        **result["location"],"captureEvidence":capture}] if result.get("location") else []
                payload={"schemaVersion":"qr_capture_observation_v1","sourceDocumentId":str(request["source_document_id"]),
                    "sourcePageId":str(request["source_page_id"]),"ingestionRunId":str(request["ingestion_run_id"]),
                    "originalQrArtifactId":str(request["qr_artifact_id"]),"originalQrItemIndex":request["qr_item_index"],
                    "captureRequestId":str(request["id"]),"captureAttemptId":attempt_id,"items":items,"captureEvidence":capture,
                    "failure":failure}
                conn.execute("""INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,storage_path,payload)
                    VALUES(%s,%s,%s,'qr_capture_observation_v1','bounded-qr-capture',%s,%s,%s)""",
                    [artifact_id,request["ingestion_run_id"],request["source_page_id"],CAPTURE_VERSION,result["manifestStoragePath"],Jsonb(payload)])
                conn.execute("""INSERT INTO qr_capture_attempts(id,request_id,attempt_number,state,artifact_id,capture_manifest_sha256,
                    capture_manifest_storage_path,capture_json,error_code) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [attempt_id,request["id"],request["attempt_count"],"failed" if failure else "succeeded",artifact_id,
                     result["manifestSha256"],result["manifestStoragePath"],Jsonb(manifest),failure["code"] if failure else None])
                state="succeeded" if not failure else "queued" if failure["retryable"] and request["attempt_count"]<MAX_ATTEMPTS else "failed"
                conn.execute("""UPDATE qr_capture_requests SET state=%s,result_artifact_id=%s,claim_token=NULL,lease_expires_at=NULL,
                    available_at=now()+(%s*interval '60 seconds'),error_code=%s,updated_at=now() WHERE id=%s AND claim_token=%s""",
                    [state,artifact_id if state=="succeeded" else None,request["attempt_count"],failure["code"] if failure else None,request["id"],request["claim_token"]])
                return artifact_id

    def process(self,request_id:str) -> bool:
        request=self.claim(request_id)
        if request is None:
            return False
        self.finish(request,capture_link(request,config=self.config,store=self.store))
        return True

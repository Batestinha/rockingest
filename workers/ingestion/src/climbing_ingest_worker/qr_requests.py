"""Schedule only exact decoded short links in the existing capture lane."""
from __future__ import annotations
from typing import Any


def enqueue_qr_capture_requests(db:Any,*,artifact_id:str,job:Any,source_page_id:str,payload:dict[str,Any]) -> list[str]:
    from psycopg.types.json import Jsonb
    items=payload.get("items",[])
    if not isinstance(items,list) or len(items)>64:
        raise ValueError("QR capture source item count exceeds bound")
    requests=[]
    with db.connect() as conn:
        with conn.transaction():
            for index,item in enumerate(items):
                location=item.get("location",{})
                if not item.get("decoded") or location.get("status")!="capture_required":
                    continue
                request={"schemaVersion":"rockingest-qr-capture-request.v1","sourceArtifactId":artifact_id,"itemIndex":index,
                    "sourceDocumentId":job.source_document_id,"sourcePageId":source_page_id,"ingestionRunId":job.run_id,
                    "requestedUrl":location["captureUrl"],"payloadSha256":item["payloadSha256"]}
                # The DB independently verifies exact QR decoded bytes, digest,
                # item ordinal and source/run/page binding before accepting it.
                row=conn.execute("""INSERT INTO qr_capture_requests(qr_artifact_id,qr_item_index,ingestion_run_id,source_document_id,source_page_id,request_json)
                    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(qr_artifact_id,qr_item_index) DO NOTHING RETURNING id""",
                    [artifact_id,index,job.run_id,job.source_document_id,source_page_id,Jsonb(request)]).fetchone()
                if row:
                    requests.append(str(row["id"]))
    return requests

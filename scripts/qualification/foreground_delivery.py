"""Single-pass native outbox delivery for an isolated, foreground source run."""
import hmac
from contextlib import contextmanager
import json
import os
from pathlib import Path
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from rockingest_engine import climb_assembly
from rockingest_engine.db import audit, connect
from rockingest_engine.delivery import checked_json, token, owner_deliveries_paused


@contextmanager
def producer_seals():
    credential = "Bearer "+Path(os.environ["FOREGROUND_SEAL_TOKEN_FILE"]).read_text().strip()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            if self.path!="/internal/v1/climb-seal" or "Cookie" in self.headers or not hmac.compare_digest(self.headers.get("authorization",""),credential):
                self.send_error(403)
                return
            try:
                size=int(self.headers.get("content-length","0"))
                if not 1<=size<=2048:
                    raise ValueError("invalid seal request")
                with connect() as db:
                    body=climb_assembly.proof(db,json.loads(self.rfile.read(size)))
                data=json.dumps(body).encode()
            except Exception:
                self.send_error(409,"seal unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("0.0.0.0",4100),Handler) as server:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


def deliver(version, *, climb_id=None):
    with connect() as db:
        if owner_deliveries_paused(db):
            raise RuntimeError("owner deliveries are paused")
        rows=db.execute("""SELECT * FROM climb_outbox WHERE version_id=%s
            AND state IN ('pending','waiting') AND (%s::text IS NULL OR climb_id=%s)
            ORDER BY climb_id,revision""",(version,climb_id,climb_id)).fetchall()
    result={"pending":len(rows),"posts":0,"receipts":[],"refusals":[],"reassemble":[]}
    if not rows:
        return result
    origin=os.environ["ROCKDB_APPROVED_DELIVERY_ORIGIN"]
    headers={"authorization":"Bearer "+token("ROCKDB_APPROVED_DELIVERY_TOKEN_FILE")}
    with producer_seals(), httpx.Client(timeout=25,follow_redirects=False) as client:
        for row in rows:
            key=str(row["id"])
            path=origin+"/v1/climbing/climb-deliveries/"+key+"/receipt"
            query={"payloadSha256":row["payload_sha256"]}
            try:
                lookup=client.get(path,params=query,headers=headers)
                if lookup.status_code==404:
                    climb_assembly.compiler("validate",row["payload"])
                    with connect() as db:
                        climb_assembly.proof(db,{"schemaVersion":1,"contract":"rocksuite.climb-seal.request.v1",
                            "idempotencyKey":key,"payloadSha256":row["payload_sha256"]},recent=False)
                    result["posts"]+=1
                    response=climb_assembly.send_contribution(client,origin,headers,row["payload"],row["payload_sha256"])
                    if response.is_error:
                        try:
                            detail=response.json().get("error")
                        except (ValueError, AttributeError):
                            detail=None
                        raise RuntimeError(f"owner HTTP {response.status_code} {str(detail or '')[:140]}")
                    sent=checked_json(response)
                    lookup=client.get(path,params=query,headers=headers)
                    if checked_json(lookup)!=sent:
                        raise ValueError("independent receipt lookup differs from the response")
                received=checked_json(lookup)
                with connect() as db:
                    climb_assembly.accepted(db,row,received)
                result["receipts"].append({"id":key,"payloadSha256":row["payload_sha256"],"climbId":row["climb_id"]})
            except (ValueError,RuntimeError,httpx.HTTPError) as exc:
                code=str(exc)[:180]
                if code=="climb_owner_changed":
                    # A seal just checked this immutable envelope against a new
                    # owner graph. The preceding receipt read established that
                    # the owner had not accepted it. Reassembly must use a new
                    # envelope while a lost acknowledgement always keeps its key.
                    with connect() as db:
                        moved=db.execute("""UPDATE climb_outbox SET state='superseded',error_code=%s
                            WHERE id=%s AND state IN ('pending','waiting') RETURNING climb_id""",(code,key)).fetchone()
                        if moved:
                            audit(db,None,'rocksuite.climb_delivery.superseded',key,
                                  {"code":code,"detail":str(getattr(exc,"detail",""))[:350]})
                            result["reassemble"].append(moved["climb_id"])
                result["refusals"].append({"id":key,"climbId":row["climb_id"],"code":code})
    return result

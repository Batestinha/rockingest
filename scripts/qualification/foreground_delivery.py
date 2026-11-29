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


def deliver(version, *, climb_id=None, climb_ids=None, current=None):
    if climb_id is not None and climb_ids is not None:
        raise ValueError("choose either one climb or a batch")
    selected=[climb_id] if climb_id is not None else None if climb_ids is None else sorted(climb_ids)
    with connect() as db:
        if owner_deliveries_paused(db):
            raise RuntimeError("owner deliveries are paused")
        rows=db.execute("""SELECT * FROM climb_outbox WHERE version_id=%s
            AND state IN ('pending','waiting') AND (%s::text[] IS NULL OR climb_id=ANY(%s::text[]))
            ORDER BY climb_id,revision""",(version,selected,selected)).fetchall()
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
                    if current is not None and current.get(row["climb_id"])!=str(row["assembly_id"]):
                        raise climb_assembly.EvidenceChanged("current_source_reading")
                    climb_assembly.compiler("validate",row["payload"])
                    with connect() as db:
                        climb_assembly.verify_before_post(db,row)
                    result["posts"]+=1
                    response=climb_assembly.send_contribution(client,origin,headers,row["payload"],row["payload_sha256"])
                    if response.is_error:
                        try:
                            detail=climb_assembly.refusal_code(response.json())
                        except (ValueError, AttributeError):
                            detail=None
                        if response.status_code==409 and detail in (
                                "climb_revision_conflict","SOURCE_REVISION_CONFLICT","DELIVERY_CONFLICT","climb_context_withdrawal_required"):
                            raise climb_assembly.CompilerFailure("climb_owner_changed",detail)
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
                if code in ("climb_owner_changed","climb_evidence_changed"):
                    # An acknowledgement could have arrived since the preflight
                    # lookup. Only an explicitly absent receipt permits a new key.
                    try:
                        latest=client.get(path,params=query,headers=headers)
                        if latest.is_success:
                            with connect() as db:
                                climb_assembly.accepted(db,row,checked_json(latest))
                            result["receipts"].append({"id":key,"payloadSha256":row["payload_sha256"],"climbId":row["climb_id"]})
                            continue
                        if latest.status_code!=404:
                            raise RuntimeError("climb_receipt_lookup_pending")
                    except (ValueError,RuntimeError,httpx.HTTPError) as error:
                        result["refusals"].append({"id":key,"climbId":row["climb_id"],"code":str(error)[:180]})
                        continue
                    with connect() as db:
                        moved=db.execute("""UPDATE climb_outbox SET state='superseded',error_code=%s
                            WHERE id=%s AND state IN ('pending','waiting') RETURNING climb_id""",(code,key)).fetchone()
                        if moved:
                            audit(db,None,'rocksuite.climb_delivery.superseded',key,
                                  {"code":code,"detail":str(getattr(exc,"check",getattr(exc,"detail","")))[:350]})
                            result["reassemble"].append(moved["climb_id"])
                result["refusals"].append({"id":key,"climbId":row["climb_id"],"code":code})
    return result


def reconcile_deliveries(source, version, result, rebuild):
    """Reassemble only explicitly unacknowledged deliveries against fresh owner state."""
    changed=set(result.pop("reassemble"))
    replaced={e["climbId"]:e["id"] for e in result["refusals"] if e["climbId"] in changed}
    result["rebuilt"]=[]
    result["refusals"]=[e for e in result["refusals"] if e["climbId"] not in changed]
    # One owner change can invalidate dozens of sibling payloads. Compile all
    # newly refused climbs against one fresh source graph. Only a climb that
    # collides again needs its own final read immediately before its next POST.
    batches=[changed] if changed else []
    for attempt in range(2):
        collided=set()
        for group in batches:
            owner=climb_assembly.snapshot(source)
            holds=rebuild(owner, group)
            eligible={h["climbId"]:h["assemblyId"] for h in holds if not h["errors"]}
            for h in holds:
                if h["errors"]:
                    result["refusals"].append({"climbId":h["climbId"],"code":",".join(h["errors"])})
            for climb in group-{h["climbId"] for h in holds}:
                result["refusals"].append({"climbId":climb,"code":"reassembly_did_not_seal"})
            if not eligible:
                continue
            sent=deliver(version,climb_ids=eligible,current=eligible)
            result["posts"]+=sent["posts"]
            result["receipts"].extend(sent["receipts"])
            retry=set(sent["reassemble"])
            existing={v["id"] for v in owner["imports"]}
            refused={v["climbId"] for v in sent["refusals"]}
            for climb in eligible:
                receipts=[v["id"] for v in sent["receipts"] if v["climbId"]==climb]
                result["rebuilt"].append({"climbId":climb,"supersededDeliveryId":replaced[climb],
                                          "acceptedDeliveryIds":receipts})
                if not receipts and climb not in existing|refused|retry:
                    result["refusals"].append({"climbId":climb,"code":"reassembly_did_not_seal"})
            for refusal in sent["refusals"]:
                if refusal["climbId"] in retry:
                    replaced[refusal["climbId"]]=refusal["id"]
                if attempt==1 or refusal["climbId"] not in retry:
                    result["refusals"].append(refusal)
            collided.update(retry)
        batches=[{climb} for climb in sorted(collided)]
    return result

"""Single-pass native outbox delivery for an isolated, foreground source run."""
from collections import Counter
import hmac
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from rockingest_engine import climb_assembly, owner_delivery_refusal
from rockingest_engine.db import audit, connect
from rockingest_engine.delivery import checked_json, token, owner_deliveries_paused


RECEIPT_PAGE_SIZE = 8
RECEIPT_MISMATCH = 'climb_receipt_mismatch'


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


def owner_basis(owner, refusal):
    """Only changes to the climb, its records, or their sharing heads justify another attempt."""
    ids=set(refusal.get("recordIds",[]))
    if not ids:
        return None
    records=sorted((s["record"]["id"],s["record"]["revision"]) for s in owner["records"] if s["record"]["id"] in ids)
    boundaries=sorted((r["id"],r["revision"]) for r in owner.get("boundaryRecords",[]) if r["id"] in ids)
    heads=sorted((h["climb_id"],h["revision_id"]) for h in owner["heads"]
                 if h["climb_id"] in ids or ids.intersection(h["context_ids"]))
    aliases=sorted(pair for pair in owner.get("aliases",[]) if ids.intersection(pair))
    return climb_assembly.wire_digest([records,boundaries,heads,aliases])


def deliver(version, *, climb_id=None, climb_ids=None, current=None, receipt_heads=None):
    if climb_id is not None and climb_ids is not None:
        raise ValueError("choose either one climb or a batch")
    selected=[climb_id] if climb_id is not None else None if climb_ids is None else sorted(climb_ids)
    with connect() as db:
        if owner_deliveries_paused(db):
            raise RuntimeError("owner deliveries are paused")
        rows=db.execute("""SELECT * FROM climb_outbox WHERE version_id=%s
            AND state IN ('pending','waiting') AND (%s::text[] IS NULL OR climb_id=ANY(%s::text[]))
            ORDER BY climb_id,revision""",(version,selected,selected)).fetchall()
    if receipt_heads is not None:
        rows=[row for row in rows if str(receipt_heads.get(row["climb_id"]))==row["payload"]["revisionId"]]
    group_size = Counter(row["climb_id"] for row in rows)
    result={"pending":len(rows),"posts":0,"receipts":[],"refusals":[],"reassemble":[]}
    if not rows:
        return result
    origin=os.environ["ROCKDB_APPROVED_DELIVERY_ORIGIN"]
    headers={"authorization":"Bearer "+token("ROCKDB_APPROVED_DELIVERY_TOKEN_FILE")}
    timeout = 8 if receipt_heads is not None else 25
    with (nullcontext() if receipt_heads is not None else producer_seals()), httpx.Client(timeout=timeout,follow_redirects=False) as client:
        for row in rows:
            key=str(row["id"])
            path=origin+"/v1/climbing/climb-deliveries/"+key+"/receipt"
            query={"payloadSha256":row["payload_sha256"]}
            owner_witness=None
            try:
                if climb_assembly.wire_digest(row["payload"])!=row["payload_sha256"]:
                    raise ValueError("climb_payload_digest_mismatch")
                lookup=client.get(path,params=query,headers=headers)
                if lookup.status_code==404:
                    if row.get("error_code")==owner_delivery_refusal.RULE_RECEIPT_PENDING:
                        if receipt_heads is not None:
                            raise RuntimeError("climb_receipt_lookup_pending")
                        with connect() as db:
                            witness=owner_delivery_refusal.retained(db,row["id"])
                            if not witness or not owner_delivery_refusal.settle_rule(db,row,witness):
                                raise RuntimeError("owner_rule_refusal_receipt_pending")
                            is_documentary=witness['reason']==owner_delivery_refusal.DOCUMENTARY_DISABLED and owner_delivery_refusal.documentary_payload(row)
                            if is_documentary:
                                from rockingest_engine.owner_documentary_recovery import admit
                                admit(db,row)
                        refusal={"id":key,"climbId":row["climb_id"],"code":"owner HTTP 422 "+witness["reason"],"ownerRefusal":witness}
                        if is_documentary:refusal["retryOn"]="owner_capability_change"
                        result["refusals"].append(refusal)
                        continue
                    if row.get("error_code")==owner_delivery_refusal.DOCUMENTARY_HELD:
                        with connect() as db:
                            witness=owner_delivery_refusal.verified_documentary_hold(db,row)
                        if witness is None or receipt_heads is not None:
                            raise RuntimeError('climb_receipt_lookup_pending' if receipt_heads is not None else 'owner_documentary_hold_unbound')
                        from rockingest_engine.reader_delivery_capabilities import documentary_state
                        state=documentary_state(client,origin,headers)
                        if state!='enabled':
                            result["refusals"].append({"id":key,"climbId":row["climb_id"],
                                "code":"owner HTTP 422 "+witness["reason"],"ownerRefusal":witness,
                                "retryOn":"owner_capability_change","capabilityStatus":state})
                            continue
                    if row.get("error_code")==RECEIPT_MISMATCH:
                        raise ValueError(RECEIPT_MISMATCH)
                    if receipt_heads is not None:
                        raise RuntimeError("climb_receipt_lookup_pending")
                    if group_size[row["climb_id"]]>1:
                        raise ValueError("climb_receipt_identity_ambiguous")
                    if current is not None and current.get(row["climb_id"])!=str(row["assembly_id"]):
                        raise climb_assembly.EvidenceChanged("current_source_reading")
                    climb_assembly.compiler("validate",row["payload"])
                    with connect() as db:
                        climb_assembly.verify_before_post(db,row)
                    result["posts"]+=1
                    response=climb_assembly.send_contribution(client,origin,headers,row["payload"],row["payload_sha256"])
                    if response.is_error:
                        if response.status_code in (408,425,429,500,502,503,504):
                            response.raise_for_status()
                        body=owner_delivery_refusal.response_body(response,limit=65536)
                        detail=owner_delivery_refusal.machine_code(climb_assembly.refusal_code(body))
                        if response.status_code==409 and detail in (
                                "climb_revision_conflict","SOURCE_REVISION_CONFLICT","DELIVERY_CONFLICT","climb_context_withdrawal_required"):
                            raise climb_assembly.CompilerFailure("climb_owner_changed",json.dumps({"error":detail},sort_keys=True))
                        rule_witness=owner_delivery_refusal.rule(response.status_code,body,row)
                        if rule_witness:
                            # Reconcile a concurrent/lost receipt before retiring
                            # this particular immutable seal; a failed lookup is
                            # not permission to repeat the POST.
                            try:
                                latest=client.get(path,params=query,headers=headers)
                                if latest.is_success:
                                    with connect() as db:
                                        climb_assembly.accepted(db,row,checked_json(latest))
                                    result["receipts"].append({"id":key,"payloadSha256":row["payload_sha256"],"climbId":row["climb_id"]})
                                    continue
                            except (ValueError,RuntimeError,httpx.HTTPError):
                                latest=None
                            with connect() as db:
                                moved=(owner_delivery_refusal.settle_rule(db,row,rule_witness)
                                       if latest is not None and latest.status_code==404 else
                                       owner_delivery_refusal.retain_pending_rule(db,row,rule_witness))
                                is_documentary=(rule_witness['reason']==owner_delivery_refusal.DOCUMENTARY_DISABLED and
                                               owner_delivery_refusal.documentary_payload(row))
                                if moved and is_documentary:
                                    from rockingest_engine.owner_documentary_recovery import admit
                                    admit(db,row)
                            refusal={"id":key,"climbId":row["climb_id"],"code":"owner HTTP 422 "+rule_witness["reason"]}
                            if moved:
                                refusal["ownerRefusal"]=rule_witness
                                if is_documentary:refusal["retryOn"]="owner_capability_change"
                            else:refusal["ownerRefusalStatus"]="sealed_refusal_not_retained"
                            if latest is None or latest.status_code!=404:
                                refusal["retryOn"]="receipt_recovery_only" if not refusal.get("retryOn") else refusal["retryOn"]
                            result["refusals"].append(refusal)
                            continue
                        owner_witness=owner_delivery_refusal.approach(response.status_code,
                            owner_delivery_refusal.response_body(response),row)
                        raise RuntimeError(f"owner HTTP {response.status_code} {detail or ''}")
                    sent=checked_json(response)
                    lookup=client.get(path,params=query,headers=headers)
                    if checked_json(lookup)!=sent:
                        raise ValueError("independent receipt lookup differs from the response")
                received=checked_json(lookup)
                with connect() as db:
                    if receipt_heads is not None and not db.execute(
                            """SELECT id FROM climb_outbox WHERE id=%s AND payload_sha256=%s
                               AND state IN ('pending','waiting') FOR UPDATE SKIP LOCKED""",
                            (row["id"],row["payload_sha256"])).fetchone():
                        continue
                    climb_assembly.accepted(db,row,received)
                result["receipts"].append({"id":key,"payloadSha256":row["payload_sha256"],"climbId":row["climb_id"]})
            except (ValueError,RuntimeError,httpx.HTTPError) as exc:
                code=str(exc)[:180]
                refusal={"id":key,"climbId":row["climb_id"],"code":code}
                if owner_witness:
                    with connect() as db:
                        if owner_delivery_refusal.retain(db,row,owner_witness):
                            refusal["ownerRefusal"]=owner_witness
                        else:
                            refusal["ownerRefusalStatus"]="sealed_refusal_not_retained"
                if code==RECEIPT_MISMATCH:
                    with connect() as db:
                        db.execute("""UPDATE climb_outbox SET error_code=%s WHERE id=%s AND payload_sha256=%s
                            AND state IN ('pending','waiting') AND error_code IS DISTINCT FROM %s""",
                            (code,row["id"],row["payload_sha256"],code))
                if isinstance(exc,httpx.TransportError) or (isinstance(exc,httpx.HTTPStatusError) and
                        exc.response.status_code in (408,425,429,500,502,503,504)) or code in ("delivery_service_unavailable","climb_receipt_lookup_pending"):
                    refusal["retryOn"]="service_recovery"
                    if isinstance(exc,httpx.ConnectError):
                        refusal["disconnectedPeer"]="ROCKDB_APPROVED_DELIVERY_ORIGIN"
                if code in ("climb_owner_changed","climb_evidence_changed"):
                    refusal.update(detail=str(getattr(exc,"check",getattr(exc,"detail","")))[:2048],
                                   payloadSha256=row["payload_sha256"],recordIds=sorted({r["id"] for r in row["payload"]["records"]}))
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
                result["refusals"].append(refusal)
    return result


def recover_website_receipts(version, section, continuation=None):
    """Check one page of sealed sends in the current inventory, without posting."""
    cursor = continuation or {}
    with connect() as db:
        rows = db.execute("""SELECT u.id inventory_id,page.climb_id,page.revision_id
            FROM source_import_sections s JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id
            LEFT JOIN LATERAL (
                SELECT o.climb_id,CASE WHEN count(*)=1 THEN min(o.payload->>'revisionId') END revision_id
                FROM climb_outbox o JOIN climb_assemblies a
                  ON a.id=o.assembly_id AND a.version_id=o.version_id AND a.climb_id=o.climb_id
                WHERE o.version_id=s.version_id AND o.state IN ('pending','waiting')
                  AND o.source_id=%s AND o.payload->>'sourceSha256'=%s
                  AND (u.id::text IS DISTINCT FROM %s OR o.climb_id COLLATE "C">%s)
                  AND EXISTS(SELECT 1 FROM jsonb_array_elements(u.input->'entries') entry
                      WHERE lower(entry->>'subjectId')=a.subject_id::text)
                GROUP BY o.climb_id ORDER BY o.climb_id COLLATE "C" LIMIT %s
            ) page ON true
            WHERE s.version_id=%s AND s.section=%s AND u.kind='source_entry_inventory'
              AND u.input->>'section'=s.section
            ORDER BY page.climb_id COLLATE "C" """,
            (version['source_id'],version['sha256'],cursor.get('inventoryId'),cursor.get('afterClimbId',''),
             RECEIPT_PAGE_SIZE+1,version['id'],section)).fetchall()
    rows = [row for row in rows if row['climb_id'] is not None]
    page = rows[:RECEIPT_PAGE_SIZE]
    heads = {row['climb_id']:row['revision_id'] for row in page if row['revision_id']}
    result = {'receipts':[],'refusals':[{'climbId':row['climb_id'],'code':'climb_receipt_identity_ambiguous'}
                                       for row in page if not row['revision_id']]}
    if heads:
        outcome = deliver(version['id'],climb_ids=heads,receipt_heads=heads)
        result['receipts'] = outcome['receipts']
        # A definitive 404 leaves the sealed body eligible for normal delivery,
        # subject to its usual current-evidence checks.
        result['refusals'].extend(item for item in outcome['refusals'] if item['code']!='climb_receipt_lookup_pending')
    if len(rows)>len(page):
        result['continuation'] = {'inventoryId':str(page[-1]['inventory_id']),'afterClimbId':page[-1]['climb_id']}
    return result



def reconcile_deliveries(source, version, result, rebuild):
    """Reassemble only explicitly unacknowledged deliveries against fresh owner state."""
    changed=set(result.pop("reassemble"))
    replaced={e["climbId"]:e for e in result["refusals"] if e["climbId"] in changed}
    result["rebuilt"]=[]
    result["refusals"]=[e for e in result["refusals"] if e["climbId"] not in changed]
    # One owner change can invalidate dozens of sibling payloads. Compile all
    # newly refused climbs against one fresh source graph. Only a climb that
    # collides again needs its own final read immediately before its next POST.
    batches=[changed] if changed else []
    # A fresh batch, then individual collisions. Even under a continuously
    # changing owner each climb has a finite foreground budget.
    for attempt in range(3):
        collided=set()
        for group in batches:
            owner=climb_assembly.snapshot(source)
            group=set(group)
            bases={climb:owner_basis(owner,replaced[climb]) for climb in group}
            for climb in sorted(group):
                basis=bases[climb]
                if basis and basis==replaced[climb].get("lastAttemptBasis"):
                    result["refusals"].append(replaced[climb])
                    group.remove(climb)
            if not group:
                continue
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
                result["rebuilt"].append({"climbId":climb,"supersededDeliveryId":replaced[climb]["id"],
                                          "previousRefusal":replaced[climb],"ownerBasis":bases[climb],
                                          "acceptedDeliveryIds":receipts})
                if not receipts and climb not in existing|refused|retry:
                    result["refusals"].append({"climbId":climb,"code":"reassembly_did_not_seal"})
            for refusal in sent["refusals"]:
                if refusal["climbId"] in retry:
                    refusal["lastAttemptBasis"]=bases[refusal["climbId"]]
                    replaced[refusal["climbId"]]=refusal
                if attempt==2 or refusal["climbId"] not in retry:
                    result["refusals"].append(refusal)
            collided.update(retry)
        batches=[{climb} for climb in sorted(collided)]
        if not batches:
            break
    return result

"""Check the real Platform grant and Rockingest decision, seal and workspace for an isolated import."""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx

from rockingest_engine import place_positions, review, reviewed_contract, system_submitter, views
from rockingest_engine.db import connect


def check(version, revoked):
    with connect() as db:
        if db.execute("SELECT current_setting('rockingest.qualification',true) AS mode").fetchone()["mode"] != "foreground":
            raise ValueError("requires the isolated qualification database")
        records = db.execute("""SELECT * FROM deliveries WHERE version_id=%s
            AND payload->>'schemaVersion'='3' ORDER BY id""",(version,)).fetchall()
        if not records:
            raise ValueError("expected actual automatic approvals for this source")
        if revoked:
            record, = (r for r in records if str(r["authorization_id"]) == revoked)
            try:
                review.proof(db, request(record))
            except RuntimeError as exc:
                if str(exc) == "platform_system_submitter_refused_403":
                    return {"revokedGrantRejectedByProducerSeal":True,"authorizationId":revoked}
                raise
            raise AssertionError("revoked grant still sealed")

        principal = system_submitter.principal()
        fact_count = 0
        for record in records:
            packet = record["payload"]
            seal = review.proof(db, request(record))
            reviewed_contract.validate_schema("rockingest.approval-seal.v3",seal)
            assert seal["approvingPrincipalId"] == principal and "approvingUserId" not in seal
            assert packet["submittedByPrincipalId"] == principal and "submittedByUserId" not in packet
            assert all(f["approval"]["actorPrincipalId"] == principal and "actorUserId" not in f["approval"] for f in packet["facts"])
            fact_count += seal["factCount"]
        source = packet["sourceId"]
        workspace = views.workspace(db, source, version, summary=True)
        approvals = [f for s in workspace["subjects"] for f in s["facts"] if f["approval"]]
        assert approvals and all(f["approval"]["actorPrincipalId"] == principal and f["reviewerUserId"] is None
                                 and f["approval"]["kind"] == "system_derivation" for f in approvals)

    packet = records[0]["payload"]
    grant = str(records[0]["authorization_id"])
    sha = records[0]["payload_sha256"]
    same = system_submitter.authorize(packet,sha)
    assert same == grant
    base = os.environ["ROCKINGEST_SYSTEM_SUBMITTER_ORIGIN"] + system_submitter.PATH
    credential = Path(os.environ["ROCKINGEST_SYSTEM_SUBMITTER_TOKEN_FILE"]).read_text().strip()
    headers = {"authorization":"Bearer "+credential}
    body = {"principalId":principal, "requestId":packet["idempotencyKey"],"sourceId":source,
            "versionId":version,"originalSha256":packet["sourceSha256"],"payloadSha256":sha}
    with httpx.Client(verify=os.environ["ROCKINGEST_SYSTEM_SUBMITTER_CA_FILE"], timeout=5, trust_env=False) as client:
        statuses = {
            "cookieWithCredential":client.get(base,headers={**headers,"Cookie":"session=qualification"}).status_code,
            "otherCredential":client.get(base,headers={"authorization":"Bearer "+"x"*43}).status_code,
            "changedPayload":client.post(base+"/authorizations",headers=headers,json={**body,"payloadSha256":"0"*64}).status_code,
            "differentSource":client.post(base+"/verify",headers=headers,json={**body,"authorizationId":grant,"sourceId":str(uuid4())}).status_code,
            "differentPrincipal":client.post(base+"/verify",headers=headers,json={**body,"authorizationId":grant,"principalId":str(uuid4())}).status_code,
        }
    assert statuses == {"cookieWithCredential":401,"otherCredential":401,"changedPayload":409,"differentSource":403,"differentPrincipal":403}
    return {"principalId":principal, "sealedBatches":len(records), "sealedFacts":fact_count,
            "workspaceSampleApprovals":len(approvals),"humanReviewerOnSample":False,
            "reissuedSameGrant":same==grant,"refusals":statuses,"sampleAuthorizationId":grant}


def request(row):
    return {"idempotencyKey":str(row["id"]),"payloadSha256":row["payload_sha256"],
            "authorizationId":str(row["authorization_id"]),"schemaVersion":3,"contract":"rockingest.approval-seal.request.v3"}


def replay_after_rollback(version, active_grant):
    """A real grant survives a rolled-back producer transaction. Repeat with reversed inputs."""
    expected = None
    for reverse in (False, True):
        with connect() as db:
            if db.execute("SELECT current_setting('rockingest.qualification',true) AS mode").fetchone()["mode"] != "foreground":
                raise ValueError("requires the isolated qualification database")
            source = db.execute("SELECT * FROM versions WHERE id=%s",(version,)).fetchone()
            delivery = db.execute("SELECT * FROM deliveries WHERE version_id=%s AND authorization_id=%s",(version,active_grant)).fetchone()
            review.proof(db,request(delivery))
            facts = db.execute("""SELECT f.* FROM facts f JOIN decisions d ON d.fact_id=f.id
                WHERE d.request_id=%s AND NOT f.superseded ORDER BY f.id LIMIT 2""",(delivery["id"],)).fetchall()
            assert len(facts)==2
            identifier = place_positions.deliver(db,source,list(reversed(facts)) if reverse else facts,
                                                "isolated rollback and retry check",request_assembly=False)
            row = db.execute("SELECT * FROM deliveries WHERE id=%s",(identifier,)).fetchone()
            seal = review.proof(db,request(row))
            reviewed_contract.validate_schema("rockingest.approval-seal.v3",seal)
            binding = (identifier,str(row["authorization_id"]),row["payload_sha256"])
            if expected is not None:
                assert binding == expected
            expected=binding
            db.rollback()
    return {"sameGrantAfterRollbackAndReversedInput":True,"facts":2,"grantId":expected[1]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version",type=lambda value:str(UUID(value)),required=True)
    parser.add_argument("--revoked",type=lambda value:str(UUID(value)))
    parser.add_argument("--test-replay-with",type=lambda value:str(UUID(value)))
    args = parser.parse_args()
    print(json.dumps(replay_after_rollback(args.version,args.test_replay_with) if args.test_replay_with
                     else check(args.version,args.revoked)))

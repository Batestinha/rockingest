"""Classify Rockexplorer's published imports using current source-bound absence receipts."""
from uuid import UUID

from .db import digest


def verified_omissions(db, snapshot, version_id, original):
    records = {state["record"]["id"]: state["record"] for state in snapshot.get("records", ())}
    pending = [records[item["id"]] for item in snapshot["imports"] if not item["complete"] and item["id"] in records]
    if not pending:
        return {}
    published = {(route["climbId"], publication["photoSha256"]) for record in records.values()
                 for asset in record.get("media", ()) if (publication := asset.get("publication"))
                 for route in publication["routes"] if route["labelDrawn"] and route["climbId"] in publication["expectedClimbIds"]}
    candidates = {}
    for record in pending:
        details = record.get("climb") or {}
        omissions = details.get("omissions", ())
        if details.get("processing") or len(omissions) != 1:
            continue
        omission, = omissions
        if (omission.get("sourceDocumentId") != str(version_id) or omission.get("sourceSha256") != original
                or not omission.get("reason") or not omission.get("assessmentId")):
            continue
        try:
            assessment = UUID(str(omission["assessmentId"]))
        except ValueError:
            continue
        element = omission["element"]
        drawings = details.get("drawings", ())
        if element == "name" and not record.get("name") and drawings:
            evidenced = all((record["id"], drawing["photoSha256"]) in published for drawing in drawings)
        elif element == "line" and not drawings and (parent := records.get(record.get("variantOfId"))):
            photos = {m["sha256"] for m in record.get("media", ()) if
                      (m.get("preparation") or {}).get("sourceDocumentId") == str(version_id)}
            evidenced = (parent.get("parentId") == record.get("parentId") and
                         bool(photos & {m["sha256"] for m in parent.get("media", ())}))
        else:
            continue
        if evidenced:
            candidates[(record["id"], assessment)] = omission
    if not candidates:
        return {}
    rows = db.execute("""SELECT id,input->'climb'->>'id' AS climb_id,receipt->'assessments' AS findings
        FROM units WHERE id=ANY(%s::uuid[]) AND version_id=%s AND kind='climb_verify_absence'
        AND receipt->>'absenceVerified'='true' AND receipt->>'originalSha256'=%s""",
        ([key[1] for key in candidates], version_id, original))
    verified = {}
    for row in rows:
        item = candidates.get((row["climb_id"], row["id"]))
        if item and any(f.get("status") == "ABSENT" and f.get("element") == item["element"] and
                        f.get("reason") == item["reason"] for f in row["findings"] or ()):
            verified[row["climb_id"]] = item
    return verified


def observation(db, version, owner):
    if (not version.get("id") or not version.get("sha256") or "records" not in owner
            or owner.get("sourceId") != str(version["source_id"])):
        return None
    imports = sorted(owner["imports"], key=lambda v: v["id"])
    records = sorted((s["record"] for s in owner["records"]), key=lambda r: r["id"])
    if not {v["id"] for v in imports} <= {r["id"] for r in records}:
        return None
    publications = {}
    originals={}
    for r in records:
        for m in r.get('media',()):
            if (m.get('imageView') or {}).get('role')=='CLEANED':
                originals.setdefault(m['sha256'],set()).add(m['imageView'].get('originalSha256'))
    drawn={r['id']:{sha for d in r['climb'].get('drawings',()) for sha in originals.get(d.get('photoSha256'),{None})}
           for r in records if r.get('climb')}
    for record in records:
        for item in record.get("media",()):
            info = item.get("publication")
            if not info or not item.get("versionId") or not item.get("sha256"):
                continue
            for route in info["routes"]:
                if route["labelDrawn"] and route["climbId"] in info["expectedClimbIds"]:
                    publications.setdefault(route["climbId"],set()).add((item["versionId"],item["sha256"]))
                    drawn.setdefault(route["climbId"],set()).update(originals.get(info.get("photoSha256"),{None}))
    result = {"sourceVersion": str(version["id"]), "sourceSha256": version["sha256"],
            "ownerContentSha256": digest({"sourceId": owner["sourceId"], "imports": imports, "records": records}),
            "publishedDrawings":{cid:sorted(drawings) for cid,drawings in publications.items()},
            "drawnSourcePhotos":{cid:sorted(values,key=lambda v:v or '') for cid,values in drawn.items()},
            "verifiedOmissions": verified_omissions(db, owner, version["id"], version["sha256"])}
    if version.get('media_type')=='application/zip':
        from .documentary_publication import owner_heads
        result['documentaryHeads'] = owner_heads(owner)
    return result

"""Carry each numbered entry and its distinct gallery placements through assembly."""
from rockingest_engine import source_appearances
from rockingest_engine.db import digest
from numbered_web_photo import verified_number


def inventory_rows(readings, primary):
    rows=[]
    for entry in [*readings["tableClimbs"],*readings["legendOnlyReadings"]]:
        listings=entry.get("table") or entry["legends"]
        locator=next((v["citation"] for v in listings if v["citation"]["sourceUrl"]==primary),listings[0]["citation"])
        views={}
        for ref in entry["legends"]:
            key=ref["slot"],ref["label"]
            if key not in views or ref["citation"]["sourceUrl"]==primary:
                views[key]={"slot":key[0],"number":key[1],"quote":ref["quote"],
                            "source":ref["citation"],"trace":"awaiting_reader"}
        rows.append({"place":entry["place"],"number":entry["label"],"name":entry["name"],"source":locator,
                     "overviewCitations":[r["citation"] for r in entry.get("overview",[])],
                     **({"assemblyErrors":[entry["identityHold"]],"sourceRowKey":digest(locator)} if entry.get("identityHold") else {}),
                     "appearances":[views[k] for k in sorted(views)]})
    return rows


def record_traces(db, version, rows, plates, bindings, subjects):
    for row in rows:
        key=(row["place"],row["number"],row["name"])
        row["subjectId"]=subjects.get(key)
        if not row["subjectId"] and not row.get("assemblyErrors"):
            row["assemblyErrors"]=["source_row_identity_unverified"]
        for view in row["appearances"]:
            slot,number=view["slot"],view["number"]
            photo=plates.get(slot,{}).get("reading",{})
            geometry=bindings.get((row["subjectId"],slot,number))
            issues=[issue for issue in photo.get("sourceHolds",[]) if issue.get("label")==number]
            roster=photo.get("visibleRoster")
            visible=any(m.get("label")==number and verified_number(m) for m in photo.get("marks",[]))
            sibling=next((other for other in row["appearances"] if other["slot"]!=slot and
                          (peer:=plates.get(other["slot"],{}).get("reading",{})).get("caption")==photo.get("caption") and
                          peer.get("originalSha256")!=photo.get("originalSha256") and
                          any(m.get("label")==other["number"] and verified_number(m) for m in peer.get("marks",[]))),None)
            image=plates.get(slot,{}).get("original",{}).get("image")
            if (not geometry and not visible and roster and number not in roster["labels"] and sibling and image and
                    roster["originalSha256"]==photo["originalSha256"] and row["subjectId"]):
                evidence={**roster,"number":number,"receiverOriginalSha256":image,"otherOriginal":plates[sibling["slot"]]["reading"]["originalSha256"],
                          "otherNumber":sibling["number"],"citation":view["source"],"subjectId":row["subjectId"]}
                proof=source_appearances.absent(db,version,digest([key,slot,number]),evidence)
                view.update(visibility="absent",visibilityRequirementId=proof,visibilityEvidence=evidence,
                            trace="absent",originalSha256=photo["originalSha256"],issues=[])
                continue
            if not geometry and not issues:
                reason=("source_photo_missing" if not photo else "source_row_unbound" if not row["subjectId"]
                        else "numbered_trace_unbound")
                issues=[{"code":reason}]
            basis={"originalSha256":photo.get("originalSha256"),"source":view["source"],"slot":slot,
                   "subjectId":row["subjectId"],"number":number,"reader":photo.get("detectorRecipe")}
            proof=source_appearances.trace(db,version,digest([key,slot,number]),basis,geometry,issues)
            view.update(originalSha256=basis["originalSha256"],trace="verified" if geometry else "blocked",
                        visibility="visible" if geometry or visible else "unresolved",
                        traceRequirementId=proof,issues=issues)
            if visible and not geometry and any(issue.get("originalSha256")==basis["originalSha256"] and
                    issue.get("code")=="ambiguous_junction" and issue.get("point") for issue in issues):
                view["extent"]="partial"


def record_preparations(rows, preparations):
    ready={p["slot"]:p for p in preparations.get("prepared",[])}
    held={p["slot"]:p for p in preparations.get("held",[])}
    for row in rows:
        for view in row["appearances"]:
            slot=view["slot"]
            if slot in ready:
                view["cleanPhoto"]={"verificationId":ready[slot]["verificationId"],"assetId":ready[slot]["cleanedAsset"]}
            elif slot in held:
                view["photoHold"]={"reason":held[slot]["reason"],"inputSha256":held[slot]["basis"]}

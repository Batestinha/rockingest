"""Carry each numbered entry and its distinct gallery placements through assembly."""
from rockingest_engine import source_appearances
from rockingest_engine.db import digest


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
            if not geometry and not issues:
                reason=("source_photo_missing" if not photo else "source_row_unbound" if not row["subjectId"]
                        else "numbered_trace_unbound")
                issues=[{"code":reason}]
            basis={"originalSha256":photo.get("originalSha256"),"source":view["source"],"slot":slot,
                   "subjectId":row["subjectId"],"number":number,"reader":photo.get("detectorRecipe")}
            proof=source_appearances.trace(db,version,digest([key,slot,number]),basis,geometry,issues)
            view.update(originalSha256=basis["originalSha256"],trace="verified" if geometry else "blocked",
                        traceRequirementId=proof,issues=issues)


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

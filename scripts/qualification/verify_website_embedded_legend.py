"""Independent source, identity and native-line controls for the embedded-key qualification."""
import hashlib
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image

from verify_website_caption_faces import sealed

REFERENCE="e6c88e7e54fcbc23b48f35dc86f75a844d54a457957008f686167de658540db4"
PIGMENT="39f929171e4a5ab7c7192384aa7b115778af54ae520fd1c63de562f9824b7bbc"



def reference():
    return sealed(Path(__file__).with_name("gold")/"cabo-espinhaco-embedded-legend-v1.json",REFERENCE)


def controls(html, *, continuous=False):
    ref=reference()
    specs=[]
    def table(number):
        matching={(r["fields"]["Route Name"],r["fields"]["Grade"]) for doc in html["pages"]
                  if doc["url"].endswith("/sectores/espinhaco") for t in doc["tables"] for r in t["rows"]
                  if r["fields"].get("Sub Sector")=="Espinhaço" and r["fields"].get("#")==number}
        if len(matching)!=1:
            raise ValueError("Frozen publisher rows disagree on the route name or grade")
        return next(iter(matching))
    for number,views in ref["contemporary"].items():
        name,grade=table(number)
        common=dict(place="Espinhaço",number=number,name=name,tableGrade=grade)
        for slot,v in views.items():
            if slot=="variant":
                continue
            specs.append({**common,**v,"number":number,"localNumber":v["number"],"slot":int(slot),
                          "originalSha256":ref["originals"][slot]})
        historic,=[v for v in ref["legend"] if v["catalogueNumber"]==number]
        measurement=ref["routeMeasurements"][historic["number"]]
        specs.append({**common,**measurement,"localNumber":historic["number"],"slot":43,"originalSha256":ref["originals"]["43"]})
    if continuous:
        updated=sealed(Path(__file__).with_name("gold")/"cabo-espinhaco-continuous-pigment-v2.json",PIGMENT)
        if updated["baseSha256"]!=REFERENCE or updated["tolerancePixels"]!=9:
            raise ValueError("Revised pigment trace belongs to another edition or tolerance")
        for spec in specs:
            plate=updated["plates"].get(str(spec["slot"]))
            if plate and spec["number"]==updated["catalogueNumber"]:
                if plate["originalSha256"]!=spec["originalSha256"] or plate["localNumber"]!=spec["localNumber"]:
                    raise ValueError("Wrong original or route in the continuous pigment trace")
                spec.update(points=plate["points"],extent=plate["extent"],comparisonReference=PIGMENT)
    from verify_website_main_face import REFERENCE as prior
    old=sealed(Path(__file__).with_name("gold")/"cabo-espinhaco-main-face-traverses-v1.json",prior)
    for plate in old["plates"]:
        for n in ("26","27"):
            name,grade=table(n)
            path,=plate["routes"][n]["segments"]
            specs.append(dict(place="Espinhaço",number=n,localNumber=n,slot=plate["slot"],name=name,tableGrade=grade,
                         originalSha256=plate["originalSha256"],points=(np.array(path)*1000/old["measurementWidth"]).tolist(),
                         comparisonReference=prior))
    return specs


def measured_paths(spec, raw):
    if spec.get("extent")=="partial":
        return []
    if "points" in spec:
        return [spec["points"]]
    # The six belays and both paths between the fourth and fifth were frozen
    # before the reader was written. Follow the pigment without using producer points.
    from trace_reference_lines import to_lab,trace_route
    with Image.open(io.BytesIO(raw)) as im:
        rgb=np.array(im.convert("RGB").resize((2000,round(im.height*2000/im.width)),Image.Resampling.LANCZOS))
    lab=to_lab(rgb);lines=[]
    for option in spec["fifthPitchOptions"]:
        points=spec["stations"][:4]+option+spec["stations"][-1:]
        path=trace_route(lab,dict(waypoints=[[*p,"fixed"] for p in points],colour=[5,136,54]),42)
        if path["inkFraction"]>=.92 and path["longestOffInkUnits"]<=6:
            lines.append(path["points"])
    return lines


def source_checks(ledger):
    from rockingest_engine import blobs,climb_assembly
    from rockingest_engine.db import connect, digest
    from rockingest_engine.web_sector_reading import normalized
    ref=reference();sha=ref["originals"]["43"]
    def observation(r):
        data=blobs.read(r["receipt"]["sha256"])
        if r["input_key"]!=digest(r["input"]) or hashlib.sha256(data).hexdigest()!=r["receipt"]["sha256"]:
            raise ValueError("An embedded-photo observation differs from its stored receipt")
        return json.loads(data)
    with connect() as db:
        raw=db.execute("""SELECT input_key,input,receipt FROM units WHERE version_id=%s AND
               kind='source_embedded_photo_key' AND input->>'originalSha256'=%s AND receipt IS NOT NULL
               ORDER BY completed_at DESC LIMIT 1""",(ledger["versionId"],sha)).fetchone()
        regs=db.execute("""SELECT DISTINCT ON (input->>'original') input_key,input,receipt FROM units
               WHERE version_id=%s AND kind='source_scan_registration' AND input->>'scan'=%s AND receipt IS NOT NULL
               ORDER BY input->>'original',completed_at DESC""",(ledger["versionId"],sha)).fetchall()
    if not raw:
        return {"passed":False,"reason":"awaiting_embedded_key"}
    read=observation(raw);key=read.get("embeddedKey",{})
    rows=[];items=ledger["entries"];size=np.array([1344,1840,1344,1840])
    for expected in ref["legend"]:
        n=expected["number"];found=[r for r in key.get("rows",[]) if r["label"]==n]
        bound=[e["number"] for e in items for view in e["appearances"] if view["slot"]==43 and view["number"]==n
               and view.get("originalSha256")==sha and view.get("embeddedKey",{}).get("sourceOriginalSha256")==sha]
        row=dict(number=n,expectedCatalogue=expected["catalogueNumber"],actualCatalogue=bound,passed=False)
        if len(found)==1:
            val=found[0];box=np.array(val["box"])*size
            mid=(box[:2]+box[2:])/2;target=expected["box"]
            checked_marks=[np.round(np.array([m["x"],m["y"]])*[1000,1840/1.344],2).tolist()
                           for m in read["marks"] if m["label"]==n]
            marks_ok=all(min(np.linalg.norm(np.array(point)-spot) for spot in expected["numerals"])<=9 for point in checked_marks)
            grade_match=(val["grade"]==expected["printedGrade"])
            hand_ok=not expected.get("handwritingBox") or (val.get("annotationHold")=="unresolved_handwriting"
                                                         and val["grade"]=="?" and val.get("annotationBox"))
            row.update(name=val["name"],printedGrade=val["grade"],gradeHold=val.get("gradeHold"),gradeRead=grade_match,
                       box=val["box"],numerals=checked_marks,handwritingHold=val.get("annotationHold"))
            row["passed"]=bool(val["sourceOriginalSha256"]==sha and normalized(val["name"])==normalized(expected["name"])
                 and (grade_match or (val["grade"] is None and val.get("gradeHold"))) and hand_ok and marks_ok
                 and target[0]<=mid[0]<=target[2] and target[1]<=mid[1]<=target[3]
                 and bound==([expected["catalogueNumber"]] if expected["catalogueNumber"] else []))
        rows.append(row)
    targets={n:next(e for e in items if e["place"]=="Espinhaço" and e["number"]==n) for n in ref["contemporary"]}
    by_subject={e["subjectId"]:n for n,e in targets.items()}
    catalogue={n:[] for n in targets};historical={n:[] for n in targets}
    with connect() as db:
        ids=climb_assembly.approved_rows(db,ledger["versionId"],subjects=list(by_subject),revision_ids=True)
        facts=db.execute("""SELECT id,payload FROM source_fact_revisions WHERE id=ANY(%s::uuid[])
                AND payload->>'field' IN ('source_table_grade','source_listing')""",([r["revision_id"] for r in ids],)).fetchall()
    for fact in facts:
        payload=fact["payload"];number=by_subject[payload["sourceSubjectId"]];cite=payload["citation"]
        evidence=dict(value=payload["value"],acceptedRevision=str(fact["id"]),sourceDocumentId=cite["sourceDocumentId"],
                      citedSha256=cite["evidenceSha256"])
        if payload["field"]=="source_table_grade" and cite["locator"].get("publisherRecord"):
            catalogue[number].append(evidence)
        elif (keyrow:=cite["locator"].get("embeddedPhotoKey")) and keyrow["sourceOriginalSha256"]==sha:
            historical[number].append({**evidence,"box":keyrow["box"],"printedNumber":keyrow["label"]})
    grades={}
    for n,entry in targets.items():
        printed=next(r for r in ref["legend"] if r["catalogueNumber"]==n)
        tables=[v["payload"]["value"]["Grade"] for v in facts if v["payload"]["sourceSubjectId"]==entry["subjectId"]
                and v["payload"]["field"]=="source_listing" and v["payload"]["value"].get("#")==n
                and "Type" in v["payload"]["value"]]
        good=bool(tables and {v["value"] for v in catalogue[n]}==set(tables) and
              len(historical[n])==1 and historical[n][0]["value"].get("Grade")==printed["printedGrade"] and
              historical[n][0]["printedNumber"]==printed["number"] and
              historical[n][0]["citedSha256"] not in {v["citedSha256"] for v in catalogue[n]})
        grades[n]=dict(passed=good,catalogue=catalogue[n],historical=historical[n])
    registration={r["input"]["original"]:observation(r) for r in regs}
    variant=any(e["number"]=="15.a" and any(v["slot"]==43 for v in e["appearances"]) for e in items)
    required={ref["originals"][n] for n in ("6","7","8")}
    cameras=set(registration)==required and all(len(r["landmarks"])>=3 and
        r["status"] in ("registered","terrain_registration_unverified") for r in registration.values())
    return dict(passed=len(key.get("rows",[]))==10 and all(r["passed"] for r in rows) and not variant
                and cameras and all(g["passed"] for g in grades.values()),gradeCitations=grades,
                originalSha256=sha,rows=rows,registration=registration,variantConflated=variant)

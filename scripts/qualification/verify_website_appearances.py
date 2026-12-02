"""Verify the seven Bloco Superior and Baieta deliveries against frozen source and native publications."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image

from score_sector_lines import line_error, TOLERANCE
from verify_foreground_photo import read
from verify_website_receiver import publication_check


CASES={2:("Bloco Superior",("2","3")),22:("Sector Baieta",("1","2","3","4","5"))}
REFERENCE='33503e14af6b7183793d35592b5d7a0df4507a1b66103e2325eb2ef917dad867'


def compare_prior(baseline, records):
    kept,changed,missing=0,[],[]
    for row in baseline:
        cid=row["climb"]
        current=(records.get(cid,{}).get("climb") or {}).get("drawings",[])
        for old in row["drawings"]:
            key={"climbId":cid,"place":row["sub"],"number":old["label"]}
            matches=[draw for draw in current if draw["label"]==old["label"] and draw["points"]==old["points"]]
            if len(matches)!=1:
                missing.append(key)
            else:
                kept+=1
                if matches[0]["photoSha256"]!=old["photoSha256"]:
                    changed.append(key)
    return {"unchangedStoredTraces":kept,"missingOrChangedTraces":missing,"changedBackgrounds":changed}


def verify(args):
    load=lambda path:json.loads(path.read_bytes())
    if hashlib.sha256(args.reference.read_bytes()).hexdigest()!=REFERENCE:
        raise ValueError("the independently frozen drawing reference changed")
    ref=load(args.reference)
    trial=load(args.gold/"cabo-sector-trials-20261129.json")
    tables=args.gold/trial["tableReference"]["file"]
    if hashlib.sha256(tables.read_bytes()).hexdigest()!=trial["tableReference"]["sha256"]:
        raise ValueError("table reference digest changed")
    page,=[v for v in load(tables)["pages"] if v["url"]==trial["development"]["url"]]
    fields={(r["fields"]["Sub Sector"],r["fields"]["#"]):r["fields"] for t in page["tables"] for r in t["rows"]}
    owner=load(args.snapshot)
    if owner["sourceId"]!=trial["sourceId"]:
        raise ValueError("unexpected source")
    records={v["record"]["id"]:v["record"] for v in owner["records"]}
    heads={h["climb_id"]:h for h in owner["heads"]}
    imported={v["id"] for v in owner["imports"]}
    deliveries={v["climbId"]:v for v in sorted(load(args.receipts)["deliveries"],key=lambda v:v["revision"])}
    if imported!=heads.keys() or imported!=deliveries.keys():
        raise ValueError("owner heads and receipt export differ")
    for cid,delivery in deliveries.items():
        receipt=delivery["receipt"]
        if (receipt["climbId"],receipt["payloadSha256"],int(heads[cid]["revision"]))!=(cid,delivery["payloadSha256"],delivery["revision"]):
            raise ValueError("owner receipt does not identify current delivery")
    media={m["id"]:m for r in records.values() for m in r.get("media",[])}
    tapes={}
    for row in args.tapes.read_text().splitlines():
        tape=json.loads(row)
        key=tuple(tape[k] for k in ("climb","revision","png","background"))
        if key in tapes:
            raise ValueError("duplicate native recording")
        tapes[key]=tape
    blobs={}
    def body(origin,path,credential):
        if path not in blobs:
            value=read(origin,path,credential,args.ca,32*1024**2)
            if hashlib.sha256(value).hexdigest()!=path.rsplit("/",1)[1]:
                raise ValueError("receiver bytes differ from their digest")
            blobs[path]=value
        return blobs[path]
    def photo(m):
        data=body(args.catalog,"/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"],args.projection_token)
        if len(data)!=m["byteSize"]:
            raise ValueError("unexpected photograph size")
        return Image.open(io.BytesIO(data))
    baseline=load(args.baseline)
    prior=compare_prior(baseline,records)
    received_ids={row["climb"] for row in baseline}
    checks={slot:(place,[(label,None) for label in labels]) for slot,(place,labels) in CASES.items()}
    # A new preparation on an already delivered route needs a fresh receiver
    # comparison, even if its stored geometry stayed byte-for-byte identical.
    for item in prior["changedBackgrounds"]:
        place=item["place"]
        slots=[int(k) for k,v in ref.items() if isinstance(v,dict) and v.get("title","").strip().casefold()==place.casefold()]
        if len(slots)==1:
            checks.setdefault(slots[0],(place,[]))[1].append((item["number"],item["climbId"]))
    rows,regressions=[],[]
    with ZipFile(args.archive) as archive:
        for slot,(place,labels) in checks.items():
            plate=ref[str(slot)]
            raw=archive.read("sha256/"+plate["originalSha256"])
            if hashlib.sha256(raw).hexdigest()!=plate["originalSha256"]:
                raise ValueError("frozen photo differs from source")
            frame=np.asarray(plate["frame"])
            def preview(image):
                return np.asarray(image.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),np.int16)
            with Image.open(io.BytesIO(raw)) as im:
                original=preview(im)
            for label,prior_id in labels:
                source=fields[place,label]
                result={"place":place,"number":label,"slot":slot,"name":source["Route Name"],
                        "originalSha256":plate["originalSha256"],"passed":False}
                (regressions if prior_id else rows).append(result)
                try:
                    rec,=[records[cid] for cid in imported if records[cid].get("kind")=="ROUTE"
                          and (cid==prior_id if prior_id else records[cid].get("name")==source["Route Name"]) and
                          records.get(records[cid].get("parentId"),{}).get("name")==place]
                    cid=rec["id"]
                    result.update(climbId=cid,payloadSha256=deliveries[cid]["payloadSha256"])
                    grades=[(rec.get("grade") or {}).get("value"),((rec.get("gradeConversion") or {}).get("source") or {}).get("value")]
                    result["gradeMatches"]=source["Grade"] in grades
                    images={m["assetId"]:m for m in rec["media"] if m.get("imageView")}
                    pairs=[]
                    for draw in rec["climb"]["drawings"]:
                        clean=images[draw["photoId"]]
                        if draw.get("label")!=label or draw["photoSha256"]!=clean["sha256"] or clean["imageView"]["role"]!="CLEANED":
                            continue
                        src,=[m for m in images.values() if m["imageView"]["role"]=="ORIGINAL" and
                              m["sha256"]==clean["imageView"]["originalSha256"]]
                        with photo(src) as observed, photo(clean) as repaired:
                            if observed.size==repaired.size and np.abs(preview(observed)-original).mean()<=3.5:
                                pairs.append((draw,clean,repaired.size))
                    (draw,clean,size),=pairs
                    result["preparation"]=clean["preparation"]["verificationId"]
                    hand=np.asarray(plate["routes"][label]["points"],float)
                    error=line_error(hand,np.asarray([[p["x"],p["y"]] for p in draw["points"]])*frame)
                    result["storedLineError"]=error
                    publication_check(result,args,body,media,clean,cid,size,hand,frame,TOLERANCE,tapes)
                    pub=result.get("publication",{})
                    result["passed"]=bool((prior_id or result["gradeMatches"]) and error is not None and error<=TOLERANCE and
                        pub.get("inkError") is not None and pub["inkError"]<=TOLERANCE and
                        pub["bottomAnchorError"]<=TOLERANCE and result.get("nativeRecording",{}).get("passed"))
                except (ValueError,KeyError) as error:
                    result["issue"]=str(error)
    prior["backgroundChecks"]=regressions
    prior["passed"]=(not prior["missingOrChangedTraces"] and len(regressions)==len(prior["changedBackgrounds"])
                     and all(v["passed"] for v in regressions))
    return {"referenceSha256":hashlib.sha256(args.reference.read_bytes()).hexdigest(),
            "uniqueGuideClimbs":sum(records[c]["kind"]!="PITCH" for c in imported),"pitchChildren":sum(records[c]["kind"]=="PITCH" for c in imported),
            "missingPriorReceiverIds":sorted(received_ids-imported),"priorDrawings":prior,"checked":rows,
            "passed":received_ids<=imported and prior["passed"] and all(v["passed"] for v in rows)}




if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("gold","reference","archive","snapshot","receipts","tapes","baseline","ca","projection-token","rockdev-token","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    for name in ("catalog","rockdev"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--record-version")
    args=parser.parse_args()
    result=verify(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    if args.record_version:
        from record_publication_checks import record_views
        record_views(args.record_version,result['referenceSha256'],[*result['checked'],*result['priorDrawings']['backgroundChecks']],
                     json.loads(args.snapshot.read_bytes()))
    print(json.dumps({k:v for k,v in result.items() if k not in ("checked","priorDrawings")}))
    raise SystemExit(0 if result["passed"] else 1)

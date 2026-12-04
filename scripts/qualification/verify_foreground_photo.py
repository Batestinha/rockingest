"""Read a delivered climb and both photo binaries at their owners, independently of Rockingest."""
import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import ssl
import urllib.request

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree
from verify_foreground_maps import inspect_maps

from compare_foreground_guide import (
    compare_drawings, distance, norm, published_route, published_anchor_errors, registered_reference,
    reference_photos, verified_unnamed,
)


def read(origin, path, token, ca, limit, *, follow_redirects=True, body=None):
    headers={"authorization":"Bearer "+token.read_text().strip()}
    if body is not None:
        headers["content-type"]="application/json"
    request=urllib.request.Request(origin+path,data=body,headers=headers)
    context=ssl.create_default_context(cafile=ca)
    if follow_redirects:
        opened=urllib.request.urlopen(request,context=context,timeout=25)
    else:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*_args):
                return None

        opener=urllib.request.build_opener(NoRedirect,urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=context))
        opened=opener.open(request,timeout=25)
    with opened as response:
        data=response.read(limit+1)
    if len(data)>limit:
        raise ValueError("receiver response exceeds bound")
    return data


def source_mark_regions(ref, original, expected, frame, size):
    """Locate the *printed* ink independently. Natural rock can contain the same colour."""
    h,w=size
    l,t,r,b=frame
    ax,ay=ref["annotation"]["width"],ref["annotation"]["height"]
    def native(points):
        return np.rint([[(x/ax-l)/(r-l)*w,(y/ay-t)/(b-t)*h] for x,y in points]).astype(np.int32)
    mask=np.zeros((h,w),np.uint8)
    radius=max(4,round(ref["annotation"]["traceTolerancePixels"]*max(w/((r-l)*ax),h/((b-t)*ay))))
    for panel in ref["panels"]:
        for number,trace in panel["traces"].items():
            matches=expected.get((norm(panel["rock"]),number),[])
            if not any(sha==original and candidate==trace for sha,_,candidate,_ in matches):
                continue
            cv2.polylines(mask,[native(trace)],False,255,2*radius+1)
            glyph=panel.get("glyphCenters",{}).get(number,panel["markers"][number])
            cv2.circle(mask,tuple(native([glyph])[0]),radius*2,255,-1)
    return mask>0


def printed_yellow_pixels(original,region):
    r,g,b=original.transpose(2,0,1)
    yellow=(r>178)&(g>175)&(b+75<np.minimum(r,g))&(abs(g-r)<65)
    # Include soft JPEG edges connected to the bright printed colour. The
    # photographic background can also contain isolated, faint yellow pixels.
    core=(r>215)&(g>205)&(b<95)&(abs(g-r)<35)
    _,components=cv2.connectedComponents(yellow.astype(np.uint8))
    recognized=np.bincount(components[core&yellow&region],minlength=int(components.max())+1)>0
    recognized[0]=False
    return yellow&region&recognized[components],yellow


def dense_path(points):
    parts=[np.linspace(a,b,max(2,int(np.ceil(np.linalg.norm(np.asarray(a)-b)/.25))),endpoint=False)
           for a,b in zip(points,points[1:])]
    return np.vstack([*parts,np.asarray(points[-1:])])


def published_image(args, by_id, rec, cleaned, frame, hand, ref, expected_size, fetch):
    item,route=published_route((m for record in by_id.values() for m in record["media"]),cleaned,rec["id"])
    path="/v1/providers/rockdb-explorer/media/climbing/"+"/".join(item[k] for k in ("assetId","versionId","sha256"))
    data=fetch(args.rockdev,path,args.rockdev_token,args.rockdev_ca,32*1024**2)
    if len(data)!=item["byteSize"] or hashlib.sha256(data).hexdigest()!=item["sha256"]:
        raise ValueError("RockDev publication bytes differ from the owner reference")
    with Image.open(io.BytesIO(data)) as image:
        if image.format!="PNG":
            raise ValueError("unexpected published image format")
        rgb=np.asarray(image.convert("RGB"),dtype=np.int16)
    color=bytes.fromhex(route["color"].removeprefix("#"))
    mask=(np.abs(rgb-np.array(list(color))).max(axis=2)<34).astype(np.uint8)
    if not mask.any():
        raise ValueError("the reported route colour does not appear in the PNG")
    h,w=mask.shape
    if (w,h)!=expected_size:
        raise ValueError("the published drawing has a different frame from the original photograph")
    l,t,r,b=frame
    ax,ay=ref["annotation"]["width"],ref["annotation"]["height"]
    pts=dense_path(hand)
    # Other routes on a photograph can use the same colour. Bind the start and
    # climb id separately, then check the entire path from the independent guide.
    start_error,bottom_error=published_anchor_errors(route,frame,(w,h),hand,ref["annotation"])
    ys,xs=np.where(mask)
    pixels=cKDTree(np.column_stack((ax*(l+(r-l)*xs/w),ay*(t+(b-t)*ys/h))))
    def ink_error(points):
        distances,_=pixels.query(points)
        return float(distances.max())
    sections=[]
    key=norm(by_id[rec["parentId"]]["printedLabel"]),norm(rec["printedLabel"])
    for entry in ref.get("sharedRoutes",[]):
        if (entry["rock"],entry["number"])!=key:
            continue
        for clause in entry["sections"]:
            i=clause["junctionIndex"]
            part=clause["part"]
            shared=dense_path(hand[:i+1] if part=="start" else hand[i:])
            field="START_POSITION" if part=="start" else "FINISH_RULE"
            links=[o.get("relatedClimbId") for c in rec["characteristics"] if c["key"]==field
                   for o in c["value"].get("observations",[]) if o.get("text")==clause["quote"]]
            target=by_id.get(links[0],{}) if len(links)==1 else {}
            if target.get("parentId")!=rec["parentId"] or norm(target.get("printedLabel"))!=clause["target"]:
                raise ValueError("published climb lacks the source's same-rock "+part+" relationship")
            sections.append(dict(part=part,sourceText=clause["quote"],relatedClimbId=target["id"],
                                 relatedPrintedNumber=clause["target"],handJunctionPagePixels=hand[i],
                                 maxDistanceToRenderedInkPagePixels=round(ink_error(shared),3)))
    finishes=[]
    for finish in ref.get("optionalFinishes",[]):
        if (finish["rock"],finish["number"])!=key:
            continue
        records=[v for v in by_id.values() if v.get("kind")==rec["kind"] and v.get("parentId")==rec["parentId"]
                 and norm(v.get("printedLabel"))==key[1] and v.get("stage")!="ARCHIVED"]
        if len(records)!=1 or finish["quote"] not in (rec.get("description") or ""):
            raise ValueError("optional finish lacks one numbered climb with the guide's drop-off wording")
        tip=ink_error(np.asarray([finish["topPagePixels"]]))
        if tip>ref["annotation"]["traceTolerancePixels"]:
            raise ValueError("the published ink does not reach the optional top-out")
        finishes.append(dict(descriptionQuote=finish["quote"],numberedRecords=len(records),topPagePixels=finish["topPagePixels"],
                             topDistanceToRenderedInkPagePixels=round(tip,3)))
    return dict(sha256=item["sha256"],revisionId=item["versionId"],byteSize=len(data),
                routeNumber=route["number"],sourceLabel=rec["printedLabel"],ownerClimbId=route["climbId"],
                sourceRockLabel=by_id[rec["parentId"]]["printedLabel"],startErrorPagePixels=round(start_error,2),
                bottomAnchorErrorPagePixels=round(bottom_error,2),
                maxDistanceToRenderedInkPagePixels=round(ink_error(pts),5),labelDrawn=route["labelDrawn"],
                documentedSections=sections,optionalFinishes=finishes)


def inspect(args, *, read_peer=read, owner_snapshot=None):
    ref=registered_reference(args.gold,args.pdf,getattr(args,'copy_receipt',None))
    raw=owner_snapshot
    if raw is None:
        raw=read_peer(args.owner,"/v1/climbing/sources/"+args.source+"/assembly-snapshot",
                      args.owner_token,args.owner_ca,32*1024**2)
        if args.snapshot_output:
            with args.snapshot_output.open("xb") as target:
                target.write(raw)
    source=json.loads(raw)
    if source['sourceId']!=args.source:
        raise ValueError('receiver returned a different source')
    by_id={r["record"]["id"]:r["record"] for r in source["records"]}
    expected=reference_photos(ref,args.pdf)
    media={m["id"]:m for owner in by_id.values() for m in owner["media"]}
    field_ref=ref["fieldReference"]
    field_bytes=args.gold.with_name(field_ref["file"]).read_bytes()
    if hashlib.sha256(field_bytes).hexdigest()!=field_ref["sha256"]:
        raise ValueError("field reference checksum mismatch")
    facts=defaultdict(list)
    for row in map(json.loads,field_bytes.splitlines()):
        if len(row["path"])==3 and row["path"][-1].startswith("problem:"):
            facts[tuple(norm(v.split(":",1)[1]) for v in row["path"][-2:])].append(row)
    ref_hash=hashlib.sha256(args.gold.read_bytes()).hexdigest()
    if args.received_assets:
        args.received_assets.mkdir(exist_ok=False)
    @lru_cache(maxsize=12)
    def fetch(origin, path, token, ca, limit):
        data=read_peer(origin,path,token,ca,limit)
        if args.received_assets:
            sha=hashlib.sha256(data).hexdigest()
            if path.rsplit("/",1)[-1]!=sha:
                raise ValueError("received media checksum differs from its requested immutable address")
            asset=args.received_assets/sha
            if not asset.exists():
                with asset.open("xb") as output:
                    output.write(data)
        return data
    imports={i["id"]:i["complete"] for i in source["imports"]}
    def one(identifier):
        rec=by_id[identifier]
        key=norm(by_id[rec["parentId"]]["printedLabel"]),norm(rec["printedLabel"])
        return inspect_climb(args,ref,ref_hash,by_id,rec,key,expected,media,facts[key],imports[identifier],fetch)
    if args.climb:
        return one(args.climb)
    matching=defaultdict(list)
    for identifier in imports:
        rec=by_id[identifier]
        parent=by_id.get(rec.get("parentId"),{})
        matching[(norm(parent.get("printedLabel")),norm(rec.get("printedLabel")))].append(identifier)
    reports=[]
    issues=[]
    for key in sorted(expected,key=lambda v:(expected[v][0][0],v)):
        ids=matching.get(key,[])
        if len(ids)!=1:
            issues.append(dict(printedRock=key[0],printedNumber=key[1],issue="missing" if not ids else "duplicate"))
            continue
        result=one(ids[0])
        reports.append(result)
        if result["issues"] or not (result["ownerComplete"] or result["verifiedSourceNameOmission"]):
            issues.append(dict(printedRock=key[0],printedNumber=key[1],issues=result["issues"],climbId=ids[0]))
    report=dict(sourceVersion=ref["sourceVersionId"],referenceSha256=ref_hash,ownerSnapshotSha256=hashlib.sha256(raw).hexdigest(),
                expectedNumbered=len(expected),numberedPassed=len(expected)-len(issues),
                expectedAppearances=sum(map(len,expected.values())),inspectedAppearances=sum(len(v["firstHandPhotoChecks"]) for v in reports),
                checked=reports,issues=issues)
    if args.map_controls:
        report["mapChecks"]=inspect_maps(args,ref,ref_hash,by_id,list(map(json.loads,field_bytes.splitlines())),fetch)
    return report


def inspect_climb(args,ref,ref_hash,by_id,rec,key,expected,media,facts,complete,fetch):
    problems=compare_drawings(ref,key,rec,media,expected)
    proof=[]
    for sha,frame,hand,size in expected[key]:
        pixels={}
        roles={}
        for m in rec["media"]:
            view=m.get("imageView") or {}
            if view.get("originalSha256")!=sha or view["role"] not in ("ORIGINAL","CLEANED"):
                continue
            data=fetch(args.catalog,"/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"],
                      args.catalog_token,args.catalog_ca,32*1024**2)
            if hashlib.sha256(data).hexdigest()!=m["sha256"] or len(data)!=m["byteSize"]:
                raise ValueError("RockDB bytes differ from the owner reference")
            with Image.open(io.BytesIO(data)) as im:
                pixels[view["role"]]=np.array(im.convert("RGB"),dtype=np.int16)
            roles[view["role"]]=m["sha256"]
        if roles.get("ORIGINAL")!=sha or "CLEANED" not in roles:
            problems.append("missing matching original or cleaned bytes")
            continue
        original,cleaned=pixels["ORIGINAL"],pixels["CLEANED"]
        if original.shape!=cleaned.shape or original.shape[:2]!=size[::-1]:
            problems.append("source and delivery image dimensions differ")
            continue
        def ink(rgb):
            r,g,b=rgb.transpose(2,0,1)
            return (r>178)&(g>175)&(b+75<np.minimum(r,g))&(abs(g-r)<65)
        region=source_mark_regions(ref,sha,expected,frame,original.shape[:2])
        marks,broad_yellow=printed_yellow_pixels(original,region)
        retained=broad_yellow&ink(cleaned)
        remaining=int((retained&marks).sum())
        if not marks.any() or remaining or np.abs(original-cleaned).mean()>10:
            problems.append("ink-removal or frame-preservation check failed")
        drawings=[d for d in rec["climb"]["drawings"] if d["photoSha256"]==roles["CLEANED"]]
        error=None
        if len(drawings)==1:
            l,t,r,b=frame
            pts=[[(l+(r-l)*v["x"])*ref["annotation"]["width"],(t+(b-t)*v["y"])*ref["annotation"]["height"]]
                 for v in drawings[0]["points"]]
            error=round(distance(pts,hand),2)
        publication=None
        if args.rockdev:
            try:
                publication=published_image(args,by_id,rec,roles["CLEANED"],frame,hand,ref,size,fetch)
                if max(publication["bottomAnchorErrorPagePixels"],publication["maxDistanceToRenderedInkPagePixels"])>ref["annotation"]["traceTolerancePixels"]:
                    problems.append("published PNG misses the reference line or its numbered lower section")
            except (ValueError,OSError) as exc:
                problems.append(str(exc))
        proof.append(dict(assetSha256=roles,originalInkPixels=int(marks.sum()),remainingAtOriginalInk=remaining,
                          retainedYellowPixelsOutsideSourceMarkings=int((retained&~marks).sum()),publication=publication,
                          traceErrorPagePixels=error,traceTolerancePagePixels=ref["annotation"]["traceTolerancePixels"]))
    verified_omission=not complete and verified_unnamed(ref,rec,facts,media)
    return dict(sourceVersion=ref["sourceVersionId"],referenceSha256=ref_hash,
                climbId=rec["id"],name=rec["name"],grade=rec.get("grade"),printedRock=key[0],printedNumber=key[1],
                firstHandPhotoChecks=proof,issues=problems,ownerComplete=complete,verifiedSourceNameOmission=verified_omission)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("owner","catalog","source"):
        p.add_argument("--"+arg,required=True)
    selection=p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--climb")
    selection.add_argument("--all-numbered",action="store_true")
    for arg in ("gold","pdf","owner-token","owner-ca","catalog-token","catalog-ca","output"):
        p.add_argument("--"+arg,type=Path,required=True)
    p.add_argument("--rockdev")
    p.add_argument("--rockdev-token",type=Path)
    p.add_argument("--rockdev-ca",type=Path)
    p.add_argument("--map-controls",type=Path)
    p.add_argument("--copy-receipt",type=Path,help="RockDB archive receipt for a new registration of the frozen PDF")
    p.add_argument("--snapshot-output",type=Path,help="Keep the exact owner response for independent field and map comparisons")
    p.add_argument("--received-assets",type=Path,help="New directory for the checksum-verified media used in the comparison")
    args=p.parse_args()
    if args.rockdev and not (args.rockdev_token and args.rockdev_ca):
        p.error("a RockDev read requires its token and CA")
    if args.all_numbered and not args.rockdev:
        p.error("a source-wide photo inspection requires the published PNG provider")
    result=inspect(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:v for k,v in result.items() if k!="checked"},ensure_ascii=False))
    raise SystemExit(1 if result["issues"] or not result.get("mapChecks",{}).get("passed",True) or
                     (args.climb and not (result["ownerComplete"] or result["verifiedSourceNameOmission"])) else 0)

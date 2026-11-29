"""Read a delivered climb and both photo binaries at their owners, independently of Rockingest."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import ssl
import urllib.request

import cv2
import numpy as np
from PIL import Image

from compare_foreground_guide import compare_drawings, distance, norm, published_route, reference_photos, samples


def read(origin, path, token, ca, limit):
    request=urllib.request.Request(origin+path,headers={"authorization":"Bearer "+token.read_text().strip()})
    with urllib.request.urlopen(request,context=ssl.create_default_context(cafile=ca),timeout=25) as response:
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
            if not any(sha==original and candidate==trace for sha,_,candidate in matches):
                continue
            cv2.polylines(mask,[native(trace)],False,255,2*radius+1)
            cv2.circle(mask,tuple(native([panel["markers"][number]])[0]),radius*2,255,-1)
    return mask>0


def published_image(args, by_id, rec, cleaned, frame, hand, ref):
    item,route=published_route((m for record in by_id.values() for m in record["media"]),cleaned,rec["id"])
    path="/v1/providers/rockdb-explorer/media/climbing/"+"/".join(item[k] for k in ("assetId","versionId","sha256"))
    data=read(args.rockdev,path,args.rockdev_token,args.rockdev_ca,32*1024**2)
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
    l,t,r,b=frame
    ax,ay=ref["annotation"]["width"],ref["annotation"]["height"]
    pts=samples(hand)
    xs=np.rint((pts[:,0]/ax-l)/(r-l)*w).astype(int).clip(0,w-1)
    ys=np.rint((pts[:,1]/ay-t)/(b-t)*h).astype(int).clip(0,h-1)
    # Other routes on a photograph can use the same colour. Bind the start and
    # climb id separately, then check the entire path from the independent guide.
    start=route["start"]
    start_error=float(np.linalg.norm(np.array([ax*(l+(r-l)*start[0]/w),ay*(t+(b-t)*start[1]/h)])-pts[0]))
    nearest=cv2.distanceTransform(1-mask,cv2.DIST_L2,5)
    error=float(nearest[ys,xs].max())*max(ax*(r-l)/w,ay*(b-t)/h)
    return dict(sha256=item["sha256"],revisionId=item["versionId"],byteSize=len(data),
                routeNumber=route["number"],sourceLabel=rec["printedLabel"],ownerClimbId=route["climbId"],
                sourceRockLabel=by_id[rec["parentId"]]["printedLabel"],startErrorPagePixels=round(start_error,2),
                maxDistanceToRenderedInkPagePixels=round(error,2),labelDrawn=route["labelDrawn"])


def inspect(args):
    ref=json.loads(args.gold.read_bytes())
    source=json.loads(read(args.owner,"/v1/climbing/sources/"+args.source+"/assembly-snapshot",args.owner_token,args.owner_ca,32*1024**2))
    by_id={r["record"]["id"]:r["record"] for r in source["records"]}
    rec=by_id[args.climb]
    key=norm(by_id[rec["parentId"]]["printedLabel"]),norm(rec["printedLabel"])
    expected=reference_photos(ref,args.pdf)
    media={m["id"]:m for owner in by_id.values() for m in owner["media"]}
    problems=compare_drawings(ref,key,rec,media,expected)
    proof=[]
    for sha,frame,hand in expected[key]:
        pixels={}
        roles={}
        for m in rec["media"]:
            view=m.get("imageView") or {}
            if view.get("originalSha256")!=sha or view["role"] not in ("ORIGINAL","CLEANED"):
                continue
            data=read(args.catalog,"/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"],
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
        if original.shape!=cleaned.shape:
            problems.append("source and delivery image dimensions differ")
            continue
        def ink(rgb):
            r,g,b=rgb.transpose(2,0,1)
            return (r>178)&(g>175)&(b+75<np.minimum(r,g))&(abs(g-r)<65)
        marks=ink(original)
        region=source_mark_regions(ref,sha,expected,frame,marks.shape)
        retained=marks&ink(cleaned)
        remaining=int((retained&region).sum())
        if not (marks&region).any() or remaining or np.abs(original-cleaned).mean()>10:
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
                publication=published_image(args,by_id,rec,roles["CLEANED"],frame,hand,ref)
                if max(publication["startErrorPagePixels"],publication["maxDistanceToRenderedInkPagePixels"])>ref["annotation"]["traceTolerancePixels"]:
                    problems.append("published PNG misses the reference line or its start")
            except (ValueError,OSError) as exc:
                problems.append(str(exc))
        proof.append(dict(assetSha256=roles,originalInkPixels=int((marks&region).sum()),remainingAtOriginalInk=remaining,
                          retainedYellowPixelsOutsideSourceMarkings=int((retained&~region).sum()),publication=publication,
                          traceErrorPagePixels=error,traceTolerancePagePixels=ref["annotation"]["traceTolerancePixels"]))
    return dict(sourceVersion=ref["sourceVersionId"],referenceSha256=hashlib.sha256(args.gold.read_bytes()).hexdigest(),
                climbId=rec["id"],name=rec["name"],grade=rec.get("grade"),printedRock=key[0],printedNumber=key[1],
                firstHandPhotoChecks=proof,issues=problems,ownerComplete=next(i["complete"] for i in source["imports"] if i["id"]==args.climb))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("owner","catalog","source","climb"):
        p.add_argument("--"+arg,required=True)
    for arg in ("gold","pdf","owner-token","owner-ca","catalog-token","catalog-ca","output"):
        p.add_argument("--"+arg,type=Path,required=True)
    p.add_argument("--rockdev")
    p.add_argument("--rockdev-token",type=Path)
    p.add_argument("--rockdev-ca",type=Path)
    args=p.parse_args()
    if args.rockdev and not (args.rockdev_token and args.rockdev_ca):
        p.error("a RockDev read requires its token and CA")
    result=inspect(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(1 if result["issues"] or not result["ownerComplete"] else 0)

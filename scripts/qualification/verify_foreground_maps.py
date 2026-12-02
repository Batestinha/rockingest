"""Read the guide's maps, scale bars and boulder positions at the receiving applications."""
import hashlib
import io
import json
import math
from contextlib import closing

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

from compare_foreground_guide import norm, words


def degrees(parts):
    degree, minute, second = parts
    return degree + minute/60 + second/3600


def map_positions(control, sheet, obj, reference, annotation, rocks):
    width, height = sheet.get_size()
    pixel_size = np.array(obj.get_px_size())
    m = obj.get_matrix()
    matrix = np.array([[m.a, m.c], [m.b, m.d]])
    labels = list(reference["rockCentres"])
    page = np.asarray([reference["rockCentres"][key] for key in labels], dtype=float)
    pdf = np.column_stack((page[:, 0]/annotation["width"]*width, (1-page[:, 1]/annotation["height"])*height))
    unit = np.linalg.solve(matrix, (pdf-[m.e, m.f]).T).T
    native = np.column_stack((unit[:, 0], 1-unit[:, 1])) * pixel_size
    delta = np.diff(control["northArrowFromTo"],axis=0)[0]
    north = delta/np.linalg.norm(delta)
    east = np.array([-north[1], north[0]])
    metres_per_pixel = 10/math.dist(*control["tenMetreBarFromTo"])
    anchor = control["anchor"]
    lat0 = degrees(anchor["northDms"])
    lon0 = -degrees(anchor["westDms"])
    metres_per_degree = np.array([111320*math.cos(math.radians(lat0)),111132.])
    displacement = (native-native[labels.index(anchor["rock"])])*metres_per_pixel
    expected = np.column_stack((displacement@east, displacement@north))
    coordinates = []
    for key in labels:
        spatial=rocks[key]["spatial"]
        if (spatial.get("precision")!="APPROXIMATE" or not spatial.get("evidenceIds") or
                not spatial.get("horizontalUncertaintyMetres") or (spatial.get("point") or {}).get("type")!="Point"):
            raise ValueError("missing approximate source location for boulder "+key)
        coordinates.append(spatial["point"]["coordinates"][:2])
    actual=(np.asarray(coordinates)-[lon0,lat0])*metres_per_degree
    offsets=np.linalg.norm(actual-expected,axis=1)
    # Fit the other boulders to the printed map and locate the held-out letter.
    # This catches interchanged close neighbors even inside a GPS uncertainty circle.
    positions=actual[:,0]-1j*actual[:,1]
    print_points=page[:,0]+1j*page[:,1]
    result=[]
    for i,key in enumerate(labels):
        keep=np.arange(len(labels))!=i
        a,b=positions[keep],print_points[keep]
        centered=a-a.mean()
        factor=np.vdot(centered,b-b.mean())/np.vdot(centered,centered)
        prediction=b.mean()+factor*(positions[i]-a.mean())
        page_error=abs(prediction-print_points[i])
        uncertainty=rocks[key]["spatial"]["horizontalUncertaintyMetres"]
        result.append(dict(rock=key,id=rocks[key]["id"],coordinates=coordinates[i],reportedUncertaintyMetres=uncertainty,
                           absoluteMapDifferenceMetres=round(float(offsets[i]),3),relativePageError=round(float(page_error),3),
                           passed=bool(offsets[i]<=uncertainty and page_error<=annotation["comparisonTolerancePixels"])))
    for point in [anchor]+([control["otherNamedCoordinate"]] if "otherNamedCoordinate" in control else []):
        row=result[labels.index(point["rock"])]
        printed=np.array([-degrees(point["westDms"]),degrees(point["northDms"])])
        error=float(np.linalg.norm((np.asarray(row["coordinates"])-printed)*metres_per_degree))
        row["printedCoordinateDifferenceMetres"]=round(error,3)
        row["passed"]=row["passed"] and error<=row["reportedUncertaintyMetres"]
    return result


def published_map(args, item, sheet, obj, fetch):
    path="/v1/rockdev-projections/source-maps/"+item["assetId"]+"/"+item["sha256"]
    data=fetch(args.catalog,path,args.catalog_token,args.catalog_ca,16*1024**2)
    if len(data)!=item["byteSize"] or hashlib.sha256(data).hexdigest()!=item["sha256"]:
        raise ValueError("map delivery differs from its Rockexplorer checksum")
    with Image.open(io.BytesIO(data)) as image:
        supplied=image.convert("RGB")
    with closing(sheet.render(scale=3)) as bitmap:
        original=bitmap.to_pil().convert("RGB")
    w,h=original.size
    role=item["source"]["role"]
    if role=="FIGURE":
        pw,ph=sheet.get_size()
        left,bottom,right,top=obj.get_bounds()
        frame=np.array([left/pw,1-top/ph,(right-left)/pw,(top-bottom)/ph])
        if not np.allclose(item["source"]["crop"],frame,atol=1e-5,rtol=0):
            raise ValueError("published map crop differs from the embedded figure")
        l,t,r,b=left/pw,1-top/ph,right/pw,1-bottom/ph
        original=original.crop((round(w*l),round(h*t),round(w*r),round(h*b)))
    elif role!="PAGE" or item["source"].get("crop") is not None:
        raise ValueError("unexpected full-page map role or crop")
    if max(abs(a-b) for a,b in zip(supplied.size,original.size))>1:
        raise ValueError("published map dimensions differ from the original")
    def thumb(image):
        return np.asarray(image.resize((256,256),Image.Resampling.LANCZOS),dtype=float)
    diff=float(np.abs(thumb(supplied)-thumb(original)).mean())
    return dict(role=role,sha256=item["sha256"],byteSize=len(data),dimensions=supplied.size,
                meanChannelErrorOf255=round(diff,4),passed=diff<=5.1)


def inspect_maps(args, reference, reference_hash, records, fields, fetch):
    raw=args.map_controls.read_bytes()
    controls=json.loads(raw)
    if (controls["guideReferenceSha256"]!=reference_hash or controls["sourceVersionId"]!=reference.get("annotationVersionId",reference["sourceVersionId"])
            or controls["sourceSha256"]!=reference["originalSha256"]):
        raise ValueError("control sheet belongs to a different original or guide reference")
    visible=[v for v in records.values() if v.get("stage")!="ARCHIVED"]
    names={norm(f["path"][1].split(":",1)[1]):f["value"] for f in fields if len(f["path"])==2 and f["field"]=="name"}
    areas=[r for r in visible if r["kind"]=="AREA"]
    if len(areas)!=1:
        raise ValueError("expected one source area")
    pages=[]
    with closing(pdfium.PdfDocument(args.pdf)) as doc:
        for control in controls["maps"]:
            n=control["page"]
            entry,=tuple(m for m in reference["maps"] if m["page"]==n)
            sector,=tuple(r for r in visible if r["kind"]=="SECTOR" and words(r["name"])==words(entry["title"])
                          and r["parentId"]==areas[0]["id"])
            members=[r for r in visible if r["kind"]=="BOULDER" and r["parentId"]==sector["id"]]
            rocks={norm(r["printedLabel"]):r for r in members}
            if len(members)!=len(rocks) or set(rocks)!=set(entry["rocks"]):
                raise ValueError("wrong boulder inventory or map parent on page "+str(n))
            if any(words(rocks[k]["name"])!=words(name) for k,name in names.items() if k in rocks):
                raise ValueError("source boulder name differs from the guide")
            def maps(rec):
                return [m for m in rec["media"] if m["kind"]=="SOURCE_MAP" and m["status"]=="READY"
                        and m["source"]["sourceDocumentId"]==reference["sourceVersionId"] and m["source"]["page"]==n]
            assets=maps(sector)
            if sorted(a["source"]["role"] for a in assets)!=["FIGURE","PAGE"] or {a["sha256"] for a in maps(areas[0])}!={a["sha256"] for a in assets}:
                raise ValueError("sector and area lack the same complete map page and figure")
            with closing(doc[n-1]) as sheet:
                obj,=tuple(o for o in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]) if o.get_px_size()[0]>=300)
                buf=io.BytesIO();obj.extract(buf)
                if hashlib.sha256(buf.getvalue()).hexdigest()!=control["originalSha256"] or list(obj.get_px_size())!=control["nativeSize"]:
                    raise ValueError("original map figure differs from the independent control sheet")
                positions=map_positions(control,sheet,obj,entry,reference["annotation"],rocks)
                copies=[published_map(args,a,sheet,obj,fetch) for a in assets]
            pages.append(dict(page=n,sectorId=sector["id"],boulders=positions,publishedMaps=copies,
                              passed=all(v["passed"] for v in [*positions,*copies])))
    return dict(controlsSha256=hashlib.sha256(raw).hexdigest(),pages=pages,passed=all(p["passed"] for p in pages))

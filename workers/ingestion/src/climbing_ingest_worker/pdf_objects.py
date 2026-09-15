"""Bounded native PDF paths with explicit object-to-rendered-page transforms.

Native objects are evidence, including objects that are clipped or hidden. Only
opaque, uniformly transformed strokes corroborated by the actual source raster
can replace raster path hypotheses. No PDF object supplies a semantic meaning.
"""
from __future__ import annotations

import ctypes
from contextlib import closing
import math
from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .evidence import MAX_FEATURES, MAX_IMAGE_PIXELS, MAX_PATHS, MAX_POINTS, canonical_json, validate_artifact_size

VERSION = "native-pdf-objects-v1"
MAX_OBJECTS = 10_000
MAX_NATIVE_PATHS = 1024
MAX_NATIVE_POINTS = 32_768
IDENTITY = [1., 0., 0., 0., 1., 0.]


def transform(matrix: list[float], point: list[float]) -> list[float]:
    a, b, c, d, e, f = matrix
    x, y = point
    return [a*x+b*y+c, d*x+e*y+f]


def compose(outer: list[float], inner: list[float]) -> list[float]:
    a,b,c,d,e,f=outer
    g,h,i,j,k,l=inner
    return [a*g+b*j,a*h+b*k,a*i+b*l+c,d*g+e*j,d*h+e*k,d*i+e*l+f]


def page_transform(bounds: tuple[float, float, float, float], rotation: int) -> list[float]:
    left,bottom,right,top=bounds
    width,height=right-left,top-bottom
    if not all(math.isfinite(v) for v in bounds) or width<=0 or height<=0:
        raise ValueError("Native PDF page bounds are invalid")
    matrices={0:[1/width,0,-left/width,0,-1/height,top/height],
        90:[0,1/height,-bottom/height,1/width,0,-left/width],
        180:[-1/width,0,right/width,0,1/height,-bottom/height],
        270:[0,-1/height,top/height,-1/width,0,right/width]}
    if rotation not in matrices:
        raise ValueError("Native PDF page rotation is unsupported")
    return matrices[rotation]


def _point_segment_distance(point: list[float], start: list[float], end: list[float]) -> float:
    dx,dy=end[0]-start[0],end[1]-start[1]
    denominator=dx*dx+dy*dy
    amount=max(0.,min(1.,((point[0]-start[0])*dx+(point[1]-start[1])*dy)/denominator)) if denominator else 0
    return math.dist(point,[start[0]+amount*dx,start[1]+amount*dy])


def _curve(start: list[float], control1: list[float], control2: list[float], end: list[float], depth: int=0) -> list[list[float]]:
    # The convex hull of a cubic bounds its distance to the endpoint chord.
    # Subdivide in final source pixels, so the guarantee survives PDF matrices.
    if max(_point_segment_distance(control1,start,end),_point_segment_distance(control2,start,end))<=.5:
        return [end]
    if depth>=12:
        raise ValueError("Native PDF curve exceeds bounded source-pixel precision")
    middle=lambda a,b:[(a[0]+b[0])/2,(a[1]+b[1])/2]
    a,b,c=middle(start,control1),middle(control1,control2),middle(control2,end)
    d,e=middle(a,b),middle(b,c)
    f=middle(d,e)
    result=_curve(start,a,d,f,depth+1)+_curve(f,e,c,end,depth+1)
    if len(result)>MAX_POINTS:
        raise ValueError("Native PDF curve exceeds 512 points")
    return result


def _flatten(segments: list[dict[str, Any]], matrix: list[float]) -> list[list[list[float]]]:
    paths=[]
    index=0
    while index<len(segments):
        segment=segments[index]
        point=transform(matrix,segment["point"])
        if segment["type"]=="move":
            paths.append([point])
        elif segment["type"]=="line" and paths:
            paths[-1].append(point)
        elif segment["type"]=="bezier" and paths and index+2<len(segments) and all(
                segments[n]["type"]=="bezier" for n in (index+1,index+2)):
            paths[-1].extend(_curve(paths[-1][-1],point,transform(matrix,segments[index+1]["point"]),transform(matrix,segments[index+2]["point"])))
            index+=2
            segment=segments[index]
        else:
            raise ValueError("Native PDF path has an unsupported segment sequence")
        if segment["close"] and paths and paths[-1][-1]!=paths[-1][0]:
            paths[-1].append(paths[-1][0])
        if len(paths)>MAX_PATHS or (paths and len(paths[-1])>MAX_POINTS):
            raise ValueError("Native PDF path exceeds bounded path geometry")
        index+=1
    return [path for path in paths if len(path)>=2]


def native_pdf_vectors(path: Path, page_number: int, width: int, height: int) -> dict[str, Any]:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    if width<=0 or height<=0 or width*height>MAX_IMAGE_PIXELS:
        raise ValueError("Native PDF rendered dimensions exceed the page bound")
    output={"schemaVersion":"native_pdf_vectors_v1","extractorVersion":VERSION,
        "pdfiumBindingVersion":version("pypdfium2"),"pageNumber":page_number,
        "pdfiumVersion":str(pdfium.PDFIUM_INFO),
        "renderedDimensions":[width,height],"origin":"source_native","objects":[],"issues":[]}
    total_points=0
    with pdfium.PdfDocument(str(path)) as document:
        if not 1<=page_number<=len(document):
            raise ValueError("Native PDF source page is out of range")
        with closing(document[page_number-1]) as page:
            pdf_to_page=page_transform(page.get_bbox(),page.get_rotation())
            output.update({"pageBounds":list(page.get_bbox()),"pageRotation":page.get_rotation(),"pdfToNormalized":pdf_to_page})
            for object_index,obj in enumerate(page.get_objects(max_depth=8)):
                if object_index>=MAX_OBJECTS:
                    output["issues"].append("native_object_limit_requires_raster_fallback")
                    break
                if obj.type!=raw.FPDF_PAGEOBJ_PATH:
                    continue
                fill,stroke=ctypes.c_int(),raw.FPDF_BOOL()
                if not raw.FPDFPath_GetDrawMode(obj,fill,stroke) or not stroke.value:
                    continue
                count=raw.FPDFPath_CountSegments(obj)
                if not 2<=count<=4096:
                    output["issues"].append(f"object_{object_index}_segment_limit")
                    continue
                segments=[]
                names={raw.FPDF_SEGMENT_MOVETO:"move",raw.FPDF_SEGMENT_LINETO:"line",raw.FPDF_SEGMENT_BEZIERTO:"bezier"}
                for index in range(count):
                    segment=raw.FPDFPath_GetPathSegment(obj,index)
                    x,y=ctypes.c_float(),ctypes.c_float()
                    kind=names.get(raw.FPDFPathSegment_GetType(segment))
                    if kind is None or not raw.FPDFPathSegment_GetPoint(segment,x,y) or not all(math.isfinite(v) for v in (x.value,y.value)):
                        segments=[]
                        break
                    segments.append({"type":kind,"point":[x.value,y.value],"close":bool(raw.FPDFPathSegment_GetClose(segment))})
                if not segments:
                    continue
                object_to_pdf=IDENTITY
                container=obj
                clipped=False
                while container is not None:
                    matrix=container.get_matrix()
                    object_to_pdf=compose([matrix.a,matrix.c,matrix.e,matrix.b,matrix.d,matrix.f],object_to_pdf)
                    clip=raw.FPDFPageObj_GetClipPath(container)
                    clipped=clipped or bool(clip and raw.FPDFClipPath_CountPaths(clip)>0)
                    container=container.container
                normalized=compose(pdf_to_page,object_to_pdf)
                pixels=compose([width,0,0,0,height,0],normalized)
                if not all(math.isfinite(v) for v in pixels):
                    continue
                try:
                    paths=_flatten(segments,pixels)
                except ValueError as error:
                    output["issues"].append(f"object_{object_index}:{error}")
                    continue
                total_points+=sum(len(points) for points in paths)
                if total_points>MAX_NATIVE_POINTS or len(output["objects"])>=MAX_NATIVE_PATHS:
                    output["issues"].append("native_path_limit_requires_raster_fallback")
                    break
                rgba=[ctypes.c_uint() for _ in range(4)]
                stroke_width,phase=ctypes.c_float(),ctypes.c_float()
                dash_count=raw.FPDFPageObj_GetDashCount(obj)
                if not 0<=dash_count<=64 or not raw.FPDFPageObj_GetStrokeColor(obj,*rgba) or not raw.FPDFPageObj_GetStrokeWidth(obj,stroke_width):
                    continue
                dashes=(ctypes.c_float*dash_count)()
                if dash_count and (not raw.FPDFPageObj_GetDashArray(obj,dashes,dash_count) or not raw.FPDFPageObj_GetDashPhase(obj,phase)):
                    continue
                sx,sy=math.hypot(pixels[0],pixels[3]),math.hypot(pixels[1],pixels[4])
                # Integer raster dimensions introduce a sub-pixel aspect
                # rounding difference; actual skew/shear still requires raster.
                uniform=abs(sx-sy)<=max(sx,sy)*.002 and abs(pixels[0]*pixels[1]+pixels[3]*pixels[4])<=max(sx*sy,1)*.002
                output["objects"].append({"objectIndex":object_index,"segments":segments,
                    "objectToPdf":object_to_pdf,"objectToPageNormalized":normalized,"objectToPagePixels":pixels,
                    "paths":[[[point[0]/width,point[1]/height] for point in points] for points in paths],
                    "strokeRgba":[item.value for item in rgba],"strokeWidthPixels":stroke_width.value*sx,
                    "dashPatternPixels":[float(item)*sx for item in dashes],"dashPhasePixels":phase.value*sx,
                    "requiresRasterFallback":clipped or not uniform,"origin":"source_native"})
    validate_artifact_size(output)
    return output


def visible_native_paths(image: Any, evidence: dict[str, Any], *, source_to_crop: list[float],
                         excluded_boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Admit geometry only when its source-native painted pixels remain visible."""
    import numpy as np

    if evidence.get("schemaVersion")!="native_pdf_vectors_v1" or len(evidence.get("objects",[]))>MAX_NATIVE_PATHS:
        raise ValueError("Native vector evidence is invalid")
    if source_to_crop[:2]!=[1,0] or source_to_crop[3:5]!=[0,1]:
        return []
    rgb=np.asarray(image.convert("RGB"),dtype=np.int16)
    page_width,page_height=evidence["renderedDimensions"]
    result=[]
    tested=0
    for obj in evidence["objects"]:
        if obj["requiresRasterFallback"] or obj["strokeRgba"][3]!=255 or min(obj["strokeRgba"][:3])>210 or not 0<obj["strokeWidthPixels"]<=max(12,min(image.size)*.018):
            continue
        pattern=obj["dashPatternPixels"]
        if pattern and (not all(math.isfinite(v) and v>=0 for v in pattern) or sum(pattern)<=0):
            continue
        pattern=pattern*2 if len(pattern)%2 else pattern
        cycle=sum(pattern)
        for path_index,points in enumerate(obj["paths"]):
            path=[transform(source_to_crop,[point[0]*page_width,point[1]*page_height]) for point in points]
            if any(not 0<=point[0]<image.width or not 0<=point[1]<image.height for point in path):
                continue
            if sum(math.dist(a,b) for a,b in zip(path,path[1:]))<max(12,min(image.size)*.03):
                continue
            visible=painted=0
            length=0.
            blocked=False
            for start,end in zip(path,path[1:]):
                span=math.dist(start,end)
                steps=max(1,math.ceil(span))
                if tested+steps>200_000:
                    return result
                for step in range(steps):
                    tested+=1
                    amount=step/steps
                    point=[start[0]+amount*(end[0]-start[0]),start[1]+amount*(end[1]-start[1])]
                    if any(box["x"]<=point[0]/image.width<=box["x"]+box["width"] and box["y"]<=point[1]/image.height<=box["y"]+box["height"] for box in excluded_boxes):
                        blocked=True
                        break
                    phase=(length+amount*span+obj["dashPhasePixels"])%cycle if pattern else 0
                    section=0
                    while pattern and section<len(pattern)-1 and phase>=pattern[section]:
                        phase-=pattern[section]
                        section+=1
                    if pattern and section%2:
                        continue
                    painted+=1
                    x,y=round(point[0]),round(point[1])
                    crop=rgb[max(0,y-1):min(image.height,y+2),max(0,x-1):min(image.width,x+2)]
                    if crop.size and np.any(np.max(np.abs(crop-np.asarray(obj["strokeRgba"][:3])),axis=2)<=45):
                        visible+=1
                if blocked:
                    break
                length+=span
            if blocked or painted<8 or visible/painted<.98:
                continue
            result.append({"objectIndex":obj["objectIndex"],"pathIndex":path_index,
                "path":[[point[0]/image.width,point[1]/image.height] for point in path],
                "style":"dashed" if pattern else "solid","objectToPageNormalized":obj["objectToPageNormalized"],
                "sourceToCrop":source_to_crop,"origin":"source_native"})
            if len(result)>=250:
                return result
    return result


def native_path_mask(native: list[dict[str, Any]], width: int, height: int) -> Any:
    import cv2
    import numpy as np
    mask=np.zeros((height,width),dtype=np.uint8)
    for item in native:
        points=np.rint(np.asarray(item["path"])*[width,height]).astype(np.int32)
        cv2.polylines(mask,[points],False,255,5)
    return mask


def native_path_covered(path: list[list[float]], mask: Any, width: int, height: int) -> bool:
    import numpy as np
    for first,last in zip(path,path[1:]):
        a,b=np.asarray(first)*[width,height],np.asarray(last)*[width,height]
        count=max(1,math.ceil(float(np.linalg.norm(b-a))))
        points=np.rint(np.linspace(a,b,count+1)).astype(np.int32)
        if np.any(points<0) or np.any(points[:,0]>=width) or np.any(points[:,1]>=height) or not np.all(mask[points[:,1],points[:,0]]):
            return False
    return True


def prefer_native_strokes(strokes: dict[str, Any], native: list[dict[str, Any]], *,
                          width: int, height: int, asset_sha256: str, labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Use corroborated native paths in place of their raster fragments."""
    from .topo_extraction import associate_labels

    if not native:
        return strokes
    mask=native_path_mask(native,width,height)
    features=[item for item in strokes["features"] if not all(native_path_covered(path,mask,width,height) for path in item["polylines"])]
    bindings={}
    for item in native:
        feature_id=str(uuid5(NAMESPACE_URL,canonical_json({"asset":asset_sha256,"nativeObject":item}).decode()))
        features.append({"id":feature_id,"polylines":[item["path"]],"displayLabel":"","sourceAlternatives":[],
            "citationIds":[],"componentConfidences":{},"disposition":"unresolved"})
        bindings[feature_id]=item
    if len(features)>MAX_FEATURES:
        raise ValueError("Native and raster topo hypotheses exceed 250 features; split source panels")
    return {**strokes,"features":associate_labels(features,labels),"nativeObjectBindings":bindings}

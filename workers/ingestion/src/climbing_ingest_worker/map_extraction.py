"""QR, explicit coordinates and source-image map feature observations.

QR payloads are data. Network resolution belongs to the existing web-capture
service and this module never requests a URL or follows a redirect.
"""
from __future__ import annotations

import base64
import hashlib
import math
import re
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid5

from .evidence import MAX_FEATURES, MAX_IMAGE_PIXELS, canonical_json, validate_bbox, validate_point
from .topo_extraction import detect_topo, _line_masks, simplify_path

MAX_QR_PAYLOAD_BYTES = 8192
MAX_QR_CODES = 64
COORDINATE_VERSION = "source-coordinate-v1"
QR_DETECTOR_VERSION = "opencv-qr-bounded-v2"
DECIMAL_PAIR = re.compile(r"^\s*([+-]?\d{1,3}(?:\.\d+)?)\s*[,;]\s*([+-]?\d{1,3}(?:\.\d+)?)\s*$")
DMS_PART = re.compile(r"(?P<degree>[+-]?\d{1,3})\s*[°º]\s*(?:(?P<minute>\d{1,2}(?:[.,]\d+)?)\s*['′]\s*(?:(?P<second>\d{1,2}(?:[.,]\d+)?)\s*[\"″]?)?)?\s*(?P<hemisphere>[NSEWO])", re.IGNORECASE)


def _coordinates(latitude: float, longitude: float) -> list[float]:
    if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Coordinate is outside the latitude/longitude range")
    return [longitude, latitude]


def parse_printed_coordinates(text: str, *, datum: str | None = None, axis_order: str | None = None) -> dict[str, Any]:
    if not isinstance(text, str) or len(text) > MAX_QR_PAYLOAD_BYTES:
        raise ValueError("Coordinate text exceeds bounded length")
    result: dict[str, Any] = {"schemaVersion": COORDINATE_VERSION, "sourceText": text, "datum": datum, "axisOrder": "longitude_latitude", "status": "unresolved", "issues": []}
    if datum not in {"WGS84", "EPSG:4326"}:
        result["issues"].append("unknown_or_unsupported_datum")
    try:
        dms = list(DMS_PART.finditer(text))
        if len(dms) == 2:
            remainder = DMS_PART.sub("", text).strip(" ,;\t\n")
            if remainder:
                raise ValueError("Coordinate text contains ambiguous trailing data")
            values = {}
            for part in dms:
                degree = int(part.group("degree"))
                minute_text = part.group("minute") or "0"
                minute = float(minute_text.replace(",", "."))
                second = float((part.group("second") or "0").replace(",", "."))
                if minute >= 60 or second >= 60:
                    raise ValueError("DMS minutes and seconds must be below 60")
                if part.group("second") and ("," in minute_text or "." in minute_text):
                    raise ValueError("Fractional minutes cannot also declare seconds")
                hemisphere = part.group("hemisphere").upper()
                axis = "latitude" if hemisphere in "NS" else "longitude"
                if axis in values or (degree < 0 and hemisphere in "NE"):
                    raise ValueError("Contradictory coordinate axis or hemisphere")
                values[axis] = (abs(degree) + minute / 60 + second / 3600) * (-1 if hemisphere in "SWO" else 1)
            if set(values) != {"latitude", "longitude"}:
                raise ValueError("Coordinate must identify both axes")
            result["coordinates"] = _coordinates(values["latitude"], values["longitude"])
        else:
            # Decimal hemispheres (including Portuguese oeste) preserve axes.
            hemispheres = re.fullmatch(r"\s*([+-]?\d{1,3}(?:[.,]\d+)?)\s*([NS])\s*[,; ]+\s*([+-]?\d{1,3}(?:[.,]\d+)?)\s*([EWO])\s*", text, re.IGNORECASE)
            pair = DECIMAL_PAIR.fullmatch(text)
            if hemispheres:
                latitude, longitude = float(hemispheres[1].replace(",", ".")), float(hemispheres[3].replace(",", "."))
                if (latitude < 0 and hemispheres[2].upper() == "N") or (longitude < 0 and hemispheres[4].upper() == "E"):
                    raise ValueError("Contradictory coordinate hemisphere")
                latitude = abs(latitude) * (-1 if hemispheres[2].upper() == "S" else 1)
                longitude = abs(longitude) * (-1 if hemispheres[4].upper() in "WO" else 1)
                result["coordinates"] = _coordinates(latitude, longitude)
            elif pair and axis_order in {"latitude_longitude", "longitude_latitude"}:
                first, second = float(pair[1]), float(pair[2])
                result["coordinates"] = _coordinates(first, second) if axis_order == "latitude_longitude" else _coordinates(second, first)
            elif pair:
                result["issues"].append("ambiguous_coordinate_axis_order")
            else:
                result["issues"].append("unrecognized_coordinate_format")
    except ValueError as error:
        result["issues"].append(str(error))
    if result.get("coordinates") and not result["issues"]:
        result["status"] = "coordinate_candidate"
    return result


def parse_map_payload(payload: str) -> dict[str, Any]:
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_QR_PAYLOAD_BYTES:
        raise ValueError("QR payload exceeds bounded size")
    result: dict[str, Any] = {"schemaVersion": COORDINATE_VERSION, "rawPayload": payload, "status": "unresolved", "semantics": "unknown", "issues": []}
    if payload.lower().startswith("geo:"):
        # RFC 5870 has an explicit latitude,longitude axis order and WGS84 datum.
        coordinate, *parameters = payload[4:].split(";")
        if any(p.startswith("crs=") and p != "crs=wgs84" for p in parameters):
            result["issues"].append("unsupported_datum")
            return result
        parsed = parse_printed_coordinates(coordinate, datum="WGS84", axis_order="latitude_longitude")
        return {**result, **parsed, "semantics": "explicit_point"}
    try:
        url = urlsplit(payload)
    except ValueError:
        return {**result, "issues": ["invalid_url"]}
    if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
        return {**result, "issues": ["non_map_or_unsafe_payload"]}
    host = url.hostname.casefold().rstrip(".")
    params = parse_qs(url.query, keep_blank_values=True)
    if any(len(values) != 1 for values in params.values()):
        return {**result, "issues": ["ambiguous_repeated_map_parameters"]}
    if host in {"maps.app.goo.gl", "goo.gl", "g.co"}:
        return {**result, "status": "capture_required", "semantics": "shortened_map_link", "captureUrl": payload, "issues": ["resolve_only_through_bounded_web_capture"]}
    google = host in {"google.com", "www.google.com", "maps.google.com", "google.pt", "www.google.pt", "maps.google.pt"}
    osm = host in {"openstreetmap.org", "www.openstreetmap.org"}
    apple = host == "maps.apple.com"
    coordinate: str | None = None
    if google:
        if params.get("destination"):
            coordinate = params["destination"][0]
            result["semantics"] = "route_destination"
        elif params.get("q") or params.get("query"):
            coordinate = (params.get("q") or params["query"])[0]
            result["semantics"] = "explicit_pin" if DECIMAL_PAIR.fullmatch(coordinate) else "search_text"
        elif params.get("ll") or params.get("center"):
            coordinate = (params.get("ll") or params["center"])[0]
            result["semantics"] = "camera_center"
        elif re.search(r"/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)", url.path):
            match = re.search(r"/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)", url.path)
            coordinate = f"{match[1]},{match[2]}" if match else None
            result["semantics"] = "camera_center"
    elif osm and params.get("mlat") and params.get("mlon"):
        coordinate = f"{params['mlat'][0]},{params['mlon'][0]}"
        result["semantics"] = "explicit_pin"
    elif apple:
        if params.get("daddr"):
            coordinate = params["daddr"][0]
            result["semantics"] = "route_destination"
        elif params.get("ll"):
            coordinate = params["ll"][0]
            result["semantics"] = "explicit_pin" if params.get("q") else "camera_center"
    if coordinate:
        # parse_qs already decoded the query exactly once. A second pass would
        # silently reinterpret doubly escaped source text as coordinate evidence.
        parsed = parse_printed_coordinates(coordinate, datum="WGS84", axis_order="latitude_longitude")
        result.update({key: value for key, value in parsed.items() if key not in {"schemaVersion", "status", "issues"}})
        result["issues"].extend(parsed["issues"])
        if parsed["status"] == "coordinate_candidate" and result["semantics"] in {"explicit_pin", "explicit_point", "route_destination"}:
            result["status"] = "coordinate_candidate"
        elif result["semantics"] == "camera_center":
            result["issues"].append("camera_center_is_not_destination")
    elif not result["issues"]:
        result["issues"].append("unsupported_map_link_or_search_text")
    return result


def decode_qr_codes(image: Any) -> list[dict[str, Any]]:
    import cv2
    import numpy as np

    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("QR image exceeds pixel bound")
    source_scale = min(1.0, 2048 / max(image.size))
    base = image.resize((max(1, round(image.width * source_scale)), max(1, round(image.height * source_scale)))) if source_scale < 1 else image
    rgb = np.asarray(base.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    variants = [("original", gray, 0, 1), ("contrast", cv2.createCLAHE(2, (8, 8)).apply(gray), 0, 1),
                ("rotate90", cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE), 90, 1),
                ("rotate270", cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE), 270, 1)]
    if base.width * base.height <= 4_000_000:
        variants.append(("scale2", cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST), 0, 2))
    found: dict[tuple[int, ...], dict[str, Any]] = {}
    for recipe, pixels, rotation, scale in variants:
        detector = cv2.QRCodeDetector()
        decode_issue = None
        try:
            _, texts, points, _ = detector.detectAndDecodeMulti(pixels)
        except UnicodeDecodeError:
            _, points = detector.detectMulti(pixels)
            texts = []
            decode_issue = "unsupported_non_utf8_payload"
        if points is None:
            continue
        if len(points) > MAX_QR_CODES:
            raise ValueError("Source exceeds QR code count bound")
        for index, polygon in enumerate(points):
            payload = texts[index] if index < len(texts) else ""
            if len(payload.encode("utf-8")) > MAX_QR_PAYLOAD_BYTES:
                raise ValueError("QR payload exceeds bound")
            polygon = polygon.astype(float) / scale
            if rotation == 90:
                polygon = np.column_stack((polygon[:, 1], base.height - 1 - polygon[:, 0]))
            elif rotation == 270:
                polygon = np.column_stack((base.width - 1 - polygon[:, 1], polygon[:, 0]))
            polygon[:, 0] *= image.width / base.width
            polygon[:, 1] *= image.height / base.height
            polygon[:, 0] = np.clip(polygon[:, 0], 0, image.width)
            polygon[:, 1] = np.clip(polygon[:, 1], 0, image.height)
            x1, y1 = polygon.min(axis=0)
            x2, y2 = polygon.max(axis=0)
            key = tuple(round(float(v) / 4) for v in (x1, y1, x2, y2))
            box = {"x": max(0, float(x1) / image.width), "y": max(0, float(y1) / image.height), "width": float(x2 - x1) / image.width, "height": float(y2 - y1) / image.height}
            if box["width"] <= 0 or box["height"] <= 0:
                continue
            for prior_key, prior in found.items():
                old = prior["boundingBox"]
                overlap = max(0, min(box["x"]+box["width"],old["x"]+old["width"])-max(box["x"],old["x"])) * max(0,min(box["y"]+box["height"],old["y"]+old["height"])-max(box["y"],old["y"]))
                union = box["width"]*box["height"]+old["width"]*old["height"]-overlap
                if union > 0 and overlap / union >= .7:
                    key = prior_key
                    break
            candidate = {
                "boundingBox": validate_bbox(box), "polygon": [[float(p[0]) / image.width, float(p[1]) / image.height] for p in polygon],
                "detectorVersion": QR_DETECTOR_VERSION, "opencvVersion": cv2.__version__,
                "recipe": recipe, "sourceDimensions": [image.width, image.height], "decoderDimensions": [pixels.shape[1], pixels.shape[0]],
                "decoded": bool(payload), "rawPayloadBase64": base64.b64encode(payload.encode("utf-8")).decode(),
                "payloadSha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                "location": parse_map_payload(payload) if payload else {"status": "unresolved", "issues": [decode_issue or "undecodable_qr"]},
            }
            if key not in found or (payload and not found[key]["decoded"]):
                found[key] = candidate
            if len(found) > MAX_QR_CODES:
                raise ValueError("Source exceeds QR code count bound")
    return list(found.values())


def associate_location(location: Mapping[str, Any], subjects: list[dict[str, Any]], *, panel_id: str | None = None, leader_target_ids: list[str] | None = None) -> dict[str, Any]:
    # Proximity alone never chooses a parking/sector/alternative approach.
    possible = [s for s in subjects if panel_id is not None and s.get("panelId") == panel_id]
    if leader_target_ids:
        possible = [s for s in possible if s.get("id") in leader_target_ids]
    else:
        possible = []
    candidates = [s["id"] for s in possible]
    return {**location, "subjectCandidates": candidates, "association": "unique_explicit_leader" if len(candidates) == 1 else "needs_human_selection", **({"proposedSubjectId": candidates[0]} if len(candidates) == 1 else {})}


def validate_manual_map_feature(feature: Mapping[str, Any]) -> dict[str, Any]:
    if feature.get("kind") not in {"parking", "trailhead", "approach", "road", "sector", "depicted_boundary", "access", "hazard"}:
        raise ValueError("Unsupported source map feature kind")
    geometry = feature.get("imageGeometry")
    if not isinstance(geometry, dict):
        raise ValueError("Map feature needs source-image geometry")
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Point":
        validate_point(coordinates)
    elif kind == "LineString":
        if not isinstance(coordinates, list) or not 2 <= len(coordinates) <= 512:
            raise ValueError("Map path exceeds bounded point count")
        for point in coordinates:
            validate_point(point)
    elif kind == "Polygon":
        if not isinstance(coordinates, list) or not 1 <= len(coordinates) <= 8:
            raise ValueError("Map boundary exceeds bounded ring count")
        for ring in coordinates:
            if not isinstance(ring, list) or not 4 <= len(ring) <= 512 or ring[0] != ring[-1]:
                raise ValueError("Map boundary rings must be bounded and closed")
            for point in ring:
                validate_point(point)
    else:
        raise ValueError("Map geometry must be Point, LineString or Polygon")
    expected = {"parking": "Point", "trailhead": "Point", "sector": "Point", "road": "LineString", "approach": "LineString", "depicted_boundary": "Polygon"}.get(str(feature["kind"]))
    if expected and kind != expected:
        raise ValueError("Map geometry does not match feature kind")
    if feature.get("disposition") not in {"accepted", "rejected", "unresolved"}:
        raise ValueError("Every map item needs an explicit disposition")
    if feature.get("style", "unknown") not in {"solid", "dashed", "dotted", "unknown"}:
        raise ValueError("Unknown depicted line style")
    if "geographicGeometry" in feature or "coordinates" in feature:
        raise ValueError("Geography must remain separate from source-image geometry")
    return dict(feature)


def broken_map_lines(image: Any, *, excluded_boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Trace repeated separated marks without silently joining intersections.

    Components must have comparable sizes and regular spacing. Mutual nearest
    neighbors form degree-two chains; branches remain separate review evidence.
    This preserves a depicted pattern, without assigning access meaning.
    """
    import cv2
    import numpy as np
    from statistics import median, pstdev
    from .topo_extraction import photographic_texture

    output=[]
    photograph = photographic_texture(image)
    for colour,mask in _line_masks(image,excluded_boxes,strict=True):
        count,components,stats,centers=cv2.connectedComponentsWithStats(mask,connectivity=8)
        if count>100000:
            raise ValueError("Map component count exceeds bounded detection")
        marks=[]
        for index,(x,y,width,height,area) in enumerate(stats[1:],start=1):
            x,y,width,height,area=map(int,(x,y,width,height,area))
            if not (3<=max(width,height)<=min(64,max(12,min(image.size)*.06)) and area>=4 and area/(width*height)>=.22):
                continue
            ys,xs=np.where(components[y:y+height,x:x+width]==index)
            if len(xs)<3:
                continue
            points=np.column_stack((xs,ys)).astype(float)
            covariance=np.cov(points,rowvar=False)
            eigenvalues,eigenvectors=np.linalg.eigh(covariance)
            elongation=float(eigenvalues[-1]/max(eigenvalues[0],.25))
            axis=eigenvectors[:,-1].tolist()
            projection=(points-points.mean(axis=0)) @ np.asarray(axis)
            ends=[[float(centers[index][dimension]+axis[dimension]*distance) for dimension in (0,1)]
                  for distance in (float(projection.min()),float(projection.max()))]
            marks.append({"center":centers[index].tolist(),"box":[x,y,x+width,y+height],"size":max(width,height),
                          "area":area,"axis":axis,"ends":ends,"elongated":elongation>=4})
        if len(marks)>4096:
            raise ValueError("Map dash candidates exceed bounded graph input")
        if len(marks)<4:
            continue
        radius=min(100,max(12,median(mark["size"] for mark in marks)*4))
        buckets={}
        for index,mark in enumerate(marks):
            x,y=mark["center"]
            buckets.setdefault((int(x//radius),int(y//radius)),[]).append(index)
        selected={}
        for index,mark in enumerate(marks):
            x,y=mark["center"]; gx,gy=int(x//radius),int(y//radius)
            nearby=[other for dx in (-1,0,1) for dy in (-1,0,1) for other in buckets.get((gx+dx,gy+dy),[]) if other!=index]
            if len(nearby)>256:
                selected[index]=[]
                continue
            choices=[]
            for other in nearby:
                target=marks[other]
                distance=math.dist(mark["center"],target["center"])
                if not max(mark["size"],target["size"])*.8<distance<=min(radius,max(mark["size"],target["size"])*4):
                    continue
                if not .45<=mark["area"]/target["area"]<=2.2:
                    continue
                direction=[(target["center"][axis]-mark["center"][axis])/distance for axis in (0,1)]
                if any(item["elongated"] and abs(sum(a*b for a,b in zip(item["axis"],direction)))<.72 for item in (mark,target)):
                    continue
                choices.append((distance,other,direction))
            choices.sort()
            accepted=choices[:1]
            if accepted:
                opposite=next((choice for choice in choices[1:] if sum(a*b for a,b in zip(choice[2],accepted[0][2]))<-.1),None)
                if opposite:
                    accepted.append(opposite)
            selected[index]=[choice[1] for choice in accepted]
        graph={index:[other for other in neighbors if index in selected.get(other,[])] for index,neighbors in selected.items()}
        visited=set()
        for start in sorted(graph,key=lambda index:(len(graph[index])==2,index)):
            if start in visited or not graph[start]:
                continue
            chain=[]; previous=None; current=start
            while current not in visited:
                visited.add(current); chain.append(current)
                following=next((other for other in graph[current] if other!=previous and other not in visited),None)
                if following is None:
                    break
                previous,current=current,following
            if len(chain) < (6 if photograph else 4):
                continue
            points=[marks[index]["center"] for index in chain]
            distances=[math.dist(left,right) for left,right in zip(points,points[1:])]
            areas=[marks[index]["area"] for index in chain]
            if sum(distances)<max(30,min(image.size)*(.25 if photograph else .1)) or pstdev(distances)/median(distances)>.4 or pstdev(areas)/median(areas)>.6:
                continue
            dashed = sum(marks[index]["elongated"] for index in chain)>len(chain)/2
            if photograph and not dashed:
                # Repeated colored flecks can be indistinguishable from dots
                # over a photograph. Keep photo dots for native/manual tracing;
                # ordinary line-art maps still support automatic dotted paths.
                continue
            if start in graph[chain[-1]] and len(chain)>4:
                points.append(points[0])
            elif dashed:
                # Terminal dash centres omit half a printed mark. Retain the
                # actual foreground extent along each terminal principal axis.
                points.insert(0,max(marks[chain[0]]["ends"],key=lambda point:math.dist(point,marks[chain[1]]["center"])))
                points.append(max(marks[chain[-1]]["ends"],key=lambda point:math.dist(point,marks[chain[-2]]["center"])))
            points=simplify_path(points)
            path=[[round(point[0]/image.width,9),round(point[1]/image.height,9)] for point in points]
            output.append({"path":path,"style":"dashed" if dashed else "dotted",
                           "colour":colour,"componentBoxes":[marks[index]["box"] for index in chain]})
            if len(output)>MAX_FEATURES:
                raise ValueError("Broken map lines exceed bounded feature count")
    return output


def annotate_map_connections(features: list[dict[str, Any]], *, width: int, height: int) -> list[dict[str, Any]]:
    """Keep explicit endpoint contacts and recognizable drawn arrow heads."""
    def pixels(point):
        return [point[0]*width,point[1]*height]
    lines=[feature for feature in features if feature["imageGeometry"]["type"]=="LineString"]
    removed=set()
    for feature in lines:
        path=feature["imageGeometry"]["coordinates"]
        length=sum(math.dist(pixels(a),pixels(b)) for a,b in zip(path,path[1:]))
        for endpoint,inside in ((path[0],path[1]),(path[-1],path[-2])):
            joint=pixels(endpoint); stem=[pixels(inside)[i]-joint[i] for i in (0,1)]
            norm=math.hypot(*stem)
            if norm==0:
                continue
            wings=[]
            for other in lines:
                if other["id"]==feature["id"]:
                    continue
                branch=other["imageGeometry"]["coordinates"]
                if len(branch)>8:
                    continue
                near,far=(branch[0],branch[-1]) if math.dist(joint,pixels(branch[0]))<math.dist(joint,pixels(branch[-1])) else (branch[-1],branch[0])
                branch_length=sum(math.dist(pixels(a),pixels(b)) for a,b in zip(branch,branch[1:]))
                vector=[pixels(far)[i]-joint[i] for i in (0,1)]; span=math.hypot(*vector)
                if math.dist(joint,pixels(near))<=3 and 5<span<=length*.35 and branch_length<=span*1.2:
                    cosine=sum(a*b for a,b in zip(stem,vector))/(norm*span)
                    if .45<cosine<.98:
                        wings.append((other,stem[0]*vector[1]-stem[1]*vector[0]))
            if len(wings)==2 and wings[0][1]*wings[1][1]<0:
                feature["arrows"].append(endpoint)
                removed.update(wing[0]["id"] for wing in wings)
    result=[feature for feature in features if feature["id"] not in removed]
    lines=[feature for feature in result if feature["imageGeometry"]["type"]=="LineString"]
    for index,left in enumerate(lines):
        a=left["imageGeometry"]["coordinates"]
        for right in lines[index+1:]:
            b=right["imageGeometry"]["coordinates"]
            if min(math.dist(pixels(p),pixels(q)) for p in (a[0],a[-1]) for q in (b[0],b[-1]))<=2:
                left["connections"].append(right["id"]); right["connections"].append(left["id"])
    return result


def detect_map_features(image: Any, *, asset_sha256: str, labels: list[dict[str, Any]], excluded_boxes: list[dict[str, Any]] | None = None, citation_ids: list[str] | None = None, native_paths: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    strokes = detect_topo(image, asset_sha256=asset_sha256, labels=labels, excluded_boxes=excluded_boxes, citation_ids=citation_ids, native_paths=native_paths,include_broken=False)
    broken=broken_map_lines(image,excluded_boxes=list(excluded_boxes or [])+[label["boundingBox"] for label in labels if label.get("boundingBox")])
    if native_paths:
        from .pdf_objects import native_path_mask, native_path_covered
        mask=native_path_mask(native_paths,image.width,image.height)
        broken=[line for line in broken if not native_path_covered(line["path"],mask,image.width,image.height)]
    items = []
    for stroke in strokes["features"]:
        for index, path in enumerate(stroke["polylines"]):
            if any(any(all(box[0]-2<=point[0]*image.width<=box[2]+2 and box[1]-2<=point[1]*image.height<=box[3]+2
                               for point in path) for box in line["componentBoxes"]) for line in broken):
                continue
            closed = len(path) >= 4 and math.dist(path[0], path[-1]) < 0.003
            if closed:
                path = [*path[:-1], path[0]]
            items.append({
                "id": str(uuid5(NAMESPACE_URL, stroke["id"] + f":map:{index}")),
                "kind": "depicted_boundary" if closed else "approach",
                "imageGeometry": {"type": "Polygon" if closed else "LineString", "coordinates": [path] if closed else path},
                "label": stroke["displayLabel"], "alternatives": ["Source depicts a line; meaning requires legend or human confirmation"],
                "style": strokes.get("nativeObjectBindings",{}).get(stroke["id"],{}).get("style","solid"), "arrows": [], "connections": [], "meaningConfirmed": False,
                "disposition": "unresolved", "citationIds": citation_ids or [],
            })
    for line in broken:
        path=line["path"]
        closed=len(path)>=4 and path[0]==path[-1]
        items.append({"id":str(uuid5(NAMESPACE_URL,canonical_json({"asset":asset_sha256,"line":line}).decode())),
            "kind":"depicted_boundary" if closed else "approach","imageGeometry":{"type":"Polygon" if closed else "LineString","coordinates":[path] if closed else path},
            "label":"","alternatives":["Repeated source marks; meaning and connectivity require review"],"style":line["style"],
            "arrows":[],"connections":[],"meaningConfirmed":False,"disposition":"unresolved","citationIds":citation_ids or []})
    if len(items)>MAX_FEATURES:
        raise ValueError("Access map exceeds 250 bounded features")
    items=annotate_map_connections(items,width=image.width,height=image.height)
    for label in labels:
        text = str(label.get("text") or "").strip()
        normalized = text.casefold()
        if normalized not in {"p", "parking", "parque", "estacionamento", "trailhead", "início do trilho"}:
            continue
        box = validate_bbox(label["boundingBox"])
        point = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
        items.append({"id": str(uuid5(NAMESPACE_URL, canonical_json({"asset": asset_sha256, "label": text, "box": box}).decode())), "kind": "trailhead" if "trail" in normalized or "trilho" in normalized else "parking", "imageGeometry": {"type": "Point", "coordinates": point}, "label": text, "alternatives": [], "style": "unknown", "arrows": [], "connections": [], "meaningConfirmed": False, "disposition": "unresolved", "citationIds": citation_ids or []})
    if len(items) > MAX_FEATURES:
        raise ValueError("Access map exceeds 250 bounded features")
    return {"schemaVersion": "access_map_hypothesis_v1", "detectorVersion":"map-paths-v2", "assetSha256": asset_sha256, "state": "image_only", "features": items, "qrCodes": decode_qr_codes(image), "issues": strokes["issues"],
        "nativeObjectBindings":{str(uuid5(NAMESPACE_URL,key+":map:0")):value for key,value in strokes.get("nativeObjectBindings",{}).items()}}

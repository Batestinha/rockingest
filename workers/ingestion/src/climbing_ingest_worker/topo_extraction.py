"""Bounded source-local topo hypotheses; no route identities are invented."""
from __future__ import annotations

import math
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Iterator, Mapping, Sequence
from uuid import NAMESPACE_URL, uuid5

from .evidence import (
    MAX_FEATURES, MAX_IMAGE_PIXELS, MAX_PATHS, MAX_POINTS, canonical_json,
    pixel_box, validate_artifact_size, validate_bbox, validate_paths,
)

DETECTOR_VERSION = "topo-strokes-v11"
MAX_SKELETON_PIXELS = 200_000


def _normalize(value: Any) -> str:
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return " ".join("".join(c for c in value if not unicodedata.combining(c) and (c.isalnum() or c.isspace())).split())


def skeletonize(mask: Any) -> Any:
    """Zhang-Suen thinning, bounded independently of input pixel content."""
    import numpy as np

    pixels = (mask > 0).astype(np.uint8)
    pixels[[0, -1], :] = 0
    pixels[:, [0, -1]] = 0
    for _ in range(256):
        removed = 0
        for phase in (0, 1):
            p2, p3, p4 = pixels[:-2, 1:-1], pixels[:-2, 2:], pixels[1:-1, 2:]
            p5, p6, p7 = pixels[2:, 2:], pixels[2:, 1:-1], pixels[2:, :-2]
            p8, p9 = pixels[1:-1, :-2], pixels[:-2, :-2]
            neighbors = [p2, p3, p4, p5, p6, p7, p8, p9, p2]
            count = sum(neighbors[:-1])
            transitions = sum(((a == 0) & (b == 1)).astype(np.uint8) for a, b in zip(neighbors, neighbors[1:]))
            if phase == 0:
                structure = (p2 * p4 * p6 == 0) & (p4 * p6 * p8 == 0)
            else:
                structure = (p2 * p4 * p8 == 0) & (p2 * p6 * p8 == 0)
            remove = (pixels[1:-1, 1:-1] == 1) & (count >= 2) & (count <= 6) & (transitions == 1) & structure
            removed += int(remove.sum())
            pixels[1:-1, 1:-1][remove] = 0
        if not removed:
            return pixels
    raise ValueError("Stroke thinning did not converge within its iteration bound")


def _skeleton_graph(skeleton: Any) -> dict[tuple[int,int],list[tuple[int,int]]]:
    import numpy as np

    ys, xs = np.where(skeleton > 0)
    if len(xs) > MAX_SKELETON_PIXELS:
        raise ValueError("Stroke skeleton exceeds bounded graph size")
    vertices = set(zip(xs.tolist(), ys.tolist()))
    adjacency: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for x, y in vertices:
        neighbors = []
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)):
            p = (x + dx, y + dy)
            if p not in vertices:
                continue
            # Do not add a diagonal shortcut to an existing orthogonal bend.
            if dx and dy and ((x + dx, y) in vertices or (x, y + dy) in vertices):
                continue
            neighbors.append(p)
        adjacency[(x, y)] = sorted(neighbors)
    return adjacency


def trace_skeleton(skeleton: Any) -> list[list[list[float]]]:
    adjacency=_skeleton_graph(skeleton)
    seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    paths = []
    starts = sorted(adjacency, key=lambda p: (len(adjacency[p]) == 2, p))
    for start in starts:
        for neighbor in adjacency[start]:
            edge = tuple(sorted((start, neighbor)))
            if edge in seen:
                continue
            seen.add(edge)
            path = [start, neighbor]
            previous, current = start, neighbor
            while len(adjacency[current]) == 2:
                following = next(p for p in adjacency[current] if p != previous)
                edge = tuple(sorted((current, following)))
                if edge in seen:
                    break
                seen.add(edge)
                path.append(following)
                previous, current = current, following
                if current == start:
                    break
            if len(path) >= 2:
                paths.append([[float(x), float(y)] for x, y in path])
    return paths


def continuous_stroke_path(skeleton: Any, *, thickness: float) -> list[list[float]] | None:
    """Trace between two terminal pixels without letting raster loops cut gaps.

    Every point follows the original skeleton. Alternate branches are collapsed
    only within half the observed stroke width, capped at eight source pixels;
    a real fork or larger loop retains all its branches for explicit review.
    """
    import heapq
    import cv2
    import numpy as np

    graph=_skeleton_graph(skeleton)
    terminals=sorted(point for point,neighbors in graph.items() if len(neighbors)==1)
    if len(terminals)!=2:
        return None
    start,end=terminals
    distances={start:0.0};parents={};queue=[(0.0,start)]
    while queue:
        distance,current=heapq.heappop(queue)
        if distance!=distances[current]:
            continue
        if current==end:
            break
        for following in graph[current]:
            cost=distance+math.dist(current,following)
            if cost<distances.get(following,math.inf):
                distances[following]=cost;parents[following]=current
                heapq.heappush(queue,(cost,following))
    if end not in distances:
        return None
    points=[end]
    while points[-1]!=start:
        points.append(parents[points[-1]])
    path_mask=np.ones(skeleton.shape,dtype=np.uint8)
    for x,y in points:
        path_mask[y,x]=0
    deviation=cv2.distanceTransform(path_mask,cv2.DIST_L2,3)
    if float(deviation[skeleton>0].max())>max(2,min(8,thickness/2)):
        return None
    return [[float(x),float(y)] for x,y in reversed(points)]


def simplify_path(points: list[list[float]], *, epsilon_pixels: float = 1.0) -> list[list[float]]:
    import cv2
    import numpy as np

    if not 0 < epsilon_pixels <= 2:
        raise ValueError("Simplification must remain within two source pixels")
    simplified = cv2.approxPolyDP(np.asarray(points, dtype=np.float32).reshape(-1, 1, 2), epsilon_pixels, False)
    result = [[float(p[0]), float(p[1])] for p in simplified[:, 0]]
    if len(result) > MAX_POINTS:
        raise ValueError("Topo path exceeds 512 points at the required source-pixel accuracy")
    return result


def _path_length(path: Sequence[Sequence[float]]) -> float:
    return sum(math.dist(a, b) for a, b in zip(path, path[1:]))


def compact_terminal_marker(crop: Any, *, thickness_limit: float, min_length: float) -> dict[str,Any] | None:
    """Separate one compact terminal source mark from a genuinely thin stroke.

    No pixel or geometry is added. A single connected, unbranched stroke must
    survive outside the bounded disk and pass the unchanged thickness limit.
    Multiple marks, internal junctions, broad paint and isolated logos abstain.
    """
    import cv2
    import numpy as np

    distance=cv2.distanceTransform(np.pad(crop,1),cv2.DIST_L2,3)[1:-1,1:-1]
    radius=float(distance.max())
    if not thickness_limit/2<radius<=min(20,thickness_limit):
        return None
    count,_,_,centers=cv2.connectedComponentsWithStats((distance>=radius*.8).astype(np.uint8),8)
    if count!=2:
        return None
    mx,my=map(float,centers[1]);extent=radius+1.5
    ys,xs=np.ogrid[:crop.shape[0],:crop.shape[1]]
    disk=(xs-mx)**2+(ys-my)**2<=extent**2
    if np.count_nonzero((crop>0)&disk)<.7*np.count_nonzero(disk):
        return None
    exterior=((crop>0)&~disk).astype(np.uint8)
    count,_,stats,_=cv2.connectedComponentsWithStats(exterior,8)
    if count!=2 or max(stats[1,2:4])<min_length or stats[1,4]<min_length:
        return None
    stroke_thickness=float(cv2.distanceTransform(np.pad(exterior,1),cv2.DIST_L2,3).max())*2
    if stroke_thickness>min(thickness_limit,radius/1.25):
        return None
    skeleton=prune_raster_spurs(skeletonize(exterior),max_length=min(12,stroke_thickness))
    path=continuous_stroke_path(skeleton,thickness=stroke_thickness)
    if path is None:
        return None
    endpoint_distances=[math.dist(point,[mx,my]) for point in (path[0],path[-1])]
    if min(endpoint_distances)>extent+3 or max(endpoint_distances)<max(min_length,3*radius):
        return None
    return {"center":[mx,my],"markerDiameterPixels":radius*2,
        "strokeThicknessPixels":stroke_thickness,"qualificationThicknessLimitPixels":thickness_limit,
        "boundedExclusionRadiusPixels":extent,"disposition":"unresolved"}


def prune_raster_spurs(skeleton: Any, *, max_length: float) -> Any:
    """Remove only terminal teeth shorter than the observed stroke width.

    Internal segments and loops are never removed. Real intersections with
    longer arms remain explicit branches for review; no gap is bridged here.
    """
    from collections import Counter

    result=skeleton.copy()
    for _ in range(8):
        paths=trace_skeleton(result)
        degree=Counter(tuple(point) for path in paths for point in (path[0],path[-1]))
        removed=set()
        for path in paths:
            if _path_length(path)>max_length:
                continue
            if degree[tuple(path[0])]==1 and degree[tuple(path[-1])]>=3:
                removed.update((int(x),int(y)) for x,y in path[:-1])
            elif degree[tuple(path[-1])]==1 and degree[tuple(path[0])]>=3:
                removed.update((int(x),int(y)) for x,y in path[1:])
        if not removed:
            return result
        for x,y in removed:
            result[y,x]=0
    return result


def photographic_texture(image: Any) -> bool:
    """Conservative appearance gate for ambiguous dark paths in photographs.

    Monochrome paths remain available on flat/line-art backgrounds and through
    corroborated native objects. Photographic cracks cannot be distinguished
    from black overlays by thresholding alone and require explicit tracing.
    """
    import cv2
    import numpy as np

    sample=image.convert("RGB")
    sample.thumbnail((256,256))
    rgb=np.asarray(sample,dtype=np.uint8)
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    if np.mean((gray>32)&(gray<224))<=.25:
        return False
    quantized=rgb.astype(np.uint16)//32
    codes=quantized[:,:,0]*64+quantized[:,:,1]*8+quantized[:,:,2]
    histogram=np.bincount(codes.ravel(),minlength=512)
    probabilities=histogram[histogram>0]/codes.size
    entropy=float(-np.sum(probabilities*np.log2(probabilities)))
    if max(probabilities)>=.7 or entropy<=1.4:
        return False
    smooth=cv2.GaussianBlur(gray,(5,5),1)
    variation=np.abs(gray.astype(np.int16)-smooth.astype(np.int16))
    broad=cv2.GaussianBlur(gray,(21,21),6)
    broad_variation=np.abs(gray.astype(np.int16)-broad.astype(np.int16))
    return bool(np.mean(variation>6)>.12 or np.mean(broad_variation>3)>.12)


def _line_masks(image: Any, excluded_boxes: list[dict[str, Any]], *, strict: bool = False) -> Iterator[tuple[str, Any]]:
    import cv2
    import numpy as np

    rgb = np.asarray(image.convert("RGB"))
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    # Learn at most six source hue modes from strongly coloured pixels. Fixed
    # named-colour boundaries split a continuous antialiased/gradient stroke.
    # Nearby hues share one mode, while each pixel belongs to at most one mask.
    strong=(hsv[:,:,1]>=110)&(hsv[:,:,2]>=55)
    for box in excluded_boxes:
        x1,y1,x2,y2=pixel_box(box,image.width,image.height)
        strong[max(0,y1-2):min(image.height,y2+2),max(0,x1-2):min(image.width,x2+2)]=False
    histogram=np.bincount(hsv[:,:,0][strong],minlength=180).astype(float)
    smooth=sum(np.roll(histogram,offset) for offset in range(-2,3))/5
    narrow=sum(np.roll(histogram,offset) for offset in range(-1,2))/3
    peaks=[]
    peak_widths=[]
    for hue in sorted(range(180),key=lambda h:(-smooth[h],h)):
        if smooth[hue]<3.2 or len(peaks)>=6:
            break
        distances=[min(abs(hue-other),180-abs(hue-other)) for other in peaks]
        # A narrow second mode can be real paint beside similarly coloured
        # rock. Admit it only at an observed local peak with lower shoulders;
        # slicing a smooth hue gradient would invent photographic contours.
        narrow_mode=(narrow[hue]>=max(narrow[(hue+offset)%180] for offset in range(-2,3))
            and all(narrow[hue]>=1.5*min(narrow[(hue+direction*offset)%180] for offset in range(2,7))
                for direction in (-1,1)))
        if all(distance>=24 for distance in distances) or (narrow_mode and all(distance>=8 for distance in distances)):
            peaks.append(hue)
            peak_widths.append(4 if any(distance<24 for distance in distances) else 24)
    assigned=np.full(180,255,dtype=np.uint8)
    if peaks:
        distances=np.abs(np.arange(180)[:,None]-np.asarray(peaks)[None,:])
        distances=np.minimum(distances,180-distances)
        nearest=np.argmin(distances,axis=1)
        eligible=distances[np.arange(180),nearest]<=np.asarray(peak_widths)[nearest]
        assigned[eligible]=nearest[eligible]
    classes=assigned[hsv[:,:,0]]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # Monochrome hypotheses need review; texture is filtered by component width
    # and graph complexity below, never promoted directly to route candidates.
    monochrome = cv2.inRange(gray, 0, 65)
    monochrome[hsv[:, :, 1] > 80] = 0
    if photographic_texture(image):
        monochrome[:]=0
    # Yield one mask at a time so a 40 MP source does not retain six full-size
    # colour masks alongside the image, OCR model and component labels.
    def chromatic_masks():
        if strict:
            # Separated marks need narrow colour identity: broad palette modes
            # could group unrelated yellow/green natural flecks into dashes.
            for label,low,high in (("red",0,12),("orange",13,27),("yellow",28,38),("green",39,85),("blue",86,130),("purple",131,169)):
                selected=(hsv[:,:,0]>=low)&(hsv[:,:,0]<=high)
                if label=="red":
                    selected|=hsv[:,:,0]>=170
                yield label,((selected&strong)*255).astype(np.uint8)
        else:
            for index,peak in enumerate(peaks):
                selected=(classes==index)&strong
                # A single antialiased source pixel may drift outside the
                # palette core. Retain it only between opposing original core
                # pixels and only when that pixel itself has matching paint.
                # This cannot fill a blank gap or propagate along a new path.
                supported=np.zeros(selected.shape,dtype=bool)
                center=supported[1:-1,1:-1]
                for dy,dx in ((1,0),(0,1),(1,1),(1,-1)):
                    center |= (selected[1+dy:image.height-1+dy,1+dx:image.width-1+dx]
                        & selected[1-dy:image.height-1-dy,1-dx:image.width-1-dx])
                hue_distance=np.abs(hsv[:,:,0].astype(np.int16)-peak)
                hue_distance=np.minimum(hue_distance,180-hue_distance)
                eligible=((hue_distance<=max(8,peak_widths[index]))&(hsv[:,:,1]>=80)&(hsv[:,:,2]>=55)
                    & (nearest[hsv[:,:,0]]==index))
                # Restrict recovery to at most four-pixel-wide local paint.
                # Reclassifying holes inside a broad marker changes its measured
                # thickness, so leave those source components untouched.
                local_paint=cv2.boxFilter(selected.astype(np.uint8),cv2.CV_16U,(9,9),normalize=False)
                eligible &= local_paint<=36
                selected |= supported&eligible
                yield f"source_hue_{peak}",(selected*255).astype(np.uint8)
        yield "monochrome",monochrome
    for label,mask in chromatic_masks():
        margin = max(2, round(min(image.size) * 0.008))
        mask[:margin, :] = mask[-margin:, :] = 0
        mask[:, :margin] = mask[:, -margin:] = 0
        for box in excluded_boxes:
            x1, y1, x2, y2 = pixel_box(box, image.width, image.height)
            mask[max(0, y1 - 2):min(image.height, y2 + 2), max(0, x1 - 2):min(image.width, x2 + 2)] = 0
        yield label,mask


def uniform_paint_components(image: Any, crop: Any, *, x: int, y: int, min_length: float,
                             component_budget: int = MAX_FEATURES) -> Iterator[tuple[int,int,int,int,int,Any]]:
    """Separate narrow saturation modes inside one rejected hue component.

    Printed paint can share a hue with adjacent rock yet have a distinct,
    consistent saturation. This only removes source pixels: it never bridges
    gaps, changes the thickness/branch gates, or upgrades a review proposal.
    At most three disjoint modes and 250 retained subcomponents are examined.
    """
    import cv2
    import numpy as np

    if not 0 <= component_budget <= MAX_FEATURES:
        raise ValueError("Topo paint separation has an invalid page feature budget")
    height,width=crop.shape
    saturation=cv2.cvtColor(np.asarray(image.crop((x,y,x+width,y+height)).convert("RGB")),cv2.COLOR_RGB2HSV)[:,:,1]
    histogram=np.bincount(saturation[crop>0],minlength=256).astype(float)
    smooth=np.convolve(histogram,np.ones(9)/9,mode="same")
    peaks=[]
    for value in sorted(range(110,256),key=lambda value:(-smooth[value],value)):
        if smooth[value]<max(8,min_length/24) or len(peaks)>=3:
            break
        # A threshold slice through a smooth saturation gradient would invent
        # contour-like paths in water and rock. Require an actual narrow mode,
        # stronger than both shoulders, rather than selecting a mode's tail.
        shoulders=[smooth[other] for other in (value-20,value+20) if 0<=other<256]
        if (smooth[value]<float(smooth[max(0,value-16):min(256,value+17)].max())
                or any(smooth[value]<shoulder*1.5 for shoulder in shoulders)):
            continue
        if all(abs(value-peak)>=32 for peak in peaks):
            peaks.append(value)
    retained=0
    for peak in peaks:
        mask=((crop>0)&(np.abs(saturation.astype(np.int16)-peak)<=12)).astype(np.uint8)
        count,labels,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
        if count>100_000:
            raise ValueError("Paint colour separation exceeds bounded components")
        for index in range(1,count):
            sx,sy,sw,sh,area=map(int,stats[index])
            if max(sw,sh)<min_length or area<min_length:
                continue
            retained+=1
            if retained>component_budget:
                raise ValueError("Topo paint separation exceeds its page feature budget")
            selected=((labels[sy:sy+sh,sx:sx+sw]==index)*255).astype(np.uint8)
            yield x+sx,y+sy,sw,sh,area,selected


def detect_topo(
    image: Any, *, asset_sha256: str, labels: list[dict[str, Any]] | None = None,
    excluded_boxes: list[dict[str, Any]] | None = None,
    source_role: str = "topo", citation_ids: list[str] | None = None,
    native_paths: list[dict[str, Any]] | None = None,
    include_broken: bool = True,
) -> dict[str, Any]:
    import cv2
    import numpy as np
    from collections import deque

    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("Topo source exceeds bounded pixel size")
    if source_role == "numbered_photo":
        from .numbered_topo import numbered_photo
        return numbered_photo(image, asset_sha256, labels or [], citation_ids or [])
    if source_role != "topo":
        return {"schemaVersion": "topo_hypothesis_v1", "detectorVersion": DETECTOR_VERSION, "assetSha256": asset_sha256, "features": [], "issues": ["source_role_is_not_topo"]}
    exclusions = list(excluded_boxes or []) + [label["boundingBox"] for label in labels or [] if isinstance(label.get("boundingBox"), dict)]
    photograph = photographic_texture(image)
    broken=[]
    if include_broken:
        from .map_extraction import broken_map_lines
        broken=broken_map_lines(image,excluded_boxes=exclusions)
    features = []
    marker_centers = {}
    issues = ([{"code":"monochrome_photo_texture_requires_explicit_trace",
                "reason":"Dark photographic contours are ambiguous; native objects or manual tracing retain these paths"}]
              if photograph else [])
    # Small colored flecks in stone, vegetation and JPEG fringes cannot be
    # separated from overlays by a hue threshold. Keep only long photo strokes;
    # short marks remain available in the source for native/manual extraction.
    min_length = max(24, max(image.size) * .15) if photograph else max(12, min(image.size) * .03)
    refined_count=0
    for colour, mask in _line_masks(image, exclusions):
        for line in broken:
            for x1,y1,x2,y2 in line["componentBoxes"]:
                mask[max(0,y1-2):min(image.height,y2+2),max(0,x1-2):min(image.width,x2+2)]=0
        count, component, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if count > 100_000:
            raise ValueError("Topo connected components exceed bound")
        pending=deque((index,None) for index in range(1,count))
        while pending:
            index,refinements=pending.popleft()
            refined=None
            if refinements is not None:
                try:
                    refined=next(refinements)
                except StopIteration:
                    continue
                refined_count+=1
                if refined_count>MAX_FEATURES:
                    raise ValueError("Topo paint separation exceeds its page feature budget")
                # Queue the lazy iterator, never a page worth of dense crops.
                # Its next bitmap is materialized only after this one is used.
                pending.appendleft((index,refinements))
            if refined is None:
                x,y,width,height,area=(int(v) for v in stats[index])
            else:
                x,y,width,height,area,crop=refined
            if any(any(box[0]-1<=x and box[1]-1<=y and x+width<=box[2]+1 and y+height<=box[3]+1
                           for box in line["componentBoxes"]) for line in broken):
                continue
            if max(width, height) < min_length or area < min_length:
                continue
            if photograph:
                edge_band = max(6, min(image.size)*.03)
                parallel_edge = ((height <= edge_band and (y <= edge_band or image.height-y-height <= edge_band))
                    or (width <= edge_band and (x <= edge_band or image.width-x-width <= edge_band)))
                if parallel_edge:
                    issues.append({"code":"edge_parallel_photo_stroke_requires_explicit_trace","colour":colour,
                        "boundingBox":{"x":x/image.width,"y":y/image.height,"width":width/image.width,"height":height/image.height}})
                    continue
            if refined is None:
                crop = ((component[y:y + height, x:x + width] == index) * 255).astype(np.uint8)
            def separate_rejected_paint():
                if not photograph or refined is not None or colour=="monochrome":
                    return
                pending.appendleft((index,uniform_paint_components(image,crop,x=x,y=y,min_length=min_length,
                    component_budget=MAX_FEATURES-refined_count)))
            # Solid blocks/photos/letters do not look like thin overlaid strokes.
            if min(width, height) > 12 and max(width,height)/min(width,height)<6 and area / (width * height) > 0.65:
                separate_rejected_paint()
                continue
            # Tight horizontal/vertical component crops can be entirely ink;
            # distanceTransform needs an explicit background border then.
            thickness = float(cv2.distanceTransform(np.pad(crop, 1), cv2.DIST_L2, 3).max()) * 2
            thickness_limit=max(12,min(image.size)*.025)
            terminal_marker=None
            if thickness > thickness_limit:
                terminal_marker=compact_terminal_marker(crop,thickness_limit=thickness_limit,min_length=min_length)
                if terminal_marker is None:
                    separate_rejected_paint()
                    continue
            padded = np.pad(crop, 1)
            # Fill only enclosed pinholes of at most 4x4 source pixels: every
            # added centre is at most two source pixels from actual ink. Unlike
            # morphological closing, this never bridges separate strokes or
            # connects neighbouring texture marks across an open gap.
            holes,hole_labels,hole_stats,_=cv2.connectedComponentsWithStats((padded==0).astype(np.uint8),connectivity=8)
            if holes>100_000:
                raise ValueError("Stroke pinhole count exceeds bounded detection")
            for hole in range(1,holes):
                hx,hy,hw,hh,ha=(int(v) for v in hole_stats[hole])
                if hx>0 and hy>0 and hx+hw<padded.shape[1] and hy+hh<padded.shape[0] and hw<=4 and hh<=4:
                    patch=padded[hy:hy+hh,hx:hx+hw]
                    patch[hole_labels[hy:hy+hh,hx:hx+hw]==hole]=255
            path_thickness=terminal_marker["strokeThicknessPixels"] if terminal_marker is not None else thickness
            skeleton=prune_raster_spurs(skeletonize(padded),max_length=min(12,path_thickness))
            continuous=continuous_stroke_path(skeleton,thickness=path_thickness)
            raw_paths = [continuous] if continuous is not None else trace_skeleton(skeleton)
            # The component already passed a global source-span bound. Cutting
            # short *internal* edges here would silently create holes in a long
            # stroke; retain its complete graph or require manual tracing.
            if not raw_paths:
                continue
            if len(raw_paths) > MAX_PATHS:
                issues.append({"code": "complex_stroke_requires_manual_trace", "colour": colour, "boundingBox": {"x": x / image.width, "y": y / image.height, "width": width / image.width, "height": height / image.height}})
                separate_rejected_paint()
                continue
            if len(raw_paths)>1:
                if terminal_marker is not None:
                    issues.append({"code":"marker_junction_requires_explicit_trace","colour":colour})
                    continue
                issues.append({"code":"branched_stroke_requires_explicit_review","colour":colour,
                    "boundingBox":{"x":x/image.width,"y":y/image.height,"width":width/image.width,"height":height/image.height}})
            polylines = []
            for path in raw_paths:
                source = [[p[0] + x - 1, p[1] + y - 1] for p in path]
                source = simplify_path(source)
                polylines.append([[round(p[0] / image.width, 9), round(p[1] / image.height, 9)] for p in source])
            if photograph:
                points = [point for path in polylines for point in path]
                if any(all(point[axis]*size <= edge_band+1e-6 for point in points)
                       or all(point[axis]*size >= size-edge_band-1e-6 for point in points)
                       for axis,size in enumerate(image.size)):
                    issues.append({"code":"edge_parallel_photo_stroke_requires_explicit_trace","colour":colour,
                        "boundingBox":{"x":x/image.width,"y":y/image.height,"width":width/image.width,"height":height/image.height}})
                    continue
            validate_paths(polylines)
            identity = canonical_json({"asset": asset_sha256, "colour": colour, "polylines": polylines}).decode()
            features.append({
                "id": str(uuid5(NAMESPACE_URL, identity)), "polylines": polylines,
                "displayLabel": "", "sourceAlternatives": [], "citationIds": citation_ids or [],
                "componentConfidences": {}, "disposition": "unresolved",
            })
            if terminal_marker is not None:
                mx,my=terminal_marker["center"]
                features[-1]["sourceTerminalMarker"]={**terminal_marker,
                    "center":[(mx+x)/image.width,(my+y)/image.height]}
                issues.append({"code":"terminal_source_marker_requires_visual_review",
                    "featureId":features[-1]["id"],"reason":"Compact source endpoint mark qualified separately from attached thin stroke"})
            if len(labels or [])>=2 and len(polylines)==1:
                distance=cv2.distanceTransform(padded,cv2.DIST_L2,3)
                radius=float(distance.max())
                stroke_radius=float(np.median(distance[skeleton>0]))
                if radius>=4 and radius>=2.5*stroke_radius:
                    marker_count,_,_,centers=cv2.connectedComponentsWithStats(
                        (distance>=radius*.8).astype(np.uint8),connectivity=8)
                    if marker_count==2:
                        mx,my=centers[1]
                        marker_centers[features[-1]["id"]]=([float(mx+x-1)/image.width,float(my+y-1)/image.height],radius)
            if refined is not None:
                issues.append({"code":"separated_paint_requires_visual_review","featureId":features[-1]["id"],
                    "reason":"Source saturation separated this path from a rejected connected hue component"})
            if len(features) > MAX_FEATURES:
                raise ValueError("Topo exceeds 250 features; split into independent source panels")
    styles={}
    for line in broken:
        feature_id=str(uuid5(NAMESPACE_URL,canonical_json({"asset":asset_sha256,"brokenStroke":line}).decode()))
        features.append({"id":feature_id,"polylines":[line["path"]],"displayLabel":"","sourceAlternatives":[],
            "citationIds":citation_ids or [],"componentConfidences":{},"disposition":"unresolved"})
        styles[feature_id]={"style":line["style"],"origin":"deterministic"}
    if len(features)>MAX_FEATURES:
        raise ValueError("Topo exceeds 250 features; split into independent source panels")
    features,marker_issues=split_labelled_marker_paths(features,marker_centers,labels or [],width=image.width,height=image.height)
    issues.extend(marker_issues)
    features = associate_labels(features, labels or [])
    result = {"schemaVersion": "topo_hypothesis_v1", "detectorVersion": DETECTOR_VERSION, "assetSha256": asset_sha256, "width": image.width, "height": image.height, "features": features, "issues": issues}
    if styles:
        result["strokeStyles"]=styles
    if native_paths:
        from .pdf_objects import prefer_native_strokes
        result = prefer_native_strokes(result, native_paths, width=image.width, height=image.height, asset_sha256=asset_sha256, labels=labels or [])
    validate_artifact_size(result)
    return result


def labels_from_regions(region_set: Mapping[str, Any], role: str = "topo_label") -> list[dict[str, Any]]:
    labels = []
    for region in region_set.get("regions", []):
        if region.get("role") != role:
            continue
        alternatives = list(dict.fromkeys([*(str(h["text"]) for h in region.get("hypotheses", []) if h.get("text")), *region.get("alternatives", [])]))
        text = region.get("admittedText") or ""
        confidences = [h["confidence"] / 100 for h in region.get("hypotheses", []) if isinstance(h.get("confidence"), (int, float))]
        labels.append({"regionId": region["regionId"], "text": text, "alternatives": alternatives, "boundingBox": validate_bbox(region["boundingBox"]), "confidence": min(confidences) if confidences else None})
    return labels


def _source_label_proposals(features: list[dict[str, Any]], labels: list[dict[str, Any]]) -> dict[int,list[tuple[dict[str,Any],list[float]]]]:
    proposals: dict[int, list[tuple[dict[str, Any], list[float]]]] = {}
    for label in labels:
        box = validate_bbox(label["boundingBox"])
        center = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
        distances = sorted((min(math.dist(center, endpoint) for path in f["polylines"] for endpoint in (path[0], path[-1])), i) for i, f in enumerate(features))
        if not distances or distances[0][0] > 0.08:
            continue
        if len(distances) > 1 and distances[1][0] - distances[0][0] < max(box["width"], box["height"], 0.01):
            continue
        proposals.setdefault(distances[0][1], []).append((label, center))
    return proposals


def split_labelled_marker_paths(features: list[dict[str,Any]], markers: dict[str,Any], labels: list[dict[str,Any]],
                               *, width: int, height: int) -> tuple[list[dict[str,Any]],list[dict[str,Any]]]:
    """Propose two source-labelled routes sharing one visible interior marker.

    A connected U-shaped stroke alone does not identify two routes. Two unique
    endpoint labels and one localized thick source marker are required. Split
    only at an existing source-path vertex; never infer or bridge a branch.
    """
    proposals=_source_label_proposals(features,labels)
    output=[];issues=[]
    for index,feature in enumerate(features):
        candidates=proposals.get(index,[])
        if feature["id"] not in markers or len(candidates)!=2 or len(feature["polylines"])!=1:
            output.append(feature);continue
        if len({str(label.get("text") or "").strip() for label,_ in candidates})!=2 or any(not label.get("text") for label,_ in candidates):
            output.append(feature);continue
        if len({label.get("regionId") for label,_ in candidates})!=2 or any(not label.get("regionId") for label,_ in candidates):
            output.append(feature);continue
        path=feature["polylines"][0]
        endpoints=[]
        for label,center in candidates:
            distances=sorted((math.dist(center,path[0 if end==0 else -1]),end) for end in range(2))
            box=validate_bbox(label["boundingBox"])
            if distances[1][0]-distances[0][0]<max(box["width"],box["height"],.01):
                issues.append({"code":"shared_source_marker_label_ambiguity",
                    "sourceComponentId":feature["id"],"sourceLabelRegionIds":[label["regionId"] for label,_ in candidates],
                    "sourceLabelAlternatives":[str(label["text"]) for label,_ in candidates],
                    "reason":"Endpoint rival distance does not clear the ordinary label ambiguity margin"})
                break
            endpoints.append(distances[0][1])
        if set(endpoints)!={0,1}:
            output.append(feature);continue
        marker,radius=markers[feature["id"]]
        pixels=lambda point:[point[0]*width,point[1]*height]
        split=min(range(len(path)),key=lambda point:math.dist(pixels(path[point]),pixels(marker)))
        if (split in {0,len(path)-1} or math.dist(pixels(path[split]),pixels(marker))>max(2,min(8,radius))
                or min(_path_length([pixels(p) for p in part]) for part in (path[:split+1],path[split:]))<max(12,2*radius)):
            output.append(feature);continue
        shared=[]
        for end,(label,center) in zip(endpoints,candidates):
            selected=path[:split+1] if end==0 else path[split:]
            identity=canonical_json({"component":feature["id"],"sourceLabelRegion":label["regionId"],"path":selected}).decode()
            feature_id=str(uuid5(NAMESPACE_URL,identity))
            output.append({**feature,"id":feature_id,"polylines":[selected],"displayLabel":str(label["text"]),
                "observedLabelBox":label["boundingBox"],"labelAnchor":center,"sourceAlternatives":label.get("alternatives",[])})
            shared.append(feature_id)
        issues.append({"code":"shared_source_marker_requires_visual_review","sourceComponentId":feature["id"],
            "featureIds":shared,"sourceLabelRegionIds":[label["regionId"] for label,_ in candidates],
            "sourceMarkerAnchor":path[split],"reason":"Distinct endpoint labels share a printed marker; source route identity remains unresolved"})
        if len(output)>MAX_FEATURES:
            raise ValueError("Shared source markers exceed 250 features; split source panels")
    if len(output)>MAX_FEATURES:
        raise ValueError("Shared source markers exceed 250 features; split source panels")
    return output,issues


def associate_labels(features: list[dict[str, Any]], labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = [dict(feature) for feature in features]
    proposals=_source_label_proposals(features,labels)
    for index, candidates in proposals.items():
        if len(candidates) != 1:
            continue
        label, center = candidates[0]
        results[index].update({"displayLabel": str(label.get("text") or ""), "observedLabelBox": label["boundingBox"], "labelAnchor": center, "sourceAlternatives": label.get("alternatives", [])})
        if isinstance(label.get("confidence"), (float, int)):
            results[index]["componentConfidences"] = {"labelOcr": label["confidence"]}
    return results


def match_topo_labels(
    features: list[dict[str, Any]], candidates: list[dict[str, Any]], *,
    source_document_id: str, hierarchy: list[str],
    memberships: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Unique source-local identity first, then its current reconciled identity.

    Grades are intentionally absent from both filtering and scoring. Matches are
    suggestions, and never change a feature's unresolved review disposition.
    """
    def hierarchy_key(values: Any) -> list[str]:
        if not isinstance(values, list):
            return []
        return [_normalize(value.get("kind")) + ":" + _normalize(value.get("name")) if isinstance(value, dict) else _normalize(value) for value in values]

    matching_hierarchy = hierarchy_key(hierarchy)
    if len(features) > MAX_FEATURES or len(candidates) > 20000:
        raise ValueError("Source-local topo matching exceeds its bounded input")
    eligible = [candidate for candidate in candidates
        if candidate.get("sourceDocumentId") == source_document_id
        and candidate.get("entityType") in {"sport_route", "boulder_problem", "multipitch_route", "pitch", "numbered_climb"}
        and candidate.get("sourceLocalIdentity", {}).get("hierarchyCertain") is True
        and hierarchy_key(candidate["sourceLocalIdentity"].get("hierarchy", [])) == matching_hierarchy and matching_hierarchy]
    matches = []
    for feature in features:
        label = _normalize(feature.get("displayLabel"))
        possible = []
        basis = {}
        for candidate in eligible:
            context = candidate.get("sourceLocalIdentity", {})
            if candidate["entityType"] == "numbered_climb":
                # Punctuation is significant in printed identifiers (4.1 and 41).
                if feature.get("displayLabel") and feature["displayLabel"] == context.get("sourceLabel"):
                    possible.append(candidate)
                    basis[candidate["id"]] = "exact_source_label"
                continue
            candidate_label = _normalize(context.get("sourceLabel"))
            name = _normalize(candidate.get("name") or candidate.get("displayName"))
            if label and (label == candidate_label or label == name):
                possible.append(candidate)
                basis[candidate["id"]] = "exact_source_label" if label == candidate_label else "exact_normalized_name"
        proposal = {"featureId": feature["id"], "status": "needs_match_review", "candidateIds": [c["id"] for c in possible]}
        if len(possible) == 1:
            candidate = possible[0]
            proposal.update({"status": "proposed", "sourceCandidateId": candidate["id"], "basis": basis[candidate["id"]]})
            membership = (memberships or {}).get(candidate["id"])
            if membership:
                proposal["reconciliationTarget"] = dict(membership)
        matches.append(proposal)
    # Fuzzy names need two independently exact adjacent label anchors. A bare
    # similarity score or an unverified "orderingAnchors" array is insufficient.
    by_id = {candidate["id"]: candidate for candidate in eligible}
    for index in range(1, len(matches) - 1):
        proposal, previous, following = matches[index], matches[index - 1], matches[index + 1]
        if proposal["candidateIds"] or previous["status"] != "proposed" or following["status"] != "proposed" or not all(
                neighbor.get("basis", "").startswith("exact_") for neighbor in (previous, following)):
            continue
        before, after = by_id[previous["sourceCandidateId"]], by_id[following["sourceCandidateId"]]
        label = _normalize(features[index].get("displayLabel"))
        possible = []
        for candidate in eligible:
            context = candidate["sourceLocalIdentity"]
            if not label or SequenceMatcher(None, label, _normalize(candidate.get("name"))).ratio() < .92:
                continue
            adjacent_names = (_normalize(context.get("previousName")) == _normalize(before.get("name"))
                and _normalize(context.get("nextName")) == _normalize(after.get("name"))
                and context.get("previousName") and context.get("nextName"))
            position = context.get("listPosition")
            adjacent_positions = (isinstance(position, int) and not isinstance(position, bool)
                and before["sourceLocalIdentity"].get("listPosition") == position - 1
                and after["sourceLocalIdentity"].get("listPosition") == position + 1)
            if adjacent_names or adjacent_positions:
                possible.append(candidate)
        proposal["candidateIds"] = [candidate["id"] for candidate in possible]
        if len(possible) == 1:
            candidate = possible[0]
            proposal.update({"status": "proposed", "sourceCandidateId": candidate["id"], "basis": "anchored_neighbor_name"})
            if (memberships or {}).get(candidate["id"]):
                proposal["reconciliationTarget"] = dict(memberships[candidate["id"]])
    # Two labels claiming the same route is a competing alignment, not two
    # successful one-to-one matches.
    for proposal in matches:
        if proposal.get("sourceCandidateId") and sum(p.get("sourceCandidateId") == proposal["sourceCandidateId"] for p in matches) > 1:
            proposal["status"] = "needs_match_review"
            proposal.pop("reconciliationTarget", None)
    return matches

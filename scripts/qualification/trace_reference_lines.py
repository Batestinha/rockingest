#!/usr/bin/env python3
"""Waypoint-guided reference tracer for Cabo gallery photos.

Whoever prepares the reference decides, on a gridded preview, which printed
number a line belongs to, which branch it follows and where it ends, by placing
waypoints. This tool only snaps those waypoints to the printed ink and follows
the ink between them. The frozen reference therefore never depends on the
importer's own association rules.

Coordinates use the scorer's frame: the image scaled to 1000 units wide.
"""
import argparse
import hashlib
import io
import json
import math
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

Image.MAX_IMAGE_PIXELS = None
FRAME_WIDTH = 1000
WORK_SCALE = 2.0  # working pixels per frame unit
NAMED_COLOURS = {
    "white": (255, 255, 255), "black": (0, 0, 0), "red": (220, 30, 30),
    "blue": (40, 90, 230), "yellow": (250, 230, 40), "green": (40, 190, 60),
    "orange": (250, 140, 20), "magenta": (220, 40, 200), "cyan": (40, 220, 230),
}


def load_original(sha, sources):
    for path in sources:
        with ZipFile(path) as archive:
            try:
                raw = archive.read("sha256/" + sha)
            except KeyError:
                continue
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError("archived bytes differ from " + sha)
        return Image.open(io.BytesIO(raw)).convert("RGB")
    raise KeyError("original not archived: " + sha)


def plate(plates_dir, slot):
    return json.loads((Path(plates_dir) / ("slot-%02d.json" % slot)).read_text())


def frame_of(image):
    width, height = image.size
    return [FRAME_WIDTH, round(FRAME_WIDTH * height / width)]


def font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def draw_grid(image, x0, y0, units_w, units_h, scale, step, label_step):
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(overlay)
    small = font(max(11, int(scale * 4)))
    first_x = math.ceil(x0 / step) * step
    first_y = math.ceil(y0 / step) * step
    x = first_x
    while x <= x0 + units_w:
        px = (x - x0) * scale
        strong = x % label_step == 0
        pen.line([(px, 0), (px, image.size[1])], fill=(255, 255, 255, 150 if strong else 70), width=1)
        if strong:
            for py in range(0, image.size[1], 240):
                pen.text((px + 2, py + 2), str(int(x)), fill=(255, 255, 0, 255), font=small,
                         stroke_width=2, stroke_fill=(0, 0, 0, 255))
        x += step
    y = first_y
    while y <= y0 + units_h:
        py = (y - y0) * scale
        strong = y % label_step == 0
        pen.line([(0, py), (image.size[0], py)], fill=(255, 255, 255, 150 if strong else 70), width=1)
        if strong:
            for px in range(0, image.size[0], 300):
                pen.text((px + 2, py + 2), str(int(y)), fill=(0, 255, 255, 255), font=small,
                         stroke_width=2, stroke_fill=(0, 0, 0, 255))
        y += step
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def previews(args):
    sources = [args.archive, args.supplement]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index = {}
    for slot in args.slots:
        info = plate(args.plates, slot)
        image = load_original(info["originalSha256"], sources)
        frame = frame_of(image)
        index[slot] = {"title": info.get("title"), "originalSha256": info["originalSha256"],
                       "frame": frame, "pixels": list(image.size)}
        scale = 1.5
        whole = image.resize((round(frame[0] * scale), round(frame[1] * scale)), Image.LANCZOS)
        draw_grid(whole, 0, 0, frame[0], frame[1], scale, 50, 100).save(
            out / ("slot-%02d-whole.jpg" % slot), quality=86)
        tile = args.tile
        if tile <= 0:
            continue
        zoom = 1400 / tile
        xs = list(range(0, max(1, frame[0] - tile + 1), tile - 100)) or [0]
        if xs[-1] + tile < frame[0]:
            xs.append(frame[0] - tile)
        ys = list(range(0, max(1, frame[1] - tile + 1), tile - 100)) or [0]
        if ys[-1] + tile < frame[1]:
            ys.append(max(0, frame[1] - tile))
        px_per_unit = image.size[0] / frame[0]
        for row, ty in enumerate(ys):
            for col, tx in enumerate(xs):
                th = min(tile, frame[1] - ty)
                box = tuple(round(v * px_per_unit) for v in (tx, ty, tx + tile, ty + th))
                crop = image.crop(box).resize((round(tile * zoom), round(th * zoom)), Image.LANCZOS)
                draw_grid(crop, tx, ty, tile, th, zoom, 10, 50).save(
                    out / ("slot-%02d-tile-r%d-c%d.jpg" % (slot, row, col)), quality=84)
                index[slot].setdefault("tiles", []).append(
                    {"name": "slot-%02d-tile-r%d-c%d.jpg" % (slot, row, col), "x0": tx, "y0": ty,
                     "w": tile, "h": th})
    (out / "index.json").write_text(json.dumps(index, indent=1))


def crop(args):
    sources = [args.archive, args.supplement]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    info = plate(args.plates, args.slot)
    image = load_original(info["originalSha256"], sources)
    frame = frame_of(image)
    x0, y0, x1, y1 = args.box
    ppu = image.size[0] / frame[0]
    zoom = args.width / (x1 - x0)
    part = image.crop(tuple(round(v * ppu) for v in (x0, y0, x1, y1))).resize(
        (round((x1 - x0) * zoom), round((y1 - y0) * zoom)), Image.LANCZOS)
    step = 10 if (x1 - x0) <= 400 else 25
    draw_grid(part, x0, y0, x1 - x0, y1 - y0, zoom, step, 50).save(
        out / ("slot-%02d-crop-%d-%d-%d-%d.jpg" % (args.slot, x0, y0, x1, y1)), quality=86)


def to_lab(rgb):
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)


def colour_distance(lab, target):
    return np.linalg.norm(lab - np.asarray(target, np.float32), axis=-1)


def estimate_colour(lab, points, radius):
    samples = []
    for x, y in points:
        x0, y0 = max(0, int(x - radius)), max(0, int(y - radius))
        window = lab[y0:int(y + radius) + 1, x0:int(x + radius) + 1].reshape(-1, 3)
        if not len(window):
            continue
        chroma = np.hypot(window[:, 1] - 128, window[:, 2] - 128)
        keep = window[chroma >= np.quantile(chroma, 0.92)]
        samples.append(np.median(keep, axis=0))
    return np.median(np.asarray(samples), axis=0)


def snap(distance, point, radius, threshold):
    x, y = point
    x0, y0 = max(0, int(x - radius)), max(0, int(y - radius))
    window = distance[y0:int(y + radius) + 1, x0:int(x + radius) + 1]
    ink = (window < threshold).astype(np.uint8)
    if not ink.any():
        return (x, y), False
    depth = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
    gy, gx = np.mgrid[0:window.shape[0], 0:window.shape[1]]
    reach = np.hypot(gx + x0 - x, gy + y0 - y)
    # Prefer the middle of a printed stroke, but never the thicker interior of a
    # neighbouring disc or arrowhead: depth counts only up to a line's half width.
    score = np.where(ink > 0, np.minimum(depth, 3.0) * 2.0 - reach * 0.35, -1e9)
    best = np.unravel_index(np.argmax(score), score.shape)
    return (float(best[1] + x0), float(best[0] + y0)), True


def snap_disc(distance, point, radius, threshold):
    x, y = point
    x0, y0 = max(0, int(x - radius)), max(0, int(y - radius))
    window = distance[y0:int(y + radius) + 1, x0:int(x + radius) + 1]
    ink = (window < threshold).astype(np.uint8)
    if not ink.any():
        return (x, y), False
    padded = np.pad(1 - ink, 1, constant_values=1)
    flood = padded.copy()
    cv2.floodFill(flood, np.zeros((flood.shape[0] + 2, flood.shape[1] + 2), np.uint8), (0, 0), 2)
    filled = ink | (flood[1:-1, 1:-1] == 1).astype(np.uint8)
    depth = cv2.distanceTransform(filled, cv2.DIST_L2, 5)
    gy, gx = np.mgrid[0:window.shape[0], 0:window.shape[1]]
    reach = np.hypot(gx + x0 - x, gy + y0 - y)
    score = np.where(filled > 0, depth - reach * 0.25, -1e9)
    best = np.unravel_index(np.argmax(score), score.shape)
    return (float(best[1] + x0), float(best[0] + y0)), True


def shortest_path(cost, start, end, margin):
    height, width = cost.shape
    x0 = max(0, int(min(start[0], end[0]) - margin))
    x1 = min(width, int(max(start[0], end[0]) + margin) + 1)
    y0 = max(0, int(min(start[1], end[1]) - margin))
    y1 = min(height, int(max(start[1], end[1]) + margin) + 1)
    region = cost[y0:y1, x0:x1]
    h, w = region.shape
    ids = np.arange(h * w).reshape(h, w)
    rows, cols, weights = [], [], []
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        a = ids[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
        b = ids[max(0, -dy) + dy:h - max(0, dy) + dy, max(0, -dx) + dx:w - max(0, dx) + dx]
        step = math.hypot(dx, dy)
        ca = region.reshape(-1)[a.reshape(-1)]
        cb = region.reshape(-1)[b.reshape(-1)]
        rows.append(a.reshape(-1))
        cols.append(b.reshape(-1))
        weights.append((ca + cb) * 0.5 * step)
    graph = coo_matrix((np.concatenate(weights), (np.concatenate(rows), np.concatenate(cols))),
                       shape=(h * w, h * w)).tocsr()
    source = int(round(start[1]) - y0) * w + int(round(start[0]) - x0)
    target = int(round(end[1]) - y0) * w + int(round(end[0]) - x0)
    _, previous = dijkstra(graph, directed=False, indices=source, return_predecessors=True)
    path = [target]
    while path[-1] != source:
        step = previous[path[-1]]
        if step < 0:
            raise ValueError("no path between waypoints")
        path.append(int(step))
    path.reverse()
    return [(p % w + x0, p // w + y0) for p in path]


def simplify(points, epsilon):
    if len(points) < 3:
        return points
    array = np.asarray(points, np.float32).reshape(-1, 1, 2)
    return [tuple(map(float, p[0])) for p in cv2.approxPolyDP(array, epsilon, False)]


def trace_route(lab, route, threshold):
    kinds = [w[2] if len(w) > 2 else "ink" for w in route["waypoints"]]
    waypoints = [(w[0] * WORK_SCALE, w[1] * WORK_SCALE) for w in route["waypoints"]]
    colour = route.get("colour")
    if isinstance(colour, str):
        colour = NAMED_COLOURS[colour]
    if colour is not None:
        target = to_lab(np.uint8([[colour]]))[0, 0]
    else:
        target = estimate_colour(lab, waypoints, 8 * WORK_SCALE)
    distance = colour_distance(lab, target)
    limit = route.get("threshold", threshold)
    snapped, missed = [], []
    for index, (point, kind) in enumerate(zip(waypoints, kinds)):
        if kind == "fixed":
            snapped.append(point)
            continue
        if kind == "disc":
            place, found = snap_disc(distance, point, 14 * WORK_SCALE, limit)
        else:
            place, found = snap(distance, point, route.get("snapRadius", 9) * WORK_SCALE, limit)
        snapped.append(place)
        if not found:
            missed.append(index)
    cost = 1.0 + 60.0 * np.minimum(1.0, distance / limit) ** 2
    pixels = []
    for a, b in zip(snapped, snapped[1:]):
        segment = shortest_path(cost, a, b, 25 * WORK_SCALE)
        pixels.extend(segment if not pixels else segment[1:])
    on_ink = np.asarray([distance[y, x] < limit for x, y in pixels])
    longest, run = 0, 0
    for flag in on_ink:
        run = 0 if flag else run + 1
        longest = max(longest, run)
    units = [(x / WORK_SCALE, y / WORK_SCALE) for x, y in pixels]
    snapped_units = [[round(x / WORK_SCALE, 2), round(y / WORK_SCALE, 2)] for x, y in snapped]
    smooth = cv2.blur(np.asarray(units, np.float32).reshape(-1, 1, 2), (1, 5)).reshape(-1, 2) \
        if len(units) > 7 else np.asarray(units, np.float32)
    smooth[0], smooth[-1] = units[0], units[-1]
    points = simplify([tuple(p) for p in smooth], 0.6)
    return {
        "extent": route.get("extent", "full"),
        "points": [[round(x, 2), round(y, 2)] for x, y in points],
        "waypoints": route["waypoints"],
        "inkLab": [round(float(v), 1) for v in target],
        "inkFraction": round(float(on_ink.mean()), 3),
        "longestOffInkUnits": round(longest / WORK_SCALE, 1),
        "unsnappedWaypoints": missed,
        "snappedWaypoints": snapped_units,
        **({"note": route["note"]} if route.get("note") else {}),
    }


def trace(args):
    sources = [args.archive, args.supplement]
    spec = json.loads(Path(args.spec).read_text())
    result = {}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for slot_key, entry in spec.items():
        slot = int(slot_key)
        info = plate(args.plates, slot)
        image = load_original(info["originalSha256"], sources)
        frame = frame_of(image)
        work = cv2.resize(np.asarray(image), (round(frame[0] * WORK_SCALE), round(frame[1] * WORK_SCALE)),
                          interpolation=cv2.INTER_AREA)
        lab = to_lab(work)
        routes = {}
        for label, route in entry["routes"].items():
            if route.get("extent", "full") != "full" and not route.get("waypoints"):
                routes[label] = {"extent": route["extent"], **({"note": route["note"]} if route.get("note") else {})}
                continue
            try:
                routes[label] = trace_route(lab, route, args.threshold)
            except ValueError as error:
                routes[label] = {"extent": route.get("extent", "full"), "error": str(error),
                                 "waypoints": route["waypoints"]}
        result[slot_key] = {"slot": slot, "title": info.get("title"), "originalSha256": info["originalSha256"],
                            "frame": frame, "routes": routes}
        scale = 1.5
        canvas = image.resize((round(frame[0] * scale), round(frame[1] * scale)), Image.LANCZOS).convert("RGBA")
        pen = ImageDraw.Draw(canvas)
        label_font = font(16)
        for label, route in routes.items():
            if "points" not in route:
                continue
            line = [(x * scale, y * scale) for x, y in route["points"]]
            pen.line(line, fill=(0, 0, 0, 255), width=5)
            pen.line(line, fill=(0, 255, 255, 255), width=2)
            for x, y, *_ in route["waypoints"]:
                pen.ellipse([x * scale - 4, y * scale - 4, x * scale + 4, y * scale + 4], outline=(255, 0, 255, 255), width=2)
            sx, sy = line[0]
            pen.text((sx + 6, sy - 8), label, fill=(255, 255, 0, 255), font=label_font, stroke_width=3,
                     stroke_fill=(0, 0, 0, 255))
        canvas.convert("RGB").save(out / ("slot-%02d-trace.jpg" % slot), quality=86)
        for label, route in routes.items():
            if "points" not in route:
                continue
            xs = [p[0] for p in route["points"]] + [w[0] for w in route["waypoints"]]
            ys = [p[1] for p in route["points"]] + [w[1] for w in route["waypoints"]]
            pad = 30
            bx0, by0 = max(0, min(xs) - pad), max(0, min(ys) - pad)
            bx1, by1 = min(frame[0], max(xs) + pad), min(frame[1], max(ys) + pad)
            zoom = min(6.0, 1300 / max(1, bx1 - bx0), 1300 / max(1, by1 - by0))
            ppu = image.size[0] / frame[0]
            crop = image.crop(tuple(round(v * ppu) for v in (bx0, by0, bx1, by1))).resize(
                (round((bx1 - bx0) * zoom), round((by1 - by0) * zoom)), Image.LANCZOS).convert("RGBA")
            cpen = ImageDraw.Draw(crop)
            line = [((x - bx0) * zoom, (y - by0) * zoom) for x, y in route["points"]]
            cpen.line(line, fill=(0, 255, 255, 200), width=1)
            crop.convert("RGB").save(out / ("slot-%02d-route-%s.jpg" % (slot, label.replace("/", "_"))), quality=88)
    Path(args.out, "reference.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    for slot_key, entry in result.items():
        for label, route in entry["routes"].items():
            print(slot_key, label, route.get("extent"), "ink=%s" % route.get("inkFraction"),
                  "offink=%s" % route.get("longestOffInkUnits"), "unsnapped=%s" % route.get("unsnappedWaypoints"),
                  route.get("error", ""))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("previews", "trace"):
        command = sub.add_parser(name)
        command.add_argument("--plates", required=True)
        command.add_argument("--archive", required=True)
        command.add_argument("--supplement", required=True)
        command.add_argument("--out", required=True)
    sub.choices["previews"].add_argument("--slots", type=lambda s: [int(v) for v in s.split(",")], required=True)
    sub.choices["previews"].add_argument("--tile", type=int, default=0)
    command = sub.add_parser("crop")
    command.add_argument("--plates", required=True)
    command.add_argument("--archive", required=True)
    command.add_argument("--supplement", required=True)
    command.add_argument("--out", required=True)
    command.add_argument("--slot", type=int, required=True)
    command.add_argument("--box", type=lambda s: [int(v) for v in s.split(",")], required=True)
    command.add_argument("--width", type=int, default=1400)
    sub.choices["trace"].add_argument("--spec", required=True)
    sub.choices["trace"].add_argument("--threshold", type=float, default=34.0)
    args = parser.parse_args()
    {"previews": previews, "trace": trace, "crop": crop}[args.command](args)


if __name__ == "__main__":
    main()

"""Compare each published climb's own native brush recording with the original guide."""
import argparse
import base64
import hashlib
import json
import struct
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from compare_foreground_guide import distance, in_order, read_reference, reference_photos
from verify_foreground_photo import dense_path


def decode_strokes(raw):
    if raw[:6] != b"DPREC\0":
        raise ValueError("missing Drawpile header")
    offset = 8 + int.from_bytes(raw[6:8], "big")
    if json.loads(raw[8:offset]).get("version") != "dp:4.25.1":
        raise ValueError("unexpected Drawpile version")
    strokes, points = [], []
    while offset < len(raw):
        size, command, context = struct.unpack_from(">HBB", raw, offset)
        if context != 1 or offset + size + 4 > len(raw):
            raise ValueError("invalid native brush message")
        if command == 149 and size == 22:
            x, y = struct.unpack_from(">ii", raw, offset + 8)
            diameter = struct.unpack_from(">H", raw, offset + 23)[0]
            if not 3 <= diameter <= 256 or raw[offset + 25] != 255:
                raise ValueError("unexpected native brush size or opacity")
            points.append((x, y, diameter))
        elif command == 140 and size == 3 and points:
            strokes.append(np.asarray(points))
            points = []
        else:
            raise ValueError("unexpected source recording command")
        offset += size + 4
    if points or not strokes:
        raise ValueError("incomplete native source stroke")
    return strokes


def inspect_tape(tape, photo, hand, frame, size, annotation):
    publication = photo["publication"]
    if (publication["sha256"], photo["assetSha256"]["CLEANED"]) != (tape["png"], tape["background"]):
        raise ValueError("different native cut or background")
    markup = tape["markup"]
    if (markup["image"]["sha256"], markup["image"]["width"], markup["image"]["height"]) != (tape["background"], *size):
        raise ValueError("source recording was prepared against a different photo")
    raw = base64.b64decode("".join(tape["bytes"].split()), validate=True)
    if hashlib.sha256(raw).hexdigest() != tape["recording"] or int(tape["layerPixels"]) <= 0:
        raise ValueError("unverified recording or empty published layer")
    strokes = decode_strokes(raw)
    if len(strokes) != 1 or len(markup["strokes"]) != 1:
        raise ValueError("the printed appearance requires one attributed path")
    left, top, right, bottom = frame
    scale = np.array([annotation["width"], annotation["height"]])
    span = np.array([right-left, bottom-top]) * scale
    origin = np.array([left, top]) * scale
    points = np.asarray([[p["x"], p["y"]] for p in markup["strokes"][0]["points"]]) * span + origin
    tolerance = annotation["traceTolerancePixels"]
    error = distance(points, hand)
    if error > tolerance or not in_order(points, hand, tolerance):
        raise ValueError("the attributed source path departs from or reverses the printed route")
    dabs = strokes[0]
    centers = origin + dabs[:, :2] * (span / size)
    route = dense_path(hand)
    # Only this climb's dabs participate. The lower scale gives a conservative
    # circular footprint for a native dab under the page-to-image transform.
    if len(np.unique(dabs[:, 2])) != 1:
        raise ValueError("unexpected variable diameter in the source preset")
    radius = float(dabs[0, 2] * np.min(span / size) / 2)
    ink_to_route = float(cKDTree(route).query(centers)[0].max())
    route_to_ink = max(0., float(cKDTree(centers).query(route)[0].max()) - radius)
    return dict(recordingSha256=tape["recording"], nativeLineId=tape["line"], semanticLayer=tape["semanticLayer"],
                appliedOperation=tape["operation"], verifiedLayerPixels=int(tape["layerPixels"]), nativeDabs=len(dabs), brushDiameterPixels=int(dabs[0,2]),
                orderedTraceError=round(error, 5), maxDabCenterToGuide=round(ink_to_route, 5),
                maxGuideToAttributedBrush=round(route_to_ink, 5), passed=max(ink_to_route, route_to_ink) <= tolerance)


def inspect(gold, pdf, publications, recordings):
    ref = read_reference(gold)
    photos = reference_photos(ref, pdf)
    audit = json.loads(publications.read_bytes())
    if hashlib.sha256(gold.read_bytes()).hexdigest() != audit["referenceSha256"]:
        raise ValueError("photo audit used a different guide reference")
    tapes = {}
    for row in recordings.read_bytes().splitlines():
        tape = json.loads(row)
        key = tape["climb"], tape["revision"]
        if key in tapes:
            raise ValueError("duplicate native recording for a published climb")
        tapes[key] = tape
    checks, issues = [], []
    for climb in audit["checked"]:
        rock, number = climb["printedRock"], climb["printedNumber"]
        for photo in climb["firstHandPhotoChecks"]:
            p = photo.get("publication") or {}
            key = climb["climbId"], p.get("revisionId")
            check = dict(rock=rock, number=number, climbId=key[0], revision=key[1])
            try:
                tape = tapes.pop(key)
                _, frame, hand, size = next(v for v in photos[rock, number] if v[0] == photo["assetSha256"]["ORIGINAL"])
                check.update(inspect_tape(tape, photo, hand, frame, size, ref["annotation"]))
                if not check["passed"]:
                    issues.append({**check, "issue": "the attributed brush missed the guide tolerance"})
            except (KeyError, StopIteration, ValueError) as exc:
                issues.append({**check, "issue": str(exc) or "missing native recording or original"})
            checks.append(check)
    if tapes:
        raise ValueError("native evidence contains unexpected climb revisions")
    return dict(referenceSha256=audit["referenceSha256"], ownerSnapshotSha256=audit["ownerSnapshotSha256"],
                photoAuditSha256=hashlib.sha256(publications.read_bytes()).hexdigest(),
                sourceReceiptExportSha256=hashlib.sha256(recordings.read_bytes()).hexdigest(),
                expected=sum(map(len, photos.values())), checked=checks, issues=issues)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gold", "pdf", "publications", "recordings", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    result = inspect(args.gold, args.pdf, args.publications, args.recordings)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps(dict(expected=result["expected"], checked=len(result["checked"]), issues=result["issues"])))
    raise SystemExit(bool(result["issues"]) or len(result["checked"]) != result["expected"])

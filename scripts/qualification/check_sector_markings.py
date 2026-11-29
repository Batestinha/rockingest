"""Check number positions and route coverage against controls taken from the original photos."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def sample(path, spacing=2):
    pts = []
    for a, b in zip(path, path[1:]):
        steps = max(1, math.ceil(math.dist(a, b) / spacing))
        for i in range(steps):
            pts.append(tuple(x + (y-x)*i/steps for x, y in zip(a, b, strict=True)))
    return [*pts, path[-1]]


def distance(a, b):
    return max(min(math.dist(p, q) for q in b) for p in a)


def compare(catalogue, labels, route_result, controls, identity):
    scope = catalogue["pages"]["pt"]["publisherItems"]
    issues, drawings, pictures = [], [], []
    for expected in identity["extraPrintedClimb"]["appearances"]:
        slot = expected["slot"]
        result = next(r for r in labels if r["slot"] == slot)
        starts = [m for m in result["marks"] if m.get("label") == identity["extraPrintedClimb"]["label"]]
        printed = {m["label"] for m in result["marks"] if m.get("label")}
        error = min((math.dist([m["x"], m["y"]], expected["anchor"]) for m in starts), default=1.)
        bodies = catalogue["originals"][scope[slot-1]["slug"]]
        ok = (result["image"] in {b["bodySha256"] for b in bodies} and
              printed == set(expected["visibleLabels"]) and error <= .012)
        pictures.append({"slot": slot, "originalSha256": result["image"], "visibleLabels": sorted(printed),
                         "additionalLabelNormalizedError": round(error, 5), "passed": ok})
        if not ok:
            issues.append({"slot": slot, "issue": "visible printed labels differ"})
    frame = controls["coordinateFrame"]
    w, h, tolerance = frame["width"], frame["height"], frame["distanceTolerancePixels"]
    known = {b["bodySha256"] for b in catalogue["originals"][scope[0]["slug"]]}
    if route_result["original"] not in known:
        raise ValueError("Wrong original photograph")
    traced = {line["label"]: line for line in route_result["lines"]}
    if len(traced) != len(route_result["lines"]) or set(traced) != {r["label"] for r in controls["routes"]}:
        issues.append({"slot": 1, "issue": "route set differs"})
    for wanted in controls["routes"]:
        if wanted["label"] not in traced:
            continue
        points = [(x*w, y*h) for x, y in traced[wanted["label"]]["points"]]
        original = wanted["points"]
        interpolated, observed = sample(original), sample(points)
        errors = {"start": math.dist(original[0], points[0]), "end": math.dist(original[-1], points[-1]),
                  "controlToTrace": distance(interpolated, observed), "traceToControl": distance(observed, interpolated)}
        ok = max(errors.values()) <= tolerance
        drawings.append({"label": wanted["label"], "sourcePhotoGrade": wanted["photoGrade"],
                         "errorsPixels": {k: round(v, 2) for k, v in errors.items()}, "passed": ok})
        if not ok:
            issues.append({"slot": 1, "label": wanted["label"], "issue": "route differs from the original controls"})
    return {"sourcePhotoNumberComparison": pictures, "forcaNaVergaFullTraceComparison": drawings,
            "forcaNaVergaOriginalSha256": route_result["original"], "sourceCoordinateFrame": frame,
            "nativeReceiverRecordingsCompared": 0, "issues": issues}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("catalogue", "labels", "routes", "controls", "identity", "output"):
        p.add_argument(key, type=Path)
    args = p.parse_args()
    paths = [getattr(args, key) for key in ("catalogue", "labels", "routes", "controls", "identity")]
    result = compare(*(json.loads(path.read_bytes()) for path in paths))
    result["inputSha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["issues"]))
    if result["issues"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

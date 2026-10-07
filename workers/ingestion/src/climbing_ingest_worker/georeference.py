"""Affine georeferencing with independent checks and conservative error bounds.

GDAL/PROJ perform CRS conversion. The fit is in projected metres, never degrees.
Fit success is a proposal for human review, not acceptance or publication.
"""
from __future__ import annotations

import hashlib
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .evidence import canonical_json, file_sha256, finite_number, validate_point

SCHEMA_VERSION = "rockingest-affine-georeference.v1"
TOLERANCE_METERS = 10.0
MAX_ANCHORS = 64


def _cross(o: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def convex_hull(points: Sequence[Sequence[float]]) -> list[list[float]]:
    ordered = sorted(set((float(p[0]), float(p[1])) for p in points))
    if len(ordered) < 3:
        raise ValueError("Georeferencing needs at least three distinct fitting anchors")
    lower: list[tuple[float, float]] = []
    upper: list[tuple[float, float]] = []
    for target, source in ((lower, ordered), (upper, list(reversed(ordered)))):
        for point in source:
            while len(target) >= 2 and _cross(target[-2], target[-1], point) <= 0:
                target.pop()
            target.append(point)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        raise ValueError("Fitting anchors are collinear")
    return [list(p) for p in hull] + [list(hull[0])]


def inside_extent(point: Sequence[float], extent: Sequence[Sequence[float]], *, strict: bool = False) -> bool:
    if len(extent) < 4 or list(extent[0]) != list(extent[-1]):
        return False
    signs = [_cross(a, b, point) for a, b in zip(extent, extent[1:])]
    return (all(v > 1e-7 for v in signs) or all(v < -1e-7 for v in signs)) if strict else (all(v >= -1e-7 for v in signs) or all(v <= 1e-7 for v in signs))


def utm_crs(coordinates: Sequence[Sequence[float]]) -> str:
    if not coordinates:
        raise ValueError("Missing geographic anchors")
    if any(not -180 <= p[0] <= 180 or not -80 <= p[1] <= 84 for p in coordinates):
        raise ValueError("Coordinates are outside supported WGS84 UTM extent")
    longitudes = [p[0] for p in coordinates]
    latitudes = [p[1] for p in coordinates]
    if max(longitudes) - min(longitudes) > 5 or max(latitudes) - min(latitudes) > 5:
        raise ValueError("Anchor extent is too large for local affine map fitting")
    if min(latitudes) < 0 <= max(latitudes):
        raise ValueError("Mixed hemispheres require a separately qualified projection")
    zone = min(60, max(1, math.floor((sum(longitudes) / len(longitudes) + 180) / 6) + 1))
    return f"EPSG:{(32600 if sum(latitudes) >= 0 else 32700) + zone}"


def gdal_project(points: Sequence[Sequence[float]], source_crs: str, target_crs: str) -> list[list[float]]:
    allowed = re.compile(r"EPSG:(?:4326|326[0-5][0-9]|32660|327[0-5][0-9]|32760)\Z")
    if not allowed.fullmatch(source_crs) or not allowed.fullmatch(target_crs):
        raise ValueError("Unsupported or unknown coordinate reference system")
    if len(points) > 4096:
        raise ValueError("Coordinate transform exceeds point bound")
    payload = "".join(f"{finite_number(p[0], 'x'):.15g} {finite_number(p[1], 'y'):.15g}\n" for p in points)
    result = subprocess.run(
        ["gdaltransform", "-s_srs", source_crs, "-t_srs", target_crs],
        input=payload, capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", "PROJ_NETWORK": "OFF", "GDAL_NUM_THREADS": "1"},
    )
    if result.returncode or "transformation failed" in result.stdout.lower():
        raise RuntimeError("GDAL coordinate transformation failed")
    rows = result.stdout.strip().splitlines()
    if len(rows) != len(points):
        raise RuntimeError("GDAL returned an incomplete coordinate transformation")
    transformed = []
    for row in rows:
        parts = row.split()
        if len(parts) != 3:
            raise RuntimeError("Invalid GDAL coordinate output")
        transformed.append([finite_number(float(parts[0]), "projected x"), finite_number(float(parts[1]), "projected y")])
    return transformed


def gdal_manifest() -> dict[str, Any]:
    binary = shutil.which("gdaltransform")
    if binary is None:
        raise RuntimeError("Qualified GDAL/PROJ georeferencing engine is unavailable")
    gdal = subprocess.run(["gdalinfo", "--version"], capture_output=True, text=True, timeout=10, check=True)
    proj = subprocess.run(["proj"], capture_output=True, text=True, timeout=10, check=False)
    proj_version = re.search(r"Rel\.\s+([0-9.]+)", proj.stderr)
    proj_database = Path("/usr/share/proj/proj.db")
    if proj_version is None or not proj_database.is_file():
        raise RuntimeError("Qualified PROJ version and database cannot be attested")
    manifest = {
        "gdalVersion": gdal.stdout.strip(), "projVersion": proj_version.group(1),
        "binarySha256": file_sha256(Path(binary)), "projDatabaseSha256": file_sha256(proj_database),
        "axisMapping": "traditional_gis_order", "network": False,
    }
    return {"gdalVersion": manifest["gdalVersion"], "projVersion": manifest["projVersion"], "manifestSha256": hashlib.sha256(canonical_json(manifest)).hexdigest()}


def apply_affine(coefficients: Sequence[float], pixel: Sequence[float]) -> list[float]:
    if len(coefficients) != 6:
        raise ValueError("Affine transform requires six coefficients")
    a, b, c, d, e, f = [finite_number(v, "coefficient") for v in coefficients]
    x, y = validate_point(pixel, normalized=False)
    return [a * x + b * y + c, d * x + e * y + f]


def fit_affine(
    anchors: list[dict[str, Any]], *, width: int, height: int,
    source_precision_meters: float,
    project: Callable[..., list[list[float]]] = gdal_project,
    engine: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    import numpy as np

    precision = finite_number(source_precision_meters, "sourcePrecisionMeters")
    if precision < 0:
        raise ValueError("Source precision must be known and nonnegative")
    if not 4 <= len(anchors) <= MAX_ANCHORS or width <= 0 or height <= 0:
        raise ValueError("Georeferencing requires 4..64 anchors and source dimensions")
    normalized = []
    seen_ids = set()
    seen_pixels = set()
    seen_locations = set()
    for anchor in anchors:
        if not isinstance(anchor, dict) or not isinstance(anchor.get("id"), str) or anchor["id"] in seen_ids:
            raise ValueError("Anchor IDs must be unique")
        if anchor.get("crs") != "EPSG:4326" or anchor.get("role") not in {"fit", "check"}:
            raise ValueError("Anchor requires known WGS84 coordinates and fit/check role")
        pixel = validate_point(anchor.get("pixel"), normalized=False)
        if not 0 <= pixel[0] <= width or not 0 <= pixel[1] <= height:
            raise ValueError("Anchor pixel is outside source extent")
        coordinates = validate_point(anchor.get("coordinates"), normalized=False)
        uncertainty = finite_number(anchor.get("uncertaintyMeters"), "anchor uncertaintyMeters")
        if uncertainty < 0 or not anchor.get("reference") or not anchor.get("reviewerUserId"):
            raise ValueError("Anchor requires reference, reviewer and known uncertainty")
        if tuple(pixel) in seen_pixels or tuple(coordinates) in seen_locations:
            raise ValueError("Independent anchors must have distinct source and reference locations")
        seen_ids.add(anchor["id"])
        seen_pixels.add(tuple(pixel))
        seen_locations.add(tuple(coordinates))
        normalized.append({**anchor, "pixel": pixel, "coordinates": coordinates, "uncertaintyMeters": uncertainty})
    fitting = [a for a in normalized if a["role"] == "fit"]
    checking = [a for a in normalized if a["role"] == "check"]
    if len(fitting) < 3 or not checking:
        raise ValueError("At least three fitting anchors and one independent check are required")
    extent = convex_hull([a["pixel"] for a in fitting])
    # Tiny or nearly collinear anchor distributions provide no useful coverage.
    area = abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(extent, extent[1:]))) / 2
    if area < width * height * 0.01:
        raise ValueError("Fitting anchors do not cover a usable source extent")
    if any(not inside_extent(a["pixel"], extent, strict=True) for a in checking):
        raise ValueError("Independent check is outside the fitted extent")
    # Checks never participate in selecting or fitting the transformation.
    utm_crs([a["coordinates"] for a in normalized])
    crs = utm_crs([a["coordinates"] for a in fitting])
    projected = project([a["coordinates"] for a in normalized], "EPSG:4326", crs)
    if len(projected) != len(normalized):
        raise ValueError("Incomplete projection output")
    for anchor, xy in zip(normalized, projected):
        anchor["projectedCoordinates"] = validate_point(xy, normalized=False)
    fitting = [a for a in normalized if a["role"] == "fit"]
    # Scale source axes before least squares; the condition number then measures
    # anchor degeneracy instead of arbitrary pixel units.
    matrix = np.array([[a["pixel"][0] / width, a["pixel"][1] / height, 1.0] for a in fitting])
    targets = np.array([a["projectedCoordinates"] for a in fitting])
    if np.linalg.matrix_rank(matrix) < 3 or np.linalg.cond(matrix) > 1e6:
        raise ValueError("Degenerate affine anchor fit")
    solution, _, _, _ = np.linalg.lstsq(matrix, targets, rcond=None)
    coefficients = [float(solution[0, 0] / width), float(solution[1, 0] / height), float(solution[2, 0]), float(solution[0, 1] / width), float(solution[1, 1] / height), float(solution[2, 1])]
    if abs(coefficients[0] * coefficients[4] - coefficients[1] * coefficients[3]) < 1e-12:
        raise ValueError("Affine transform collapses source geometry")
    errors = {a["id"]: math.dist(apply_affine(coefficients, a["pixel"]), a["projectedCoordinates"]) for a in normalized}
    fit_errors = [{"anchorId": a["id"], "error": errors[a["id"]]} for a in fitting]
    check_errors = [{"anchorId": a["id"], "error": errors[a["id"]]} for a in normalized if a["role"] == "check"]
    uncertainty = precision + max(a["uncertaintyMeters"] for a in normalized) + max(e["error"] for e in fit_errors) + max(e["error"] for e in check_errors)
    issues = []
    if any(e["error"] > TOLERANCE_METERS for e in check_errors):
        issues.append("independent_check_exceeds_10m")
    if uncertainty > TOLERANCE_METERS:
        issues.append("conservative_uncertainty_exceeds_10m")
    return {
        "schemaVersion": SCHEMA_VERSION, "state": "georeference_proposed",
        "sourceCrs": "IMAGE_PIXELS", "targetCrs": "EPSG:4326", "fitCrs": crs,
        "axisOrder": "longitude_latitude",
        "anchors": normalized, "coefficients": coefficients, "validityExtent": extent,
        "fitResidualsMeters": fit_errors, "independentCheckErrorsMeters": check_errors,
        "sourcePrecisionMeters": precision, "uncertaintyMeters": uncertainty,
        "toleranceMeters": TOLERANCE_METERS, "engine": dict(engine) if engine is not None else gdal_manifest(),
        "issues": issues,
    }


def geographic_geometry(
    image_geometry: Mapping[str, Any], alignment: Mapping[str, Any], *,
    width: int, height: int,
    project: Callable[..., list[list[float]]] = gdal_project,
) -> dict[str, Any]:
    """Convert only after a current human interpretation accepts the transform."""
    if alignment.get("schemaVersion") != SCHEMA_VERSION or alignment.get("state") != "georeference_accepted":
        raise ValueError("Geographic output requires an accepted affine interpretation")
    checks = alignment.get("independentCheckErrorsMeters")
    if not isinstance(checks, list) or not checks or any(finite_number(e.get("error"), "check error") > 10 or e["error"] < 0 for e in checks):
        raise ValueError("Independent check errors exceed geographic acceptance")
    if alignment.get("issues") or not 0 <= finite_number(alignment.get("uncertaintyMeters"), "uncertaintyMeters") <= 10:
        raise ValueError("Geographic uncertainty exceeds acceptance")
    kind = image_geometry.get("type")
    coords = image_geometry.get("coordinates")
    if kind == "Point":
        flat = [validate_point(coords)]
    elif kind == "LineString":
        if not isinstance(coords, list) or not 2 <= len(coords) <= 512:
            raise ValueError("Invalid bounded source LineString")
        flat = [validate_point(p) for p in coords]
    elif kind == "Polygon":
        if not isinstance(coords, list) or not 1 <= len(coords) <= 8:
            raise ValueError("Invalid bounded source Polygon")
        if any(not isinstance(r, list) or not 4 <= len(r) <= 512 or r[0] != r[-1] for r in coords):
            raise ValueError("Polygon rings must be bounded and closed")
        flat = [validate_point(p) for ring in coords for p in ring]
    else:
        raise ValueError("Unsupported geographic geometry type")
    pixels = [[p[0] * width, p[1] * height] for p in flat]
    if any(not inside_extent(p, alignment["validityExtent"]) for p in pixels):
        raise ValueError("Geographic conversion would extrapolate beyond verified extent")
    transformed = project([apply_affine(alignment["coefficients"], p) for p in pixels], alignment["fitCrs"], "EPSG:4326")
    if any(not -180 <= p[0] <= 180 or not -90 <= p[1] <= 90 for p in transformed):
        raise ValueError("Invalid WGS84 output")
    output: Any = transformed
    if kind == "Point":
        output = transformed[0]
    elif kind == "Polygon":
        offset = 0
        output = []
        for ring in coords:
            output.append(transformed[offset:offset + len(ring)])
            offset += len(ring)
    return {"type": kind, "coordinates": output}

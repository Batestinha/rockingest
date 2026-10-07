"""Closed, bounded contracts shared by the source extraction workflows.

These records are observations. They carry no human approval or Catalog identity.
All geometry here is in source-image coordinates unless a CRS is explicit.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal, TypedDict

MAX_FEATURES = 250
MAX_PATHS = 8
MAX_POINTS = 512
MAX_REGIONS = 256
MAX_IMAGE_PIXELS = 40_000_000
MAX_REGION_PIXELS = 16_000_000
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
RegionRole = Literal[
    "text", "table", "topo_label", "picture", "unknown", "map_label",
    "legend", "qr_code", "coordinate_text", "pictogram", "chart",
]
REGION_ROLES = frozenset(RegionRole.__args__)


class BoundingBox(TypedDict):
    x: float
    y: float
    width: float
    height: float


class SourceLocator(TypedDict, total=False):
    documentId: str
    pageNumber: int
    sourcePageId: str
    sourceUrl: str
    pageKey: str
    boundingBox: BoundingBox


def finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def bounded_text(value: Any, name: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError(f"{name} must be {'an optional' if empty else 'a nonempty'} string of at most {limit} characters")
    return value


def validate_bbox(value: Any) -> BoundingBox:
    if not isinstance(value, dict) or set(value) != {"x", "y", "width", "height"}:
        raise ValueError("boundingBox must contain x, y, width and height")
    box = {key: finite_number(value[key], f"boundingBox.{key}") for key in value}
    if any(v < 0 or v > 1 for v in box.values()) or box["width"] <= 0 or box["height"] <= 0:
        raise ValueError("boundingBox must be positive normalized source coordinates")
    if box["x"] + box["width"] > 1 + 1e-9 or box["y"] + box["height"] > 1 + 1e-9:
        raise ValueError("boundingBox extends beyond the source")
    return box  # type: ignore[return-value]


def pixel_box(box: Any, width: int, height: int) -> tuple[int, int, int, int]:
    valid = validate_bbox(box)
    return (
        max(0, math.floor(valid["x"] * width)),
        max(0, math.floor(valid["y"] * height)),
        min(width, math.ceil((valid["x"] + valid["width"]) * width)),
        min(height, math.ceil((valid["y"] + valid["height"]) * height)),
    )


def validate_point(value: Any, *, normalized: bool = True) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("point must have two coordinates")
    point = [finite_number(value[0], "point.x"), finite_number(value[1], "point.y")]
    if normalized and any(v < 0 or v > 1 for v in point):
        raise ValueError("image point must be normalized to [0,1]")
    return point


def validate_paths(paths: Any, *, min_points: int = 2) -> list[list[list[float]]]:
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_PATHS:
        raise ValueError(f"feature requires 1..{MAX_PATHS} paths")
    result = []
    for path in paths:
        if not isinstance(path, list) or not min_points <= len(path) <= MAX_POINTS:
            raise ValueError(f"path requires {min_points}..{MAX_POINTS} points")
        result.append([validate_point(point) for point in path])
    return result


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def validate_artifact_size(value: Any) -> None:
    if len(canonical_json(value)) > MAX_ARTIFACT_BYTES:
        raise ValueError("extraction artifact exceeds the bounded output limit")


def file_sha256(path: Path, *, io_budget: Any = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
    return digest.hexdigest()


def content_id(namespace: str, value: Any) -> str:
    return namespace + ":" + hashlib.sha256(canonical_json(value)).hexdigest()[:32]


def valid_sha256(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value

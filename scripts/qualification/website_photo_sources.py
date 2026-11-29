"""Bind a foreground reader's numbered photo observations back to the sealed web originals."""
import hashlib
import io
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, semantics
from rockingest_engine.db import stable_id
from rockingest_engine.web_gallery import media_slug
from read_website_photos import body


def supplement_images(archive, source_sha, evidence_sha):
    if archive is None:
        return {}
    with Path(archive.filename).open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    meta = json.loads(archive.read("manifest.json"))
    if (actual != evidence_sha or meta["schema"] != "rockingest.cabo-gallery-supplement.v1"
            or meta["sourceArchiveSha256"] != source_sha):
        raise ValueError("Photo supplement does not match the selected archive and digest")
    items = {item["slot"]: item for item in meta["images"]}
    if len(items) != len(meta["images"]):
        raise ValueError("Photo supplement repeats a gallery placement")
    return items


def checked_plates(directory, manifest, document, supplement=None, *, supplement_sha=None, source_sha=None):
    manifest_sha, records = manifest
    originals = {(o.get("url"), o.get("original")): (i, o)
                 for i, o in enumerate(records["originals"], 1) if o.get("image")}
    extra = supplement_images(supplement, source_sha, supplement_sha)
    result = {}
    for b in document["blocks"]:
        g = b.get("galleryItem")
        if not g:
            continue
        slot = g["index"] + 1
        reading = json.loads((Path(directory) / f"slot-{slot:02d}.json").read_bytes())
        if (reading["slot"], reading["slug"], reading["title"], reading["caption"], reading["sourceUrl"],
                reading["frozenManifestSha256"]) != (slot, g["slug"], g["title"], g["caption"], document["url"], manifest_sha):
            raise ValueError("Photo reading does not cite its source gallery placement")
        provenance = None
        if reading["evidenceSource"] == "frozen":
            member = originals.get((reading["imageUrl"], reading["originalSha256"]))
            if not member or media_slug(member[1]["url"]) != g["slug"]:
                raise ValueError("Photo reading is absent from the primary edition")
            index, original = member
        elif reading["evidenceSource"] == "supplement" and supplement is not None:
            item = extra.pop(slot, None)
            if not item or (item["slug"], item["url"], item["title"], item["sha256"], item["pixels"]) != (
                    g["slug"], reading["imageUrl"], g["title"], reading["originalSha256"], reading["pixels"]):
                raise ValueError("Supplemental photo does not match its published gallery placement")
            raw = body(supplement, item["sha256"])
            if len(raw) != item["bytes"] or media_slug(item["url"]) != g["slug"]:
                raise ValueError("Supplemental photo differs from the capture receipt")
            index = len(records["originals"]) + slot
            original = {"url": item["url"], "original": item["sha256"], "image": item["sha256"]}
            provenance = {"supplementSha256": supplement_sha, "fetchedAtUtc": item["fetchedAtUtc"],
                          "gallerySlot": slot, "sectorUrl": document["url"]}
        else:
            continue
        result[slot] = {"reading": reading, "original": original, "gallery": g, "block": b,
                        "pageNumber":len(records["documents"])+index, "supplementReceipt": provenance}
    if extra:
        raise ValueError("Photo supplement contains images outside the checked sector placements")
    return result


def reliable_marks(plate, label):
    return [m for m in plate["reading"].get("marks", ()) if m.get("label") == label and
            m.get("ocr") == m.get("glyph") == label and m.get("ocrConfidence", 0) >= 65 and
            m.get("glyphScore", 0) >= .62]


def matched_views(entry, plates, primary, languages):
    refs = {}
    for ref in entry["legends"]:
        refs.setdefault((ref["slot"], ref["label"], ref["name"], ref["grade"]), []).append(ref)
    result = []
    for (slot, label, _, _), variants in refs.items():
        if slot not in plates or {r["citation"]["language"] for r in variants} != languages:
            continue
        plate = plates[slot]
        # Featured routes have their own legend. Old pitch numbers can remain on
        # the same image. Resolving a name alone does not identify the right ink.
        if label != entry["label"] or plate.get("renumbered"):
            continue
        src = next((r for r in variants if r["citation"]["sourceUrl"] == primary), None)
        marks = reliable_marks(plate, label)
        if src and marks:
            result.append((slot, src, marks))
    return result


def register_photo(db, version, archive, plate):
    item, reading, g = plate["original"], plate["reading"], plate["gallery"]
    number = plate["pageNumber"]
    original, image = (body(archive, item[k]) for k in ("original", "image"))
    with Image.open(io.BytesIO(original)) as full, Image.open(io.BytesIO(image)) as frame:
        width, height = frame.size
        if list(full.size) != reading["pixels"] or abs((full.width/full.height)/(width/height)-1) > .004:
            raise ValueError("Photo coordinate frame differs from the source")
    if blobs.put(original) != item["original"] or blobs.put(image) != item["image"]:
        raise ValueError("Photo bytes changed during staging")
    unit = stable_id(version["id"], "archived-website-image", item["url"], item["original"])
    pid = stable_id(unit, "page")
    receipt = {"originalSha256": item["original"], "imageSha256": item["image"], "sourceUrl": item["url"],
               **(plate.get("supplementReceipt") or {})}
    db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                  VALUES (%s,%s,'foreground_photo_check',%s,%s,%s,now()) ON CONFLICT DO NOTHING""",
               (unit, version["id"], str(pid), Jsonb({"url": item["url"]}), Jsonb(receipt)))
    db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,url,blob,sha256,image_blob,width,height)
                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
               (pid, version["id"], unit, number, g["slug"], "", item["url"], item["original"],
                item["original"], item["image"], width, height))
    result = db.execute("SELECT * FROM pages WHERE id=%s", (pid,)).fetchone()
    if not result or (result["sha256"], result["image_blob"], result["number"]) != (item["original"], item["image"], number):
        raise ValueError("Staged gallery page conflicts with the citation")
    return result, unit


def ink_coverage(rgb, points, colour):
    channel = {"red": 0, "green": 1, "blue": 2}.get(colour)
    if channel is None or len(points) < 2 or any(len(p) != 2 or not all(0 <= v <= 1 for v in p) for p in points):
        return 0.
    h,w = rgb.shape[:2]
    radius = max(2, round(max(w,h)*.0028))
    samples = 0
    coloured = 0
    for a, b in zip(points, points[1:]):
        length = math.hypot((a[0]-b[0])*w, (a[1]-b[1])*h)
        for i in range(steps := max(1, math.ceil(length / max(1, radius)))):
            x, y = (round((v+(q-v)*i/steps)*size) for v,q,size in zip(a,b,(w,h),strict=True))
            patch = rgb[max(0,y-radius):min(h,y+radius+1), max(0,x-radius):min(w,x+radius+1)]
            others = [c for c in (0,1,2) if c != channel]
            local = patch[...,channel].astype(np.int16)
            coloured += bool(np.any((local >= 60) & (local >= patch[...,others[0]].astype(np.int16)+30)
                                    & (local >= patch[...,others[1]].astype(np.int16)+30)))
            samples += 1
    return coloured / max(1, samples)


def visual_fields(photo, plate, ref, marks, rgb):
    reading = plate["reading"]
    width, height = reading["pixels"]
    mark = max(marks, key=lambda r: r["ocrConfidence"])
    rx, ry = mark["radiusPixels"]/width, mark["radiusPixels"]/height
    left, top = max(0, mark["x"]-rx), max(0, mark["y"]-ry)
    region = {"x": left, "y": top, "width": min(1,mark["x"]+rx)-left, "height": min(1,mark["y"]+ry)-top}
    cite = semantics.citation(photo, ref["quote"], region)
    cite["locator"].update(plate.get("supplementReceipt") or {})
    cite["locator"].update(gallerySlot=ref["slot"], sourceBlock=ref["citation"], printedLabel=ref["label"],
                           sourceOriginalSha256=reading["originalSha256"], numeralEvidence=marks)
    value = {"imageSha256": photo["image_blob"], "meaning": reading["title"], "label": ref["label"]}
    fields = {"rock_photo": {**value, "geometry": {"type": "box", "points": [{"x":0,"y":0},{"x":1,"y":1}]}}}
    found = [l for l in reading["lines"] if l["label"] == ref["label"]]
    if len(found) == 1:
        line = found[0]
        start = line["points"][0]
        if any(m["colour"] == line["colour"] and math.dist(start, (m["x"],m["y"])) < .006 for m in marks):
            coverage = ink_coverage(rgb, line["points"], line["colour"])
            if coverage >= .98:
                cite["locator"]["originalInkCoverage"] = round(coverage, 5)
                fields["topo_line"] = {**value, "geometry": {"type":"polyline", "points":[{"x":x,"y":y} for x,y in line["points"]]}}
    return cite, fields

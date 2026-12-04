"""Read separately framed photographs and printed keys on a single gallery sheet."""
from collections import defaultdict
from io import BytesIO
from itertools import pairwise
import re
import subprocess
from time import monotonic

import cv2
import numpy as np
from PIL import Image

from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import normalized


RECIPE = "bordered-composite-photo-panels-v3"
MAX_FRAME = 1100
MAX_NATIVE_PIXELS = 24_000_000
OCR_SECONDS = 40
NUMBERED_LINE = re.compile(r"^(\d{1,3})\s*[-–—.:)]\s*(.*)$")
INK_THRESHOLDS = (39, 34, 20)
MAX_GLYPHS = 72
MAX_COLOUR_KEY_ROWS = 8


def background_coverage(rgb):
    """Measure a flat backdrop even when the small lettering is very noisy."""
    data = rgb[::3, ::3].reshape(-1, 3).astype(np.int16)
    if not len(data):
        return 0.
    palette = data // 16
    counts = np.bincount(palette @ [256, 16, 1], minlength=4096)
    best = int(counts.argmax())
    base = np.median(data[(palette @ [256, 16, 1]) == best], axis=0)
    return float((np.max(np.abs(data-base), axis=1) <= 23).mean())


def straight_edges(rgb):
    """A sheet border crosses nearly the whole perpendicular axis."""
    data = rgb.astype(np.int16)
    differences = np.abs(data[:, 4:] - data[:, :-4]).max(axis=2)
    strength = (differences >= 27).mean(axis=0)
    candidates = np.flatnonzero(strength >= .86) + 2
    groups = np.split(candidates, np.flatnonzero(np.diff(candidates) > 5) + 1)
    return [int(np.floor(np.mean(group) + .5)) for group in groups if len(group) and group[-1]-group[0] <= 12]


def horizontal_legend(rgb):
    height, width = rgb.shape[:2]
    candidates = []
    for y in straight_edges(rgb[:, 3:width-3].transpose(1, 0, 2)):
        if height*.075 <= y <= height*.32 and background_coverage(rgb[:y]) >= .52:
            candidates.append(([0, y, width, height], [0, 0, width, y]))
        elif height*.68 <= y <= height*.925 and background_coverage(rgb[y:]) >= .52:
            candidates.append(([0, 0, width, y], [0, y, width, height]))
    return candidates


def layout(rgb):
    """Bound the reader to two photographic panes sharing a printed sheet."""
    h, w = rgb.shape[:2]
    if min(h, w) < 280 or not 1.07 <= w/h <= 2.5:
        return None
    spread = cv2.dilate(rgb, np.ones((3, 3), np.uint8)) - cv2.erode(rgb, np.ones((3, 3), np.uint8))
    quiet = spread.max(axis=2) <= 12
    edges = [x for x in straight_edges(rgb) if .20*w <= x <= .80*w]
    candidates = []
    for a, b in pairwise(edges):
        width = b-a
        if not .012*w <= width <= .30*w or any(quiet[:, x:y].mean() >= .65 for x, y in ((0, a), (b, w))):
            continue
        if width <= .10*w and quiet[:, a+2:b-2].mean() >= .56:
            candidates.append((a, b, "separate_keys"))
        elif width >= .075*w and background_coverage(rgb[:, a+3:b-3]) >= .59:
            candidates.append((a, b, "shared_key"))
    if not candidates:
        return None
    dividers = [[a, 0, b, h] for a, b, _ in candidates]
    if len(candidates) != 1:
        return {"holds": [{"code": "composite_divider_ambiguous", "candidateBoxes": dividers[:8]}]}
    left, right, mode = candidates[0]
    photos = [[0, 0, left, h], [right, 0, w, h]]
    if mode == "shared_key":
        return {"layout": mode, "divider": dividers[0], "sharedLegend": dividers[0],
                "panels": [{"box": box} for box in photos], "holds": []}
    panels = []
    for l, t, r, b in photos:
        choices = horizontal_legend(rgb[t:b, l:r])
        if len(choices) != 1:
            return {"holds": [{"code": "composite_local_legend_unresolved", "box": [l, t, r, b],
                               "divider": dividers[0], "candidateBoxes": [
                                   [p+o for p, o in zip(legend, (l, t, l, t))] for _, legend in choices[:8]]}]}
        photo, legend = choices[0]
        panels.append({"box": [p+o for p, o in zip(photo, (l, t, l, t))],
                       "legend": [p+o for p, o in zip(legend, (l, t, l, t))]})
    return {"layout": mode, "divider": dividers[0], "panels": panels, "holds": []}


def numeral_tiles(mask, sizes):
    _, ids, stats, _ = cv2.connectedComponentsWithStats(mask)
    parts = [(int(x), int(y), int(w), int(h), i) for i, (x, y, w, h, area) in enumerate(stats[1:], 1)
             if sizes[0] <= h <= sizes[1] and .19*h <= w <= 1.16*h and area >= max(10, .16*w*h)]
    if len(parts) > MAX_GLYPHS:
        return None
    result = []
    taken = set()
    for x, y, w, h, i in sorted(parts):
        if i in taken:
            continue
        taken.add(i)
        neighbours = [(a, b, u, v, j) for a, b, u, v, j in parts if j not in taken
                      and 0 <= a-x-w <= .45*h and abs(y-b) <= .28*h and abs(y+h-b-v) <= .28*h]
        # Send nearby components to OCR together when their baselines agree.
        pair = min(neighbours, default=None)
        left, top, right, bottom = x, y, x+w, y+h
        if pair:
            a, b, u, v, j = pair
            taken.add(j)
            top, right, bottom = min(y, b), a+u, max(y+h, b+v)
        tile = ids[top:bottom, left:right]
        mask = (tile == i) | ((tile == pair[4]) if pair else False)
        result.append(([left, top, right, bottom], mask.astype(np.uint8)))
    return result


def box_match(a, b):
    w, h = min(a[2], b[2])-max(a[0], b[0]), min(a[3], b[3])-max(a[1], b[1])
    return (w > 0 and h > 0 and w*h >= .49*max((p[2]-p[0])*(p[3]-p[1]) for p in (a, b)))


def nearby_pigment(contrast, glyph, *, nearest=False):
    x, y, X, Y = glyph
    glyph_height = Y-y
    radius = round(glyph_height*2.7)
    left, top = max(0, x-radius), max(0, y-radius)
    right, bottom = min(contrast.shape[1], X+radius), min(contrast.shape[0], Y+radius)
    ink = (contrast[top:bottom, left:right] >= 14).astype(np.uint8)
    ink[max(0, y-top-3):Y-top+3, max(0, x-left-3):X-left+3] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    measured = [(max(w, h), [left+a, top+b, left+a+w, top+b+h]) for a, b, w, h, area in stats[1:]
                if max(w, h) >= glyph_height*1.6 and area <= max(w, h)*glyph_height*.34]
    if nearest and measured:
        def distance(item):
            _, (a, c, u, v) = item
            return (max(0, x-u, a-X)**2 + max(0, y-v, c-Y)**2, -item[0])

        return min(measured, key=distance)[1]
    return max(measured, default=(0, None))[1]


def colour_contrasts(image):
    r, g, b = np.moveaxis(image.astype(np.int16), 2, 0)
    return {"green": g-np.maximum(r, b), "red": r-np.maximum(g, b), "blue": b-np.maximum(r, g),
            "cyan": np.minimum(g, b)-r, "yellow": np.minimum(r, g)-b}


def panel_numerals(rgb, box, height, deadline):
    """Keep independently localized numeral ink only. A line is a separate observation."""
    from numbered_web_photo import ocr_discs

    left, top, right, bottom = box
    pigments = colour_contrasts(rgb[top:bottom, left:right])
    sizes = max(8, round(height*.011)), max(19, round(height*.044))
    marks, holds = [], []
    for pigment, contrast in pigments.items():
        buckets = [numeral_tiles((contrast >= th).astype(np.uint8), sizes) for th in INK_THRESHOLDS]
        if any(group is None for group in buckets):
            holds.append({"code": "composite_numeral_capacity", "box": box, "pigment": pigment})
            continue
        track = []
        for tier, cells in zip(INK_THRESHOLDS, buckets, strict=True):
            for bounds, bitmap in cells:
                matching = [group for group in track if box_match(group[0][1], bounds)]
                if len(matching) == 1 and not any(level == tier for level, _, _ in matching[0]):
                    matching[0].append((tier, bounds, bitmap))
                elif not matching:
                    track.append([(tier, bounds, bitmap)])
        observations = [group for group in track if len(group) >= 2]
        flat = [item for group in observations for item in group]
        result = ocr_discs([bitmap for _, _, bitmap in flat], deadline=deadline)
        offset = 0
        for group in observations:
            votes = []
            for tier, bounds, _ in group:
                text, confidence = result.get(offset, ("", 0.))
                offset += 1
                if re.fullmatch(r"[1-9]\d{0,2}", text) and confidence >= 64:
                    votes.append({"threshold": tier, "number": text, "confidence": confidence})
            if len(votes) < 2:
                continue
            native = [n+shift for n, shift in zip(group[0][1], (left, top, left, top))]
            strong, second = votes[:2]
            if strong["number"] != second["number"]:
                holds.append({"code": "composite_panel_numeral_ambiguous", "box": native,
                              "pigment": pigment, "observations": votes})
            elif max(strong["confidence"], second["confidence"]) >= 75:
                nearby = nearby_pigment(contrast, group[0][1])
                if nearby is None:
                    holds.append({"code": "composite_numeral_context_unverified", "box": native,
                                  "pigment": pigment, "observations": votes})
                else:
                    witness = [int(n)+shift for n, shift in zip(nearby, (left, top, left, top))]
                    marks.append({"number": strong["number"], "box": native, "pigment": pigment,
                                  "nearbyPigmentBox": witness, "observations": votes})
    result = []
    for mark in marks:
        overlaps = [m for m in marks if box_match(mark["box"], m["box"])]
        if len({m["number"] for m in overlaps}) > 1:
            holds.append({"code": "composite_panel_numeral_ambiguous", "box": mark["box"], "observations": overlaps[:4]})
        elif not any(box_match(mark["box"], old["box"]) for old in result):
            result.append(mark)
    if len(holds) > 24 or len(result) > 32:
        holds = holds[:24]+[{"code": "composite_panel_observation_limit", "box": box}]
    return result[:32], holds


def colour_key_rows(rgb, legend):
    """Use a distinguishable printed paint only for its unique numbered key row."""
    if not legend["heading"] or not 2 <= len(legend["rows"]) <= MAX_COLOUR_KEY_ROWS:
        return {}
    found = defaultdict(list)
    for row in legend["rows"]:
        a, b, c, d = row["box"]
        counts = sorted((int(np.count_nonzero(channel >= 28)), colour)
                        for colour, channel in colour_contrasts(rgb[b:d, a:c]).items())
        (count, colour), (runner, _) = counts[-1], counts[-2]
        if count >= max(18, .07*(d-b)*(c-a)) and count >= 4*runner:
            found[colour].append(row)
    if len(found) < 2:
        return {}
    return {colour: rows[0] for colour, rows in found.items() if len(rows) == 1 and
            sum(row["number"] == rows[0]["number"] for row in legend["rows"]) == 1 and
            re.fullmatch(r"[1-9]\d", rows[0]["number"])}


def panel_ink_candidates(contrast, min_height, max_height, deadline):
    """Form whole numerals on different local contrast masks at the source resolution."""
    from numbered_web_photo import ocr_discs

    narrow, wide = (contrast-cv2.morphologyEx(contrast, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
                    for size in (5, 7))
    candidates = []
    masks = ((narrow, 30, False), (narrow, 36, False), (wide, 36, False), (wide, 45, True),
             (contrast, 45, False), (narrow, 56, False), (wide, 56, False))
    for index, (channel, level, join) in enumerate(masks):
        mask = (channel >= level).astype(np.uint8)
        if join:
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
        tiles = numeral_tiles(mask, (min_height, max_height))
        if tiles is None:
            continue
        tiles = [(bounds, bitmap) for bounds, bitmap in tiles if 1.15 <= bitmap.shape[1]/bitmap.shape[0] <= 2.35]
        reads = ocr_discs([bitmap for _, bitmap in tiles], deadline=deadline)
        for offset, (bounds, _) in enumerate(tiles):
            text, confidence = reads.get(offset, ("", 0.))
            if re.fullmatch(r"[1-9]\d", text) and confidence >= 76:
                candidates.append({"number": text, "confidence": confidence, "box": bounds, "mask": index})
    return candidates, narrow


def isolated_panel_number(contrast, bounds):
    """Reject the numeric prefix of a longer on-image note."""
    x, y, X, Y = bounds
    h = Y-y
    a, b = max(0, x-round(.65*h)), min(contrast.shape[1], X+round(.65*h))
    if a == x or b == X:
        return False
    mask = (contrast[y:Y, a:b] >= 22).astype(np.uint8)
    mask[:, x-a:X-a] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    return not any(.45*h <= t <= .96*h and .26*h <= w <= 1.2*h and area >= .19*w*t
                   and top+t >= .72*h for _, top, w, t, area in stats[1:])


def colour_key_numerals(rgb, panel, height, deadline):
    """Recheck a locally keyed colour without substituting the key for photo ink."""
    legend = panel["legend"]
    keyed = colour_key_rows(rgb, legend)
    if not keyed:
        return []
    panel["colourKeyRows"] = [{"number": row["number"], "box": row["box"], "pigment": colour}
                              for colour, row in keyed.items()]
    left, top, right, bottom = panel["box"]
    contrasts = colour_contrasts(rgb[top:bottom, left:right])
    marks = []
    for colour, row in keyed.items():
        number = row["number"]
        candidates, detail = panel_ink_candidates(contrasts[colour], max(6, round(.010*height)),
                                                  max(18, round(.044*height)), deadline)
        possible = []
        for seen in candidates:
            if seen["number"] != number:
                continue
            overlaps = [match for match in candidates if box_match(seen["box"], match["box"])]
            same = [match for match in overlaps if match["number"] == number]
            if len({match["mask"] for match in same}) < 2 or max(match["confidence"] for match in same) < 82 or any(
                    len({match["mask"] for match in overlaps if match["number"] == another}) >= 2
                    for another in {match["number"] for match in overlaps}-{number}):
                continue
            box = seen["box"]
            if not isolated_panel_number(detail, box):
                continue
            near = nearby_pigment(detail, box, nearest=True)
            if near is None:
                continue
            if not any(box_match(box, existing[0]) for existing in possible):
                possible.append((box, near, same))
        if len(possible) != 1:
            continue
        box, near, votes = possible[0]

        def original(bounds):
            return [int(value)+offset for value, offset in zip(bounds, (left, top, left, top))]

        marks.append({"number": number, "box": original(box), "pigment": colour, "nearbyPigmentBox": original(near),
                      "colourKey": {"box": row["box"], "number": number},
                      "observations": [{**{k: vote[k] for k in ("mask", "number", "confidence")},
                                        "box": original(vote["box"])} for vote in votes]})
        reread_colour_key_name(rgb, legend, row, colour, deadline)
    return marks


def reread_colour_key_name(rgb, legend, row, colour, deadline):
    """Retain corroborated optical text separately from the original OCR."""
    from website_description_sheets import source_languages, words

    bands = {"cyan": (1, 2), "yellow": (0, 1)}.get(colour)
    if not bands:
        return
    a, b, c, d = row["box"]
    left, top, right, bottom = legend["box"]
    box = [max(left, a-5), max(top, b-2), min(right, c+5), min(bottom, d+3)]
    a, b, c, d = box
    observations = []
    for band in bands:
        ink = 255-rgb[b:d, a:c, band]
        levels = np.percentile(ink, (5, 95))
        if levels[1]-levels[0] < 25:
            return
        ink = ((ink.astype(float)-levels[0])*255/(levels[1]-levels[0])).clip(0, 255).astype(np.uint8)
        enlarged = cv2.resize(ink, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        padded = cv2.copyMakeBorder(enlarged, 15, 15, 15, 15, cv2.BORDER_CONSTANT, value=255)
        tokens = words(padded, 7, source_languages(), timeout=min(6, max(0, deadline-monotonic())))
        text = " ".join(token["text"] for token in tokens)
        matched = NUMBERED_LINE.match(text)
        if not matched or matched[1] != row["number"]:
            return
        name, separator, _ = matched[2].partition(",")
        name = name.strip()
        if not separator or not re.fullmatch(r"[^\W\d_][^\d]{1,110}", name):
            return
        confidence = min(max((token["confidence"] for token in tokens if normalized(token["text"]) == word), default=0.)
                         for word in normalized(name).split())
        observations.append({"name": name, "text": text[:240], "channel": band, "nameConfidence": round(confidence, 2)})
    if (normalized(observations[0]["name"]) == normalized(observations[1]["name"])
            and min(obs["nameConfidence"] for obs in observations) >= 60
            and max(obs["nameConfidence"] for obs in observations) >= 85):
        row["colourKeyName"] = {"name": observations[0]["name"], "box": box, "observations": observations}


def contained_prefix(fragment, numeral):
    a, b = fragment["box"], numeral["box"]
    width = min(a[2], b[2])-max(a[0], b[0])
    height = min(a[3], b[3])-max(a[1], b[1])
    numbers = {vote["number"] for vote in fragment.get("observations", ()) if "number" in vote}
    return (fragment["pigment"] == numeral["pigment"] and len(numbers) == 1
            and len(next(iter(numbers))) == 1 and numeral["number"].startswith(next(iter(numbers)))
            and width > 0 and height > 0 and width*height >= .85*(a[2]-a[0])*(a[3]-a[1]))


def merge_key_numerals(panel, supplemental):
    for mark in supplemental:
        overlaps = [m for m in panel["numerals"] if box_match(m["box"], mark["box"])]
        if overlaps and any(old["number"] != mark["number"] or old["pigment"] != mark["pigment"] for old in overlaps):
            panel["numerals"] = [old for old in panel["numerals"] if old not in overlaps]
            panel["holds"].append({"code": "composite_panel_numeral_ambiguous", "box": mark["box"],
                                   "observations": [*overlaps, mark]})
            continue
        superseded = [issue for issue in panel["holds"] if issue["code"] == "composite_numeral_context_unverified"
                      and contained_prefix(issue, mark)]
        if superseded:
            mark["partialObservations"] = superseded
            panel["holds"] = [issue for issue in panel["holds"] if issue not in superseded]
        panel["numerals"] = [old for old in panel["numerals"] if old not in overlaps]+[mark]


def legend_text(rgb, box, title, deadline):
    from website_description_sheets import source_languages, words

    left, top, right, bottom = box
    left, top, right, bottom = left+2, top+2, right-2, bottom-2
    crop = rgb[top:bottom, left:right]
    median = float(np.median(crop))
    white = 255-np.clip((crop.min(axis=2).astype(float)-median)*4, 0, 255).astype(np.uint8)
    swatches = (cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY), *np.moveaxis(crop, 2, 0), white)
    scale = min(3., 2200/max(crop.shape[:2]))
    headings, rows = [], []
    languages = source_languages()
    for channel in swatches:
        enlarged = cv2.resize(channel, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        lines = defaultdict(list)
        for word in words(enlarged, 6, languages, timeout=min(35, max(0, deadline-monotonic()))):
            lines[word["line"]].append(word)
        for line in lines.values():
            text = " ".join(w["text"] for w in line)
            confidence = round(sum(w["confidence"] for w in line)/len(line), 2)
            if confidence < 58:
                continue
            loc = (min(w["x"] for w in line), min(w["y"] for w in line),
                   max(w["x"]+w["w"] for w in line), max(w["y"]+w["h"] for w in line))
            bounds = [int(round(value/scale))+shift for value, shift in zip(loc, (left, top, left, top))]
            observation = {"text": text[:240], "box": bounds, "ocrConfidence": confidence}
            match = NUMBERED_LINE.match(text)
            if match:
                number, detail = match.groups()
                name = detail.split(",", 1)[0].strip()
                legible = 2 <= len(name) <= 120 and not any(ch.isdigit() for ch in name)
                if (legible or not detail.strip()) and not any(
                        row["number"] == number and normalized(row["name"] or "") == normalized(name) for row in rows):
                    rows.append({**observation, "number": number, "name": name or None})
            elif (bounds[1] < top+.62*(bottom-top) and re.fullmatch(r"[^\W\d_][^\d]{3,110}", text)
                  and all(ch.isalpha() or ch in " '-" for ch in text)):
                headings.append(observation)
    if title:
        headings = [row for row in headings if normalized(row["text"]) == normalized(title)]
    else:
        first_row = min((row["box"][1] for row in rows), default=bottom)
        headings = [row for row in headings if row["box"][3] <= first_row+2]
    heading = max(headings, key=lambda row: (row["ocrConfidence"], row["box"][3]-row["box"][1]), default=None)
    return {"box": box, "heading": heading, "rows": sorted(rows, key=lambda r: (r["box"][1], -r["ocrConfidence"]))[:32]}


def read_sheet(raw, original_sha, gallery_title):
    """Keep sheet coordinates in the original file's pixel frame."""
    with Image.open(BytesIO(raw)) as photo:
        width, height = photo.size
        if width*height > MAX_NATIVE_PIXELS or min(width, height) < 280:
            return None
        photo.thumbnail((MAX_FRAME, MAX_FRAME), Image.Resampling.BOX)
        rgb = np.asarray(photo.convert("RGB"))
    working_height, working_width = rgb.shape[:2]
    frame = layout(rgb)
    if not frame:
        return None
    deadline = monotonic()+OCR_SECONDS
    completed = []
    interrupted_box = frame.get("divider")
    try:
        shared = frame.pop("sharedLegend", None)
        if shared:
            frame["sharedLegend"] = legend_text(rgb, shared, gallery_title, deadline)
        for panel in frame.get("panels", ()):
            interrupted_box = panel["box"]
            if "legend" in panel:
                panel["legend"] = legend_text(rgb, panel["legend"], None, deadline)
            panel["numerals"], panel["holds"] = panel_numerals(rgb, panel["box"], working_height, deadline)
            completed.append(panel)
        # Preserve the measurements from the ordinary pass even if the bounded
        # second pass exhausts the page-wide OCR deadline.
        for panel in completed:
            if "legend" not in panel:
                continue
            interrupted_box = panel["box"]
            merge_key_numerals(panel, colour_key_numerals(rgb, panel, working_height, deadline))
    except (FileNotFoundError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        frame["holds"].append({"code": "composite_optical_reader_unavailable", "box": interrupted_box,
                               "candidateBoxes": [p["box"] for p in frame.get("panels", ())[len(completed):]],
                               "reason": type(error).__name__})
        frame["panels"] = completed

    def native(rectangle):
        scale = (width/working_width, height/working_height)
        return [round(value*scale[i % 2]) for i, value in enumerate(rectangle)]

    def scale_boxes(value):
        if isinstance(value, dict):
            for key, entry in value.items():
                if key in ("box", "divider"):
                    value[key] = native(entry)
                elif key == "candidateBoxes":
                    value[key] = [native(box) for box in entry]
                elif key == "nearbyPigmentBox":
                    value[key] = native(entry)
                else:
                    scale_boxes(entry)
        elif isinstance(value, list):
            for entry in value:
                scale_boxes(entry)

    scale_boxes(frame)
    native_pixels,analysis_pixels = [width,height],[working_width,working_height]
    for panel in frame.get("panels", ()):
        panel["id"] = digest([original_sha, panel["box"]])
        if panel.get("colourKeyRows"):
            from website_composite_strokes import native_frame_holds, trace_panel

            if native_pixels==analysis_pixels:
                panel["solidStrokes"],panel["solidStrokeHolds"] = trace_panel(rgb,panel,original_sha)
            else:
                panel["solidStrokeHolds"] = native_frame_holds(panel,native_pixels,analysis_pixels,MAX_FRAME)
    return {**frame,"recipe":RECIPE,"originalSha256":original_sha,"pixels":native_pixels,"analysisPixels":analysis_pixels}

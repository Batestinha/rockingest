"""Read numbered coloured discs from a publisher's annotated photo at native resolution."""
from functools import lru_cache
import csv
import io
import re
import subprocess

import cv2
import numpy as np

from numbered_photo_lines import read_digit


HUES = {"blue": [(100, 139)], "green": [(44, 88)], "red": [(0, 9), (170, 179)]}


@lru_cache(maxsize=64)
def circle_grid(radius):
    span = radius * 2
    y, x = np.mgrid[-span:span + 1, -span:span + 1]
    return np.hypot(x, y) / radius


def colour_mask(hsv, colour):
    mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
    for low, high in HUES[colour]:
        mask |= cv2.inRange(hsv, (low, 150, 65), (high, 255, 255))
    return mask


def disc_centres(mask):
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    distance = cv2.distanceTransform(closed, cv2.DIST_L2, 5)
    peaks = (distance == cv2.dilate(distance, np.ones((7, 7), dtype=np.uint8))) & (distance >= 4.7) & (distance < 35)
    count, _, _, centres = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    height, width = mask.shape
    found = []
    for raw_x, raw_y in centres[1:count]:
        x, y = round(raw_x), round(raw_y)
        radius = round(float(distance[y, x]))
        if radius < 5 or x < 2 * radius or y < 2 * radius or x + 2 * radius >= width or y + 2 * radius >= height:
            continue
        area = mask[y-2*radius:y+2*radius+1, x-2*radius:x+2*radius+1] != 0
        ring = circle_grid(radius)
        # Distinguish filled discs from stroke intersections and coloured rock.
        inside = area[ring <= .92].mean()
        shell = area[(ring >= 1.15) & (ring < 1.55)].mean()
        if inside >= .61 and shell <= .35 and inside - shell >= .39:
            found.append((x, y, radius))
    return found


def glyph_bitmap(rgb, x, y, radius):
    cx, cy, r = round(x), round(y), max(2, round(radius))
    crop = rgb[cy-r:cy+r+1, cx-r:cx+r+1]
    if crop.shape[:2] != (2*r+1, 2*r+1):
        return None
    yy, xx = np.ogrid[-r:r+1, -r:r+1]
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    return ((hsv[:, :, 1] < 104) & (hsv[:, :, 2] >= 152) & (xx**2 + yy**2 < (.9*r)**2)).astype(np.uint8)


def read_disc(ink):
    if ink is None:
        return None
    r = ink.shape[0] // 2
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    parts = []
    for i, (left, top, w, h, area) in enumerate(stats[1:], 1):
        if area >= max(2, r*r*.008):
            parts.append((int(left), int(top), int(w), int(h), i))
    if not 1 <= len(parts) <= 5:
        return None
    max_h = max(p[3] for p in parts)
    if not .64*r <= max_h <= 1.6*r:
        return None
    digits, scores = [], []
    for left, top, w, h, i in sorted(parts):
        if h <= .38*max_h and top > r and w < .48*max_h:
            digits.append(".")
        else:
            glyph = labels[top:top+h, left:left+w] == i
            match = read_digit(glyph)
            if h >= .72*r and .20 <= w/h <= .61:
                # A sans-serif 1 with a flag but no base is narrower than the
                # PDF font templates. Its lower stroke stays straight.
                bottom = glyph[round(.44*h):round(.94*h)]
                yy, xx = np.nonzero(bottom)
                if (len(yy) and xx.max()-xx.min()+1 <= .73*w and xx.min() >= .22*w
                        and bottom.sum(axis=0).max() >= .91*bottom.shape[0]
                        and np.any(glyph[:round(.42*h), :max(1,round(.24*w))])):
                    match = "1", .9
            if not match:
                return None
            digits.append(match[0])
            scores.append(match[1])
    value = "".join(digits)
    if not scores or value[0] == "." or value[-1] == "." or value.count(".") > 1:
        return None
    return value, min(scores)


def ocr_discs(images):
    results = {}
    for start in range(0, len(images), 24):
        batch = images[start:start+24]
        sheet = np.full((72*len(batch), 220), 255, dtype=np.uint8)
        for i, bitmap in enumerate(batch):
            if bitmap is None or not bitmap.any():
                continue
            ys, xs = np.nonzero(bitmap)
            crop = bitmap[ys.min():ys.max()+1, xs.min():xs.max()+1]
            width = min(185, max(1, round(39 * crop.shape[1] / crop.shape[0])))
            text = cv2.resize((1-crop)*255, (width, 39), interpolation=cv2.INTER_CUBIC)
            sheet[72*i+15:72*i+54, 20:20+width] = text
        ok, png = cv2.imencode(".png", sheet)
        if not ok:
            raise ValueError("Cannot encode the printed-number crops")
        call = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6", "-c",
                               "tessedit_char_whitelist=0123456789.", "tsv"], input=png.tobytes(),
                              capture_output=True, timeout=30, check=True)
        for word in csv.DictReader(io.StringIO(call.stdout.decode()), delimiter="\t"):
            if word["level"] != "5" or not re.fullmatch(r"\d{1,3}(?:\.\d+)?", word["text"]):
                continue
            row = (int(word["top"]) + int(word["height"]) // 2) // 72
            if 0 <= row < len(batch):
                results[start + row] = word["text"], round(float(word["conf"]), 2)
    return results


def printed_discs(rgb):
    height, width = rgb.shape[:2]
    scale = min(1., 1400 / max(width, height))
    small = cv2.resize(rgb, (round(width*scale), round(height*scale)), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    marks, bitmaps = [], []
    for colour in HUES:
        for x, y, radius in disc_centres(colour_mask(hsv, colour)):
            bitmap = glyph_bitmap(rgb, x / scale, y / scale, radius / scale)
            if bitmap is None or not .018 < bitmap.mean() < .42:
                continue
            bitmaps.append(bitmap)
            marks.append({"colour": colour, "x": round(x / (width * scale), 6),
                          "y": round(y / (height * scale), 6), "radiusPixels": round(radius / scale, 2)})
    ocr = ocr_discs(bitmaps)
    for i, (bitmap, mark) in enumerate(zip(bitmaps, marks, strict=True)):
        template = read_disc(bitmap)
        reading = ocr.get(i)
        if reading:
            mark.update(ocr=reading[0], ocrConfidence=reading[1])
        if template:
            mark.update(glyph=template[0], glyphScore=template[1])
        mark["label"] = (reading[0] if reading and (reading[1] >= 72 or template and template[0] == reading[0])
                         else template[0] if template and not reading and template[1] >= .83 else None)
    return marks

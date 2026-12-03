"""Read numbered coloured discs from a publisher's annotated photo at native resolution."""
from functools import lru_cache
import csv
import io
import re
import subprocess

import cv2
import numpy as np

from numbered_photo_lines import glyphs, normalized, read_digit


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


def disc_centres(mask, edge=False):
    """Centres of filled discs in a colour mask.

    With edge set, a disc printed against the photo's edge also counts when all
    of it lies inside the photo; the photo stops where its unpainted shell would
    be measured, and nothing is painted beyond it.
    """
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    distance = cv2.distanceTransform(closed, cv2.DIST_L2, 5)
    peaks = (distance == cv2.dilate(distance, np.ones((7, 7), dtype=np.uint8))) & (distance >= 4.7) & (distance < 35)
    count, _, _, centres = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    height, width = mask.shape
    margin = 70
    padded = np.pad(mask != 0, margin) if edge else None
    found = []
    for raw_x, raw_y in centres[1:count]:
        x, y = round(raw_x), round(raw_y)
        radius = round(float(distance[y, x]))
        if radius < 5:
            continue
        if x < 2 * radius or y < 2 * radius or x + 2 * radius >= width or y + 2 * radius >= height:
            if not edge or x - radius < 1 or y - radius < 1 or x + radius >= width - 1 or y + radius >= height - 1:
                continue
            area = padded[y+margin-2*radius:y+margin+2*radius+1, x+margin-2*radius:x+margin+2*radius+1]
        else:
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


def counters(glyph):
    background = 1-np.pad((glyph>.5).astype(np.uint8),1)
    _,_,stats,_ = cv2.connectedComponentsWithStats(background,connectivity=4)
    return int(np.count_nonzero(stats[2:,4]>=2))


@lru_cache(maxsize=1)
def shape_templates():
    return [(char,glyph,aspect,counters(glyph)) for char,glyph,aspect in glyphs()]


def topology_digit(bitmap):
    """Compare silhouettes only among glyphs with the same enclosed counters."""
    sample = normalized(bitmap)
    holes = counters(sample)
    aspect = bitmap.shape[1]/bitmap.shape[0]
    scores = {}
    for char,glyph,ratio,count in shape_templates():
        if count!=holes:
            continue
        overlap = 2*np.minimum(sample,glyph).sum()/(sample.sum()+glyph.sum())
        score = float(overlap)-.12*abs(aspect-ratio)
        scores[char] = max(scores.get(char,0),score)
    order = sorted(scores,key=scores.get,reverse=True)
    if order and scores[order[0]]>=.75 and (len(order)==1 or scores[order[0]]-scores[order[1]]>=.055):
        return order[0], round(scores[order[0]],3)
    return None


def read_disc(ink, digit_reader=read_digit):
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
            match = digit_reader(glyph)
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


def ocr_discs(images, single=False, *, deadline=None):
    from time import monotonic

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
        if single:
            yy,xx = np.nonzero(sheet<128)
            if not len(xx):
                continue
            cropped = sheet[yy.min():yy.max()+1,xx.min():xx.max()+1]
            sheet = cv2.copyMakeBorder(cropped,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        ok, png = cv2.imencode(".png", sheet)
        if not ok:
            raise ValueError("Cannot encode the printed-number crops")
        timeout = 30 if deadline is None else min(30, max(0, deadline-monotonic()))
        call = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "10" if single else "6", "-c",
                               "tessedit_char_whitelist=0123456789.", "tsv"], input=png.tobytes(),
                              capture_output=True, timeout=timeout, check=True)
        for word in csv.DictReader(io.StringIO(call.stdout.decode()), delimiter="\t"):
            if word["level"] != "5" or not re.fullmatch(r"\d{1,3}(?:\.\d+)?", word["text"]):
                continue
            row = 0 if single else (int(word["top"]) + int(word["height"]) // 2) // 72
            if 0 <= row < len(batch):
                results[start + row] = word["text"], round(float(word["conf"]), 2)
    return results


def verified_number(mark):
    label = mark.get("label")
    if not label:
        return False
    primary = mark.get("ocr")==mark.get("glyph")==label and mark.get("ocrConfidence",0)>=65 and mark.get("glyphScore",0)>=.62
    second = (mark.get("singleOcr")==mark.get("contourGlyph")==label and
              mark.get("singleOcrConfidence",0)>=65 and mark.get("contourScore",0)>=.75 and
              mark.get("ocr") in (None,label))
    specimen = (mark.get("registeredGlyph")==label==mark.get("singleOcr") and
                mark.get("singleOcrConfidence",0)>=60 and mark.get("specimenIoU",0)>=.72 and
                len(mark.get("specimenOriginalSha256",""))==64)
    return primary or second or specimen


def printed_discs(rgb):
    height, width = rgb.shape[:2]
    scale = min(1., 1400 / max(width, height))
    small = cv2.resize(rgb, (round(width*scale), round(height*scale)), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    marks, bitmaps = [], []
    for colour in HUES:
        for x, y, radius in disc_centres(colour_mask(hsv, colour), edge=True):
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
        if not verified_number(mark):
            contour = read_disc(bitmap,topology_digit)
            if contour:
                single = ocr_discs([bitmap],single=True).get(0)
                if single:
                    mark.update(singleOcr=single[0],singleOcrConfidence=single[1],contourGlyph=contour[0],contourScore=contour[1])
                    if not mark["label"] and single[0]==contour[0] and single[1]>=65:
                        mark["label"] = single[0]
    return marks

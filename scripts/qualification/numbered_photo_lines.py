"""Locate printed yellow numbers and follow the dashed ink in native PDF photos.

A trace is a candidate. Endpoints, uncertain digit readings and junctions stay
visible to the verifier. No adjacent text list supplies a missing photo number.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

cv2.setNumThreads(1)


def normalized(bitmap):
    return cv2.resize(bitmap.astype(np.float32), (24, 32), interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=1)
def glyphs():
    result = []
    for path in sorted(Path("/usr/share/fonts/truetype/dejavu").glob("DejaVu*.ttf")):
        if "Oblique" in path.name or "Condensed" in path.name:
            continue
        font = ImageFont.truetype(str(path), 66)
        for number in "0123456789":
            image = Image.new("L", (100, 100))
            ImageDraw.Draw(image).text((10, 0), number, font=font, fill=255)
            glyph = np.asarray(image.crop(image.getbbox())) > 100
            result.append((number, normalized(glyph), glyph.shape[1] / glyph.shape[0]))
    return result


def read_digit(bitmap):
    height, width = bitmap.shape
    if not .40 <= width / height <= 1.05:
        return None
    candidate = normalized(bitmap)
    choices = {}
    for char, glyph, aspect in glyphs():
        overlap = np.minimum(candidate, glyph).sum() / max(1, np.maximum(candidate, glyph).sum())
        score = float(overlap) - .12 * abs(width / height - aspect)
        choices[char] = max(score, choices.get(char, 0))
    ordered = sorted(choices, key=choices.get, reverse=True)
    char = ordered[0]
    return (char, round(choices[char], 3)) if choices[char] >= .66 else None


def ink_parts(rgb):
    red, green, blue = rgb.transpose(2, 0, 1).astype(np.int16)
    mask = ((red > 175) & (green > 170) & (blue < np.minimum(red, green) - 70)
            & (np.abs(red - green) < 80)).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    # Dashes are printed with a uniform length. Natural rock colours do not
    # determine the font size. Use the most frequent long side of a stroke.
    lengths = [int(max(w, h)) for _, _, w, h, size in stats[1:]
               if 5 <= max(w, h) < min(rgb.shape[:2]) / 7 and size >= 12 and max(w, h) > 2 * min(w, h)]
    if not lengths:
        return [], []
    em = int(np.bincount(lengths).argmax())
    glyph_parts, strokes, marks = [], [], []
    for index, (x, y, w, h, size) in enumerate(stats[1:], 1):
        x, y, w, h, size = map(int, (x, y, w, h, size))
        crop = labels[y:y+h, x:x+w] == index
        digit = read_digit(crop) if .83 * em <= h <= 1.18 * em and size >= em ** 2 * .17 else None
        if digit:
            glyph_parts.append((x, y, w, h, *digit))
            continue
        if .17*em <= h <= .45*em and .09*em <= w <= .32*em:
            marks.append((x, y))
        if size < .06 * em ** 2 or max(w, h) < .32 * em or max(w, h) > 2.1 * em:
            continue
        yy, xx = np.nonzero(crop)
        pts = np.column_stack((xx+x, yy+y)).astype(float)
        direction = np.linalg.eigh(np.cov(pts.T))[1][:, -1]
        centre = pts.mean(axis=0)
        offsets = (pts-centre) @ direction
        strokes.append(np.stack((centre+offsets.min()*direction, centre+offsets.max()*direction)))
    labels_out = []
    for x, y, w, h, char, score in sorted(glyph_parts):
        prior = next((g for g in reversed(labels_out) if 0 <= x-g["right"] <= .38*em
                      and abs(y-g["y"]) < .25*em), None)
        if prior:
            prior.update(number=prior["number"]+char, right=x+w, score=min(score, prior["score"]))
        else:
            labels_out.append(dict(number=char, x=x, y=y, right=x+w, bottom=y+h, score=score))
    for label in labels_out:
        if any(-1 <= x-label["right"] <= .33*em and abs(y-label["y"]) <= .24*em for x,y in marks):
            label["number"] += "'"
    return labels_out, strokes


def chains(strokes):
    if not strokes:
        return {}
    edges = np.asarray(strokes).reshape(-1, 2)
    direction = edges - edges[np.arange(len(edges)) ^ 1]
    length = np.linalg.norm(direction, axis=1)
    typical = np.median(length)
    direction /= np.maximum(length[:, None], .01)
    proposed = []
    for a, p in enumerate(edges):
        displacement = edges[a+1:] - p
        distances = np.linalg.norm(displacement, axis=1)
        for offset in np.flatnonzero((distances > .2) & (distances <= typical * 1.05)):
            b = a+1+int(offset)
            if b == a ^ 1:
                continue
            step = displacement[offset] / distances[offset]
            left, right = step @ direction[a], -step @ direction[b]
            if min(left, right) >= .12:
                proposed.append((distances[offset] + (2-left-right)*typical*.55, a, b))
    joins = {}
    for _, a, b in sorted(proposed):
        if a not in joins and b not in joins:
            joins[a], joins[b] = b, a
    return joins


def trace(photo):
    labels, strokes = ink_parts(photo)
    if not strokes:
        return []
    values = np.asarray(strokes).reshape(-1, 2)
    joins = chains(strokes)

    def walk(start):
        seen, points = set(), []
        while start // 2 not in seen:
            seen.add(start // 2)
            points.extend((values[start], values[start ^ 1]))
            if start ^ 1 not in joins:
                break
            start = joins[start ^ 1]
        return points

    found = []
    for label in labels:
        middle = np.array([(label["x"]+label["right"])/2, (label["y"]+label["bottom"])/2])
        near = int(np.argmin(np.linalg.norm(values-middle, axis=1)))
        if np.linalg.norm(values[near]-middle) > photo.shape[0] * .14:
            continue
        part = walk(near)
        if near in joins:
            part = list(reversed(walk(joins[near]))) + part
        if len(part) < 4:
            continue
        if np.linalg.norm(part[0]-middle) > np.linalg.norm(part[-1]-middle):
            part.reverse()
        poly = cv2.approxPolyDP(np.asarray(part, np.float32), .9, False).reshape(-1, 2).tolist()
        found.append(dict(number=label["number"], glyphScore=label["score"],
                          label=middle.tolist(), points=poly))
    return found

"""Read the white grade beside a numbered route start from the source photograph."""
import csv
import io
import re
import subprocess

import cv2
import numpy as np

GRADE = re.compile(r"(?:[1-9][a-cA-C][+-]?|[IVX]+[+-]?)")


def grade_words(rgb, mark):
    height, width = rgb.shape[:2]
    x, y, r = mark["x"]*width, mark["y"]*height, mark["radiusPixels"]
    left, top = max(0, round(x-5*r)), max(0, round(y-8*r))
    right, bottom = min(width, round(x+7*r)), min(height, round(y+r))
    patch = rgb[top:bottom,left:right]
    if not patch.size:
        return []
    ink = (patch.min(axis=2) >= 218) & (np.ptp(patch, axis=2) < 28)
    yy,xx = np.ogrid[top:bottom,left:right]
    ink[(xx-x)**2+(yy-y)**2 < (1.2*r)**2] = False
    bitmap = ink.astype(np.uint8)*255
    _, ids, stats, _ = cv2.connectedComponentsWithStats(bitmap)
    valid = np.zeros_like(bitmap)
    for i, (lx,ty,w,h,area) in enumerate(stats[1:],1):
        if .24*r <= h <= 1.6*r and .10*r <= w <= 1.7*r and area >= r*r*.018:
            valid[ids == i] = 255
    joined = cv2.dilate(valid, np.ones((max(1,round(r*.13)),max(1,round(r*.48))),np.uint8))
    _,_,words,_=cv2.connectedComponentsWithStats(joined)
    results = []
    for lx,ty,w,h,area in words[1:]:
        if not (r <= w <= 5.5*r and .65*r <= h <= 1.75*r):
            continue
        original = valid[ty:ty+h,lx:lx+w]
        ys,xs = np.nonzero(original)
        if not len(xs):
            continue
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()+1), int(ys.max()+1)
        glyphs = original[y0:y1,x0:x1]
        scale = 52 / glyphs.shape[0]
        field = cv2.resize(255-glyphs,(max(1,round(glyphs.shape[1]*scale)),52),interpolation=cv2.INTER_CUBIC)
        field = cv2.copyMakeBorder(field,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        ok,png = cv2.imencode(".png",field)
        if not ok:
            raise ValueError("Cannot encode grade crop")
        box=[(left+lx+x0)/width,(top+ty+y0)/height,(left+lx+x1)/width,(top+ty+y1)/height]
        readings = {}
        for mode in ("8","7"):
            run = subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm",mode,"-c",
                                  "tessedit_char_whitelist=123456789abcABCIVX+-","tsv"],input=png.tobytes(),
                                 capture_output=True,timeout=12,check=True)
            for word in csv.DictReader(io.StringIO(run.stdout.decode()),delimiter="\t"):
                value=word["text"].strip()
                if word["level"] == "5" and GRADE.fullmatch(value):
                    readings[value] = max(readings.get(value,0.),float(word["conf"]))
        if len(readings) == 1:
            grade,confidence=next(iter(readings.items()))
            results.append({"grade":grade,"confidence":round(confidence,2),"box":box})
    return results


def registered_grades(raw, plate):
    """Associate one printed grade to its nearest traced route on an unambiguous plate."""
    from PIL import Image
    from rockingest_engine.web_sector_reading import caption_rows
    reading = plate["reading"]
    lines = {line["label"]:line for line in reading.get("lines", [])}
    labels = [m["label"] for m in reading.get("marks", [])]
    if (not lines or reading.get("held") or len(set(labels)) != len(labels) or set(labels) != set(lines) or
            set(lines) != {r["label"] for r in caption_rows(plate["gallery"]["caption"])}):
        return {}
    with Image.open(io.BytesIO(raw)) as im:
        rgb = np.asarray(im.convert("RGB"))
    h,w = rgb.shape[:2]
    found = {}
    for m in reading["marks"]:
        for word in grade_words(rgb,m):
            if word["confidence"] < 65:
                continue
            x0,y0,x1,y1 = word["box"]
            centre = np.array([(x0+x1)*w/2,(y0+y1)*h/2])
            scores = []
            for label, line in lines.items():
                pts = np.array(line["points"])*[w,h]
                vec = np.diff(pts,axis=0)
                t = np.clip(np.sum((centre-pts[:-1])*vec,axis=1)/np.maximum(1e-8,np.sum(vec*vec,axis=1)),0,1)
                error = np.min(np.linalg.norm(pts[:-1]+vec*t[:,None]-centre,axis=1))
                scores.append((float(error),label))
            scores.sort()
            if scores[0][1] != m["label"] or scores[0][0] > 4*m["radiusPixels"]:
                continue
            if len(scores)>1 and scores[1][0]-scores[0][0] < m["radiusPixels"]*.4:
                continue
            found.setdefault(m["label"],[]).append(word)
    return {label:words[0] for label,words in found.items() if len(words)==1}

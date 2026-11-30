"""Resolve a single photographed wall against the publisher's complete route list and map pin."""
import io
import json
import re
from collections import defaultdict
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
from bs4 import BeautifulSoup
from PIL import Image

from rockingest_engine.web_sector_reading import caption_rows, described_rocks, normalized, place_name
from numbered_web_photo import verified_number
from read_website_photos import body


def surface_samples(frame, lines):
    """Locate four interior source positions on each long numbered stroke."""
    w,h=frame
    samples=[]
    for line in lines:
        points=np.asarray(line["points"])*[w,h]
        distances=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(points,axis=0),axis=1))]
        if distances[-1] < .12*h:
            return []
        pts=np.stack([np.interp(distances[-1]*np.array([.26,.42,.57,.7]),distances,points[:,k]) for k in (0,1)],axis=1)
        samples.append({"label":line["label"],"interior":(pts/[w,h]).tolist()})
    return samples


def ink_on_one_surface(rgb, samples):
    """Inspect the rock texture between source samples independently of the proposed route ends."""
    h,w=rgb.shape[:2]
    if len(samples)<2:
        return False
    ordered=[np.asarray(sample["interior"])*[w,h] for sample in samples]
    ordered.sort(key=lambda path:np.median(path[:,0]))
    radius = max(7,round(w*.004))
    for left,right in zip(ordered,ordered[1:]):
        supported = []
        for a,b in zip(left,right,strict=True):
            rock = 0
            for fraction in (.2,.4,.6,.8):
                x,y=np.round(a+(b-a)*fraction).astype(int)
                p=rgb[max(0,y-radius):y+radius+1,max(0,x-radius):x+radius+1].astype(float)
                if not p.size:
                    return False
                avg=p.mean(axis=(0,1))
                # Sky, vegetation, open water, a panel border or white paper do
                # not corroborate a continuous exposed face.
                if p.mean(axis=2).std()>=3.0 and avg[2]<=1.35*avg[0] and avg[1]<=1.33*avg[0] and min(avg)<=222:
                    rock += 1
            supported.append(rock)
        if min(supported)<2 or sum(level>=3 for level in supported)<3:
            return False
    return True


def tupled(caption):
    return [(r["label"],normalized(r["name"] or ""),r["grade"].strip()) for r in caption_rows(caption)]


def numbered_name(name):
    """Resolve only a separate terminal ordinal, preserving the full parent name."""
    words = normalized(name).split()
    roman = ("i","ii","iii","iv","v","vi","vii","viii","ix","x")
    if len(words)<2:
        return None
    tail = words[-1]
    number = roman.index(tail)+1 if tail in roman else int(tail) if re.fullmatch(r"[1-9][0-9]?",tail) else None
    return (" ".join(words[:-1]),number) if number else None


def face_description(doc, place, members, pins, complete):
    definition = described_rocks(doc["blocks"]).get(place_name(place))
    if definition and definition["kind"]=="cliff":
        return definition
    ordinal = numbered_name(place)
    numbers = ("zero","uma","duas","três","quatro","cinco","seis","sete","oito","nove","dez")
    if ordinal and any((other:=numbered_name(name)) and other[0]==ordinal[0] and other[1]!=ordinal[1] for name in pins):
        heading = ordinal[0]
    elif complete and len(members)<len(numbers):
        heading = normalized(place)
    else:
        return None
    matches = []
    for block in doc["blocks"]:
        if block["kind"]!="text":
            continue
        for section in re.split(r"(?:^|\s)[A-Z]\s*/\s*",block["text"])[1:]:
            name = re.match(r"[A-ZÀ-ÖØ-Þ0-9]+(?:\s+[A-ZÀ-ÖØ-Þ0-9]+)*(?=\s+[A-ZÀ-ÖØ-Þ][a-zà-ÿ])",section)
            if not name or normalized(name[0])!=heading:
                continue
            if not ordinal and not re.search(r"\b(?:"+numbers[len(members)]+"|"+str(len(members))+r")\s+vias\s+curtas\b",section,re.I):
                continue
            matches.append({"block":block["key"],"text":section.strip()})
    return matches[0] if len(matches)==1 else None


def marked_faces(bundle, photo_archive, source_sha, doc, entries, plates):
    if not bundle:
        return {}
    with ZipFile(bundle) as z:
        meta=json.loads(z.read("manifest.json"))
        if meta["sourceArchiveSha256"]!=source_sha or meta["sectorPage"]!=doc["url"]:
            raise ValueError("Map refers to a different source")
        raw=body(z,meta["sha256"])
    root=ElementTree.fromstring(raw)
    pins=defaultdict(list)
    for item in root.findall(".//{*}Placemark"):
        name=item.findtext("{*}name","")
        pos=item.findtext("{*}Point/{*}coordinates","")
        if not name or not pos:
            continue
        legend=BeautifulSoup(item.findtext("{*}description",""),"html.parser")
        for br in legend.find_all("br"):
            br.replace_with("\n")
        pins[name].append((tupled(legend.get_text()),[float(v) for v in pos.split(",")[:2]]))
    grouped=defaultdict(list)
    for e in entries:
        grouped[e["place"]].append(e)
    facts={}
    for slot,plate in plates.items():
        r,g=plate["reading"],plate["gallery"]
        labels = {m["label"] for m in r.get("marks",[]) if verified_number(m)}
        lines = [line for line in r.get("lines",[]) if line["label"] in labels]
        if len({line["label"] for line in lines})<2:
            continue
        matches=[place for place in grouped if normalized(place)==normalized(g["title"])]
        if len(matches)!=1:
            continue
        place=matches[0]
        members=grouped[place]
        signature=[(e["label"],normalized(e["name"] or ""),e["table"][0]["fields"]["Grade"]) for e in members]
        if (len(members)<2 or len({n for n,_,_ in signature})!=len(signature) or tupled(g["caption"])!=signature or
                any(row["fields"]["Type"].casefold() != "single" for e in members for row in e["table"])
                or not labels <= {e["label"] for e in members}):
            continue
        ordinal = numbered_name(place)
        names = [name for name in pins if normalized(name)==normalized(place) or (ordinal and ordinal==numbered_name(name))]
        if len(names)!=1 or len(pins[names[0]])!=1:
            continue
        roster,point = pins[names[0]][0]
        complete = not r.get("held") and labels=={e["label"] for e in members} and len(r["marks"])==len(lines)==len(labels)
        quote = face_description(doc, place, members, pins, complete)
        if roster!=signature or not quote:
            continue
        if quote.get("kind")!="cliff":
            with Image.open(io.BytesIO(body(photo_archive(plate),plate["original"]["image"]))) as photo:
                samples=r.get("faceSamples")
                if samples is None:
                    samples=surface_samples(photo.size,lines)
                if not ink_on_one_surface(np.asarray(photo.convert("RGB")),samples):
                    continue
        proof={"kind":"cliff","block":quote["block"],"text":quote["text"],"slot":slot,
               "originalSha256":r["originalSha256"],"mapSha256":meta["sha256"],"mapPoint":point,
               "markerName":names[0],"matchedRouteCount":len(signature)}
        # Repeated photographic placements require a separate multi-view resolution.
        facts[place] = None if place in facts else proof
    return {place:proof for place,proof in facts.items() if proof}

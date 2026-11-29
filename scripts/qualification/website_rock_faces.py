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

from rockingest_engine.web_sector_reading import caption_rows, normalized
from read_website_photos import body


def ink_on_one_surface(rgb, lines):
    """Test the exposed rock between neighbouring traces at several heights."""
    h,w=rgb.shape[:2]
    ordered=[]
    for line in lines:
        points=np.asarray(line["points"])*[w,h]
        distances=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(points,axis=0),axis=1))]
        if distances[-1] < .12*h:
            return False
        ordered.append(np.stack([np.interp(distances[-1]*np.array([.26,.42,.57,.7]),distances,points[:,k]) for k in (0,1)],axis=1))
    for level in range(4):
        cross=sorted((v[level] for v in ordered),key=lambda p:p[0])
        for a,b in zip(cross,cross[1:]):
            for fraction in (.2,.4,.6,.8):
                x,y=np.round(a+(b-a)*fraction).astype(int)
                p=rgb[max(0,y-7):y+8,max(0,x-7):x+8].astype(float)
                if not p.size:
                    return False
                avg=p.mean(axis=(0,1))
                # Sky, vegetation, open water, a panel border or white paper do
                # not corroborate a continuous exposed face.
                if p.mean(axis=2).std()<3.0 or avg[2]>1.35*avg[0] or avg[1]>1.33*avg[0] or min(avg)>222:
                    return False
    return True


def tupled(caption):
    return [(r["label"],normalized(r["name"] or ""),r["grade"].strip()) for r in caption_rows(caption)]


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
        pins[normalized(name)].append((tupled(legend.get_text()),[float(v) for v in pos.split(",")[:2]]))
    grouped=defaultdict(list)
    for e in entries:
        grouped[e["place"]].append(e)
    numbers=("zero","uma","duas","três","quatro","cinco","seis","sete","oito","nove","dez")
    facts={}
    for slot,plate in plates.items():
        r,g=plate["reading"],plate["gallery"]
        if (not r.get("lines") or r.get("held") or not r.get("marks") or len(r["marks"])!=len(r["lines"])
                or len({m["label"] for m in r["marks"]})!=len(r["lines"])):
            continue
        matches=[place for place in grouped if normalized(place)==normalized(g["title"])]
        if len(matches)!=1:
            continue
        place=matches[0]
        members=grouped[place]
        signature=[(e["label"],normalized(e["name"] or ""),e["table"][0]["fields"]["Grade"]) for e in members]
        if (len(members)<2 or len(members)>=len(numbers) or tupled(g["caption"])!=signature or
                any(row["fields"]["Type"].casefold() != "single" for e in members for row in e["table"])
                or {m["label"] for m in r["marks"]} != {e["label"] for e in members}):
            continue
        pin=[coords for rows,coords in pins[normalized(place)] if rows==signature]
        if len(pin)!=1:
            continue
        pattern=(r"\b[A-Z]\s*/\s*"+re.escape(place)+r"\s+(.{1,400}?\b(?:"+
                 re.escape(numbers[len(members)])+"|"+str(len(members))+r")\s+vias\s+curtas\b[^.]*\.)")
        quotes=[(b,m[0]) for b in doc["blocks"] if b["kind"]=="text" and (m:=re.search(pattern,b["text"],re.I))]
        if len(quotes)!=1:
            continue
        with Image.open(io.BytesIO(body(photo_archive(plate),plate["original"]["image"]))) as photo:
            rgb=np.asarray(photo.convert("RGB"))
        if not ink_on_one_surface(rgb,r["lines"]):
            continue
        block,quote=quotes[0]
        facts[place]={"kind":"cliff","block":block["key"],"text":quote,"slot":slot,
                      "originalSha256":r["originalSha256"],"mapSha256":meta["sha256"],"mapPoint":pin[0]}
    return facts

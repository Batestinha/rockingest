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

from rockingest_engine import map_access
from rockingest_engine.website_map_capture import sector_marker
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
                if textured_rock(p, avg):
                    rock += 1
            supported.append(rock)
        if min(supported)<2 or sum(level>=3 for level in supported)<3:
            return False
    return True


def textured_rock(pixels, mean=None):
    if not pixels.size:
        return False
    avg = pixels.mean(axis=(0,1)) if mean is None else mean
    return bool(pixels.mean(axis=2).std() >= 3 and avg[2] <= 1.35*avg[0] and avg[1] <= 1.33*avg[0] and min(avg) <= 222)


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
    automatic="capturedSourceVersionId" in meta
    _, sector_name=map_access.map_kind(root.findtext(".//{*}Document/{*}name", ""))
    pins=defaultdict(list)
    for item in root.findall(".//{*}Placemark"):
        name=item.findtext("{*}name","")
        pos=item.findtext("{*}Point/{*}coordinates","")
        if not name or not pos or (automatic and sector_marker(name,sector_name)):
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
    proven = {place:proof for place,proof in facts.items() if proof}
    for place, proof in photographed_faces(doc, grouped, pins, meta["sha256"], plates, photo_archive).items():
        if place not in facts:
            proven[place] = proof
    return proven


PARTICLES = {"de", "da", "do", "das", "dos"}


def titled_place(title, place):
    """A photo title naming a subsector, perhaps without its particles or with a face after a dash."""
    def words(text):
        return [w for w in normalized(text).split() if w not in PARTICLES]
    head = re.split(r"\s+[-\u2013]\s+", title.strip(), maxsplit=1)[0]
    return bool(words(place)) and words(place) in (words(title), words(head))


def agrees(row, table_row):
    """A caption row agrees with its table row when every value both of them state is the same.

    A "?" or an empty value states nothing. A grade typed into the name column
    reads as that grade.
    """
    if row[0] != table_row[0]:
        return False
    if all(a == b or a in ("", "?") or b in ("", "?") for a, b in zip(row[1:], table_row[1:])):
        return True
    def text(name, grade):
        return [w for w in (name + " " + normalized(grade)).split() if w != "?"]
    return text(*row[1:]) == text(*table_row[1:])


def captioned_boulders(docs, entries, plates):
    """A gallery can explicitly name a second boulder within one catalogue subsection."""
    catalog=defaultdict(list)
    for entry in entries:
        catalog[normalized(entry["place"]),entry["label"]].append(entry)
    galleries=[{b["galleryItem"]["index"]+1:b for b in doc["blocks"] if b.get("galleryItem")} for doc in docs]
    urls={doc["url"] for doc in docs}
    proofs=[]
    for slot,plate in plates.items():
        gallery=plate["gallery"]
        parts=re.split(r"\s+[–—-]\s+",gallery["title"].strip(),maxsplit=1)
        if (len(parts)!=2 or not re.fullmatch(r"(?:bloco|boulder)\s+[\wÀ-ÿ]+(?:[ '-][\wÀ-ÿ]+)*",parts[1],re.I)
                or re.search(r"\b(?:e|ou|and|or)\b",parts[1],re.I)):
            continue
        caption=tupled(gallery["caption"])
        labels=[number for number,_,_ in caption]
        if (not labels or len(set(labels))!=len(labels) or not galleries or
                any(slot not in pages or any(pages[slot]["galleryItem"][key]!=gallery[key] for key in ("slug","title","caption"))
                    for pages in galleries)):
            continue
        for text in caption:
            number=text[0]
            rows=catalog[normalized(parts[0]),number]
            if len(rows)!=1:
                break
            row,=rows
            if ({ref["citation"]["sourceUrl"] for ref in row["legends"]}!=urls or
                    any((ref["slot"],ref["slug"],ref["label"])!=(slot,gallery["slug"],number) for ref in row["legends"]) or
                    any(r["fields"]["Type"].casefold()!="boulder" or
                        not agrees(text,(number,normalized(row["name"] or ""),r["fields"]["Grade"])) for r in row["table"])):
                break
        else:
            proofs.append({"name":gallery["title"],"subsection":row["place"],"routes":labels,"slot":slot,
                           "slug":gallery["slug"],"originalSha256":plate["reading"]["originalSha256"],
                           "editions":{doc["url"]:pages[slot]["key"] for doc,pages in zip(docs,galleries,strict=True)}})
    return proofs


def photographed_faces(doc, grouped, pins, map_sha, plates, photo_archive):
    """Cliffs shown on a titled photograph of one subsector, with or without a map pin.

    A rock can be established without a map pin (user, 2026-11-30). A photograph
    titled with a subsector, whose caption lists routes of that subsector's table
    and whose verified numbers are exactly those routes, proves that the routes
    are on the one rock face it shows once at least two of its traced routes are
    printed on one continuous exposed surface. The proof holds only the routes on
    the photograph. A map pin named like the subsector must list the same
    numbers, and then places the face.
    """
    gallery = {b["galleryItem"]["index"] + 1: b for b in doc["blocks"] if b.get("galleryItem")}
    found = {}
    for slot, plate in plates.items():
        r, g = plate["reading"], plate["gallery"]
        block = gallery.get(slot)
        matches = [place for place in grouped if titled_place(g["title"], place)]
        if len(matches) != 1 or not block or block["galleryItem"]["slug"] != g["slug"]:
            continue
        place = matches[0]
        members = grouped[place]
        table = {e["label"]: (e["label"], normalized(e["name"] or ""), e["table"][0]["fields"]["Grade"]) for e in members}
        caption = tupled(g["caption"])
        shown = [row[0] for row in caption]
        labels = {m["label"] for m in r.get("marks", []) if verified_number(m)}
        lines = [line for line in r.get("lines", []) if line["label"] in labels]
        if (len(members) < 2 or len(table) != len(members) or not caption or len(set(shown)) != len(shown) or
                any(row["fields"]["Type"].casefold() != "single" for e in members for row in e["table"]) or
                not all(row[0] in table and agrees(row, table[row[0]]) for row in caption) or
                labels != set(shown) or len({line["label"] for line in lines}) < 2):
            continue
        ordinal = numbered_name(place)
        names = [name for name in pins if normalized(name)==normalized(place) or (ordinal and ordinal==numbered_name(name))]
        point = marker = None
        if names:
            if len(names) != 1 or len(pins[names[0]]) != 1:
                continue
            roster, point = pins[names[0]][0]
            marker = names[0]
            rows = {row[0]: row for row in caption}
            if sorted(x[0] for x in roster) != sorted(shown) or not all(agrees(x, rows[x[0]]) for x in roster):
                continue
        with Image.open(io.BytesIO(body(photo_archive(plate), plate["original"]["image"]))) as photo:
            samples = r.get("faceSamples")
            if samples is None:
                samples = surface_samples(photo.size, lines)
            if not ink_on_one_surface(np.asarray(photo.convert("RGB")), samples):
                continue
        proof = {"kind": "cliff", "block": block["key"], "text": block["text"], "slot": slot,
                 "originalSha256": r["originalSha256"], "mapSha256": map_sha if marker else None,
                 "mapPoint": point, "markerName": marker, "matchedRouteCount": len(shown),
                 "routes": sorted(shown, key=lambda v: (len(v), v)), "evidence": "titled photograph of one rock face"}
        found[place] = None if place in found else proof
    return {place: proof for place, proof in found.items() if proof}

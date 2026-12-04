"""Verify the guide's hierarchy, access table and aerial sketch controls from the original."""
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import io
import re
import subprocess

import numpy as np
import pypdfium2 as pdfium
from PIL import Image

from foreground_media import proof_unit, source_fact
from foreground_verified_text import approve
from numbered_boulder_pdf import PRIMES
from numbered_guide_map import controls, degrees, positions, scale_and_north, symbols
from rockingest_engine import climbing_core, place_positions, semantics, source_maps
from rockingest_engine.db import connect, digest
from rockingest_engine.pdf_map_ocr import GuideMapOcrTimeout
from rockingest_engine.source_topos import _image_bytes

RECIPE="printed-guide-map-and-access-v1"


def space(text):
    return " ".join(text.split())


def access_fields(page,secondary):
    text=space(page["text"])
    access=re.search(r"\bACCESS\s+(.*?)\s+WALKING TIME\s+(\d+) minutes? from the parking",text,re.I)
    parking=re.search(r"PARKING COORD\.\s+(\S+)\s+(\S+)\s*\|\s*(-?\d+\.\d+),\s*(-?\d+\.\d+)",text)
    if not access or not parking:
        raise ValueError("parking or approach table is illegible")
    secondary=space(re.sub(r"\bACCESS\b"," ",secondary))
    written=access[1]
    if written not in secondary or space(parking[0]) not in secondary or access[2]+" minutes from the parking" not in secondary:
        raise ValueError("the two text layers disagree on access")
    lat,lon=map(float,parking.groups()[2:])
    dms=[degrees(p) for p in parking.groups()[:2]]
    if (not all(dms) or dms[0][1] not in "NS" or dms[1][1] not in "EW"
            or max(abs(lat-dms[0][0]),abs(lon-dms[1][0]))>.00003):
        raise ValueError("parking decimals and printed DMS differ")
    park=dict(name="Parking",where=None,point=[lon,lat])
    return [("served_by_parking",dict(schemaVersion=1,parking=park,evidence=parking[0]),parking[0]),
            ("approach_route",dict(schemaVersion=1,name=None,parking=park,directions=written,minutes=int(access[2]),
                metres=None,steepnessStars=None,safetyStars=None,line=None,lineOrigin=None),access[0])]


def area_table(page,secondary):
    headings=["CLASSIC PROBLEMS","STYLE","ROCK","LANDING","DRYING TIME","Nº OF BOULDERS","NOTES"]
    duplicated=space(re.sub(r"^\s*(?:CLASSIC|PROBLEMS)\s{2,}"," ",secondary,flags=re.M))
    text=space(page["text"])
    for heading,following in zip(headings,headings[1:]):
        match=re.search(r"\b"+re.escape(heading)+r"\s+(.+?)\s+"+re.escape(following)+r"\b",text)
        if not match:
            continue
        value=match[1]
        if value not in duplicated:
            raise ValueError(f"area table differs in the second text reading at {heading}")
        field={"STYLE":"movement_style","ROCK":"rock_type","DRYING TIME":"drying_time"}.get(heading)
        if field:
            yield field,value,heading+" "+value,heading
        # The area description retains statements whose native presentation
        # uses an enum, and table rows with no corresponding structured field.
        if heading in {"CLASSIC PROBLEMS","ROCK","LANDING","Nº OF BOULDERS"}:
            yield "source_notes",heading+" — "+value,heading+" "+value,heading


def read_map(rgb,names,*,page,map_bytes):
    try:
        anchors=controls(rgb,names)
        labels=symbols(rgb)
        legend=scale_and_north(rgb)
    except GuideMapOcrTimeout as error:
        error.bind_image(page,sha256(map_bytes).hexdigest(),rgb.shape[1::-1])
        raise
    return dict(page=page,controls=anchors,legend=legend,rocks=positions(anchors,labels,set(names),legend))


def prepare(path,version,source):
    second=subprocess.run(["pdftotext","-layout","-enc","UTF-8",str(path),"-"],capture_output=True,check=True,timeout=50).stdout.decode().split("\f")
    entities={e["key"]:e for graph in source["observations"] for e in graph["entities"]}
    seeds={f["subject_key"]:f for graph in source["observations"] for f in graph["facts"]}
    rocks=[e for e in entities.values() if e["kind"]=="boulder"]
    maps=defaultdict(list)
    report=[]
    with connect() as db, pdfium.PdfDocument(str(path)) as doc:
        pages={p["number"]:p for p in db.execute("SELECT * FROM pages WHERE version_id=%s",(version["id"],))}
        subject={r["entity_key"]:str(r["source_subject_id"]) for r in db.execute(
            "SELECT entity_key,source_subject_id FROM source_entity_bindings WHERE entity_key=ANY(%s)",(list(entities),))}
        def add(e,field,value,cite,slot=None):
            key=e["key"]
            unit=proof_unit(db,version["id"],"foreground_context_check",digest([RECIPE,cite["pageId"]]),
                            {"original":version["sha256"],"page":cite["pageNumber"]},{"method":RECIPE})
            source_fact(db,version,unit,seeds[key],subject[key],field,value,cite,slot or field,recipe=RECIPE)
        area,=tuple(e for e in entities.values() if e["kind"]=="area")
        ap=pages[area["citation"]["pageNumber"]]
        areas=second[ap["number"]-1]
        if space(area["citation"]["sourceText"]) not in space(areas):
            raise ValueError("area heading differs in independent text")
        add(area,"name",area["name"],area["citation"])
        access=access_fields(ap,areas)
        for field,value,quote,heading in area_table(ap,areas):
            add(area,field,value,semantics.citation(ap,quote),field+":"+heading)
        # Recover the guide's conditions and hazards under their stated headings.
        text=space(ap["text"])
        extent=re.search(r"\bNOTES\s+(.+)$",text)
        if extent:
            sentences=re.split(r"(?<=[.!?])\s+",extent[1])
            for i,sentence in enumerate(sentences):
                if space(sentence) not in space(re.sub(r"\bNOTES\b","",areas)):
                    raise ValueError("guide conditions disagree in second text")
                field="restrictions" if re.search(r"don[’']t|prohibit",sentence,re.I) else "hazard" if re.search(r"beware|danger|hazard",sentence,re.I) else "source_notes"
                add(area,field,sentence,semantics.citation(ap,sentence),field+str(i))
        for meta in source["maps"]:
            n=meta["page"];title=meta["title"]
            sector,=tuple(e for e in entities.values() if e["kind"]=="sector" and e["name"]==title)
            if title not in space(second[n-1]) or sector["parent_key"]!=area["key"]:
                raise ValueError("map heading or ancestry differs")
            key=sector["key"]
            add(sector,"name",title,sector["citation"])
            def parent(e,p):
                relation=dict(schemaVersion=1,contract="source.subject-relation.v1",relation="parent",targetSourceSubjectId=subject[p["key"]])
                cite={**e["citation"],"locator":{**e["citation"]["locator"],"parentHeading":p["citation"]["evidenceSha256"]}}
                add(e,"subject_relation",relation,cite)
            parent(sector,area)
            for field,val,quote in access:
                climbing_core.validate_claim("sector",field,val)
                cite=semantics.citation(ap,quote)
                cite["locator"]["sectorHeading"]=sector["citation"]["evidenceSha256"]
                add(sector,field,val,cite)
            on_map=[r for r in rocks if r["parent_key"]==key]
            with closing(doc[n-1]) as sheet:
                image,=tuple(o for o in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]) if o.get_px_size()[0]>=300)
                map_bytes=_image_bytes(image)
                with Image.open(io.BytesIO(map_bytes)) as im:
                    rgb=np.asarray(im.convert("RGB"))
                w,h=sheet.get_size();left,bottom,right,top=image.get_bounds()
                frame=[left/w,1-top/h,(right-left)/w,(top-bottom)/h]
            names={r["label"].translate(PRIMES):r["name"] for r in on_map}
            measured=read_map(rgb,names,page=n,map_bytes=map_bytes)
            report.append(measured)
            selection=dict(page=n,crop=frame,markers=[])
            maps[key].append(selection)
            maps[area["key"]].append(selection)
            for rock in on_map:
                if rock["citation"]["sourceText"] not in space(second[rock["citation"]["pageNumber"]-1]):
                    continue
                parent(rock,sector)
                label=rock["label"].translate(PRIMES)
                point=measured["rocks"].get(label)
                if point:
                    spatial=place_positions.observation(subject[rock["key"]],"boulder",subject[key],point["longitude"],point["latitude"],
                        point["uncertainty"],"the rock letter and coordinate captions on the original aerial map")
                    cite={**sector["citation"],"locator":{**sector["citation"]["locator"],
                          "controls":measured["controls"],"legend":measured["legend"],"rockPixel":point["pixel"],
                          "embeddedMapShape":list(rgb.shape[:2]),"label":label}}
                    add(rock,"spatial_observation",spatial,cite)
    audit=approve(version,Counter(mapSheets=len(report),positionedRocks=sum(len(r["rocks"]) for r in report)))
    with connect() as db:
        planned={k:dict(subject=subject[k],kind=entities[k]["kind"],maps=values) for k,values in maps.items()}
        built=source_maps.build(db,version,planned,only=set(planned))
        db.execute("UPDATE versions SET capture_closed=true WHERE id=%s AND NOT capture_closed",(version["id"],))
    return dict(maps=report,nativeMapSetsBuilt=built,approval=audit)

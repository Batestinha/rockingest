"""Bind a foreground reader's numbered photo observations back to the sealed web originals."""
import hashlib
import io
import json
import math
from pathlib import Path
from zipfile import BadZipFile

import numpy as np
from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, semantics
from rockingest_engine.capture import MAX_IMAGE
from rockingest_engine.db import canonical, connect, digest, foreground_unit, stable_id
from rockingest_engine.web_gallery import media_slug
from read_website_photos import body, inspect_original, photo_holds
from numbered_web_photo import verified_number


def stored_reading(version,kind,basis):
    with connect() as db:
        row=db.execute('SELECT receipt FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                       (version,kind,digest(basis))).fetchone()
    return json.loads(blobs.read(row['receipt']['sha256'])) if row and row['receipt'] else None


def retain_reading(version,kind,basis,reading):
    sha=blobs.put(canonical(reading))
    with connect() as db:
        unit=foreground_unit(db,version,kind,digest(basis),basis)
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',
                   (Jsonb({'sha256':sha}),unit))
        if db.execute('SELECT receipt FROM units WHERE id=%s',(unit,)).fetchone()['receipt']['sha256']!=sha:
            raise ValueError('Identical photo inputs produced different readings')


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


def checked_plates(directory, manifest, document, supplement=None, *, archive, supplement_sha=None, source_sha=None,
                   audit_directory=None, entries=(), version=None, documentary_errors=None):
    manifest_sha, records = manifest
    originals = {}
    original_urls = {}
    for i,o in enumerate(records["originals"],1):
        if o.get("image"):
            originals.setdefault(media_slug(o["url"]),[]).append((i,o))
            original_urls.setdefault(o["url"],[]).append((i,o))
    extra = supplement_images(supplement, source_sha, supplement_sha)
    result = {}
    type_specimens = {}
    single_by_slot = {}
    for entry in entries:
        if entry.get("table") and all(row["fields"]["Type"].strip().casefold()=="single" for row in entry["table"]):
            for link in entry["legends"]:
                single_by_slot.setdefault(link["slot"],set()).add(link["label"])
    if audit_directory:
        (audit_directory/"crops").mkdir(parents=True,exist_ok=True)
    cached = None
    if version:
        from rockingest_engine.source_imports import module_revision, reader_revision
        basis={"reader":reader_revision('application/zip'),"manifest":manifest_sha,"archive":source_sha,"supplement":supplement_sha,
               "document":document["url"],"gallery":digest([b["galleryItem"] for b in document["blocks"] if b.get("galleryItem")]),
               "entries":digest(entries)}
        cached=stored_reading(version,'verified_gallery_reading',basis)
        photo_reader=module_revision(('website_photo_sources','read_website_photos','website_composite_panels','website_composite_strokes',
            'website_description_sheets','website_overlaid_key','website_side_legend','numbered_web_photo','numbered_photo_lines',
            'dashed_line_graph','solid_web_lines','website_panorama','website_swatch_numbers',
            'website_pitch_topo','website_repeated_pitches','website_single_pitch','website_station_symbols',
            'website_station_forks','website_station_spans','website_printed_grades','website_grade_intervals','website_aid_stations','website_arrow_stations',
            'website_rock_faces','website_pending_appearance','rockingest_engine.web_sector_reading','climbing_ingest_worker.numbered_topo',
            'climbing_ingest_worker.topo_extraction','climbing_ingest_worker.evidence'))

    def save_crop(data):
        sha = blobs.put(data)
        if audit_directory:
            (audit_directory/"crops"/(sha+".png")).write_bytes(data)
        return sha

    for b in document["blocks"]:
        g = b.get("galleryItem")
        if not g:
            continue
        slot = g["index"] + 1
        reading = {"slot":slot,"slug":g["slug"],"title":g["title"],"caption":g["caption"],
                   "sourceUrl":document["url"],"frozenManifestSha256":manifest_sha}
        provenance = None
        try:
            optional = documentary_errors is not None and slot in documentary_errors
            if members := original_urls.get(g.get("assetUrl")) or originals.get(g["slug"]):
                index, original = members[0]
                if optional and (item := extra.pop(slot,None)) and (
                        item["slug"],item["title"],item["sha256"])!=(g["slug"],g["title"],original["original"]):
                    raise ValueError("Frozen and supplemental originals disagree for the cited photograph")
                if optional and not 0<archive.getinfo("sha256/"+original["original"]).file_size<=MAX_IMAGE:
                    raise ValueError("Documentary original exceeds its byte limit")
                raw = body(archive,original["original"])
                source = "frozen"
            elif item := extra.pop(slot,None):
                if (item["slug"],item["title"]) != (g["slug"],g["title"]):
                    raise ValueError("Supplemental photo does not match its published gallery placement")
                if optional and not 0<item["bytes"]<=MAX_IMAGE:
                    raise ValueError("Documentary original exceeds its byte limit")
                raw = body(supplement, item["sha256"])
                if len(raw) != item["bytes"] or media_slug(item["url"]) != g["slug"]:
                    raise ValueError("Supplemental photo differs from the capture receipt")
                index = len(records["originals"]) + slot
                original = {"url": item["url"], "original": item["sha256"], "image": item["sha256"]}
                provenance = {"supplementSha256": supplement_sha, "fetchedAtUtc": item["fetchedAtUtc"],
                              "gallerySlot": slot, "sectorUrl": document["url"]}
                source = "supplement"
            else:
                continue
        except (KeyError,ValueError,OSError,BadZipFile) as error:
            if not optional:
                raise
            documentary_errors[slot] = str(error)
            continue
        reading.update(evidenceSource=source, imageUrl=original["url"],originalSha256=original["original"])
        if directory:
            previous = json.loads((Path(directory) / f"slot-{slot:02d}.json").read_bytes())
            if any(previous.get(k) != v for k,v in reading.items()):
                raise ValueError("Photo reading does not cite its source gallery placement")
        saved=cached.get(str(slot)) if cached is not None else None
        if saved is None and version:
            photo_basis={'reader':photo_reader,'original':original['original'],'caption':g['caption'],'slug':g['slug'],
                         'title':g['title'],
                         'singlePitchNumbers':sorted(single_by_slot.get(slot,()))}
            visual=stored_reading(version,'source_photo_reading',photo_basis)
            if visual is not None:
                saved={**reading,**visual}
        if saved is None:
            metadata=set(reading)
            try:
                reading.update(inspect_original(raw,original["original"],g,type_specimens=type_specimens,
                                                single_pitch_labels=single_by_slot.get(slot,())))
            except (ValueError,OSError,Image.DecompressionBombError) as error:
                if not optional:
                    raise
                documentary_errors[slot] = str(error)
                continue
            if slot in single_by_slot and not reading.get("panorama") and "lines" in reading:
                from website_single_pitch import verify_paths
                with Image.open(io.BytesIO(raw)) as photo:
                    verify_paths(np.asarray(photo.convert("RGB")),reading,single_by_slot[slot])
            reading["sourceHolds"] = photo_holds(reading,raw,save_crop)
            # Panoramas share printed-type specimens across the gallery. Their
            # readings are reusable together, after cross-photo registration.
            if version and not reading.get("panorama"):
                retain_reading(version,'source_photo_reading',photo_basis,{k:v for k,v in reading.items() if k not in metadata})
        else:
            if any(saved.get(k)!=v for k,v in reading.items()):
                raise ValueError("Verified reading cites another placement")
            reading=saved
            if audit_directory:
                for issue in reading.get("sourceHolds",[]):
                    if crop:=issue.get("crop"):
                        sha=crop["sha256"]
                        data=blobs.read(sha)
                        if hashlib.sha256(data).hexdigest()!=sha:
                            raise ValueError("Stored source crop differs from its receipt")
                        (audit_directory/"crops"/(sha+".png")).write_bytes(data)
        if audit_directory:
            (audit_directory/f"slot-{slot:02d}.json").write_text(json.dumps(reading,ensure_ascii=False)+"\n")
        if source == "supplement" and reading["pixels"] != item["pixels"]:
            raise ValueError("Supplemental photo frame differs from its sealed receipt")
        result[slot] = {"reading": reading, "original": original, "gallery": g, "block": b,
                        "pageNumber":len(records["documents"])+index, "supplementReceipt": provenance}
    if extra:
        raise ValueError("Photo supplement contains images outside the checked sector placements")
    if entries and cached is None:
        from website_pitch_views import register_pitch_views
        def original_rgb(slot):
            plate=result[slot]
            selected=supplement if plate["supplementReceipt"] else archive
            with Image.open(io.BytesIO(body(selected,plate["original"]["original"]))) as im:
                return np.asarray(im.convert("RGB"))
        register_pitch_views(entries,{s:p for s,p in result.items() if not p["reading"].get("compositePanels")},original_rgb)
        for plate in result.values():
            reading=plate["reading"]
            proven={line["label"] for line in reading.get("lines",[]) if line.get("registration") and line.get("pitchSegments")}
            pending=[item for item in reading.pop("registrationHolds",[]) if item["label"] not in proven]
            if pending:
                selected=supplement if plate["supplementReceipt"] else archive
                photo=body(selected,plate["original"]["original"])
                reading["sourceHolds"].extend(photo_holds({"held":pending,"originalSha256":reading["originalSha256"],
                                                           "marks":reading["marks"]},photo,save_crop))
            reading["sourceHolds"]=[h for h in reading["sourceHolds"] if not
                                    (h["code"]=="unresolved_pitch_sequence" and h.get("label") in proven)]
        if audit_directory:
            for slot,plate in result.items():
                (audit_directory/f"slot-{slot:02d}.json").write_text(json.dumps(plate["reading"],ensure_ascii=False)+"\n")
    if version and cached is None:
        retain_reading(version,"verified_gallery_reading",basis,{str(slot):p["reading"] for slot,p in result.items()})
    return result


def reliable_marks(plate, label):
    reading = plate["reading"]
    from website_cross_view_wall import foreign_wall_mark
    legacy = [m for m in reading.get("marks", ()) if m.get("label")==label and verified_number(m) and
              not foreign_wall_mark(reading,m)]
    if any(line["label"]==label and (line.get("repeatedPitchProof") or line.get("stationSpanProof") or
                                    line.get("gradeIntervalProof") or line.get("aidStationProof"))
           for line in reading.get("lines",())):
        return legacy + [m for m in reading.get("swatchNumerals",()) if m.get("label")==label and
                         m.get("originalSha256")==reading.get("originalSha256") and not foreign_wall_mark(reading,m)]
    return legacy


def swatch_photo_membership(entry,plate,src,variants,languages):
    """Scoped source photograph, independent from any complete route ink."""
    from rockingest_engine.web_sector_reading import caption_rows,normalized
    from website_cross_view_wall import foreign_wall_mark
    from website_swatch_numbers import RECIPE,same_disc
    reading=plate['reading'];number=entry['label'];name=entry.get('name')
    if (not name or src.get('label')!=number or plate.get('renumbered') or src.get('embeddedKey') or
            not reading.get('panorama') or reading.get('originalSha256')!=plate.get('original',{}).get('original') or
            len(variants)!=len(languages) or len(languages)<2 or len(entry.get('table',()))!=len(languages)):
        return None
    table=entry['table']; urls={row['citation']['sourceUrl'] for row in table}
    if ({row['citation']['language'] for row in table}!=languages or
            {ref['citation']['sourceUrl'] for ref in variants}!=urls or
            any(normalized(ref.get('name') or '')!=normalized(name) or ref['label']!=number or ref.get('embeddedKey')
                for ref in variants) or
            any(normalized(row['fields'].get('Route Name') or '')!=normalized(name) for row in table)):
        return None
    captions=[v for v in caption_rows(reading.get('caption') or '') if v['label']==number]
    if (len(captions)!=1 or captions[0]['quote']!=src.get('quote') or captions[0]['grade']!=src.get('grade') or
            normalized(captions[0]['name'] or '')!=normalized(name)):
        return None
    original=reading['originalSha256']
    numerals=[m for m in reading.get('swatchNumerals',()) if m.get('label')==number and
              m.get('originalSha256')==original and m.get('recipe')==RECIPE and not foreign_wall_mark(reading,m)]
    if (not 2<=len(numerals)<=8 or any(not isinstance(m.get('colour'),str) for m in numerals)
            or len({m['colour'] for m in numerals})!=1):
        return None
    width,height=reading['pixels']
    if any(not isinstance(m.get('centre'),list) or len(m['centre'])!=2 or
           not all(type(v) in (int,float) for v in m['centre']) or
           not all(type(m.get(k)) in (int,float) for k in ('x','y','radiusPixels','rimAgreement','outerPaintFraction')) or
           not 0<m['x']<1 or not 0<m['y']<1 or not 4<=m['radiusPixels']<=90 or
           abs(m['x']*width-m['centre'][0])>1 or abs(m['y']*height-m['centre'][1])>1
           for m in numerals):
        return None
    for mark in numerals:
        if (mark.get('legend')!={'label':number,'name':captions[0]['name'],'grade':captions[0]['grade']} or
                not .77<=mark['rimAgreement']<=1 or not 0<=mark['outerPaintFraction']<=.29 or
                not isinstance(mark.get('inkContinuations'),list) or not 1<=len(mark['inkContinuations'])<=3 or
                any(same_disc(mark,other) for other in numerals if other is not mark)):
            return None
        observations=mark.get('observations',())
        # Preserve the same independent printed numeral votes, not the expected
        # catalogue string as an OCR hint.
        if (not isinstance(observations,list) or not 2<=len(observations)<=8 or
                any(not isinstance(v,dict) or type(v.get('confidence')) not in (int,float) or
                    v.get('glyphScore') is not None and type(v['glyphScore']) not in (int,float) for v in observations) or
                sum(v.get('ocr')==number and v['confidence']>=60 for v in observations)<2 or
                sum(v.get('glyph')==number for v in observations)<2 or
                any(v.get('ocr')!=number and v['confidence']>=75 or
                    v.get('glyph')!=number and (v.get('glyphScore') or 0)>=.84 for v in observations)):
            return None
    if any(issue.get('label')==number and issue.get('code')=='panorama_swatch_number_ambiguous'
           for issue in reading.get('held',())):
        return None
    return {'recipe':'paired-captioned-swatch-photo-membership-v1','originalSha256':original,
            'number':number,'name':name,'captionCitations':[ref['citation'] for ref in variants],
            'tableCitations':[row['citation'] for row in table],'numerals':numerals}


def matched_views(entry, plates, primary, languages):
    refs = {}
    for ref in entry["legends"]:
        refs.setdefault((ref["slot"], ref["label"], ref["name"], ref["grade"]), []).append(ref)
    result, photo_only = [], []
    for (slot, label, _, _), variants in refs.items():
        if slot not in plates or {r["citation"]["language"] for r in variants} != languages:
            continue
        plate = plates[slot]
        # Featured routes have their own legend. Old pitch numbers can remain on
        # the same image. Resolving a name alone does not identify the right ink.
        src = next((r for r in variants if r["citation"]["sourceUrl"] == primary), None)
        measured=[line for line in plate["reading"].get("lines",()) if line["label"]==label and line.get("namedExitProof")]
        if src and len(measured)==1 and label==entry["label"]:
            proof=measured[0]["namedExitProof"]
            if (src["citation"] in proof["captionCitations"] and
                    proof["originalSha256"]==plate["reading"]["originalSha256"] and len(proof["pairedOriginals"])>=2):
                result.append((slot,src,[proof["ground"]]))
                continue
        marks = reliable_marks(plate, label)
        if label != entry["label"] or plate.get("renumbered"):
            # An older number can survive elsewhere on this same photo. The
            # locally numbered foot, its pitch list and the bilingual name
            # together bind the featured photograph to the catalogue entry.
            from rockingest_engine.web_sector_reading import normalized
            from website_pitch_topo import pitch_grades
            runs = [p for p in plate["reading"].get("lines",[]) if p["label"]==label and p.get("pitchSegments")]
            if not src or not entry.get("name") or not src.get("name") or normalized(entry["name"])!=normalized(src["name"]):
                continue
            if len(runs)!=1 or pitch_grades(src["grade"])!=runs[0]["printedPitchGrades"]:
                continue
            anchor=runs[0]["sourceAnchors"][0]
            marks=[m for m in marks if math.dist(anchor,(m["x"],m["y"]))<.002]
        if src and marks:
            result.append((slot, src, marks))
        elif src and (proof:=swatch_photo_membership(entry,plate,src,variants,languages)):
            photo_only.append((slot,{**src,'swatchPhotoMembership':proof},proof['numerals']))
    # Never add incidental photos to already-attributed routes through this
    # new fallback. A completely missing photo needs paired independent
    # originals before the ordinary source-photo approval/asset path.
    if not result and len(photo_only)>=2 and len({slot for slot,_,_ in photo_only})==len(photo_only):
        originals={ref['swatchPhotoMembership']['originalSha256'] for _,ref,_ in photo_only}
        if len(originals)==len(photo_only):
            for _,ref,_ in photo_only:
                ref['swatchPhotoMembership']['pairedOriginals']=sorted(originals)
            return photo_only
    return result


def gallery_photo_unit(version, item):
    return stable_id(version["id"], "archived-website-image", item["url"], item["original"])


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
    unit = gallery_photo_unit(version,item)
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


def composite_fields(photo, view, name):
    """Stage the source line and the exact panel crop while it awaits clean preparation."""
    from website_composite_strokes import RECIPE

    panel=view["panel"]
    proof=panel.get("solidStroke")
    if not proof or (proof["recipe"],proof["number"],proof["panelId"],proof["originalSha256"]) != (
            RECIPE,view["number"],panel["panelId"],photo["sha256"]):
        return None
    width,height=panel["pixels"]
    left,top,right,bottom=panel["panelBox"]
    if (proof["panelBox"]!=panel["panelBox"] or proof["numeralBox"]!=panel["numeral"]["box"]
            or not all(left < x < right and top < y < bottom for x,y in proof["points"])
            or len(proof["points"])<2 or proof["points"][0]!=proof["stationStart"]["centre"]
            or proof["points"][-1]!=proof["stationFinish"]["centre"]):
        return None

    def normalized_points(points):
        return [{"x":x/width,"y":y/height} for x,y in points]

    x,y,X,Y=panel["numeral"]["box"]
    cite=semantics.citation(photo,view["number"],{"x":x/width,"y":y/height,"width":(X-x)/width,"height":(Y-y)/height})
    cite["locator"].update(gallerySlot=view["slot"],sourceBlock=view["source"],printedLabel=view["number"],
                           sourceOriginalSha256=photo["sha256"],sourcePanel=panel)
    values={"imageSha256":photo["image_blob"],"meaning":name,"label":view["number"]}
    return cite, {
        "rock_photo":{**values,"geometry":{"type":"box","points":normalized_points(((left,top),(right,bottom)))}},
        "topo_line":{**values,"geometry":{"type":"polyline","points":normalized_points(proof["points"])}},
    }


def ink_coverage(rgb, points, colour, pigment=None, *, marked_regions=()):
    channel = {"red": 0, "green": 1, "blue": 2}.get(colour)
    if (channel is None and pigment is None) or len(points) < 2 or any(
            len(p) != 2 or not all(0 <= v <= 1 for v in p) for p in points):
        return 0.
    h,w = rgb.shape[:2]
    radius = max(2, round(max(w,h)*.0028))
    samples = 0
    coloured = 0
    if channel is None:
        from website_panorama import paint_core
    for a, b in zip(points, points[1:]):
        length = math.hypot((a[0]-b[0])*w, (a[1]-b[1])*h)
        for i in range(steps := max(1, math.ceil(length / max(1, radius)))):
            x, y = (round((v+(q-v)*i/steps)*size) for v,q,size in zip(a,b,(w,h),strict=True))
            if any(math.hypot(x-a,y-b)<r for (a,b),r in marked_regions):
                continue
            patch = rgb[max(0,y-radius):min(h,y+radius+1), max(0,x-radius):min(w,x+radius+1)]
            if channel is None:
                coloured += bool(paint_core(patch,pigment).any())
            else:
                others = [c for c in (0,1,2) if c != channel]
                local = patch[...,channel].astype(np.int16)
                coloured += bool(np.any((local >= 60) & (local >= patch[...,others[0]].astype(np.int16)+30)
                                        & (local >= patch[...,others[1]].astype(np.int16)+30)))
            samples += 1
    return coloured / max(1, samples)


def named_exposed_coverage(rgb, line, reading):
    # Recheck the painted stroke in this rendition between the native glyph/ring rims.
    proof=line["namedExitProof"]
    symbols=[*proof["suffixedNumerals"],*(pitch["to"] for pitch in proof["pitchObservations"])]
    if occlusion:=proof.get("middlePitchOcclusion"):
        symbols.append(occlusion)
    width,height=reading["pixels"]
    scale=rgb.shape[1]/width,rgb.shape[0]/height
    marked=[([symbol["centre"][0]*scale[0],symbol["centre"][1]*scale[1]],symbol["radiusPixels"]*min(scale))
            for symbol in symbols]
    return ink_coverage(rgb,line["points"],None,reading["panorama"]["pigments"][line["colour"]],marked_regions=marked)


def passes_number(line, mark, frame):
    points = np.asarray(line["points"]) * frame
    segments = np.diff(points, axis=0)
    target = np.array([mark["x"], mark["y"]]) * frame
    fraction = np.clip(((target-points[:-1])*segments).sum(1) /
                       np.maximum((segments*segments).sum(1), 1e-12), 0, 1)
    return np.linalg.norm(points[:-1]+fraction[:,None]*segments-target, axis=1).min() <= .65*mark["radiusPixels"]


def visual_fields(photo, plate, ref, marks, rgb):
    reading = plate["reading"]
    width, height = reading["pixels"]
    mark = max(marks, key=lambda r: max(r.get("ocrConfidence",0), r.get("singleOcrConfidence",0)))
    rx, ry = mark["radiusPixels"]/width, mark["radiusPixels"]/height
    left, top = max(0, mark["x"]-rx), max(0, mark["y"]-ry)
    region = {"x": left, "y": top, "width": min(1,mark["x"]+rx)-left, "height": min(1,mark["y"]+ry)-top}
    cite = semantics.citation(photo, ref["quote"], region)
    cite["locator"].update(plate.get("supplementReceipt") or {})
    cite["locator"].update(gallerySlot=ref["slot"], sourceBlock=ref["citation"], printedLabel=ref["label"],
                           sourceOriginalSha256=reading["originalSha256"], numeralEvidence=marks)
    value = {"imageSha256": photo["image_blob"], "meaning": reading["title"], "label": ref["label"]}
    fields = {"rock_photo": {**value, "geometry": {"type": "box", "points": [{"x":0,"y":0},{"x":1,"y":1}]}}}
    if proof:=ref.get("swatchPhotoMembership"):
        if (proof["originalSha256"]!=photo["sha256"] or proof["originalSha256"]!=reading["originalSha256"] or
                proof["number"]!=ref["label"] or proof["numerals"]!=marks or
                ref["citation"] not in proof["captionCitations"] or len(set(proof["pairedOriginals"]))<2 or
                photo["sha256"] not in proof["pairedOriginals"]):
            raise ValueError("Swatch photo membership no longer binds the original")
        cite["locator"]["swatchPhotoMembership"]=proof
        return cite,fields
    found = [l for l in reading["lines"] if l["label"] == ref["label"]]
    if len(found) == 1:
        line = found[0]
        start = line["points"][0]
        bound = any(m["colour"] == line["colour"] and math.dist(start, (m["x"],m["y"])) < .006 for m in marks)
        if line.get("pitchSegments"):
            bound = (bound and line.get("originalSha256")==reading["originalSha256"] and
                     len(line["pitchSegments"])==len(line["printedPitchGrades"]))
        elif line.get("sourceAnchors"):
            anchors = [(m["x"],m["y"]) for m in marks if m["colour"] == line["colour"]]
            # All admitted numbers must also lie on the actual source stroke.
            frame = np.array([width,height])
            points = np.asarray(line["points"])*frame
            delta = np.diff(points,axis=0)
            def on_stroke(point):
                offset = np.asarray(point)*frame-points[:-1]
                t = np.clip((offset*delta).sum(1)/np.maximum((delta*delta).sum(1),1e-12),0,1)
                return np.linalg.norm(offset-delta*t[:,None],axis=1).min() <= mark["radiusPixels"]
            bound = (line.get("originalSha256") == reading["originalSha256"] and
                     len(anchors) == len(line["sourceAnchors"]) and
                     all(any(math.dist(p,q)<.002 for q in anchors) and on_stroke(p) for p in line["sourceAnchors"]))
        join = line.get("ascendingJoin")
        aid = line.get("aidStationProof")
        repeated = line.get("repeatedPitchProof")
        span = line.get("stationSpanProof")
        intervals = line.get("gradeIntervalProof")
        common = line.get("commonExitProof")
        repeated_boulder = line.get("repeatedBoulderProof")
        project = line.get("projectExitProof")
        named = line.get("namedExitProof")
        if named:
            from rockingest_engine.web_sector_reading import normalized
            from website_named_exit import RECIPE, named_exit, registered_segments
            paired = set(named["pairedOriginals"])
            stations = named["pitchObservations"]
            segments = registered_segments(named)
            choice = named_exit(ref["grade"])
            bound = (bound and line["recipe"]==named["recipe"]==RECIPE and named["label"]==ref["label"] and
                     marks==[named["ground"]] and mark["originalSha256"]==named["originalSha256"]==photo["sha256"] and
                     len(paired)>=2 and photo["sha256"] in paired and ref["citation"] in named["captionCitations"] and
                     choice and choice["grades"]==line["printedPitchGrades"]==named["catalogueGrades"] and
                     normalized(named["partner"]["name"])==choice["exit"] and
                     named["namedExitObservation"]["joinVerified"] and [span["ordinal"] for span in stations]==[1,2,3] and
                     all(a[-1]==b[0] for a,b in zip(segments,segments[1:])) and line["pitchSegments"]==segments and
                     line["points"]==segments[0]+segments[1][1:]+segments[2][1:])
        if repeated_boulder:
            from website_repeated_boulders import INTERIOR_RECIPE, RECIPE, staged_shared_foot
            from website_printed_grades import grade_key
            ordered = sorted(marks,key=lambda mark:-mark["y"])
            witness = repeated_boulder["otherOriginal"]
            interior = repeated_boulder.get("sharedFoot")
            recipe = INTERIOR_RECIPE if interior else RECIPE
            bound = (bound and line["recipe"]==repeated_boulder["recipe"]==recipe and repeated_boulder["number"]==ref["label"] and
                     repeated_boulder["originalSha256"]==photo["sha256"] and ref["citation"] in repeated_boulder["captionCitations"] and
                     len(ordered)==2 and ordered==repeated_boulder["numerals"] and
                     witness["slot"]!=ref["slot"] and witness["sha256"]!=photo["sha256"] and
                     (staged_shared_foot(repeated_boulder,reading,ref,line["colour"]) if interior else
                      not (witness["crossings"] and repeated_boulder["crossings"])) and
                     line["points"]==repeated_boulder["points"] and line["points"][0]==repeated_boulder["foot"] and
                     line["points"][-1]==repeated_boulder["finish"] and
                     all(verified_number(m) and m["colour"]==line["colour"] and
                         passes_number(line,m,np.array([width,height])) for m in ordered) and
                     grade_key(ref["grade"]).casefold()==grade_key(repeated_boulder["photographedGrade"]["grade"]).casefold())
        if common:
            from website_boulder_exits import RECIPE
            from website_printed_grades import grade_key
            peers = [p["commonExitProof"] for p in reading["lines"]
                     if p["label"]==common["peerNumber"] and p.get("commonExitProof")]
            own,shared = common["ownPoints"],common["sharedPoints"]
            bound = (bound and line["recipe"]==common["recipe"]==RECIPE and common["number"]==ref["label"] and
                     common["originalSha256"]==photo["sha256"] and ref["citation"] in common["captionCitations"] and
                     len(marks)==1 and verified_number(mark) and passes_number({"points":own},mark,np.array([width,height])) and
                     own[-1]==shared[0] and line["points"]==own+shared[1:] and len(peers)==1 and
                     peers[0]["peerNumber"]==ref["label"] and peers[0]["originalSha256"]==photo["sha256"] and
                     peers[0]["sharedPoints"]==shared and grade_key(ref["grade"]).casefold()==
                     grade_key(common["photographedGrade"]["grade"]).casefold())
        if project:
            from website_project_exits import staged
            bound=(bound and project["originalSha256"]==photo["sha256"] and
                   staged(project,line,reading,ref,marks))
        if intervals:
            from website_grade_intervals import RECIPE, catalogue_grades, grade_alignment, stitch
            parts = intervals["intervals"]
            ordered = sorted(marks,key=lambda mark:-mark["y"])
            paired = intervals["pairedViews"]
            frame = np.array([width,height])
            bound = (bound and line["recipe"]==intervals["recipe"]==RECIPE and intervals["number"]==ref["label"] and
                     intervals["originalSha256"]==photo["sha256"] and intervals["catalogueGrades"]==catalogue_grades(ref["grade"]) and
                     len({v["originalSha256"] for v in paired})>=2 and any(
                         v["slot"]==ref["slot"] and v["originalSha256"]==photo["sha256"] and ref["citation"] in v["captions"]
                         for v in paired) and ordered==intervals["numerals"] and len(parts)==len(ordered) and
                     all(m["colour"]==line["colour"] and passes_number(p,m,frame) for p,m in zip(parts,ordered,strict=True)) and
                     all(a["points"][-1]==b["points"][0] for a,b in zip(parts,parts[1:])) and
                     line["points"]==stitch(parts) and grade_alignment(
                         [p["photographedGrade"]["grade"] for p in parts],intervals["catalogueGrades"])==
                         intervals["unlistedIntervalOrdinal"])
        if span:
            from website_printed_grades import grade_key
            from website_station_spans import RECIPE
            frame = np.array([width,height])
            finish = line["points"][-1]
            bound = (bound and line.get("recipe")==span["recipe"]==RECIPE and span["number"]==ref["label"] and
                     span["originalSha256"]==photo["sha256"] and marks==[span["numeral"]] and
                     mark["originalSha256"]==photo["sha256"] and passes_number(line,mark,frame) and
                     [ring["point"] for ring in span["stations"]]==[start,finish] and
                     start[1]>mark["y"]>finish[1] and
                     grade_key(span["photographedGrade"]["grade"]).casefold()==grade_key(ref["grade"]).casefold())
        if aid:
            from website_aid_stations import RECIPE, aid_sequence
            lower,upper=line["pitchSegments"]
            pitch=aid.get("numberOnPitch",1)
            frame=np.array([width,height])
            bound = (line.get("recipe")==aid["recipe"]==RECIPE and aid["number"]==ref["label"] and
                     line["originalSha256"]==aid["originalSha256"]==photo["sha256"] and marks==[aid["numeral"]] and
                     line["colour"]==mark["colour"] and pitch in (1,2) and
                     passes_number({"points":line["pitchSegments"][pitch-1]},mark,frame) and
                     (not aid.get("lowerContact") or not passes_number({"points":line["pitchSegments"][2-pitch]},mark,frame)) and
                     line["printedPitchGrades"]==aid["captionGrades"]==aid_sequence(ref["grade"]) and
                     lower[-1]==upper[0] and line["points"]==lower+upper[1:] and
                     [r["point"] for r in aid["stations"]]==[lower[0],lower[-1],upper[-1]] and
                     len({v["originalSha256"] for v in aid["pairedViews"]})>=2 and any(
                         v["slot"]==ref["slot"] and v["originalSha256"]==photo["sha256"] and ref["citation"] in v["captions"]
                         for v in aid["pairedViews"]))
        if repeated:
            from website_pitch_topo import pitch_grades
            from website_repeated_pitches import RECIPE
            segments = line["pitchSegments"]
            frame = np.array([width,height])
            ordered = sorted(marks,key=lambda mark:-mark["y"])
            bound = (bound and line.get("recipe")==repeated["recipe"]==RECIPE and
                     repeated["number"]==ref["label"] and repeated["originalSha256"]==photo["sha256"] and
                     len(ordered)==len(segments)==2 and ordered==repeated["numerals"] and
                     line["printedPitchGrades"]==pitch_grades(ref["grade"]) and
                     start==segments[0][0] and segments[0][-1]==segments[1][0] and
                     repeated["stations"]==[segment[-1] for segment in segments] and
                     all(m["colour"]==line["colour"] and passes_number({"points":segment},m,frame)
                         for segment,m in zip(segments,ordered,strict=True)))
        if join:
            from website_graded_joins import RECIPE
            from website_printed_grades import grade_key
            bound = (bound and line.get("recipe")==join.get("recipe")==RECIPE and
                     join.get("number")==ref["label"] and join.get("originalSha256")==photo["sha256"] and
                     join.get("start")==start and join.get("finish")==line["points"][-1] and
                     grade_key(join["grade"]["grade"]).casefold()==grade_key(ref["grade"]).casefold())
        if ref["label"] in reading.get("singlePitchCheck",{}).get("labels",[]):
            proof=line.get("stationProof") or {}
            if proof.get("startKind") in ("station","foot") and proof["startKind"]==line.get("startKind"):
                frame=np.array([width,height])
                owners=[m for m in marks if verified_number(m) and m["label"]==ref["label"] and m["colour"]==line["colour"]]
                bound=(len(owners)==1 and len(proof.get("numeral",[]))==2 and
                       np.linalg.norm((np.asarray(proof["numeral"])-[owners[0]["x"],owners[0]["y"]])*frame)
                       <= .25*owners[0]["radiusPixels"] and passes_number(line,owners[0],frame))
            bound=(bound and proof.get("recipe")==reading["singlePitchCheck"].get("recipe") and
                   proof.get("originalSha256")==reading["originalSha256"] and
                   proof.get("number")==ref["label"] and proof.get("start")==start and
                   proof.get("finish")==line["points"][-1])
            if bound:
                cite["locator"]["singlePitchStation"]=proof
        if bound:
            pigment = reading.get("panorama",{}).get("pigments",{}).get(line["colour"]) if repeated or span or intervals or aid or named else None
            coverage = (named_exposed_coverage(rgb,line,reading) if named else
                        ink_coverage(rgb,line["points"],None if span or intervals or aid else line["colour"],pigment))
            if coverage >= (.68 if aid else .98):
                cite["locator"]["originalInkCoverage"] = round(coverage, 5)
                if line.get("sourceAnchors"):
                    cite["locator"].update(parserRecipe=line["recipe"],sourceAnchors=line["sourceAnchors"])
                if join:
                    cite["locator"]["gradedAscendingJoin"] = join
                if aid:
                    cite["locator"]["aidStationProof"] = aid
                if repeated:
                    cite["locator"]["repeatedPitchProof"] = repeated
                if span:
                    cite["locator"]["stationSpanProof"] = span
                if intervals:
                    cite["locator"]["gradeIntervalProof"] = intervals
                if common:
                    cite["locator"]["commonExitProof"] = common
                if repeated_boulder:
                    cite["locator"]["repeatedBoulderProof"] = repeated_boulder
                if project:
                    cite["locator"]["projectExitProof"] = project
                if named:
                    cite["locator"]["namedExitProof"] = named
                fields["topo_line"] = {**value, "geometry": {"type":"polyline", "points":[{"x":x,"y":y} for x,y in line["points"]]}}
    return cite, fields

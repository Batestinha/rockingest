"""Immutable optical gallery generation; independent of downstream facts and owner assembly."""
import hashlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from zipfile import BadZipFile

import numpy as np
from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs
from rockingest_engine.capture import MAX_IMAGE
from rockingest_engine.db import canonical, connect, digest, foreground_unit
from rockingest_engine.web_gallery import media_slug
from read_website_photos import body, inspect_original, photo_holds

def stored_reading(version,kind,basis):
    with connect() as db:
        row=db.execute('SELECT input,receipt,completed_at FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                       (version,kind,digest(basis))).fetchone()
    if not row or not row['receipt']:
        return None
    receipt=row['receipt']
    if (canonical(row['input'])!=canonical(basis) or row['completed_at'] is None or not isinstance(receipt,dict) or
            not re.fullmatch(r'[a-f0-9]{64}',receipt.get('sha256',''))):
        raise ValueError('Invalid completed source optical cache receipt')
    return json.loads(blobs.read(receipt['sha256']))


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


def pending_panorama_observations(reading, raw, save_crop):
    if not reading.get('panorama') or not any(i.get('code')=='disconnected_numbered_markers' for i in reading.get('held',())):
        return None
    from website_pending_appearance import observations
    with Image.open(io.BytesIO(raw)) as image:
        return observations(image,reading,save_crop)


def gallery_basis(manifest_sha, document, source_sha, supplement_sha, entries):
    from website_gallery_generation import core_revision
    return {"reader":core_revision(),"manifest":manifest_sha,"archive":source_sha,"supplement":supplement_sha,
            "document":document["url"],"gallery":digest([b["galleryItem"] for b in document["blocks"] if b.get("galleryItem")]),
            "entries":digest(entries)}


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
    from website_gallery_generation import legacy_gallery_revision, storage_predecessor_core_revisions
    started=time.monotonic()
    stats={'sourceSlots':0,'aggregate':'cold','photoCacheHits':0,'photoReads':0}
    def profile(phase):
        if os.environ.get('ROCKINGEST_GALLERY_PROFILE')=='1':
            print(json.dumps({'stage':'website_optical_gallery','phase':phase,**stats,
                              'elapsedSeconds':round(time.monotonic()-started,3)},sort_keys=True),
                  file=sys.stderr,flush=True)

    slots=[b['galleryItem']['index']+1 for b in document['blocks'] if b.get('galleryItem')]
    if len(set(slots))!=len(slots):
        raise ValueError('Repeated current gallery placement')
    expected={str(b["galleryItem"]["index"]+1) for b in document["blocks"]
              if b.get("galleryItem") and (original_urls.get(b["galleryItem"].get("assetUrl")) or
                  originals.get(b["galleryItem"]["slug"]) or b["galleryItem"]["index"]+1 in extra)}
    stats['sourceSlots']=len(expected)
    cached=None
    origin=None
    if version:
        # Full source placement/roster stays in both old and new basis.
        basis=gallery_basis(manifest_sha,document,source_sha,supplement_sha,entries)
        def complete(value):
            return (isinstance(value,dict) and set(value)==expected and
                    all(isinstance(v,dict) and 'pendingRepeatedInk' not in v and str(v.get('slot'))==k
                        for k,v in value.items()))
        candidate=stored_reading(version,'verified_gallery_core_reading',basis)
        if complete(candidate):
            cached=candidate;origin='current'
        elif candidate is not None:
            raise ValueError('Incomplete retained optical gallery generation')
        else:
            for previous in storage_predecessor_core_revisions():
                candidate=stored_reading(version,'verified_gallery_core_reading',{**basis,'reader':previous})
                if complete(candidate):
                    if cached is not None and digest(cached)!=digest(candidate):
                        raise ValueError('Conflicting retained storage-predecessor optical generations')
                    cached=candidate;origin='reviewed_storage_predecessor'
                elif candidate is not None:
                    raise ValueError('Incomplete retained storage-predecessor optical generation')
            if cached is None and (prior:=legacy_gallery_revision()):
                legacy_basis={**basis,'reader':prior}
                candidate=stored_reading(version,'verified_gallery_reading',legacy_basis)
                if complete(candidate):
                    cached=candidate;origin='reviewed_predecessor'
        stats['aggregate']=origin or 'cold'
        photo_reader=basis['reader']
    profile('admitted')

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
        if saved is not None:stats['photoCacheHits']+=1
        if saved is None and version:
            photo_basis={'reader':photo_reader,'original':original['original'],'caption':g['caption'],'slug':g['slug'],
                         'title':g['title'],
                         'singlePitchNumbers':sorted(single_by_slot.get(slot,()))}
            visual=stored_reading(version,'source_photo_reading',photo_basis)
            if visual is not None:
                if not isinstance(visual,dict) or visual.get('panorama') or 'pendingRepeatedInk' in visual:
                    raise ValueError('Invalid per-photo optical generation')
                saved={**reading,**visual}
                stats['photoCacheHits']+=1
        if saved is None:
            metadata=set(reading)
            stats['photoReads']+=1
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
            if cached is not None:
                # A completed aggregate must still describe every actual frame.
                # Open metadata only; expensive pixel/ink reading is retained.
                with Image.open(io.BytesIO(raw)) as photo:
                    if saved.get('pixels')!=list(photo.size):
                        raise ValueError("Retained gallery frame differs from its sealed original")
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
        if len(result)%8==0:profile("placed")
    if extra:
        raise ValueError("Photo supplement contains images outside the checked sector placements")
    if entries and cached is None:
        profile('registration_started')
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
    if cached is not None and set(map(str,result))!=expected:
        raise ValueError('Retained optical generation did not bind complete current gallery')
    if version and origin!='current' and set(map(str,result))==expected:
        # A legacy value is re-addressed only after every current placement was
        # checked against the immutable original and exact recorded metadata.
        retain_reading(version,'verified_gallery_core_reading',basis,{str(slot):p['reading'] for slot,p in result.items()})
    profile('optical_core_settled')
    return result



"""Bind an authored photographic caption to an independently identified source row."""
from collections import defaultdict
from hashlib import sha256
import io
import re
import unicodedata

from PIL import Image, ImageOps

from rockingest_engine import blobs, climb_assets, semantics
from rockingest_engine.capture import MAX_IMAGE
from rockingest_engine.web_gallery import media_slug
from rockingest_engine.web_sector_reading import caption_rows, cited


CREDIT = re.compile(r"(?:^|[.!?]\s+|\s+[—–]\s+)(?P<credit>(?:foto(?:grafia)? (?:de|por)|photo(?:graph)? by|photo credit:)\s+.+)$",re.I)
ACTION = re.compile(
    r"(?P<actor>.+?)\s+(?:"
    r"n[ao] (?:abertura|in[ií]cio|final)(?: d[eo] L\d{1,2})? d[ao]|"
    r"n[ao] L\d{1,2} d[ao]|a equipar [ao]|"
    r"a entrar n[ao] crux d[ao]|(?:j[aá] )?nos (?:puxadores|entalamentos)(?: de m[aã]o cheia)? d[ao] (?:final|entrada) d[ao]|"
    r"(?:climbing|bolting|leading)|on (?:the )?route)\s+(?P<target>.+)",re.I)
EXPLICIT = re.compile(r"(?:route|via)\s*:\s*(?P<target>.+)",re.I)
ON = re.compile(r"(?P<actor>.+?)\s+(?P<link>na|no)\s+(?P<target>.+)",re.I)


def exact_name(text):
    return " ".join(unicodedata.normalize("NFC",text).casefold().split())


def name_like(text):
    words = text.split()
    return 2<=len(words)<=8 and all(
        word in {"da","de","do","das","dos","e"} or
        word[0].isupper() and all(ch.isalpha() or ch in "-'’" for ch in word) for word in words)


def caption_target(gallery):
    original = gallery["caption"].strip()
    if not original or len(original.encode("utf-16-le"))>4000 or list(caption_rows(original)):
        return None
    caption = " ".join(original.split())
    credit = CREDIT.search(caption)
    statement = caption[:credit.start()].rstrip(" .") if credit else caption.rstrip(" .")
    if match := EXPLICIT.fullmatch(statement) or ACTION.fullmatch(statement):
        target = match["target"]
        if "actor" in match.groupdict() and not name_like(match["actor"]):
            return None
        explicit = True
    elif (match := ON.fullmatch(statement)) and name_like(match["actor"]):
        target = match["target"]
        explicit = target.lower().startswith("via ")
        title = exact_name(gallery["title"])
        if not explicit and title not in (exact_name(match["actor"]),exact_name(target)):
            return None
    else:
        return None
    target = target.strip().strip('"“”«»')
    if not target or re.search(r"[.!?;,]",target):
        return None
    # A printed "via" can be the classifier or part of the name. If the
    # catalogue has both readings, the photograph belongs to neither.
    printed = exact_name(target)
    variants = [printed,printed.removeprefix("via ")] if printed.startswith("via ") else [printed]
    return variants,explicit,credit["credit"] if credit else None


def image_key(gallery):
    url = gallery.get("assetUrl") or gallery.get("declaredUrl")
    if not url:
        return None
    slug = media_slug(url)
    return ("publisher-slug",slug) if slug and slug==gallery["slug"] else ("url",url)


def documentary_captions(documents, entries, checked):
    """Select exact named rows from the same placement in the supplied languages."""
    names = defaultdict(list)
    eligible = {id(entry) for entry in checked}
    places = {exact_name(entry["place"]) for entry in entries}
    places.update(exact_name(block["text"]) for doc in documents for block in doc["blocks"]
                  if block["kind"]=="heading")
    for entry in entries:
        if entry["name"]:
            names[exact_name(entry["name"])].append(entry)
    by_slot = defaultdict(list)
    for doc in documents:
        for block in doc["blocks"]:
            if gallery := block.get("galleryItem"):
                by_slot[gallery["index"]+1].append((doc,block,gallery,caption_target(gallery)))
    accepted,holds = [],[]
    for slot,placements in sorted(by_slot.items()):
        targets = [target for _,_,_,target in placements if target]
        if not targets or not any(explicit or any(n in names and n not in places for n in variants)
                                  for variants,explicit,_ in targets):
            continue
        evidence = {"slot":slot,"placements":[{"citation":cited(block,doc),"caption":gallery["caption"],
                                               "slug":gallery["slug"],"title":gallery["title"],
                                               **({"credit":target[2]} if target and target[2] else {})}
                                              for doc,block,gallery,target in placements]}
        keys = {image_key(gallery) for _,_,gallery,_ in placements}
        bindings = {tuple(gallery.get("binding",())) for _,_,gallery,_ in placements}
        if (len(placements)!=len(documents) or len({doc["url"] for doc,_,_,_ in placements})!=len(documents)
                or len(keys)!=1 or None in keys or len(bindings)!=1 or
                len({gallery["slug"] for _,_,gallery,_ in placements})!=1):
            holds.append({**evidence,"code":"documentary_gallery_placement_conflict"})
            continue
        matches = [[entry for name in variants if explicit or name not in places for entry in names[name]]
                   for variants,explicit,_ in targets]
        if (len(targets)!=len(placements) or any(len(m)!=1 for m in matches) or
                not all(m[0] is matches[0][0] for m in matches)):
            code = ("documentary_caption_not_matched" if len(targets)==len(placements) and
                    len({tuple(variants) for variants,_,_ in targets})==1 and not any(matches) else
                    "documentary_caption_identity_conflict")
            holds.append({**evidence,"code":code})
            continue
        entry = matches[0][0]
        if id(entry) not in eligible:
            holds.append({**evidence,"code":"documentary_catalogue_identity_unverified"})
            continue
        accepted.append({**evidence,"key":(entry["place"],entry["label"],entry["name"]),
                         "catalogueCitations":[row["citation"] for row in entry["table"]]})
    return accepted,holds


def bound_original(plate, originals):
    item = plate["original"]
    gallery = plate["gallery"]
    url,sha = item["url"],item["original"]
    key = image_key(gallery)
    if ("url",url)!=key and ("publisher-slug",media_slug(url))!=key:
        raise ValueError("Gallery original comes from another asset")
    if plate["supplementReceipt"]:
        return sha
    # An exact captured URL outranks transformed URLs for the same publisher item.
    exact = [o["original"] for o in originals if o.get("image") and o["url"]==gallery.get("assetUrl")]
    nearby = exact or [o["original"] for o in originals if o.get("image") and (
        ("url",o["url"])==key or ("publisher-slug", media_slug(o["url"]))==key)]
    if set(nearby)!={sha}:
        raise ValueError("Gallery original is not uniquely bound to its capture")
    return sha


def photo_asset(archive, original):
    member = archive.getinfo("sha256/"+original)
    if not 0<member.file_size<=MAX_IMAGE:
        raise ValueError("Documentary original exceeds its byte limit")
    raw = archive.read(member)
    if sha256(raw).hexdigest()!=original:
        raise ValueError("Documentary original differs from its capture")
    with Image.open(io.BytesIO(raw)) as image:
        if (image.width*image.height>40_000_000 or max(image.size)>20_000 or
                getattr(image,"n_frames",1)!=1):
            raise ValueError("Documentary original exceeds its pixel limit")
        image.load()
        if image.format=="JPEG" and image.mode in ("RGB","L") and image.getexif().get(274,1)==1:
            return raw,image.size
        with ImageOps.exif_transpose(image) as upright, upright.convert("RGBA") as screened:
            pixels = Image.new("RGB",upright.size,"white")
            pixels.paste(screened,mask=screened.getchannel("A"))
            output = io.BytesIO()
            pixels.save(output,"JPEG",quality=92)
            data = output.getvalue()
            if len(data)>MAX_IMAGE:
                raise ValueError("Documentary projection exceeds its byte limit")
            return data,pixels.size


def stage_documentary(db, version, entity, subject, photo, plate, raw_archive, originals, archive_pages, primary,
                      counts, fields_for):
    original = bound_original(plate,originals)
    data,(width,height) = photo_asset(raw_archive,original)
    projected = sha256(data).hexdigest()
    proof = {k:v for k,v in photo.items() if k!="key"}
    proof.update(originalSha256=original,assetSha256=projected,sourceUrl=plate["original"]["url"],
                 **(plate["supplementReceipt"] or {}))
    placement = next(item for item in proof["placements"] if item["citation"]["sourceUrl"]==primary)
    page,unit,_ = archive_pages[primary]
    cite = semantics.citation(page,placement["caption"])
    cite["locator"].update(documentaryPhoto=proof)
    asset = climb_assets.remember(db,version["id"],{"imageSha256":projected,"width":width,"height":height},blobs.put(data))
    value = {"assetId":asset,"assetSha256":projected,"attribution":placement["caption"].strip()}
    fields_for(db,version,unit,entity,subject,cite,{climb_assets.DOCUMENTARY_PHOTO:value},counts,
               placement="gallery:"+str(photo["slot"]))
    return {**proof,"assetId":asset,"attribution":value["attribution"]}


def record_documentary_receipts(rows, owner):
    received = 0
    imports = {row["id"] for row in owner["imports"]}
    records = {row["record"]["id"]:row["record"] for row in owner["records"] if row["record"]["id"] in imports}
    for row in rows:
        if not (photos := row.get("documentaryPhotos")):
            continue
        record = records.get(row.get("climbId")) or {}
        attributed = any(source["sourceId"]==owner["sourceId"] and source["subjectId"]==row["subjectId"]
                         for source in record.get("sources",()))
        drawn = {draw["photoId"] for draw in (record.get("climb") or {}).get("drawings",())}
        media = {(m["assetId"],m["sha256"],m.get("attribution")) for m in record.get("media",())
                 if m["kind"]=="PHOTO" and m.get("provider")=="CATALOG" and m.get("status")=="READY" and
                 not m.get("imageView") and m["id"] not in drawn and m["assetId"] not in drawn}
        for photo in photos:
            if not photo.get("assetId"):
                continue
            matched = attributed and (photo["assetId"],photo["assetSha256"],photo["attribution"]) in media
            photo["status"] = "received" if matched else "documented"
            if matched:
                received += 1
    return received

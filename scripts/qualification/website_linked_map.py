"""Read a dated public map through the guide's own archived links and native access rules."""
import hashlib
import json
import math
from collections import defaultdict
from xml.etree import ElementTree
from zipfile import ZipFile

from rockingest_engine import blobs, linked_maps, map_access, source_map_links, website_map_topo
from rockingest_engine.web_sector_reading import normalized, place_name
from rockingest_engine.website_map_capture import download_url, kml_root, my_maps, sector_marker
from read_website_photos import body


class MapEvidenceError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def sector_access_only(found, sector_name):
    """A map can explicitly place its sector and access without placing any rock."""
    points = [marker for marker in found["markers"] if marker["kind"] != "parking"]
    return (len(points) == 1 and sector_marker(points[0]["name"], sector_name) and
            linked_maps.climb_name(points[0]["name"]) == linked_maps.climb_name(sector_name) and
            any(marker["kind"] == "parking" for marker in found["markers"]) and
            any(len(line["points"]) >= 2 and map_access.TRAIL_WORDS.search(line["name"]) and
                map_access.trail_key(line["name"]) == map_access.trail_key(sector_name) for line in found["lines"]))


def check_map(bundle, version, archive, docs, sector_url, sector_name, table_entries, *, allow_sector_access=False):
    """Verify edition, links and title/place evidence before using map measurements."""
    with ZipFile(bundle) as supplement:
        capture = json.loads(supplement.read("manifest.json"))
        member = supplement.getinfo("sha256/" + capture["sha256"])
        if member.file_size != capture["bytes"] or not 0 < member.file_size < linked_maps.MOST_BYTES:
            raise MapEvidenceError("linked_map_invalid_member", "Map bytes differ from the capture receipt")
        data = body(supplement, capture["sha256"])
    identifier = capture["mapId"]
    if (not identifier.isascii() or not source_map_links.MY_MAP_ID.fullmatch(identifier) or capture["sourceArchiveSha256"] != version["sha256"] or
            capture["sectorPage"] != sector_url or capture["downloadUrl"] != download_url(identifier)):
        raise MapEvidenceError("linked_map_edition_mismatch", "Map supplement is not bound to this website edition")
    proofs = {e["url"]:e for e in capture["pages"]} if "capturedSourceVersionId" in capture else None
    if proofs is not None and (len(proofs) != len(capture["pages"]) or set(proofs) != {doc["url"] for _,doc in docs}):
        raise MapEvidenceError("linked_map_link_mismatch", "The captured source pages differ from the linked map receipt")
    inventories = {e["url"]:e["inventory"] for e in json.loads(archive.read("manifest.json"))["documents"]
                   if not e.get("alias")} if proofs is not None else {}
    primary_link = None
    sole_link = True
    for _, doc in docs:
        html_sha = doc.get("assembledHtmlSha256") or doc["originalSha256"]
        html = body(archive, html_sha).decode("utf-8","replace")
        links = my_maps(html, doc["url"])
        sole_link = sole_link and {link["mapId"] for link in links} == {identifier}
        if proofs is not None:
            proof = proofs[doc["url"]]
            if (proof["htmlSha256"] != html_sha or proof["inventorySha256"] != inventories.get(doc["url"])
                    or {link["mapId"] for link in links} != {identifier}
                    or len(proof["links"]) != 1 or proof["links"][0] not in links):
                raise MapEvidenceError("linked_map_link_mismatch", "The pinned map must be linked by each captured source page")
            links = proof["links"]
        else:
            links = [link for link in links if link["mapId"] == identifier]
            if len(links) != 1:
                raise MapEvidenceError("linked_map_link_mismatch", "The pinned map must be uniquely linked by each source page")
        if doc["url"] == sector_url:
            primary_link = links[0]
    if primary_link is None:
        raise MapEvidenceError("linked_map_link_mismatch", "The primary sector page does not link the pinned map")
    try:
        if proofs is not None:
            kml_root(data)
        found = {"id":identifier, **linked_maps.parse_map(data)}
    except (ElementTree.ParseError, ValueError, IndexError) as error:
        raise MapEvidenceError("linked_map_invalid_features", "Invalid features in source map") from error
    kind, name = map_access.map_kind(found["name"])
    if kind != "SECTOR" or not sector_name or normalized(name) != normalized(sector_name):
        raise MapEvidenceError("linked_map_sector_mismatch", "The map's own title does not identify this sector")
    source_names = {place_name(e["place"]) for e in table_entries}
    nonparking = [m for m in found["markers"] if m["kind"] != "parking"]
    if proofs is not None:
        # Named subsectors corroborate map scope. The primary sector already corroborates the title.
        source_names.difference_update(("",place_name(sector_name)))
    agreements = [m["name"] for m in nonparking if place_name(m["name"]) in source_names]
    if proofs is not None:
        unique_agreements = {}
        for name in agreements:
            unique_agreements.setdefault(place_name(name),name)
        agreements = list(unique_agreements.values())
    if (len(agreements) < linked_maps.MINIMUM_MATCHES or len(agreements)/max(1,len(nonparking)) < linked_maps.MINIMUM_SHARE):
        if not (allow_sector_access and sole_link and sector_access_only(found, sector_name)):
            raise MapEvidenceError("linked_map_places_uncorroborated", "Too few distinct places named in the guide corroborate this map")
        found["scope"] = "sector_access"
    for point in [m["point"] for m in found["markers"]] + [p for line in found["lines"] for p in line["points"]]:
        if len(point) != 2 or not all(math.isfinite(n) for n in point) or abs(point[0]) > 180 or abs(point[1]) > 90:
            raise MapEvidenceError("linked_map_invalid_features", "Invalid WGS84 feature in source map")
    return capture, found, agreements, primary_link, data


def read_topo_attachments(bundle, checked, archive, docs, originals):
    """Inventory a placemark rendition with its own URL and native frame."""
    capture,found,_,_,data = checked
    images = capture.get('topoImages',[])
    holds = list(capture.get('topoImageHolds',[]))
    if not images:
        return [],holds
    if ('capturedSourceVersionId' not in capture or not isinstance(images,list) or
            len(images)>website_map_topo.MAX_SECTOR_IMAGES or
            any(not isinstance(image,dict) or type(image.get('slot')) is not int or
                not isinstance(image.get('marker'),dict) or not isinstance(image.get('sha256'),str) for image in images) or
            len({image['slot'] for image in images})!=len(images)):
        return [],[*holds,{'code':'linked_map_topo_capture_unverified','mapSha256':capture['sha256']}]
    ordered = {doc['url']:doc for _,doc in docs}
    pages = [ordered[page['url']] for page in capture['pages']]
    primary = ordered[capture['sectorPage']]
    expected,_ = website_map_topo.candidates(kml_root(data),pages)
    provenance = ('marker','requestedUrl','slot','slug','galleryPages','routes')
    attachments = []
    with ZipFile(bundle) as companion:
        for image in images:
            slot,marker = image['slot'],image['marker']
            basis = {'mapSha256':capture['sha256'],'sourceArchiveSha256':capture['sourceArchiveSha256'],
                     'sectorPage':capture['sectorPage'],'slot':slot,'marker':marker,
                     'mapScope':found.get('scope','named_places'),'attachmentSha256':image['sha256']}
            matches = [item for item in expected if all(item[key]==image.get(key) for key in provenance)]
            if len(matches)!=1:
                holds.append({**basis,'code':'linked_map_topo_gallery_unresolved'})
                continue
            gallery = [item for block in primary['blocks'] if (item:=block.get('galleryItem')) and
                       (item['index']+1,item['slug'])==(slot,image['slug'])]
            sources = [item for item in originals if len(gallery)==1 and item.get('image') and
                       item['url']==gallery[0]['assetUrl']]
            if len(sources)!=1:
                holds.append({**basis,'code':'linked_map_topo_canonical_gallery_original_missing'})
                continue
            original, = sources
            gallery_sha = original['original']
            try:
                if not isinstance(gallery_sha,str) or not website_map_topo.SHA256.fullmatch(gallery_sha) or not 0<archive.getinfo(
                        'sha256/'+gallery_sha).file_size<=website_map_topo.MAX_BYTES:
                    raise ValueError('linked_map_topo_gallery_original_limit')
                raw_gallery = body(archive,gallery_sha)
                raw_attachment = website_map_topo.checked_image(companion,image)
            except (KeyError,OSError,ValueError) as error:
                holds.append({**basis,'code':'linked_map_topo_original_unverified','reason':type(error).__name__})
                continue
            check = ({'method':'identical_original_sha256'} if gallery_sha==image['sha256'] else
                     website_map_topo.compare_renditions(raw_attachment,raw_gallery))
            if not check:
                holds.append({**basis,'code':'linked_map_topo_gallery_rendition_unverified','gallerySha256':gallery_sha})
                continue
            attachments.append({**basis,'attachment':{key:image[key] for key in ('sha256','requestedUrl','finalUrl',
                               'pixels','bytes','media','capturedAt')},'canonicalGallery':{'sha256':gallery_sha,
                               'url':original['url'],'slug':image['slug'],'citations':image['galleryPages']},
                               'galleryAgreement':check,'printedRoster':image['routes']})
    return attachments,holds


def read_map(bundle, version, archive, docs, page, context, table_entries, db, *, checked=None):
    capture, found, agreements, primary_link, data = checked or check_map(
        bundle,version,archive,docs,page["url"],context["sector"]["name"],table_entries)
    identifier = capture["mapId"]
    pages = [{"pageId":str(page["id"]),"number":page["number"],"url":page["url"],
              "title":context["sector"]["name"],"links":[primary_link]}]
    nonparking = [m for m in found["markers"] if m["kind"] != "parking"]
    places = [context["sector"], *([context["mainCliff"]] if context["mainCliff"] else []), *context["rocks"].values()]
    by_key = {p["key"]:p for p in places}
    plan = map_access.plan([found], pages, {p["key"]:{"name":p["name"], "kind":p["kind"].upper(),
                           "parent":p["parent_key"]} for p in places})
    facts = []
    for key, field, origin, value, cite in map_access.wanted_facts(version["id"], plan):
        cite["locator"].update(linkedOriginalSha256=capture["sha256"], linkedOriginalCapturedAt=capture["capturedAt"])
        facts.append((by_key[key], field, origin, value, cite))
    names = linked_maps.subjects_by_name(db, version["id"])
    scopes = linked_maps.sector_scopes(found["markers"], names)
    positions = defaultdict(list)
    physical_markers = []
    automatic = "capturedSourceVersionId" in capture
    sector_name = context["sector"]["name"]
    for marker in nonparking:
        if (automatic or found.get("scope") == "sector_access") and sector_marker(marker["name"],sector_name):
            if linked_maps.climb_name(marker["name"]) == linked_maps.climb_name(sector_name):
                positions[context["sector"]["key"]].append(marker)
            continue
        physical_markers.append(marker)
        key = linked_maps.resolve(marker, names, scopes)
        if key in by_key:
            positions[key].append(marker)
    for name, proof in context.get("photographedFaces",{}).items():
        rock = context["rocks"].get(name)
        if not rock or rock["kind"]!="cliff" or proof["mapSha256"]!=capture["sha256"]:
            continue
        matches = [m for m in physical_markers if m["name"]==proof["markerName"] and m["point"]==proof["mapPoint"]]
        if len(matches)==1 and matches[0] not in positions[rock["key"]]:
            positions[rock["key"]].append(matches[0])
    matched = []
    for key, markers in positions.items():
        point = linked_maps.agreed_point([m["point"] for m in markers])
        if not point:
            continue
        place = by_key[key]
        method = "named marker on the map linked by the guide: " + found["name"]
        value = linked_maps._position(*point, linked_maps.MAP_METRES, method)
        parent = by_key.get(place["parent_key"])
        value["subject"] = {"sourceSubjectId":place["sourceSubjectId"], "kind":place["kind"],
                            "parentSourceSubjectId":parent["sourceSubjectId"] if parent else None}
        feature = {"kind":"point", "name":markers[0]["name"], "point":point, "markers":markers}
        cite = map_access.citation(version["id"], {"page":pages[0], "link":pages[0]["links"][0],
                                    "map":identifier,"mapName":found["name"]}, feature)
        cite["locator"].update(linkedOriginalSha256=capture["sha256"], linkedOriginalCapturedAt=capture["capturedAt"])
        if proof := context.get("photographedFaces",{}).get(place["name"]):
            cite["locator"]["photographedFace"] = proof
        facts.append((place, "spatial_observation", "map-position-"+identifier, value, cite))
        matched.append({"sourceName":markers[0]["name"], "place":place["name"], "kind":place["kind"], "point":point})
    if blobs.put(data) != capture["sha256"]:
        raise ValueError("Staged reference map bytes changed")
    audit = {"sha256":capture["sha256"], "supplementSha256":hashlib.sha256(bundle.read_bytes()).hexdigest(),
             "capturedAt":capture["capturedAt"],"name":found["name"], "matchedTablePlaceNames":agreements,
             "parkings":[p["parking"]["name"] for p in plan["parkings"]], "approaches":[t["name"] for t in plan["approaches"]],
             "positions":matched, "skippedTrails":plan["skipped"]}
    if scope := found.get("scope"):
        audit["scope"] = scope
    if "capturedSourceVersionId" in capture:
        audit["capture"] = {key:capture[key] for key in ("downloadUrl","finalUrl","capturedSourceVersionId","pages")}
    return facts, audit

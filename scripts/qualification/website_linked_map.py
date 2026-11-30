"""Read a dated public map through the guide's own archived links and native access rules."""
import hashlib
import json
import math
from collections import defaultdict
from zipfile import ZipFile

from rockingest_engine import blobs, linked_maps, map_access, source_map_links
from rockingest_engine.web_sector_reading import normalized, place_name
from read_website_photos import body


def read_map(bundle, version, archive, docs, page, context, table_entries, db):
    with ZipFile(bundle) as supplement:
        capture = json.loads(supplement.read("manifest.json"))
        data = body(supplement, capture["sha256"])
    identifier = capture["mapId"]
    if (not source_map_links.MY_MAP_ID.fullmatch(identifier) or capture["sourceArchiveSha256"] != version["sha256"] or
            capture["sectorPage"] != page["url"] or len(data) != capture["bytes"] or len(data) >= linked_maps.MOST_BYTES or
            capture["downloadUrl"] != "https://www.google.com/maps/d/kml?mid="+identifier+"&forcekml=1"):
        raise ValueError("Map supplement is not bound to this website edition")
    pages = []
    for _, doc in docs:
        source = body(archive, doc["assembledHtmlSha256"]).decode()
        links = [v for v in source_map_links.links_in(source,doc["url"]) if v.get("mapId") == identifier]
        if len(links) != 1:
            raise ValueError("The pinned map must be uniquely linked by each source page")
        if doc["url"] == page["url"]:
            pages.append({"pageId":str(page["id"]), "number":page["number"], "url":page["url"],
                          "title":context["sector"]["name"], "links":links})
    found = {"id":identifier, **linked_maps.parse_map(data)}
    kind, name = map_access.map_kind(found["name"])
    if kind != "SECTOR" or normalized(name) != normalized(context["sector"]["name"]):
        raise ValueError("The map's own title does not identify this sector")
    source_names = {place_name(e["place"]) for e in table_entries}
    nonparking = [m for m in found["markers"] if m["kind"] != "parking"]
    agreements = [m["name"] for m in nonparking if place_name(m["name"]) in source_names]
    if (len(agreements) < linked_maps.MINIMUM_MATCHES or len(agreements)/max(1,len(nonparking)) < linked_maps.MINIMUM_SHARE):
        raise ValueError("Too few source places corroborate this map")
    for point in [m["point"] for m in found["markers"]] + [p for line in found["lines"] for p in line["points"]]:
        if not all(math.isfinite(n) for n in point) or abs(point[0]) > 180 or abs(point[1]) > 90:
            raise ValueError("Invalid WGS84 feature in source map")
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
    for marker in nonparking:
        key = linked_maps.resolve(marker, names, scopes)
        if key in by_key:
            positions[key].append(marker)
    for name, proof in context.get("photographedFaces",{}).items():
        rock = context["rocks"].get(name)
        if not rock or rock["kind"]!="cliff" or proof["mapSha256"]!=capture["sha256"]:
            continue
        matches = [m for m in nonparking if m["name"]==proof["markerName"] and m["point"]==proof["mapPoint"]]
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
    return facts, audit

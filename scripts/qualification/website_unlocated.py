"""Answer a missing-position question for a rock face the guide shows only on a titled photograph.

A rock can be established without a map pin (user, 2026-11-30). Its climbs then
have no source position, and that gap needs an independent check before they are
delivered with it. Two separate readings of the guide's own originals give it:
the linked map has no marker named like the face, and no block of either
language of the sector page that names the face states coordinates.
"""
import json
import re
from xml.etree import ElementTree
from zipfile import ZipFile

from bs4 import BeautifulSoup
from rockingest_engine import climb_assessment
from rockingest_engine.db import connect
from rockingest_engine.web_sector_reading import caption_rows, described_rocks, normalized, place_name
from read_website_photos import body
from website_rock_faces import numbered_name, titled_place

# Decimal degree pairs ("38.7704, -9.4931") or degree-minute notation ("38° 46'").
COORDINATES = re.compile(r"-?\d{1,3}[.,]\d{3,}\s*[,;/ ]\s*-?\d{1,3}[.,]\d{3,}|\d{1,3}\s*°\s*\d{1,2}\s*['′]")


def named_like(name, place):
    ordinal = numbered_name(place)
    return (normalized(name) == normalized(place) or titled_place(name, place)
            or bool(ordinal and numbered_name(name) == ordinal))


def location_evidence(docs, faces, bundle, *, boulders=(), names=None, observed=(), authored=(), checked_map=None):
    """Photographed faces whose position neither the linked map nor the sector page gives."""
    if not bundle or not (faces or boulders or observed or authored):
        return {}
    pages = {d["language"]: d for _, d in docs}
    if set(pages) != {"pt", "en"}:
        return {}
    with ZipFile(bundle) as z:
        meta = json.loads(z.read("manifest.json"))
        raw = body(z, meta["sha256"])
    places=ElementTree.fromstring(raw).findall(".//{*}Placemark")
    markers = [m.findtext("{*}name", "") for m in places]
    map_text=[normalized(BeautifulSoup(m.findtext("{*}description",""),"html.parser").get_text(" ",strip=True)).replace(" ","")
              for m in places] if observed else []
    result = {}
    if checked_map and checked_map[0]['sha256']==meta['sha256'] and checked_map[1].get('scope')=='sector_access':
        found = checked_map[1]
        point, = [marker for marker in found['markers'] if marker['kind']!='parking']
        for rock in authored:
            if normalized(rock['name'])==normalized(rock['subsection']):
                continue
            names_in_scope = [rock['name'],rock['subsection'],*(row['name'] for row in rock['rows'].values())]
            if (any(COORDINATES.search(block.get('text') or '') for doc in pages.values() for block in doc['blocks']
                    if any(normalized(name) in normalized(block.get('text') or '') for name in names_in_scope)) or
                    COORDINATES.search(rock['panel']['numberedKey']['text'])):
                continue
            for number,row in rock['rows'].items():
                result[rock['subsection'],number] = {'authoredCliff':True,'climbKind':'ROUTE','kind':'CLIFF',
                    'place':rock['subsection'],'rockName':rock['name'],'sourceRouteName':row['name'],'routes':[number],
                    'photo':row['photo']['originalSha256'],'sheet':rock['panel']['originalSha256'],
                    'pt':pages['pt']['originalSha256'],'en':pages['en']['originalSha256'],'map':meta['sha256'],
                    'mapSectorMarker':point['name'],'markers':len(markers),'photographedCliff':rock}
    for rock in observed:
        if not rock.get("whereabouts") or rock.get("name"):
            continue
        group=rock["subsection"]
        aliases=[group,*rock["sourceRouteNames"].values()]
        if (any(named_like(n,alias) for n in markers for alias in aliases) or
                any(normalized(alias).replace(" ","") in text for text in map_text for alias in aliases) or
                any(COORDINATES.search(b.get("text") or "") for d in pages.values() for b in d["blocks"]
                    if any(normalized(alias) in normalized(b.get("text") or "") for alias in aliases)) or
                any(COORDINATES.search(v["description"]) for v in rock["descriptionRows"])):
            continue
        for n in rock["routes"]:
            result[group,n]=dict(place=group,kind=rock["kind"].upper(),climbKind="ROUTE",sourceRouteName=rock["sourceRouteNames"][n],
                 routes=[n],observedRock=True,whereabouts=rock["whereabouts"],slot=rock["slot"],photo=rock["originalSha256"],
                 sheet=rock["sheet"],pt=pages["pt"]["originalSha256"],en=pages["en"]["originalSha256"],
                 map=meta["sha256"],markers=len(markers))
    for place, face in faces.items():
        if face.get("markerName") or "routes" not in face:
            continue
        if any(named_like(name, place) for name in markers):
            continue
        if any(COORDINATES.search(b.get("text") or "") for d in pages.values() for b in d["blocks"]
               if normalized(place) in normalized(b.get("text") or "")):
            continue
        result[place] = {"place": place, "slot": face["slot"], "routes": face["routes"],
                         "photo": face["originalSha256"], "pt": pages["pt"]["originalSha256"],
                         "en": pages["en"]["originalSha256"], "map": meta["sha256"], "markers": len(markers)}
    for rock in boulders:
        group, title = rock["subsection"], rock["name"]
        if rock.get("standaloneTitle"):
            matches=[m for m in places if named_like(m.findtext("{*}name",""),group)]
            if len(matches)!=1 or any(named_like(name,title) for name in markers):
                continue
            legends=BeautifulSoup(matches[0].findtext("{*}description",""),"html.parser")
            for br in legends.find_all("br"):
                br.replace_with("\n")
            registered={r["label"] for r in caption_rows(legends.get_text())}
            if not registered or registered.intersection(rock["routes"]):
                continue
            if any(COORDINATES.search(b.get("text") or "") for d in pages.values() for b in d["blocks"]
                   if normalized(title) in normalized(b.get("text") or "")):
                continue
            # RockSuite represents the physical rock climbed by a roped route
            # as a CLIFF, including when its literal source name says Boulder.
            result[title]=dict(place=title,kind="CLIFF" if rock["climbKind"]=="ROUTE" else "BOULDER",
                    climbKind=rock["climbKind"],routes=rock["routes"],sourceRouteName=title,
                    containingMapMarker=matches[0].findtext("{*}name"),containingMapNumbers=sorted(registered),
                    photo=rock["originalSha256"],map=meta["sha256"],slot=rock["slot"],
                    pt=pages["pt"]["originalSha256"],en=pages["en"]["originalSha256"],markers=len(markers))
            continue
        row_proofs = [(names or {}).get((group,label),{}) for label in rock["routes"]]
        group_markers = {v.get("marker") for v in row_proofs}
        if not all(v.get("boulder")==title and v.get("map")==meta["sha256"] for v in row_proofs) or len(group_markers)!=1:
            continue
        group_marker, = group_markers
        title_parts = re.split(r"\s+[–—-]\s+",title,maxsplit=1)
        if len(title_parts)!=2 or normalized(title_parts[0])!=normalized(group) or group_marker not in markers:
            continue
        short = title_parts[1]
        # A marker for the containing group may list every problem on several
        # rocks. Its point identifies the individually described main boulder.
        original_planes = [b["galleryItem"] for b in pages["pt"]["blocks"] if b.get("galleryItem")]
        main_boulder = described_rocks(pages["pt"]["blocks"]).get(place_name(group),{})
        other_numbers = {v["label"] for photo in original_planes if photo["index"]+1!=rock["slot"] and
                         titled_place(photo["title"],group) for v in caption_rows(photo["caption"])}
        if main_boulder.get("kind")!="boulder" or not other_numbers or other_numbers.intersection(rock["routes"]):
            continue
        aliases = (title, short, re.sub(r"^(?:bloco|boulder)\s+(?:de\s+)?","",short,flags=re.I))
        if (any(named_like(marker,alias) for marker in markers for alias in aliases) or
                any(COORDINATES.search(b.get("text") or "") for d in pages.values() for b in d["blocks"]
                    if any(normalized(alias) in normalized(b.get("text") or "") for alias in aliases))):
            continue
        result[title] = {"place":title,"kind":"BOULDER","containingMapMarker":group_marker,"slot":rock["slot"],
                         "routes":rock["routes"],"photo":rock["originalSha256"],"map":meta["sha256"],
                         "pt":pages["pt"]["originalSha256"],"en":pages["en"]["originalSha256"],"markers":len(markers)}
    return result


def matches_photo_identity(climb, proof):
    if climb.get("kind")!=proof.get("climbKind","PROBLEM"):
        return False
    if climb.get("printedLabel") is not None:
        return climb["printedLabel"] in proof["routes"]
    # Named roped routes retain the printed number on their drawings. The
    # owner omits printedLabel on the climb itself.
    return bool(climb["kind"]=="ROUTE" and len(proof["routes"])==1 and proof.get("sourceRouteName")
                and climb.get("name")==proof["sourceRouteName"])


def check_locations(version, candidates, unlocated, tried):
    """Commit the two independent absence answers for the position of a climb on an unlocated face."""
    ids = [c["id"] for c in candidates if "location" in (c.get("missing") or [])]
    if not ids or not unlocated:
        return False
    by_subject={v["subjectId"]:v for v in unlocated.values() if
                (v.get("observedRock") or v.get("authoredCliff")) and v.get("subjectId")}
    identified={}
    for candidate in candidates:
        if proof:=by_subject.get(candidate["subjectId"]):
            parent_id=candidate["records"][0]["fields"].get("parentId")
            parents=[r for r in candidate["records"][1:] if r["id"]==parent_id and
                     r["fields"]["kind"]==proof["kind"] and (r["fields"].get("name") or None)==proof.get("rockName") and
                     any(s["subjectId"]==proof["rockSubjectId"] for s in r["fields"].get("sources",[]))]
            if len(parents)==1:
                identified[candidate["id"]]=(parent_id,proof)
    with connect() as db:
        tasks = db.execute("""SELECT * FROM units WHERE version_id=%s AND receipt IS NULL
            AND kind IN ('climb_assess','climb_verify_absence') AND input->'elements'='["location"]'::jsonb
            AND input->'climb'->>'id'=ANY(%s) ORDER BY ordinal""", (version, ids)).fetchall()
        done = False
        for unit in tasks:
            key, data = str(unit["id"]), unit["input"]
            if key in tried or not data.get("sourceCaptureClosed"):
                continue
            climb = data["climb"]
            rocks = [unlocated[v["name"]] for v in climb.get("context", []) if v["name"] in unlocated and
                     v["kind"]==unlocated[v["name"]].get("kind","CLIFF")]
            if climb["id"] in identified:
                parent_id,proof=identified[climb["id"]]
                if matches_photo_identity(climb,proof) and any(v["id"]==parent_id and v["kind"]==proof["kind"]
                        for v in climb.get("context",[])):
                    rocks.append(proof)
            if len(rocks)!=1:
                continue
            proof, = rocks
            kind = proof.get("kind","CLIFF")
            if sum(v["kind"]==kind for v in climb.get("context",[]))!=1:
                continue
            scope = {p["sha256"] for p in data["scopeManifest"]}
            evidence = {p["sha256"]: p["id"] for p in data["evidence"]}
            if not evidence or not evidence.keys() <= scope or not {proof["pt"], proof["en"]} <= scope:
                continue
            secondary = unit["kind"] == "climb_verify_absence"
            if proof.get("observedRock") and (proof["photo"] not in scope or not scope<={
                    proof["pt"],proof["en"],proof["photo"],proof["sheet"]}):
                continue
            if proof.get("authoredCliff") and scope!={proof["pt"],proof["en"],proof["photo"],proof["sheet"]}:
                continue
            if proof.get("containingMapMarker") and (not matches_photo_identity(climb,proof)
                    or scope!={proof["pt"],proof["en"],proof["photo"]}):
                continue
            reason = (f"The guide's linked map, read on its own, has none of its {proof['markers']} markers named "
                      f"like {proof['place']}." if secondary else
                      f"Neither language of the publisher's sector page gives a position for {proof['place']}; "
                      f"it is shown only on a titled photograph of its routes.")
            if proof.get("containingMapMarker") and secondary:
                reason = (f"The linked map lists {', '.join(proof['containingMapNumbers'])} at {proof['containingMapMarker']}."
                          if "containingMapNumbers" in proof else f"The linked map lists these problems at {proof['containingMapMarker']}.")
                reason += f" It supplies no separate point for the photographed boulder {proof['place']}."
            if proof.get("observedRock") and not secondary:
                reason=(f"The two sector pages and the photographed description sheet locate {proof['sourceRouteName']} "
                        f"on the slab at {proof['whereabouts']}. They supply no coordinates for that face.")
            if proof.get("authoredCliff"):
                reason = (f"The verified linked map positions {proof['mapSectorMarker']} as a sector and marks its access and parking. "
                          f"It supplies no separate geographic point for {proof['rockName']} or {proof['sourceRouteName']}." if secondary else
                          f"The two sector texts and two numbered photographs place {proof['sourceRouteName']} on {proof['rockName']}. "
                          "They give no geographic coordinates for that face or climb.")
            answer = {"method": "linked-map-markers" if secondary else "sector-page-text", "sourceEvidence": proof,
                      "assessments": [{"element": "location", "status": "ABSENT", "reason": reason,
                                       "pageIds": list(dict.fromkeys(evidence.values()))}]}
            climb_assessment.commit(db, unit, answer, dispatch=False)
            tried[key] = {"climbId": climb["id"], "check": unit["kind"], "sourceEvidence": proof}
            done = True
        return done

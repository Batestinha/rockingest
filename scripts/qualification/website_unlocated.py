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

from rockingest_engine import climb_assessment
from rockingest_engine.db import connect
from rockingest_engine.web_sector_reading import normalized
from read_website_photos import body
from website_rock_faces import numbered_name, titled_place

# Decimal degree pairs ("38.7704, -9.4931") or degree-minute notation ("38° 46'").
COORDINATES = re.compile(r"-?\d{1,3}[.,]\d{3,}\s*[,;/ ]\s*-?\d{1,3}[.,]\d{3,}|\d{1,3}\s*°\s*\d{1,2}\s*['′]")


def named_like(name, place):
    ordinal = numbered_name(place)
    return (normalized(name) == normalized(place) or titled_place(name, place)
            or bool(ordinal and numbered_name(name) == ordinal))


def location_evidence(docs, faces, bundle):
    """Photographed faces whose position neither the linked map nor the sector page gives."""
    if not bundle or not faces:
        return {}
    pages = {d["language"]: d for _, d in docs}
    if set(pages) != {"pt", "en"}:
        return {}
    with ZipFile(bundle) as z:
        meta = json.loads(z.read("manifest.json"))
        raw = body(z, meta["sha256"])
    markers = [m.findtext("{*}name", "") for m in ElementTree.fromstring(raw).findall(".//{*}Placemark")]
    result = {}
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
    return result


def check_locations(version, candidates, unlocated, tried):
    """Commit the two independent absence answers for the position of a climb on an unlocated face."""
    ids = [c["id"] for c in candidates if "location" in (c.get("missing") or [])]
    if not ids or not unlocated:
        return False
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
            cliffs = [v["name"] for v in climb.get("context", []) if v["kind"] == "CLIFF"]
            if len(cliffs) != 1 or cliffs[0] not in unlocated:
                continue
            proof = unlocated[cliffs[0]]
            scope = {p["sha256"] for p in data["scopeManifest"]}
            evidence = {p["sha256"]: p["id"] for p in data["evidence"]}
            if not evidence or not evidence.keys() <= scope or not {proof["pt"], proof["en"]} <= scope:
                continue
            secondary = unit["kind"] == "climb_verify_absence"
            reason = (f"The guide's linked map, read on its own, has none of its {proof['markers']} markers named "
                      f"like {proof['place']}." if secondary else
                      f"Neither language of the publisher's sector page gives a position for {proof['place']}; "
                      f"it is shown only on a titled photograph of its routes.")
            answer = {"method": "linked-map-markers" if secondary else "sector-page-text", "sourceEvidence": proof,
                      "assessments": [{"element": "location", "status": "ABSENT", "reason": reason,
                                       "pageIds": list(dict.fromkeys(evidence.values()))}]}
            climb_assessment.commit(db, unit, answer, dispatch=False)
            tried[key] = {"climbId": climb["id"], "check": unit["kind"], "sourceEvidence": proof}
            done = True
        return done

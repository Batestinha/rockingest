"""Rockingest assembly for the reviewed, incomplete catalog index."""
import json
import uuid


def identity(*parts):
    serial = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "rockingest:guide-index:v1:" + serial))


def assemble(plan):
    """Expand each indexed climb with its canonical parents. Retain the exact
    contribution bytes separately and bind them into the human-readable index.
    """
    places={p["id"]:p for p in plan["places"]}
    records={}
    def add(uid,kind,name,parent,point,row,climb=None):
        source=identity("guide",row["book"])
        evidence=row["evidence"]
        source_ref=dict(sourceId=source,subjectId=identity("subject",uid,row["sha256"]),
                        title=row["book"],guide=row["book"],kind="web" if row["url"] else "file",
                        url=row["url"])
        if uid in records:
            prior=records[uid]["contribution"]
            if source_ref not in prior["fields"]["sources"]:
                prior["fields"]["sources"].append(source_ref)
                prior["claimIds"].append(evidence)
            return
        spatial=dict(point=dict(type="Point",coordinates=point) if point else None,footprint=None,
                     precision="APPROXIMATE" if point else "UNKNOWN",horizontalUncertaintyMetres=None,
                     evidenceIds=[plan["mapSha256"]] if point else [])
        fields=dict(kind=kind,name=name,parentId=parent,description="",visibility="PUBLIC",
                    stage="DEVELOPMENT_STARTED",generated=False,spatial=spatial,sectorId=None,
                    sectorIds=[],parkingId=None,segmentIds=[],line=None,sources=[source_ref],
                    media=[],characteristics=[],establishment=[],grade=None)
        if climb:
            fields.update(climb=climb,grade=dict(zip(("system","value"),row["grade"])))
        claim=dict(key="guide_index:"+uid,revision=1,withdrawn=False,fields=fields,
                   claimIds=[evidence,plan["mapSha256"]] if point else [evidence])
        records[uid]=dict(id=uid,contribution=claim,aliases=[])

    for row in plan["climbs"]:
        sector=places[row["sector"]]
        area=places[sector["parent"]]
        region=places[area["parent"]]
        chain=[region,area,sector]
        if row["rock"]:
            chain.append(places[row["rock"]])
        for node in chain:
            if "rev" not in node:
                add(node["id"],node["kind"],node["name"],node["parent"],node["gps"],row)
        desc=" · ".join(dict.fromkeys([sector["name"],*row["context"]]))
        details=dict(schemaVersion=1,regionId=region["id"],areaId=area["id"],sectorId=sector["id"],
                     ownership="ROCK" if row["rock"] else "SECTOR",rockId=row["rock"],routeId=None,
                     locationHint=dict(description=desc,evidenceIds=[row["evidence"]]),
                     omissions=[],drawings=[],processing=[
                         dict(key=identity(row["id"],element),element=element,status="PENDING",
                              reason="Guide index only. This field still needs source assessment.")
                         for element in ("location","photograph","line","access","container_maps")])
        add(row["id"],row["kind"],row["name"],chain[-1]["id"],None,row,details)
    return list(records.values())

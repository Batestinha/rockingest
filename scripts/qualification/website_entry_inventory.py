"""Carry each numbered entry and its distinct gallery placements through assembly."""
import re
from collections import Counter, defaultdict

from rockingest_engine import source_appearances
from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import cited, normalized, place_name
from numbered_web_photo import verified_number


def inventory_rows(readings, primary, *, include_table=False):
    rows=[]
    for entry in [*readings["tableClimbs"],*readings["legendOnlyReadings"]]:
        listings=entry.get("table") or entry["legends"]
        locator=next((v["citation"] for v in listings if v["citation"]["sourceUrl"]==primary),listings[0]["citation"])
        views={}
        for ref in entry["legends"]:
            key=ref["slot"],ref["label"]
            if key not in views or ref["citation"]["sourceUrl"]==primary:
                views[key]={"slot":key[0],"number":key[1],"quote":ref["quote"],
                            "source":ref["citation"],"trace":"awaiting_reader"}
                if ref.get("embeddedKey"):
                    views[key]["embeddedKey"]=ref["embeddedKey"]
        rows.append({"place":entry["place"],"number":entry["label"],"name":entry["name"],"source":locator,
                     "overviewCitations":[r["citation"] for r in entry.get("overview",[])],
                     **({"linkedPitchReadings":entry["linkedPitchReadings"]} if entry.get("linkedPitchReadings") else {}),
                     **({"linkedPitchHolds":entry["linkedPitchHolds"]} if entry.get("linkedPitchHolds") else {}),
                     **({"linkedHistoryReadings":entry["linkedHistoryReadings"]} if entry.get("linkedHistoryReadings") else {}),
                     **({"linkedHistoryHolds":entry["linkedHistoryHolds"]} if entry.get("linkedHistoryHolds") else {}),
                     **({"table":entry["table"]} if include_table and entry.get("table") else {}),
                     **({"assemblyErrors":[entry["identityHold"]],"sourceRowKey":digest(locator)} if entry.get("identityHold") else {}),
                     "appearances":[views[k] for k in sorted(views)]})
    return rows


def inventory_uncaptioned_panoramas(rows, plates, documents, primary):
    """Keep the other named face on a panorama pending until its numbering can be registered."""
    by_place=defaultdict(list)
    for row in rows:
        by_place[row["place"]].append(row)
    documents_by_url={d["url"]:d for d in documents}
    for slot,plate in plates.items():
        photo=plate["reading"]
        gallery=plate["gallery"]
        if not photo.get("panorama") or "&" not in (gallery.get("title") or ""):
            continue
        headings={place_name(s) for s in gallery["title"].split("&")}
        captioned={m[1] for line in (gallery.get("caption") or "").splitlines() if (m:=re.match(r"^\s*(\d+)\s",line))}
        outside=defaultdict(list)
        for mark in photo["marks"]:
            if verified_number(mark) and mark["label"] not in captioned:
                outside[mark["colour"]].append(mark)
        if len(headings)<2 or not captioned or not outside:
            continue
        blocks={}
        for doc in documents:
            matches=[b for b in doc["blocks"] if (item:=b.get("galleryItem")) and
                     all(item.get(k)==gallery.get(k) for k in ("index","title","slug","caption"))]
            if len(matches)==1:
                blocks[doc["url"]]=matches[0]
        if primary not in blocks or len(blocks)!=len(documents) or {d["language"] for d in documents}!={"pt","en"}:
            continue
        for place,entries in by_place.items():
            if place_name(place) not in headings:
                continue
            sheets=defaultdict(set)
            for entry in entries:
                for sheet in entry.get("descriptionSheets",[]):
                    sheets[sheet["originalSha256"]].add(sheet["number"])
            witnesses=[]
            for sha,numbers in sheets.items():
                for colour,marks in outside.items():
                    observed=[m for m in marks if m["label"] in numbers]
                    labels={m["label"] for m in observed}
                    if len(labels)>=3 and len(labels)==len(observed):
                        witnesses.append((sha,colour,sorted(observed,key=lambda m:int(m["label"]))))
            if len(witnesses)!=1:
                continue
            sha,colour,observed=witnesses[0]
            for entry in entries:
                if any(v["slot"]==slot for v in entry["appearances"]):
                    continue
                entry["appearances"].append(dict(slot=slot,number=None,quote=gallery["title"].strip(),
                        source=cited(blocks[primary],documents_by_url[primary]),trace="awaiting_reader",
                        unregisteredPanorama=dict(sheetSha256=sha,colour=colour,
                            uncaptionedNumbers=[m["label"] for m in observed],
                            printedCentres=[[m["x"],m["y"]] for m in observed])))


def inventory_cross_view_walls(rows, plates, primary):
    subjects={(row['place'],row['number'],row['name']):row for row in rows if not row.get('sourceRowKey')}
    for slot,plate in plates.items():
        for proof in plate['reading'].get('crossViewRoutes',()):
            row=subjects.get((proof['place'],proof['catalogueNumber'],proof['name']))
            if not row:
                continue
            cite=next((c for c in proof['wideCitations'] if c['sourceUrl']==primary),None)
            ref=next((r for r in proof['closeCitations'] if r['citation']['sourceUrl']==primary),None)
            if cite and ref:
                previous=[v for v in row['appearances'] if v['slot']==slot]
                if any(not (v.get('crossViewWall') or v.get('unregisteredPanorama')) for v in previous):
                    continue
                row['appearances']=[v for v in row['appearances'] if v['slot']!=slot]
                number=proof['stroke']['mark']['label'] if proof.get('stroke') else None
                row['appearances'].append({'slot':slot,'number':number,'quote':ref['quote'],'source':cite,
                                          'trace':'awaiting_reader','crossViewWall':proof})


def composite_key_scope(places, placements, heading):
    """Find source places that can bound a coverage question without identifying its climb."""
    titles = {url: block["galleryItem"].get("title") or "" for url, block in placements.items()}
    named = [places.keys() & {normalized(part) for part in title.split("&")} for title in titles.values()]
    witnessed = {frozenset(scope) for scope in named if scope}
    head = normalized(heading["text"]) if heading else ""
    if len(witnessed) > 1 or (head in places and any(head not in scope for scope in witnessed)):
        basis, scope = "conflicting_place_names", ()
    elif head in places:
        basis, scope = "printed_subsector_heading", (head,)
    elif named and all(named):
        basis, scope = "captured_gallery_title", sorted(named[0])
    else:
        basis, scope = ("unconfirmed_gallery_scope" if witnessed else "unnamed_gallery_scope"), ()
    return {"basis": basis, "places": [places[key] for key in scope],
            "galleryTitles": titles, "printedHeading": heading}


def hold_composite_key_rows(rows_by_number, legend, observed, scope, basis, unresolved, stroke_holds=()):
    """Keep ambiguous printed strings as evidence and mark only plausible row coverage."""
    allowed = {normalized(place) for place in scope["places"]}
    for line in legend["rows"]:
        if line in observed:
            continue
        rows = rows_by_number[line["number"]]
        if allowed:
            candidates = [row for row in rows if normalized(row["place"]) in allowed]
        elif scope["basis"] == "unnamed_gallery_scope":
            # With no conflicting place evidence, keep the older exact name and
            # number corroboration for a uniquely named source row.
            printed_name = normalized(line.get("name") or "")
            exact = [row for row in rows if printed_name and row["name"] and normalized(row["name"]) == printed_name]
            candidates = exact if len(exact) == 1 else []
        else:
            candidates = []
        issue = {**basis, "code": "composite_legend_number_unlocated", "printedLegendRow": line,
                 "legendBox": legend["box"], "coverageScope": scope, "possibleRowCount": len(candidates)}
        if hold:=next((item for item in stroke_holds if item["number"]==line["number"]
                       and item["printedKeyBox"]==line.get("box")),None):
            issue.update(hold)
        unresolved.append(issue)
        for row in candidates:
            row.setdefault("appearanceHolds", []).append({**issue, "possibleSourceRow": row["source"]})


def composite_key_identity(entry, line, mark, scope, urls):
    """Keep the original OCR and require exact source-table agreement for a re-read."""
    name = normalized(entry["name"])
    if line.get("name") and normalized(line["name"]) == name:
        return {"printedLegendRow": line}
    rereading = line.get("colourKeyName")
    key = mark.get("colourKey")
    if (not rereading or normalized(rereading["name"]) != name or key != {"number": line["number"], "box": line["box"]}
            or len(scope["places"]) != 1 or scope["basis"] not in ("printed_subsector_heading", "captured_gallery_title")
            or entry.get("identityHold")):
        return None
    table = entry.get("table", ())
    if len(table) != len(urls) or {row["citation"]["sourceUrl"] for row in table} != urls:
        return None
    if any((fields := row.get("fields", {})).get("#") != line["number"] or
           normalized(fields.get("Sub Sector", "")) != normalized(entry["place"]) or
           normalized(fields.get("Route Name", "")) != name for row in table):
        return None
    return {"printedLegendRow": line, "sourceNameCitations": [row["citation"] for row in table]}


def inventory_composite_panels(rows, entries, plates, documents, primary):
    """Keep local keys separate and corroborate a shared number within the published gallery."""
    targets = defaultdict(list)
    rows_by_number = defaultdict(list)
    places = {}
    for row in rows:
        targets[row["place"], row["number"], row["name"]].append(row)
        rows_by_number[row["number"]].append(row)
        if row["place"]:
            places.setdefault(normalized(row["place"]), row["place"])
    gallery = defaultdict(list)
    for doc in documents:
        for block in doc["blocks"]:
            if item := block.get("galleryItem"):
                gallery[doc["url"], item["index"]+1].append(item)
    docs_by_url = {doc["url"]: doc for doc in documents}
    urls = set(docs_by_url)

    def hold_row(row, issue):
        row.setdefault("appearanceHolds", []).append(issue)
        unresolved.append(issue)

    unresolved = []
    for slot, plate in plates.items():
        published = plate["gallery"]
        sheet = plate["reading"]["compositePanels"]
        source = cited(plate["block"], docs_by_url[primary])
        placements = {}
        for doc in documents:
            matches = [block for block in doc["blocks"] if (item := block.get("galleryItem")) and
                       all(item.get(k) == published.get(k) for k in ("index", "slug", "assetUrl"))]
            if len(matches) == 1:
                placements[doc["url"]] = matches[0]
        base = {"slot": slot, "source": source, "originalSha256": sheet["originalSha256"], "reader": sheet["recipe"],
                "pixels": sheet["pixels"], "galleryCitations": [cited(block, docs_by_url[url])
                                                               for url, block in placements.items()],
                **{k: plate["reading"][k] for k in ("imageUrl", "frozenManifestSha256") if k in plate["reading"]},
                **(plate.get("supplementReceipt") or {})}
        unresolved.extend({**base, **issue} for issue in sheet["holds"])
        whole_slot = []
        for row in rows:
            for view in row["appearances"]:
                if view["slot"] == slot:
                    whole_slot.append((row, view))
            row["appearances"] = [view for view in row["appearances"] if view["slot"] != slot]
        placed = set(placements) == urls
        if not placed:
            unresolved.append({**base, "code": "composite_gallery_placement_unverified"})
        panels = sheet.get("panels", ()) if placed else ()
        shared = sheet.get("sharedLegend")
        observed_shared = []
        bound_shared = set()
        unbound_shared = set()
        repeated = defaultdict(set)
        accepted = set()
        for panel in panels:
            for mark in panel["numerals"]:
                repeated[mark["number"]].add(panel["id"])
        for panel in panels:
            legend = shared or panel["legend"]
            heading = legend["heading"]
            scope = composite_key_scope(places, placements, heading)
            allowed = {normalized(place) for place in scope["places"]}
            scoped_entries = [entry for entry in entries if scope["basis"] != "conflicting_place_names" and
                              (not allowed or normalized(entry["place"]) in allowed)]
            panel_basis = {**base, "panelId": panel["id"], "panelBox": panel["box"]}
            unresolved.extend({**panel_basis, **issue} for issue in panel["holds"])
            if not heading:
                unresolved.append({**panel_basis, "code": "composite_panel_heading_unreadable", "legendBox": legend["box"]})
            by_number = defaultdict(list)
            for mark in panel["numerals"]:
                by_number[mark["number"]].append(mark)
            colour_rows = {row["number"]: row for row in panel.get("colourKeyRows", ())}
            bound_numbers = set()
            observed = []
            for number, observed_marks in by_number.items():
                colour_row = colour_rows.get(number)
                marks = observed_marks if not colour_row else [mark for mark in observed_marks
                        if mark["pigment"] == colour_row["pigment"]
                        and mark.get("colourKey") == {"number": number, "box": colour_row["box"]}]
                printed = [v for v in legend["rows"] if v["number"] == number]
                matched = [] if not marks else [(entry, binding, line["text"])
                           for entry in scoped_entries if entry["label"] == number and entry["name"]
                           for line in printed if (binding := composite_key_identity(entry, line, marks[0], scope, urls))]
                if not matched and not any(line.get("name") for line in printed) and shared and heading and len(repeated[number]) == 2:
                    for entry in scoped_entries:
                        if entry["label"] != number or not entry["name"]:
                            continue
                        references = []
                        for ref in entry["legends"]:
                            url = ref["citation"]["sourceUrl"]
                            peers = gallery[url, ref["slot"]]
                            page_gallery = placements.get(url, {}).get("galleryItem") or {}
                            if (ref["slot"] != slot and len(peers) == 1 and ref["label"] == number and
                                    page_gallery.get("binding") and page_gallery.get("componentId") and
                                    all(peers[0].get(k) == page_gallery[k] for k in ("binding", "componentId")) and
                                    normalized(ref.get("name") or "") == normalized(entry["name"]) and
                                    normalized(peers[0].get("title") or "") == normalized(heading["text"])):
                                references.append(ref)
                        if len(references) == len(urls) and {r["citation"]["sourceUrl"] for r in references} == urls:
                            ref = next(r for r in references if r["citation"]["sourceUrl"] == primary)
                            matched.append((entry, {"companionCaptions": references}, ref["quote"]))
                if len(marks) != 1 or len(matched) != 1:
                    unresolved.append({**panel_basis, "code": "composite_panel_number_unbound", "number": number,
                                       "numerals": observed_marks, "legendBox": legend["box"]})
                    if shared:
                        unbound_shared.add(number)
                    continue
                entry, binding, quote = matched[0]
                target = targets[entry["place"], entry["label"], entry["name"]]
                if len(target) != 1:
                    unresolved.append({**panel_basis, "code": "composite_panel_climb_identity_ambiguous",
                                       "number": number, "numeral": marks[0]})
                    if shared:
                        unbound_shared.add(number)
                    continue
                accepted.add(((entry["place"], entry["label"], entry["name"]), number))
                bound_numbers.add(number)
                if printed_row := binding.get("printedLegendRow"):
                    observed.append(printed_row)
                    strokes = [stroke for stroke in panel.get("solidStrokes", ()) if
                               (stroke["number"],stroke["originalSha256"],stroke["panelId"],stroke["panelBox"],
                                stroke["numeralBox"],stroke["printedKeyBox"],stroke["pigment"]) ==
                               (number,sheet["originalSha256"],panel["id"],panel["box"],marks[0]["box"],
                                printed_row["box"],marks[0].get("pigment"))]
                    if len(strokes)==1:
                        binding["solidStroke"] = strokes[0]
                        quote = number
                trace_issue = next((h for h in panel.get("solidStrokeHolds", ()) if h["number"]==number),None)
                if trace_issue:
                    binding["solidStrokeHold"] = trace_issue
                target[0]["appearances"].append({"slot": slot, "number": number, "quote": quote,
                    "source": source, "trace": "awaiting_reader", "panel": {**panel_basis, "numeral": marks[0],
                    "legendBox": legend["box"], "heading": heading, **binding}})
            unresolved.append({**panel_basis, "code": "composite_panel_number_inventory_incomplete",
                               "locatedNumbers": sorted(bound_numbers), "legendBox": legend["box"]})
            if shared:
                observed_shared.extend(observed)
                bound_shared.update(bound_numbers)
            else:
                hold_composite_key_rows(rows_by_number, legend, observed, scope, panel_basis, unresolved,
                                        panel.get("solidStrokeHolds", ()))
        if shared:
            unresolved.append({**base, "code": "composite_shared_legend_transcription_incomplete",
                               "legendBox": shared["box"], "heading": shared["heading"],
                               "observedRows": shared["rows"]})
            if panels:
                scope = composite_key_scope(places, placements, shared["heading"])
                candidates = [{"panelId": p["id"], "panelBox": p["box"]} for p in panels]
                observed = [line for line in shared["rows"] if line["number"] not in unbound_shared and
                            (line in observed_shared or not line.get("name") and line["number"] in bound_shared)]
                hold_composite_key_rows(rows_by_number, shared, observed, scope, {**base, "panels": candidates}, unresolved)
        for row, view in whole_slot:
            if ((row["place"], row["number"], row["name"]), view["number"]) not in accepted:
                hold_row(row, {**base, "code": "composite_caption_photo_location_unverified",
                               "number": view["number"], "captionSource": view["source"]})
    return unresolved


def inventory_overlaid_keys(rows, entries, plates, documents, primary):
    """Keep the observed key placement and numeric glyph separate from a complete path."""
    inventory={(row["place"],row["number"],row["name"]):row for row in rows if not row.get("sourceRowKey")}
    places={entry["place"] for entry in entries}
    holds=[]
    for slot,plate in plates.items():
        photo=plate["reading"]
        if not (key:=photo.get("overlaidKey")):
            continue
        gallery=plate["gallery"]
        base={"slot":slot,"originalSha256":key["originalSha256"],"pixels":key["pixels"],
              "recipe":key["recipe"],"imageUrl":plate["original"]["url"]}
        sources={}
        scopes=[]
        for doc in documents:
            matching=[block for block in doc["blocks"] if (item:=block.get("galleryItem")) and
                      all(item.get(k)==gallery.get(k) for k in ("index","slug","assetUrl"))]
            if len(matching)!=1:
                continue
            block,=matching
            citation=cited(block,doc)
            if (citation.get("sourceUrl")!=doc["url"] or not citation.get("sourceSha256") or
                    citation["sourceSha256"]!=doc.get("originalSha256")):
                continue
            sources[doc["url"]]=citation
            title=f" {normalized(block['galleryItem'].get('title') or '')} "
            scopes.append({place for place in places if f" {normalized(place)} " in title})
        base["placements"]=list(sources.values())
        if (gallery.get("index")!=slot-1 or plate["original"]["original"]!=key["originalSha256"]
                or photo.get("originalSha256",key["originalSha256"])!=key["originalSha256"]
                or photo["pixels"]!=key["pixels"]
                or primary not in sources or len(sources)!=len(documents)
                or len({source["language"] for source in sources.values()})!=len(documents)):
            holds.append({**base,"code":"overlaid_photo_key_placement_unverified"})
            continue
        shared=set.intersection(*scopes)
        if len(shared)!=1 or any(scope!=shared for scope in scopes):
            holds.append({**base,"code":"overlaid_photo_key_sector_unverified"})
            continue
        place,=shared
        def placement(citation):
            return citation.get("language"),citation.get("sourceUrl"),citation.get("sourceSha256")
        catalogue_scope={placement(citation) for citation in sources.values()}
        id_count=Counter((row["namespace"],row["label"]) for col in key["columns"] for row in col["rows"])
        name_count=Counter(normalized(row["name"]) for col in key["columns"] for row in col["rows"])
        for col in key["columns"]:
            origin={**base,"columnBox":col["box"],"namespace":col.get("namespace")}
            if col["unreadRows"]:
                holds.append({**origin,"code":"overlaid_photo_key_rows_unreadable","rows":col["unreadRows"]})
            for printed in col["rows"]:
                printed_id=(printed["namespace"],printed["label"])
                name=normalized(printed["name"])
                matches=[entry for entry in entries if entry["place"]==place and normalized(entry["name"] or "")==name
                         and len(entry["table"])==len(catalogue_scope)
                         and {placement(row["citation"]) for row in entry["table"]}==catalogue_scope
                         and (printed["namespace"]=="letter" or entry["label"]==printed["label"])]
                if id_count[printed_id]!=1 or name_count[name]!=1 or len(matches)!=1:
                    holds.append({**origin,"code":"overlaid_photo_key_entry_unverified","printedKeyRow":printed})
                    continue
                entry,=matches
                target=inventory.get((entry["place"],entry["label"],entry["name"]))
                if target is None:
                    holds.append({**origin,"code":"overlaid_photo_key_entry_unverified","printedKeyRow":printed})
                    continue
                glyphs=[glyph for glyph in key["numerals"] if (glyph["namespace"],glyph["label"])==printed_id
                        and glyph["pigment"]==printed["pigment"]]
                target["appearances"].append({"slot":slot,"number":printed["label"],
                    "quote":printed["observations"][0]["text"],"source":sources[primary],"trace":"awaiting_reader",
                    "overlaidKey":{**origin,"printedKeyRow":printed,"catalogueCitations":[row["citation"] for row in entry["table"]],
                                  "photoGlyphs":glyphs,**({"numeralIssue":key["numeralIssue"]} if key.get("numeralIssue") else {})}})
    return holds


def inventory_swatch_numerals(rows, checked, plates):
    """Bind new optical observations to the same checked entry in every captured edition."""
    from website_cross_view_wall import foreign_wall_mark
    entries = defaultdict(list)
    for entry in checked:
        entries[entry["place"],entry["label"],entry["name"]].append(entry)
    for row in rows:
        candidates = entries[row["place"],row["number"],row["name"]]
        if len(candidates)!=1 or not row["name"]:
            continue
        entry = candidates[0]
        name,number = normalized(row["name"]),row["number"]
        table_sources = {r["citation"]["sourceUrl"] for r in entry["table"]}
        for view in row["appearances"]:
            if view["number"]!=number:
                continue
            photo = plates.get(view["slot"],{}).get("reading",{})
            original = photo.get("originalSha256")
            numerals = [m for m in photo.get("swatchNumerals",()) if m["label"]==number and
                        m["originalSha256"]==original and normalized(m["legend"]["name"])==name and
                        not foreign_wall_mark(photo,m)]
            if not numerals:
                continue
            captions = [ref for ref in entry["legends"] if ref["slot"]==view["slot"] and ref["label"]==number
                        and not ref.get("embeddedKey")]
            if (len(captions)!=len(table_sources) or {r["citation"]["sourceUrl"] for r in captions}!=table_sources or
                    any(normalized(r.get("name") or "")!=name for r in captions)):
                continue
            matching = [ref for ref in captions if ref["citation"]==view["source"] and
                        all(m["legend"]["grade"]==ref["grade"] for m in numerals)]
            if len(matching)==1:
                view["swatchNumerals"] = {"originalSha256":original,"numerals":numerals,"captions":captions,
                                          "table":[{"citation":r["citation"],"grade":r.get("fields",{}).get("Grade")}
                                                   for r in entry["table"]]}


def inventory_side_legends(rows, entries, plates, documents, primary):
    """Use a named diagram key's own identity, without renumbering catalogue rows."""
    from website_side_legend import identity_method

    targets={(row["place"],row["number"],row["name"]):row for row in rows if not row.get("sourceRowKey")}
    places={place for place,_,_ in targets}
    holds=[]
    for slot,plate in plates.items():
        reading=plate["reading"]
        if not (key:=reading.get("sideLegend")):
            continue
        sha=key["originalSha256"]
        gallery=plate["gallery"]
        sources={}
        scopes=[]
        for doc in documents:
            matches=[block for block in doc["blocks"] if (item:=block.get("galleryItem")) and
                     all(item.get(f)==gallery.get(f) for f in ("index","slug","assetUrl"))]
            if len(matches)!=1:
                continue
            block,=matches
            source=cited(block,doc)
            if (source.get("sourceUrl")!=doc["url"] or not source.get("sourceSha256") or
                    source["sourceSha256"]!=doc.get("originalSha256")):
                continue
            sources[doc["url"]]=source
            title=f" {normalized(block['galleryItem'].get('title') or '')} "
            scopes.append({place for place in places if f" {normalized(place)} " in title})
        base={"slot":slot,"originalSha256":sha,"imageUrl":plate["original"]["url"],"pixels":key["pixels"],
              "recipe":key["recipe"],"placements":list(sources.values())}
        if (gallery["index"]!=slot-1 or not gallery.get("assetUrl") or gallery["assetUrl"]!=base["imageUrl"] or
                plate["original"]["original"]!=sha or reading.get("originalSha256")!=sha or
                reading["pixels"]!=key["pixels"] or primary not in sources or len(sources)!=len(documents) or
                len({source["language"] for source in sources.values()})!=len(documents)):
            holds.append({**base,"code":"historical_side_legend_placement_unverified"})
            continue
        if len(scopes[0])!=1 or any(scope!=scopes[0] for scope in scopes):
            holds.append({**base,"code":"historical_side_legend_subsector_unverified"})
            continue
        place,=scopes[0]
        base["place"]=place
        if issue:=key.get("issue"):
            holds.append({**base,"code":issue})

        def proof(cite):
            return cite.get("language"),cite.get("sourceUrl"),cite.get("sourceSha256")

        sources_scope={proof(cite) for cite in sources.values()}
        members=[entry for entry in entries if entry["place"]==place and entry.get("name") and
                 len(entry["table"])==len(documents) and {proof(r["citation"]) for r in entry["table"]}==sources_scope and
                 all(r.get("publisherRecord",{}).get("sourceRowId") for r in entry["table"]) and
                 len({r["publisherRecord"]["sourceRowId"] for r in entry["table"]})==1]
        numbers=Counter(row["number"] for row in key["rows"] if row["number"])

        def held_identity(printed, candidates):
            issue={**base,"code":"historical_side_legend_identity_unverified","printedKeyRow":printed,
                   "candidateNumbers":list(dict.fromkeys(entry["label"] for entry in candidates))}
            holds.append(issue)
            for entry in candidates:
                row=targets.get((place,entry["label"],entry["name"]))
                if row is not None:
                    coverage={**issue,"possibleSourceRow":row["source"]}
                    pending=row.setdefault("appearanceHolds",[])
                    if coverage not in pending:
                        pending.append(coverage)

        tentative=[]
        for printed in key["rows"]:
            if not printed.get("name"):
                holds.append({**base,"code":"historical_side_legend_row_unreadable","printedKeyRow":printed})
                continue
            matches=[(entry,method) for entry in members if (method:=identity_method(printed,entry))]
            if len(matches)!=1:
                held_identity(printed,[entry for entry,_ in matches])
                continue
            entry,method=matches[0]
            tentative.append((printed,(place,entry["label"],entry["name"]),entry,method))
        claimed=Counter(identity for _,identity,_,_ in tentative)
        corroborated=sum(method!="nominal_ending_with_exact_word_and_printed_grade" and claimed[identity]==1
                         for _,identity,_,method in tentative)
        for printed,identity,entry,method in tentative:
            target=targets.get(identity)
            if (target is None or claimed[identity]!=1 or
                    (method=="nominal_ending_with_exact_word_and_printed_grade" and corroborated<2)):
                held_identity(printed,[entry])
                continue
            source=sources[primary]
            if any(view["slot"]==slot and view.get("sideLegend") for view in target["appearances"]):
                continue
            number=printed["number"] if numbers[printed["number"]]==1 else None
            target["appearances"].append({"slot":slot,"number":number,"quote":printed["text"],"source":source,
                "trace":"awaiting_reader","sideLegend":{**base,"printedKeyRow":printed,"identityMethod":method,
                "catalogueNumber":entry["label"],"catalogue":[{"citation":row["citation"],"name":row["fields"]["Route Name"],
                "grade":row["fields"]["Grade"],"publisherRecord":row["publisherRecord"]} for row in entry["table"]]}})
    return holds


def record_traces(db, version, rows, plates, bindings, subjects):
    from website_cross_view_wall import foreign_wall_mark
    for row in rows:
        key=(row["place"],row["number"],row["name"])
        row["subjectId"]=subjects.get(key)
        if not row["subjectId"] and not row.get("assemblyErrors"):
            row["assemblyErrors"]=["source_row_identity_unverified"]
        for view in row["appearances"]:
            slot,number=view["slot"],view["number"]
            if observation:=view.get('crossViewWall'):
                stroke=observation.get('stroke')
                geometry=bindings.get((row['subjectId'],slot,number)) if stroke else None
                issues=[] if geometry else [{'code':observation.get('hold','wide_drawing_not_staged'),
                                             'originalSha256':observation['originalSha256']}]
                basis={**observation,'source':view['source'],'subjectId':row['subjectId'],'number':number}
                proof=source_appearances.trace(db,version,digest([key,slot,'cross-view-wall']),basis,geometry,issues)
                view.update(originalSha256=basis['originalSha256'],trace='verified' if geometry else 'blocked',
                            visibility='visible' if stroke else 'unresolved',traceRequirementId=proof,issues=issues)
                continue
            if key_reading:=view.get("sideLegend"):
                printed=key_reading["printedKeyRow"]
                issue={"code":("historical_side_legend_stroke_and_endpoints_unverified" if number else
                               "historical_side_legend_drawing_number_unverified"),
                       "originalSha256":key_reading["originalSha256"],"printedKeyRow":printed}
                basis={**key_reading,"source":view["source"],"subjectId":row["subjectId"],"number":number}
                proof=source_appearances.trace(db,version,digest([key,slot,"side-legend",printed["rowBox"]]),
                                               basis,None,[issue])
                view.update(originalSha256=basis["originalSha256"],trace="blocked",visibility="unresolved",
                            traceRequirementId=proof,issues=[issue])
                continue
            if panel := view.get("panel"):
                issue = {"code": "composite_panel_trace_unverified", "panelId": panel["panelId"],
                         "panelBox": panel["panelBox"], "numeralBox": panel["numeral"]["box"]}
                if panel["numeral"].get("colourKey"):
                    issue.update(reason="complete_stroke_and_endpoints_unverified",
                                 nearbyPigmentBox=panel["numeral"]["nearbyPigmentBox"], legendBox=panel["legendBox"])
                if hold := panel.get("solidStrokeHold"):
                    issue.update(hold)
                geometry=(bindings.get((row["subjectId"],slot,number,panel["panelId"]))
                          if panel.get("solidStroke") else None)
                issues=[] if geometry else [issue]
                basis = {**panel, "source": view["source"], "subjectId": row["subjectId"], "number": number}
                proof = source_appearances.trace(db, version, digest([key, slot, panel["panelId"], number]),
                                                basis, geometry, issues)
                view.update(originalSha256=panel["originalSha256"], trace="verified" if geometry else "blocked",
                            visibility="visible", traceRequirementId=proof, issues=issues)
                if geometry:
                    view["photoHold"] = {"reason":"historical_panel_clean_background_unverified",
                                         "inputSha256":digest([basis,geometry])}
                continue
            if key_reading:=view.get("overlaidKey"):
                glyphs=key_reading["photoGlyphs"]
                visible=len(glyphs)==1
                if visible:
                    reason="overlaid_photo_key_stroke_unverified"
                elif len(glyphs)>1:
                    reason="overlaid_photo_key_glyph_ambiguous"
                else:
                    reason=key_reading.get("numeralIssue") or "overlaid_photo_key_glyph_unlocated"
                issues=[{"code":reason,"originalSha256":key_reading["originalSha256"],
                         "namespace":key_reading["namespace"],"printedKeyRow":key_reading["printedKeyRow"],
                         "photoGlyphs":glyphs}]
                basis={**key_reading,"source":view["source"],"subjectId":row["subjectId"]}
                proof=source_appearances.trace(db,version,digest([key,slot,key_reading["namespace"],number]),
                                               basis,None,issues)
                view.update(originalSha256=basis["originalSha256"],trace="blocked",traceRequirementId=proof,
                            visibility="visible" if visible else "unresolved",issues=issues,
                            photoHold={"reason":"overlaid_photo_key_clean_background_unverified",
                                       "inputSha256":digest(basis)})
                continue
            photo=plates.get(slot,{}).get("reading",{})
            if evidence:=view.get("unregisteredPanorama"):
                issue={"code":"panorama_numbering_not_registered",**evidence}
                basis=dict(originalSha256=photo["originalSha256"],source=view["source"],slot=slot,
                           subjectId=row["subjectId"],number=None,reader=photo["detectorRecipe"])
                proof=source_appearances.trace(db,version,digest([key,slot,None]),basis,None,[issue])
                view.update(originalSha256=basis["originalSha256"],trace="blocked",visibility="unresolved",
                            traceRequirementId=proof,issues=[issue])
                continue
            geometry=bindings.get((row["subjectId"],slot,number))
            if geometry:
                for line in photo.get("lines",[]):
                    if line["label"]==number and line.get("stationEvidence"):
                        view["itineraryStations"]=line["stationEvidence"]
                    if line["label"]==number and line.get("ascendingJoin"):
                        view["gradedAscendingJoin"]=line["ascendingJoin"]
                    if line["label"]==number and line.get("repeatedPitchProof"):
                        view["repeatedPitchProof"]=line["repeatedPitchProof"]
                    if line["label"]==number and line.get("aidStationProof"):
                        view["aidStationProof"]=line["aidStationProof"]
                    if line["label"]==number and line.get("stationSpanProof"):
                        view["stationSpanProof"]=line["stationSpanProof"]
                    if line["label"]==number and line.get("gradeIntervalProof"):
                        view["gradeIntervalProof"]=line["gradeIntervalProof"]
                    if line["label"]==number and line.get("commonExitProof"):
                        view["commonExitProof"]=line["commonExitProof"]
                    if line["label"]==number and line.get("repeatedBoulderProof"):
                        view["repeatedBoulderProof"]=line["repeatedBoulderProof"]
                    if line["label"]==number and line.get("projectExitProof"):
                        view["projectExitProof"]=line["projectExitProof"]
                    if line["label"]==number and line.get("namedExitProof"):
                        view["namedExitProof"]=line["namedExitProof"]
            swatch = view.get("swatchNumerals") if not geometry else None
            issues=[issue for issue in photo.get("sourceHolds",[]) if issue.get("label")==number and
                    (swatch or not issue.get("code","").startswith("panorama_swatch_")) and
                    (not geometry or not issue.get("linkedPitchSectionObservation"))]
            local=[m for m in photo.get('foreignWallMarks',()) if m['label']==number]
            if local and not geometry:
                def belongs_to_other_wall(issue):
                    point=issue.get('point')
                    if not point:
                        return False
                    x,y=point
                    return any((x*photo['pixels'][0]-m['centre'][0])**2+(y*photo['pixels'][1]-m['centre'][1])**2
                               <=m['radiusPixels']**2 for m in local)
                issues=[issue for issue in issues if not belongs_to_other_wall(issue)]
                if not any(m.get('label')==number and verified_number(m) and not foreign_wall_mark(photo,m)
                           for m in photo.get('marks',())):
                    issues.insert(0,{'code':'same_visible_number_belongs_to_another_wall',
                                     'originalSha256':photo['originalSha256'],'otherWallMarks':local})
            roster=photo.get("visibleRoster")
            visible=any(m.get("label")==number and (verified_number(m) or
                        (view.get("embeddedKey") and m.get("scanNumeral"))) and not foreign_wall_mark(photo,m)
                        for m in photo.get("marks",[]))
            visible=bool(swatch) or visible or any(issue.get("code","").startswith("graded_join_") and
                                   issue.get("originalSha256")==photo.get("originalSha256") and
                                   verified_number(issue.get("numeralEvidence",{})) for issue in issues)
            visible=visible or any(issue.get("code","").startswith("named_exit_") and issue.get("ground") and
                                   issue.get("originalSha256")==photo.get("originalSha256") for issue in issues)
            sibling=next((other for other in row["appearances"] if other["slot"]!=slot and
                          (peer:=plates.get(other["slot"],{}).get("reading",{})).get("caption")==photo.get("caption") and
                          peer.get("originalSha256")!=photo.get("originalSha256") and
                          any(m.get("label")==other["number"] and verified_number(m) for m in peer.get("marks",[]))),None)
            image=plates.get(slot,{}).get("original",{}).get("image")
            if (not geometry and not visible and roster and number not in roster["labels"] and sibling and image and
                    roster["originalSha256"]==photo["originalSha256"] and row["subjectId"]):
                evidence={**roster,"number":number,"receiverOriginalSha256":image,"otherOriginal":plates[sibling["slot"]]["reading"]["originalSha256"],
                          "otherNumber":sibling["number"],"citation":view["source"],"subjectId":row["subjectId"]}
                proof=source_appearances.absent(db,version,digest([key,slot,number]),evidence)
                view.update(visibility="absent",visibilityRequirementId=proof,visibilityEvidence=evidence,
                            trace="absent",originalSha256=photo["originalSha256"],issues=[])
                continue
            if not geometry and not issues:
                reason=("source_photo_missing" if not photo else "source_row_unbound" if not row["subjectId"]
                        else "numbered_trace_unbound")
                issues=[{"code":reason}]
            if not geometry and row.get("linkedPitchReadings"):
                from website_linked_pitches import corroborate_continuation
                for issue in list(issues):
                    if photo.get("pixels") and issue.get("originalSha256") == photo.get("originalSha256") and (
                            corroboration := corroborate_continuation(row["linkedPitchReadings"], issue, photo["pixels"])):
                        issues.append(corroboration)
                issues.append({"code":"linked_pitch_prose_needs_photographic_stroke_and_station_corroboration",
                               "documents":[{"sha256":reading["document"]["sha256"],"heading":reading["heading"],
                                             "pitchOrdinals":[p["ordinal"] for p in reading["pitches"]]}
                                            for reading in row["linkedPitchReadings"]]})
            basis={"originalSha256":photo.get("originalSha256"),"source":view["source"],"slot":slot,
                   "subjectId":row["subjectId"],"number":number,"reader":photo.get("detectorRecipe")}
            # Repeated, independently read local numerals with attached pigment
            # can establish this photograph's route membership while the full
            # route remains unknown. Restrict to the exact authored count/name
            # on that gallery caption, not to an embedded/transferred number.
            if not geometry and visible and row.get("subjectId") and row.get("name") and number==row["number"] and (
                    not any(key[0]==row["subjectId"] and value for key,value in bindings.items()) and
                    not any(view.get(k) for k in ("embeddedKey","overlaidKey","sideLegend","unregisteredPanorama","crossViewWall"))):
                from rockingest_engine.web_sector_reading import caption_rows
                observed=photo.get("pendingRepeatedInk",{}).get(number)
                legend=[ref for ref in caption_rows(photo.get("caption") or "") if ref["label"]==number]
                if (observed and len(legend)==1 and legend[0]["quote"]==view.get("quote") and
                        normalized(legend[0]["name"] or "")==normalized(row["name"]) and
                        observed["originalSha256"]==basis["originalSha256"] and
                        all(not foreign_wall_mark(photo,m) for m in observed["verifiedMarkers"]) and
                        any(i["code"]=="disconnected_numbered_markers" for i in issues)):
                    proof={**observed,"caption":view["quote"],"captionSource":view["source"]}
                    view["pendingLinePresence"]=basis["pendingLinePresence"]=proof
                    # Source observer's normal crop and original signing path;
                    # individual crop IDs remain visible despite the hold.
                    issues.extend({"code":"captioned_repeated_number_ink_present_full_trace_unverified",
                                   "originalSha256":basis["originalSha256"],"label":number,
                                   "point":[p["marker"]["x"],p["marker"]["y"]],"crop":p["crop"],
                                   "presenceRecipe":observed["recipe"]} for p in observed["attachments"])
            partial=next((observation for issue in issues if (observation:=issue.get("decimalBoulderObservation"))
                          and observation["originalSha256"]==basis["originalSha256"]
                          and observation["number"]==number and view["source"] in observation["captionCitations"]),None)
            if partial and not geometry:
                basis["decimalBoulderObservation"]=partial
                view["extent"]="partial"
            project_intervals=[p for issue in issues if (p:=issue.get("projectInterval"))
                               and (p["originalSha256"],p["number"])==(basis["originalSha256"],number)
                               and view["source"] in p["captionCitations"]]
            if not geometry and len(project_intervals)==1:
                view["projectInterval"]=basis["projectInterval"]=project_intervals[0]
                if project_intervals[0].get("intervals"):
                    view["extent"]="partial"
            sections = [obs for issue in issues if (obs:=issue.get("linkedPitchSectionObservation"))
                        and (obs["originalSha256"],obs["number"])==(basis["originalSha256"],number)
                        and view["source"] in obs["captionCitations"]]
            if not geometry and len(sections)==1:
                view["linkedPitchSectionObservation"] = basis["linkedPitchSectionObservation"] = sections[0]
                if any(section["corroboratingOriginals"] for section in sections[0]["sections"]):
                    view["extent"]="partial"
            if swatch:
                basis["swatchNumerals"]=swatch
            if join:=view.get("gradedAscendingJoin"):
                basis["gradedAscendingJoin"]=join
            if repeated:=view.get("repeatedPitchProof"):
                basis["repeatedPitchProof"]=repeated
            if aid:=view.get("aidStationProof"):
                basis["aidStationProof"]=aid
            if span:=view.get("stationSpanProof"):
                basis["stationSpanProof"]=span
            if intervals:=view.get("gradeIntervalProof"):
                basis["gradeIntervalProof"]=intervals
            if common:=view.get("commonExitProof"):
                basis["commonExitProof"]=common
            if repeated:=view.get("repeatedBoulderProof"):
                basis["repeatedBoulderProof"]=repeated
            if project:=view.get("projectExitProof"):
                basis["projectExitProof"]=project
            if named:=view.get("namedExitProof"):
                basis["namedExitProof"]=named
            proof=source_appearances.trace(db,version,digest([key,slot,number]),basis,geometry,issues)
            view.update(originalSha256=basis["originalSha256"],trace="verified" if geometry else "blocked",
                        visibility="visible" if geometry or visible else "unresolved",
                        traceRequirementId=proof,issues=issues)
            if visible and not geometry and any(issue.get("originalSha256")==basis["originalSha256"] and
                    (issue.get("code") in ("ambiguous_junction","panorama_swatch_trace_unverified") or
                     issue.get("code","").startswith(("station_span_","grade_intervals_","aid_station_","aid_contact_","boulder_common_exit_","named_exit_"))) and issue.get("point")
                    for issue in issues):
                view["extent"]="partial"


def record_preparations(rows, preparations):
    def key(placement):
        panel=placement.get("panel") or placement
        if panel_id:=panel.get("panelId"):
            return placement["slot"],panel_id,panel.get("sourceOriginalSha256",panel.get("originalSha256"))
        return placement["slot"],None,None

    ready={key(p):p for p in preparations.get("prepared",[])}
    held={key(p):p for p in preparations.get("held",[])}
    for row in rows:
        for view in row["appearances"]:
            if view.get("sideLegend") or view.get("overlaidKey") or (view.get("panel") and view.get("trace")!="verified"):
                continue
            if result:=ready.get(key(view)):
                view["cleanPhoto"]={"verificationId":result["verificationId"],"assetId":result["cleanedAsset"]}
                view.pop("photoHold",None)
            elif result:=held.get(key(view)):
                view.pop("cleanPhoto",None)
                view["photoHold"]={"reason":result["reason"],"inputSha256":result["basis"]}
                if result.get("panelPixelBoxes"):
                    view["photoHold"]["panelPixelBoxes"]=result["panelPixelBoxes"]

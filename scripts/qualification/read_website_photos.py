"""Inspect a sector gallery from sealed source bytes; report every supplied or missing placement."""
import argparse
import hashlib
import io
import json
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image

from rockingest_engine.web_gallery import media_slug
from rockingest_engine.web_sector_reading import caption_rows
from read_sector_website import captured
from numbered_web_photo import printed_discs
from solid_web_lines import numbered_routes


def body(archive, sha):
    raw = archive.read("sha256/" + sha)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("Image bytes differ from the seal")
    return raw


def inspect_original(raw, original_sha, gallery, *, type_specimens=None, single_pitch_labels=()):
    from website_composite_panels import read_sheet

    if composite := read_sheet(raw, original_sha, gallery.get("title")):
        return {"pixels": composite["pixels"], "reading": "composite_photo_sheet", "compositePanels": composite}
    with Image.open(io.BytesIO(raw)) as photo:
        out = {"pixels":list(photo.size)}
        if not (legend := list(caption_rows(gallery["caption"]))):
            if getattr(photo,"n_frames",1)==1:
                w,h=photo.size
                rgb=None
                if 360<=w<=1800 and 280<=h<=1450:
                    from website_overlaid_key import read
                    rgb=np.asarray(photo.convert("RGB"))
                    if key:=read(rgb,original_sha):
                        return {**out,"reading":"overlaid_photo_key","overlaidKey":key}
                if min(w,h)>=350 and w*h<=22_000_000 and 1.16<=w/h<=2.6:
                    from website_side_legend import read
                    if key:=read(rgb if rgb is not None else np.asarray(photo.convert("RGB")),original_sha):
                        return {**out,"reading":"historical_side_legend","sideLegend":key}
            return {**out, "reading":"no_numbered_text_legend"}
        rgb = np.asarray(photo.convert("RGB"))
    reading = numbered_routes(rgb,printed_discs(rgb),original_sha=original_sha,legend=legend,placement=gallery["slug"])
    from website_pitch_topo import pitch_grades, pitch_lines
    multipart = {r["label"] for r in legend if pitch_grades(r["grade"])}
    if reading.get("detectorRecipe") and reading["lines"]:
        from website_panorama import pitch_plate, read_panorama
        if pitch_plate(legend,reading["marks"]):
            reading.update(read_panorama(rgb,reading,legend,type_specimens,
                                         single_pitch_labels=single_pitch_labels, original_sha=original_sha))
            if multipart:
                complete = pitch_lines(rgb, {**reading,"originalSha256":original_sha}, legend)
                reading["lines"] = [line for line in reading["lines"] if line["label"] not in multipart] + complete
                solved = {line["label"] for line in complete}
                for label in sorted(multipart-solved):
                    foot = max((m for m in reading["marks"] if m.get("label")==label),key=lambda m:m["y"],default=None)
                    if foot:
                        reading["held"].append({"label":label,"code":"unresolved_pitch_sequence",
                                                "point":[foot["x"],foot["y"]],"originalSha256":original_sha})
            from website_swatch_numbers import read_swatch_numbers
            from collections import Counter
            from numbered_web_photo import verified_number
            from website_grade_intervals import catalogue_grades, observe_intervals
            known = Counter(m["label"] for m in reading["marks"] if verified_number(m))
            second = {row["label"] for row in legend if len(pitch_grades(row["grade"]))==2 and known[row["label"]]==1
                      and row["label"] not in single_pitch_labels}
            additional = {row["label"] for row in legend if (grades:=catalogue_grades(row["grade"])) and
                          0<known[row["label"]]<=len(grades) and row["label"] not in single_pitch_labels}-second
            numerals,holds = read_swatch_numbers(rgb,reading,legend,original_sha,look_for_second=second|additional)
            if numerals:
                reading["swatchNumerals"] = [mark for mark in numerals if mark["label"] not in additional]
            reading["held"].extend(hold for hold in holds if hold.get("label") not in additional)
            if multipart:
                from website_repeated_pitches import recover_repeated_pitches
                recover_repeated_pitches(rgb,reading,legend,original_sha,single_pitch_labels=single_pitch_labels)
                existing = {line["label"] for line in reading["lines"]}
                extra = additional-existing
                if numerals:
                    reading["swatchNumerals"].extend(mark for mark in numerals if mark["label"] in extra)
                    reading["held"].extend(hold for hold in holds if hold.get("label") in extra)
                sequences = observe_intervals(rgb,reading,legend,original_sha)
                if any(sequences.values()):
                    reading["gradeIntervalCandidates"] = sequences
                    reading["held"].extend(sequences["holds"])
                from website_aid_stations import observe_aid_paths
                observe_aid_paths(rgb,reading,legend,original_sha)
            if numerals:
                from website_station_spans import observe_station_spans
                reading["stationSpanCandidates"] = observe_station_spans(rgb,reading,legend,original_sha)
            return {**out,"reading":"coloured_route_marks",**reading}
        from website_printed_grades import printed_annotations, unknown_annotations
        try:
            reading["printing"] = printed_annotations(rgb,reading["marks"])
            if not reading["printing"] and all(row["grade"]=="?" for row in legend):
                reading["printing"] = unknown_annotations(rgb,reading["marks"],len(legend))
        except ValueError as exc:
            if str(exc)!="numbered_photo_print_inventory_limit":
                raise
            reading.update(printing=[],printingIssue={"code":str(exc),"originalSha256":original_sha})
    return {**out,"reading":"coloured_route_marks",**reading}


def photo_holds(reading, raw, save_crop):
    """Attach reproducible source crops to localization and transcription holds."""
    issues = [*reading.get("held",()),*reading.get("stationSpanCandidates",{}).get("holds",())]
    panorama = reading.get("panorama")
    if panorama:
        for word in reading["printing"]:
            if not word["recognized"]:
                issues.append({"code":"unreadable_panorama_lettering","box":word["box"]})
        for line in reading["lines"]:
            if not (line.get("repeatedPitchProof") or line.get("stationSpanProof") or line.get("gradeIntervalProof")) and not any(
                    w.get("printedLabel")==line["label"] for w in reading["printing"]):
                issues.append({"code":"no_unique_route_grade_on_stroke","label":line["label"],"point":line["points"][0]})
    if not issues:
        return []
    marks = reading.get("marks",[])
    with Image.open(io.BytesIO(raw)) as image:
        w,h = image.size
        # Reuse this very original decode. A presence-only observation
        # never upgrades the existing complete-path solver or its holds.
        if panorama:
            from website_pending_appearance import observations
            reading["pendingRepeatedInk"] = observations(image,reading,save_crop)
        radius = max(6.,float(np.median([m["radiusPixels"] for m in marks]))) if marks else 8.
        for issue in issues:
            box = issue.get("box")
            if box:
                x0,y0,x1,y1 = (round(t*n) for t,n in zip(box,(w,h,w,h)))
            else:
                center = issue.get("point")
                if not center:
                    mark = next((m for m in marks if m.get("label")==issue.get("label")),None)
                    if not mark:
                        continue
                    center = (mark["x"],mark["y"])
                x0=x1=round(center[0]*w)
                y0=y1=round(center[1]*h)
            pad = round(radius*1.8)
            bounds = [max(0,x0-pad),max(0,y0-pad),min(w,x1+pad),min(h,y1+pad)]
            crop = image.crop(bounds)
            crop.thumbnail((384,384),Image.Resampling.LANCZOS)
            output = io.BytesIO()
            crop.convert("RGB").save(output,"PNG")
            issue["crop"] = {"sourceOriginalSha256":reading["originalSha256"],"sourcePixelBox":bounds,
                             "sha256":save_crop(output.getvalue()),"pixels":list(crop.size)}
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sector_url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--supplement", type=Path)
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int, required=True)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    with ZipFile(args.archive) as archive:
        type_specimens = {}
        raw_manifest = archive.read("manifest.json")
        manifest = json.loads(raw_manifest)
        record = next(r for r in manifest["documents"] if r["url"] == args.sector_url and not r.get("alias"))
        page = captured(archive, record)
        members = defaultdict(list)
        for original in manifest["originals"]:
            if original.get("image") and (slug := media_slug(original["url"])):
                members[slug].append(original)
        supplemental = {}
        if args.supplement:
            with ZipFile(args.supplement) as z:
                details = json.loads(z.read("manifest.json"))
            for item in details["images"]:
                if media_slug(item["url"]) != item["slug"] or item["slug"] in supplemental:
                    raise ValueError("Inconsistent supplement member")
                supplemental[item["slug"]] = item
        for block in page["blocks"]:
            gallery = block.get("galleryItem")
            if not gallery:
                continue
            slot, slug = gallery["index"] + 1, gallery["slug"]
            if not args.first <= slot <= args.last:
                continue
            output = {"slot": slot, "slug": slug, "title": gallery["title"], "caption": gallery["caption"],
                      "frozenManifestSha256": hashlib.sha256(raw_manifest).hexdigest(), "sourceUrl": record["url"]}
            originals = members[slug]
            if originals:
                selected = next((r for r in originals if r["url"] == gallery["assetUrl"]), originals[0])
                sha = selected["original"]
                raw = body(archive, sha)
                output.update(evidenceSource="frozen", originalSha256=sha, imageUrl=selected["url"])
            elif slug in supplemental:
                item = supplemental[slug]
                with ZipFile(args.supplement) as z:
                    raw = body(z, item["sha256"])
                output.update(evidenceSource="supplement", originalSha256=item["sha256"], imageUrl=item["url"])
            else:
                raw = None
                output.update(evidenceSource="missing")
            if raw:
                output.update(inspect_original(raw, output["originalSha256"], gallery,type_specimens=type_specimens))
            dest = args.output / f"slot-{slot:02d}.json"
            dest.with_suffix(".tmp").write_text(json.dumps(output, ensure_ascii=False) + "\n")
            dest.with_suffix(".tmp").replace(dest)
            print(slot, output["evidenceSource"], len(output.get("lines", [])), flush=True)


if __name__ == "__main__":
    main()

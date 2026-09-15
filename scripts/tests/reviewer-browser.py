#!/usr/bin/env python3
"""Exercise the built reviewer UI in a network-isolated Chromium fixture.

All identities, approvals, source rasters and API responses here are synthetic.
This complements the actual PostgreSQL/API tests; it never contacts production.
"""
import argparse
import copy
import hashlib
import json
import mimetypes
from pathlib import Path
import struct
import time
from urllib.parse import parse_qs, unquote, urlparse
import uuid
import zlib

from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright


def ident(number):
    return str(uuid.UUID(int=number, version=4))


NOW = "2026-09-15T00:00:00Z"
DIGEST = "a" * 64
USER, DOC, DOC2, PAGE, WORK, EDITION = map(ident, range(1, 7))
ASSET, ASSET_SUBJECT, ASSET_STAMP, TOPO, TOPO2, ACCESS, OBS, LEGEND = map(ident, range(20, 28))
C1, C2, C3 = map(ident, range(40, 43))
CITATION = "synthetic-page-citation"


def png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = []
    for y in range(600):
        row = bytearray()
        for x in range(800):
            row.extend((105, 118, 110) if (x // 80 + y // 60) % 2 else (171, 170, 154))
        rows.append(b"\0" + row)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 800, 600, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def subject(sid, kind, payload, stamped=False):
    value = dict(subjectId=sid, subjectKind=kind, revision=1, payload=payload,
                 dependencies=[], sourceDocumentIds=[DOC], citationIds=[CITATION],
                 dependencySha256=DIGEST, stale=False, staleReasons=[], publicationIssues=[], createdAt=NOW, stamp=None)
    if stamped:
        value["stamp"] = dict(id=ASSET_STAMP if sid == ASSET_SUBJECT else ident(uuid.UUID(sid).int % 1000 + 300), reviewerId=USER, revision=1,
                              dependencySha256=DIGEST, decision="approve", safetyAcknowledged=True, reason="Synthetic test review", citationIds=[CITATION], createdAt=NOW)
    return value


def summary(value):
    keys = ("subjectId", "subjectKind", "revision", "sourceDocumentIds", "citationIds", "dependencySha256", "createdAt")
    return {**{key: value[key] for key in keys}, "summary": {"label": value.get("label", value["subjectKind"])}}


class Fixture:
    def __init__(self, dist):
        self.dist = dist.resolve()
        self.requests, self.mutations, self.unexpected = [], [], []
        self.image = png()
        asset = dict(schemaVersion="rockingest-source-asset.v1", assetId=ASSET, evidenceId=ident(28), sha256=hashlib.sha256(self.image).hexdigest(), canonicalPixelSha256=DIGEST,
                     pixelDecoderSha256=DIGEST, mimeType="image/png", byteSize=len(self.image), width=800, height=600, orientationDegrees=0,
                     sourceToCrop=[1, 0, 0, 0, 1, 0], sourceLocator={"page": 1}, usageDeclaration=dict(visibility="MEMBERS", allowed=True, description="Synthetic browser fixture"))
        self.subjects = {ASSET_SUBJECT: subject(ASSET_SUBJECT, "topo_asset", asset, True)}
        for index, sid in enumerate((C1, C2, C3)):
            members = [ident(100 + index * 2), ident(101 + index * 2)]
            payload = dict(schemaVersion="rockingest-reconciliation.v1", entityType="boulder_problem", state="active", memberCandidateIds=members, sourceDocumentIds=[DOC, DOC2],
                           hierarchy=[dict(kind="boulder", name="Synthetic Boulder")], identityReviewRequired=False, resolutions=[], selectedValues={"name": f"Route {index + 1}"}, sourceCount=2, safetySensitive=False, lineage=[])
            self.subjects[sid] = subject(sid, "reconciliation", payload, True)
        feature = dict(id="line-a", polylines=[[[0.2, 0.8], [0.3, 0.3]]], displayLabel="10", sourceAlternatives=["Source label 10"],
                       target=dict(clusterId=C1, clusterRevision=1, clusterStampId=self.subjects[C1]["stamp"]["id"]), citationIds=[CITATION], componentConfidences={}, disposition="mapped")
        for sid, label in ((TOPO, "Synthetic topo A"), (TOPO2, "Synthetic topo B")):
            other = {**copy.deepcopy(feature), "id": "line-b", "displayLabel": "11", "polylines": [[[0.6, 0.8], [0.65, 0.3]]], "disposition": "unresolved"}
            other.pop("target")
            self.subjects[sid] = subject(sid, "topo_mapping", dict(schemaVersion="rockingest-topo-mapping.v1", assetSubjectId=ASSET_SUBJECT, assetStampId=ASSET_STAMP, features=[copy.deepcopy(feature), other]))
            self.subjects[sid]["dependencies"] = [dict(subjectId=ASSET_SUBJECT, revision=1, stampId=ASSET_STAMP), dict(subjectId=C1, revision=1, stampId=self.subjects[C1]["stamp"]["id"])]
            self.subjects[sid]["label"] = label
        self.subjects[ACCESS] = subject(ACCESS, "access_map", dict(schemaVersion="rockingest-access-map.v1", assetSubjectId=ASSET_SUBJECT, assetStampId=ASSET_STAMP, state="image_only", features=[dict(id="road", kind="road", imageGeometry=dict(type="LineString", coordinates=[[0.1, 0.7], [0.8, 0.4]]), label="Access road", alternatives=[], style="dashed", arrows=[], connections=[], meaningConfirmed=False, disposition="unresolved", citationIds=[CITATION])]))
        self.subjects[ACCESS]["dependencies"] = [dict(subjectId=ASSET_SUBJECT, revision=1, stampId=ASSET_STAMP)]
        self.subjects[ACCESS]["label"] = "Synthetic access map"
        provenance = dict(sourceDocumentId=DOC, sourceWorkId=WORK, editionAssertionId=EDITION, sourcePageId=PAGE, extractionVersion="fixture.v1", origin="source_native", citationIds=[CITATION])
        self.subjects[OBS] = subject(OBS, "place_observation", dict(schemaVersion="rockingest-place-observations.v1", observations=[dict(id="attribute", kind="attribute", subjectName=None, attribute="facilities", value=None, sourceWording="The source does not establish this facility.", disposition="unresolved", provenance=provenance, alternatives=[], uncertainty="")]))
        self.subjects[OBS]["label"] = "Synthetic unknown attribute"
        self.subjects[LEGEND] = subject(LEGEND, "legend", dict(schemaVersion="rockingest-legend.v1", sourceWorkId=WORK, editionAssertionId=EDITION,
            symbols=[dict(id="legend-a", shape="circle", colours=["blue"], label="Facility", meaning="Source symbol meaning pending", category="facilities", state="unknown", disposition="unresolved", citationIds=[CITATION])], provenance=provenance))
        self.subjects[LEGEND]["label"] = "Synthetic legend"

    def dto(self, sid, citations=False):
        result = copy.deepcopy(self.subjects[sid])
        result.pop("label", None)
        if citations:
            result["citations"] = [dict(id=CITATION, citation=dict(sourceText="Synthetic source wording", sourceLocator={"page": 1}))]
        return result

    def cluster(self, sid):
        result = self.dto(sid, True)
        result["members"] = [dict(id=cid, sourceDocumentId=[DOC, DOC2][index], name=f"Source route {index + 1}", entityType="boulder_problem", citationIds=[CITATION], payload={"name": "Synthetic route"}, sourcePageId=PAGE,
            identity=dict(hierarchy=[dict(kind="boulder", name="Synthetic Boulder")], hierarchyCertain=True, sourceLabel=str(index + 10), citationIds=[CITATION]), identityRevision=1, sourceWorkId=WORK, editionAssertionId=EDITION, confirmedDate=None)
            for index, cid in enumerate(result["payload"]["memberCandidateIds"])]
        result.update(lineage=[], protectedHistory=True)
        return result

    def route(self, route):
        request = route.request
        url = urlparse(request.url)
        if url.hostname != "review.test":
            route.fulfill(status=200, content_type="image/png", body=self.image)
            return
        path = unquote(url.path)
        if not path.startswith("/api/"):
            file = (self.dist / (path.lstrip("/") or "index.html")).resolve()
            if file.is_relative_to(self.dist) and file.is_file():
                route.fulfill(path=str(file), content_type=mimetypes.guess_type(str(file))[0] or "application/octet-stream")
            else:
                self.unexpected.append(path)
                route.fulfill(status=404, body="fixture file missing")
            return
        self.requests.append(dict(method=request.method, path=path, query=url.query))
        if path.endswith("/image"):
            route.fulfill(content_type="image/png", body=self.image)
            return
        query = parse_qs(url.query)
        offset = int(query.get("offset", [0])[0])
        limit = int(query.get("limit", [50])[0])
        reply, status = None, 200
        if path == "/api/v1/auth/session":
            reply = dict(authenticated=True, user=dict(id=USER, displayName="Synthetic Browser Reviewer"))
        elif path.endswith("-authorization"):
            name = path.rsplit("/", 1)[-1].replace("-authorization", "")
            permission = dict(operation="operate", submission="submit", configuration="configure").get(name, name)
            reply = dict(schemaVersion=1, authorized=True, applicationKey="climbing-ingest", permissionKey="climbing_ingest." + permission, topomareUserId=USER, accountStatus="ACTIVE")
        elif path.endswith("/summary"):
            reply = dict(summary={key: 0 for key in ("fileSources", "webSources", "activeIngestionRuns", "activeWebChecks", "activeCodexJobs", "awaitingFinalStamp", "submissions", "failures")}, pollAfterMs=30000)
        elif path.endswith("/workflow-status"):
            reply = dict(sources=[], pagination=dict(limit=limit, offset=offset, total=0), pollAfterMs=30000)
        elif path.endswith("/operations/codex-runtime"):
            status, reply = 503, dict(error="fixture_runtime_unavailable", message="Synthetic browser fixture has no subscription runtime.")
        elif path.endswith("/source-works/documents"):
            documents = [dict(id=DOC if n == 0 else DOC2 if n == 1 else ident(1000 + n), originalFilename=f"Synthetic guidebook {n + 1}.pdf", sha256=DIGEST, sourceKind="pdf") for n in range(101)]
            reply = dict(documents=documents[offset:offset + limit], limit=limit, offset=offset)
        elif path.endswith("/reconciliation/matches"):
            reply = dict(matches=[], limit=limit, offset=offset)
        elif path.endswith("/reconciliation/clusters"):
            clusters = [dict(subjectId=sid, subjectKind="reconciliation", entityType="boulder_problem", revision=self.subjects[sid]["revision"], state="active", selectedValues=self.subjects[sid]["payload"]["selectedValues"], identityReviewRequired=False, sourceDocumentIds=[DOC, DOC2], createdAt=NOW, stampId=self.subjects[sid]["stamp"]["id"] if self.subjects[sid]["stamp"] else None) for sid in (C1, C2, C3)]
            reply = dict(clusters=clusters[offset:offset + limit], limit=limit, offset=offset)
        elif "/reconciliation/clusters/" in path and request.method == "GET":
            reply = self.cluster(path.rsplit("/", 1)[-1])
        elif path.endswith("/evidence/subjects"):
            kind = query.get("subjectKind", [""])[0]
            values = [summary(s) for s in self.subjects.values() if s["subjectKind"] == kind]
            reply = dict(subjects=values[offset:offset + limit], limit=limit, offset=offset)
        elif "/evidence/subjects/" in path and path.endswith("/publications") and request.method == "GET":
            reply = dict(publications=[], limit=limit, offset=offset)
        elif path.endswith("/georeference-jobs"):
            reply = dict(jobs=[], limit=limit, offset=offset)
        elif path.endswith("/evidence/catalog-capabilities"):
            reply = dict(schemaVersion=2, contract="topomare.rockdb.catalog-capabilities.v2", proposalContract="topomare.rockdb.catalog-proposal.v2", families=[dict(family=f, contract="fixture.v2") for f in ("ROCKINGEST_TOPO", "ACCESS_MAP", "PLACE_CONTEXT", "ACCESS_FEATURE", "PLACE", "PROBLEM", "ROUTE", "PITCH")])
        elif "/evidence/subjects/" in path and request.method == "GET":
            reply = self.dto(path.rsplit("/", 1)[-1], True)
        elif path.endswith("/evidence/assets"):
            reply = dict(assets=[], limit=limit, offset=offset)
        elif path.endswith("/evidence/artifacts"):
            reply = dict(artifacts=[], limit=limit, offset=offset)
        elif path.endswith("/evidence/items"):
            reply = dict(items=[dict(id=ident(150 + index), kind="qr_observation", payload=dict(location=dict(semantics=meaning)), sourcePageId=PAGE, extractionArtifactId=ident(160), citationIds=[CITATION], interpretations=[], interpretationsTruncated=False, coordinateInterpretation=dict(eligible=index == 0, issueCode=None if index == 0 else "camera_center_is_not_a_place")) for index, meaning in enumerate(("explicit_pin", "camera_center"))], limit=limit, offset=offset)
        elif path.endswith("/source-works"):
            reply = dict(sourceWorks=[dict(id=WORK, title="Synthetic work", publisher=None, authors=[], createdAt=NOW)], limit=limit, offset=offset)
        elif path.endswith("/priority-policies"):
            reply = dict(policies=[], limit=limit, offset=offset)
        elif "/source-works/documents/" in path:
            reply = dict(document={}, assertions=[], observations=[], citations=[dict(id=CITATION, citation=dict(sourceText="Synthetic edition wording"))])
        if request.method in ("POST", "PATCH", "PUT"):
            body = request.post_data_json
            self.mutations.append(dict(path=path, body=body))
            assert request.headers.get("x-topomare-csrf") == "browser-fixture"
            assert not {"reviewerId", "reviewerUserId", "topomareUserId"}.intersection(body)
            if path.endswith("/revisions"):
                sid = path.split("/")[-2]
                current = self.subjects[sid]
                assert body["expectedRevision"] == current["revision"]
                current.update(payload=body["payload"], dependencies=body["dependencies"], revision=current["revision"] + 1, stamp=None)
                reply = self.dto(sid)
            elif path.endswith("/stamps"):
                sid = path.split("/")[-2]
                current = self.subjects[sid]
                current["stamp"] = dict(id=ident(500 + len(self.mutations)), reviewerId=USER, revision=current["revision"], dependencySha256=DIGEST, decision=body["decision"], safetyAcknowledged=body["safetyAcknowledged"], reason=body["reason"], citationIds=body["citationIds"], createdAt=NOW)
                reply = self.dto(sid)
            elif path.endswith("/split"):
                reply = dict(survivorClusterId=C1, clusters=[self.dto(C1), self.dto(C2)])
            elif path.endswith("/reconciliation/merge"):
                reply = dict(cluster=self.dto(C1), predecessors=[C2])
        if reply is None:
            self.unexpected.append(request.method + " " + path)
            status, reply = 404, dict(error="unexpected_fixture_request", message=path)
        route.fulfill(status=status, content_type="application/json", body=json.dumps(reply))


def choose(page, label, option):
    page.get_by_role("combobox", name=label, exact=True).locator("xpath=ancestor::div[contains(@class, 'ant-select-selector')][1]").click()
    page.locator(".ant-select-dropdown:visible").get_by_text(option, exact=True).click()


def close_drawer(page):
    page.locator(".ant-drawer:visible").get_by_role("button", name="Close", exact=True).click()
    expect(page.locator(".ant-drawer-open")).to_have_count(0)
    page.get_by_role("heading", name="Source maps and guidebook evidence").or_(page.get_by_role("heading", name="Reconcile source evidence")).first.click()


def capture(page, path, retries):
    # Chromium's software compositor can miss the first requested screenshot
    # after drawer transitions. Retry the artifact capture, never a failed UI check.
    for attempt in range(2):
        try:
            page.screenshot(path=str(path), full_page=False, animations="disabled", timeout=5000)
            return
        except BrowserTimeout:
            retries.append(dict(path=path.name, attempt=attempt + 1))
            if attempt: raise


def run(dist, output):
    fixture = Fixture(dist)
    results, errors, screenshot_retries = [], [], []
    started = time.monotonic()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-gpu", "--num-raster-threads=1", "--renderer-process-limit=2"])
        context = browser.new_context(viewport=dict(width=1600, height=1100), device_scale_factor=1, service_workers="block")
        context.add_cookies([dict(name="__Host-topomare-csrf", value="browser-fixture", url="https://review.test/", secure=True, sameSite="Strict")])
        context.route("**/*", fixture.route)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(15000)
        try:
            page.goto("https://review.test/")
            page.get_by_role("button", name="Review", exact=True).click()
            expect(page.get_by_role("heading", name="Reconcile source evidence")).to_be_visible()
            page.get_by_role("button", name="Load more source documents", exact=True).click()
            assert any(r["query"].endswith("offset=100") for r in fixture.requests)
            page.get_by_role("button", name="Route 1", exact=True).click()
            page.get_by_role("button", name="Split cluster", exact=True).click()
            split = page.get_by_role("dialog", name="Split Route 1", exact=True)
            expect(split.get_by_role("button", name="Record split", exact=True)).to_be_disabled()
            split.get_by_role("textbox", name="Split reason").fill("Synthetic candidates represent different entities.")
            split.get_by_role("radio", name="Group 2 (1 source candidates)", exact=True).check()
            split.get_by_role("checkbox").check()
            split.get_by_role("button", name="Record split", exact=True).click()
            expect(split).not_to_be_visible()
            split_request = next(m["body"] for m in fixture.mutations if m["path"].endswith("/split"))
            assert split_request["survivorGroupIndex"] == 1 and split_request["confirmSubmittedHistory"] is True
            assert len(split_request["groups"]) == 2 and sum(map(len, split_request["groups"])) == 2
            close_drawer(page)
            results.append("submitted split requires explicit survivor and history acknowledgement")

            page.get_by_role("tab", name="Maps and guidebook evidence", exact=True).click()
            choose(page, "Evidence review kind", "Topo mappings")
            page.get_by_role("button", name="Synthetic topo A", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            image = drawer.get_by_role("img", name="Source image and editable evidence geometry").first
            expect(image).to_be_visible()
            drawer.get_by_role("textbox", name="Observed feature label").fill("10 corrected")
            drawer.get_by_role("tab", name="Final Stamp", exact=True).click()
            expect(drawer.get_by_text("Save or discard the current edits before reviewing a Final Stamp.", exact=True)).to_be_visible()
            drawer.get_by_role("tab", name="Interpretation", exact=True).click()
            drawer.get_by_text("Label box", exact=True).click()
            image.click(position=dict(x=120, y=120))
            image.click(position=dict(x=180, y=160))
            drawer.get_by_role("textbox", name="Evidence revision reason").fill("Synthetic label and box correction")
            drawer.get_by_role("button", name="Save evidence revision", exact=True).click()
            expect(drawer.get_by_text("Revision 2", exact=True)).to_be_visible()
            saved = fixture.subjects[TOPO]["payload"]["features"][0]
            assert saved["displayLabel"] == "10 corrected" and saved["observedLabelBox"]["width"] > 0
            assert saved["target"]["clusterId"] == C1
            results.append("topo edits preserve identity and block stamping unsaved drafts")

            drawer.get_by_text("Compare source interpretations", exact=True).click()
            compare = drawer.get_by_role("combobox", name="Evidence source to compare", exact=True)
            compare.press("ArrowDown")
            page.locator(".ant-select-dropdown:visible").get_by_text("Synthetic topo B", exact=False).click()
            expect(drawer.get_by_role("img", name="Source image and editable evidence geometry")).to_have_count(3)
            capture(page, output / "reviewer-topo-comparison.png", screenshot_retries)
            choose(page, "Source feature", "2. 11 · unresolved")
            choose(page, "Reviewed target identity", "Route 1 · boulder_problem · 00000000")
            expect(drawer.get_by_text("A logical route has one feature per topo", exact=False)).to_be_visible()
            expect(drawer.get_by_role("button", name="Save evidence revision", exact=True)).to_be_disabled()
            drawer.get_by_role("button", name="Discard unsaved edits", exact=True).click()
            results.append("duplicate logical route targets remain editable and cannot be saved")
            drawer.get_by_role("textbox", name="Observed feature label").fill("unsaved label")
            drawer.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("button", name="Keep editing", exact=True).click()
            expect(drawer.get_by_role("textbox", name="Observed feature label")).to_have_value("unsaved label")
            drawer.get_by_role("button", name="Discard unsaved edits", exact=True).click()
            close_drawer(page)
            results.append("independent source comparison and guarded draft close")

            choose(page, "Evidence review kind", "Place observations")
            page.get_by_role("button", name="Synthetic unknown attribute", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            choose(page, "Attribute value type", "boolean")
            expect(drawer.get_by_role("combobox", name="Boolean source attribute", exact=True)).to_have_value("")
            drawer.get_by_role("textbox", name="Evidence revision reason").fill("Synthetic unresolved boolean remains unknown")
            drawer.get_by_role("button", name="Save evidence revision", exact=True).click()
            expect(drawer.get_by_text("Revision 2", exact=True)).to_be_visible()
            assert fixture.subjects[OBS]["payload"]["observations"][0]["value"] is None
            close_drawer(page)
            results.append("selecting boolean type does not invent a false source fact")

            choose(page, "Evidence review kind", "Access maps")
            page.get_by_role("button", name="Synthetic access map", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            drawer.get_by_text("Mark source arrow", exact=True).click()
            drawer.get_by_role("img", name="Source image and editable evidence geometry").click(position=dict(x=200, y=200))
            drawer.get_by_role("textbox", name="Evidence revision reason").fill("Mark the original source arrow position")
            drawer.get_by_role("button", name="Save evidence revision", exact=True).click()
            expect(drawer.get_by_text("Revision 2", exact=True)).to_be_visible()
            assert fixture.subjects[ACCESS]["payload"]["features"][0]["kind"] == "road"
            assert len(fixture.subjects[ACCESS]["payload"]["features"][0]["arrows"]) == 1
            assert fixture.subjects[ACCESS]["payload"]["state"] == "image_only"
            close_drawer(page)
            results.append("access road and arrow edits retain image-only geography")

            choose(page, "Filter evidence by source document", "Synthetic guidebook 1.pdf")
            page.get_by_role("tab", name="Source images and extraction", exact=True).click()
            expect(page.get_by_role("button", name="Interpret coordinates", exact=True)).to_have_count(1)
            expect(page.get_by_role("button", name="Record rejection for review", exact=True)).to_have_count(2)
            assert not any(m["path"].endswith("/stamps") for m in fixture.mutations)
            results.append("only explicit QR locations offer coordinate interpretation; no automatic stamps")
            assert not fixture.unexpected, fixture.unexpected
            assert not errors, errors
            capture(page, output / "reviewer-qr-review.png", screenshot_retries)
        except Exception:
            try:
                capture(page, output / "reviewer-browser-failure.png", screenshot_retries)
            except BrowserTimeout:
                pass
            (output / "reviewer-browser-failure.html").write_text(page.content())
            raise
        finally:
            (output / "reviewer-browser-report.json").write_text(json.dumps(dict(results=results, pageErrors=errors, screenshotRetries=screenshot_retries, unexpected=fixture.unexpected, requests=fixture.requests, mutations=fixture.mutations, elapsedSeconds=round(time.monotonic() - started, 2), browserVersion=browser.version), indent=2))
            browser.close()
    print(json.dumps(dict(passed=len(results), results=results)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, default=Path("apps/web/dist"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    run(args.dist, args.output)

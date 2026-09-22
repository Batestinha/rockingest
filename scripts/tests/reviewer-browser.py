#!/usr/bin/env python3
"""Exercise the built reviewer UI in a network-isolated Chromium fixture.

All identities, approvals, source rasters and API responses here are synthetic.
This complements the actual PostgreSQL/API tests; it never contacts production.
"""
import argparse
import os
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
OBS_COMPARE = ident(70)
OBS_VISUAL = ident(71)
CATALOG_ACCEPTED, CATALOG_EXACT, CATALOG_OTHER, CATALOG_BOULDER = map(ident, range(700, 704))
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
    return {**{key: value[key] for key in keys}, "summary": {"label": value.get("label", value["subjectKind"]), **({"assetId": value["payload"]["assetId"]} if value["subjectKind"] == "topo_asset" else {})}}


class Fixture:
    def __init__(self, dist):
        self.dist = dist.resolve()
        self.requests, self.mutations, self.unexpected = [], [], []
        self.stale_comparison_once = False
        self.image = png()
        asset = dict(schemaVersion="rockingest-source-asset.v1", assetId=ASSET, evidenceId=ident(28), sha256=hashlib.sha256(self.image).hexdigest(), canonicalPixelSha256=DIGEST,
                     pixelDecoderSha256=DIGEST, mimeType="image/png", byteSize=len(self.image), width=800, height=600, orientationDegrees=0,
                     sourceToCrop=[1, 0, 0, 0, 1, 0], sourceLocator={"page": 1, "sourcePageId": PAGE}, usageDeclaration=dict(visibility="MEMBERS", allowed=True, description="Synthetic browser fixture"))
        self.subjects = {ASSET_SUBJECT: subject(ASSET_SUBJECT, "topo_asset", asset, True)}
        self.subjects[ASSET_SUBJECT]["label"] = "Synthetic verified OCR crop"
        for index, sid in enumerate((C1, C2, C3)):
            members = [ident(100 + index * 2), ident(101 + index * 2)]
            payload = dict(schemaVersion="rockingest-reconciliation.v1", entityType="boulder_problem", state="active", memberCandidateIds=members, sourceDocumentIds=[DOC, DOC2],
                           hierarchy=[dict(kind="boulder", name="Synthetic Boulder")], identityReviewRequired=False, resolutions=[], selectedValues={"name": f"Route {index + 1}"}, sourceCount=2, safetySensitive=False, lineage=[])
            self.subjects[sid] = subject(sid, "reconciliation", payload, True)
        self.subjects[C2]["payload"]["selectedValues"].update(grade="V8", gradeSystem="hueco_boulder")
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
        self.subjects[OBS_VISUAL] = subject(OBS_VISUAL, "place_observation", dict(schemaVersion="rockingest-place-observations.v1", observations=[dict(id="visual-rock", kind="attribute", subjectName="Source crag", attribute="rock", value="granite", sourceWording="Granite", disposition="accepted",
            provenance={**provenance, "assetId": ASSET, "cropSha256": asset["sha256"], "origin": "human_corrected"}, alternatives=[], uncertainty="")]))
        self.subjects[OBS_VISUAL]["label"] = "Synthetic visual rock observation"
        self.subjects[OBS_VISUAL]["publicationIssues"] = ["visual_asset_stamp_required"]
        walking = dict(id="walking-duration", kind="attribute", subjectName="Route 1", attribute="walking_duration", value=90, unit="min", startingPoint="North parking",
                       sourceWording="90 minutes from the explicitly identified north parking.", disposition="accepted", provenance={**provenance, "origin": "human_corrected"}, alternatives=[], uncertainty="Source walking estimate",
                       target=dict(clusterId=C1, clusterRevision=1, clusterStampId=self.subjects[C1]["stamp"]["id"]))
        self.subjects[OBS_COMPARE] = subject(OBS_COMPARE, "place_observation", dict(schemaVersion="rockingest-place-observations.v1", observations=[walking]), True)
        self.subjects[OBS_COMPARE]["dependencies"] = [dict(subjectId=C1, revision=1, stampId=self.subjects[C1]["stamp"]["id"])]
        self.subjects[OBS_COMPARE]["label"] = "Synthetic walking comparison"
        self.subjects[LEGEND] = subject(LEGEND, "legend", dict(schemaVersion="rockingest-legend.v1", sourceWorkId=WORK, editionAssertionId=EDITION,
            symbols=[dict(id="legend-a", shape="circle", colours=["blue"], label="Facility", meaning="Source symbol meaning pending", category="facilities", state="unknown", disposition="unresolved", citationIds=[CITATION])], provenance=provenance))
        self.subjects[LEGEND]["label"] = "Synthetic legend"

    def comparison_page(self, query):
        assert query["expectedRevision"] == [str(self.subjects[OBS_COMPARE]["revision"])]
        assert query["observationId"] == ["walking-duration"] and query["limit"] == ["10"]
        observation = self.subjects[OBS_COMPARE]["payload"]["observations"][0]
        reference = dict(subjectId=OBS_COMPARE, revision=1, approvalState="current_approved", stampId=self.subjects[OBS_COMPARE]["stamp"]["id"], reviewIssues=[], observation=copy.deepcopy(observation),
                         source=dict(documentId=DOC, originalFilename="Reference walking guidebook.pdf", sourceWorkId=WORK, editionAssertionId=EDITION, editionLabel="2022", date=dict(precision="year", value="2022")), legendDefinition=None)
        rows = []
        for index in range(12):
            item = copy.deepcopy(observation)
            item.update(id=f"comparison-{index + 1}", sourceWording=f"Source wording for compared edition {index + 1}.")
            item["provenance"].update(sourceDocumentId=ident(800 + index), sourceWorkId=ident(820 + index), editionAssertionId=ident(840 + index), citationIds=[f"comparison-citation-{index + 1}"])
            value, unit, disposition = (1.5, "horas", "accepted") if index == 0 else (120, "min", "accepted") if index == 1 else (None, "min", "unresolved") if index == 2 else (90, "min", "accepted")
            item.update(value=value, unit=unit, disposition=disposition)
            if index == 0:
                item.update(sourceWording="Original complete source wording. " * 80 + "FULL-WORDING-END", alternatives=["one and a half hours", "90 source minutes"], uncertainty="Publisher estimate retained")
            independent = index != 3
            state = "equivalent" if index != 1 else "conflict"
            reasons = []
            if index == 2:
                state, reasons = "not_comparable", ["unsupported_physical_units_or_value"]
            elif index == 3:
                state, reasons = "not_comparable", ["same_source_work_and_edition"]
                item["provenance"].update(sourceWorkId=WORK, editionAssertionId=ident(863))
            if index == 11:
                state, reasons = "not_comparable", ["stale_review_dependencies"]
            physical = lambda val, source, factor: dict(version="physical-units-v1", value=val, unit="min", sourceValue=source, sourceUnit=unit, conversionFactor=factor)
            normalization = None if value is None else dict(version="physical-units-v1", left={**physical(90, 90, 1), "sourceUnit": "min"}, right=physical(90 if index == 0 else value, value, 60 if index == 0 else 1))
            evidence = dict(subjectId=ident(880 + index), revision=1, approvalState="stale" if index == 11 else "draft" if index == 2 else "current_approved", stampId=None if index == 2 else ident(900 + index),
                            reviewIssues=["dependency_stamp_changed"] if index == 11 else ["unresolved_observation"] if index == 2 else [], observation=item,
                            source=dict(documentId=item["provenance"]["sourceDocumentId"], originalFilename=f"Comparison guidebook {index + 1}.pdf", sourceWorkId=item["provenance"]["sourceWorkId"], editionAssertionId=item["provenance"]["editionAssertionId"],
                                        editionLabel="2022" if index == 3 else str(2010 + index), date=dict(precision="year", value="2022" if index == 3 else str(2010 + index))), legendDefinition=None)
            rows.append(dict(evidence=evidence, comparison=dict(status=state, reasons=reasons, normalization=normalization, groupKey=DIGEST if not reasons else None, independentSource=independent)))
        continuation = "afterSubjectId" in query
        if continuation:
            assert query["afterSubjectId"] == [rows[9]["evidence"]["subjectId"]] and query["afterObservationId"] == ["comparison-10"]
            assert query["generationSha256"] == [DIGEST]
        return dict(schemaVersion="rockingest-place-comparisons.v1", reference=reference, rows=rows[10:] if continuation else rows[:10], issues=[], generationSha256=DIGEST,
                    nextCursor=None if continuation else dict(afterSubjectId=rows[9]["evidence"]["subjectId"], afterObservationId="comparison-10", generationSha256=DIGEST), truncated=not continuation, limit=10)

    def catalog_page(self, query):
        assert not any("grade" in key.lower() for key in query), "Grades must not enter Catalog identity search"
        assert query["sort"] == ["RELEVANCE"] and query["direction"] == ["DESC"]
        kind = query["entityKind"][0]
        def result(sid, name, rank, ancestor="Synthetic Boulder", version=1):
            return dict(id=sid, entityKind=kind, name=name, ancestors=[] if kind == "PLACE" else [dict(id=CATALOG_BOULDER, entityKind="PLACE", placeKind="BOULDER", name=ancestor)],
                        visibility="MEMBERS", version=version, updatedAt=NOW, rank=rank, **({"placeKind": "BOULDER"} if kind == "PLACE" else {"gradeSystem": "hueco_boulder", "gradeValue": "V8"}))
        if kind == "PLACE":
            values = [result(CATALOG_BOULDER, "Synthetic Boulder", 1, version=2)]
        elif query["q"] == ["Route 2"]:
            values = [result(ident(730), "Different route alias", 100),
                      {**result(ident(731), "Route 2", 50), "gradeValue": "V9"},
                      result(ident(732), "Roúte 2", 1)]
        else:
            assert kind == "PROBLEM" and query["q"] == ["Route"]
            values = [result(CATALOG_OTHER, "Route 1", 100, "Different Boulder"), result(CATALOG_EXACT, "Route 1", 50),
                      *[result(ident(740 + index), f"Other route {index + 1}", 20 - index) for index in range(17)], result(CATALOG_ACCEPTED, "Historical route alias", 1, version=7),
                      result(ident(770), "Last Catalog candidate", 0, version=9)]
        offset, limit = int(query["offset"][0]), int(query["limit"][0])
        return dict(results=values[offset:offset + limit], total=len(values), offset=offset, limit=limit)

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
            reply = dict(sources=[], active=False, pagination=dict(limit=limit, offset=offset, total=0), pollAfterMs=30000)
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
        elif path.endswith("/catalog/search"):
            reply = self.catalog_page(query)
        elif path.endswith("/evidence/subjects"):
            kind = query.get("subjectKind", [""])[0]
            values = [summary(s) for s in self.subjects.values() if s["subjectKind"] == kind]
            reply = dict(subjects=values[offset:offset + limit], limit=limit, offset=offset)
        elif "/evidence/subjects/" in path and path.endswith("/publications") and request.method == "GET":
            reply = dict(publications=[], limit=limit, offset=offset)
        elif path.endswith("/catalog-accepted-targets"):
            sid = path.split("/")[-2]
            hint = dict(snapshotId=ident(780), subjectRevision=1, schemaVersion=1, proposalId=ident(781), proposalPayloadSha256=DIGEST, publicationRequestSha256=DIGEST,
                        publicationResultSha256=DIGEST, publishedAt=NOW, localRef=f"cluster:{sid}", catalogEntityId=CATALOG_ACCEPTED, catalogVersion=4)
            reply = dict(subjectId=sid, hints=[hint] if sid == C1 else [])
        elif path.endswith("/comparisons"):
            assert path.split("/")[-2] == OBS_COMPARE
            if self.stale_comparison_once:
                self.stale_comparison_once = False
                status, reply = 409, dict(error="comparison_generation_changed", message="Source review evidence changed; restart the comparison")
            else:
                reply = self.comparison_page(query)
                if getattr(self, "wrong_comparison_revision_once", False):
                    self.wrong_comparison_revision_once = False
                    reply["reference"]["revision"] += 1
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
                if sid == OBS_VISUAL:
                    assert body["dependencies"] == [dict(subjectId=ASSET_SUBJECT, revision=1, stampId=ASSET_STAMP)]
                    assert body["payload"]["observations"][0]["provenance"]["assetId"] == ASSET
                    current["publicationIssues"] = []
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
            elif path.endswith("/publication-preview"):
                sid = path.split("/")[-2]
                assert body["selection"]["target"] == dict(kind="CATALOG", catalogEntityId=CATALOG_ACCEPTED, catalogVersion=7)
                assert body["selection"]["boulder"] == dict(kind="CATALOG", catalogEntityId=CATALOG_BOULDER, catalogVersion=2)
                reply = dict(envelope=dict(schemaVersion=body["schemaVersion"], sourceSystem="CLIMBING_INGEST", sourceRecordId=f"cluster:{sid}", changes=[dict(localRef=f"cluster:{sid}")]),
                             envelopeSha256=DIGEST, evidenceSha256=DIGEST, subjectId=sid, subjectRevision=body["expectedRevision"], finalStampId=body["finalStampId"])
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
    page.get_by_role("heading", name="Source evidence").or_(page.get_by_role("heading", name="Reconcile source evidence")).first.click()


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
        browser = playwright.chromium.launch(executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'),headless=True, args=["--disable-dev-shm-usage", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-gpu", "--num-raster-threads=1", "--renderer-process-limit=2"])
        context = browser.new_context(viewport=dict(width=1600, height=1100), device_scale_factor=1, service_workers="block")
        context.add_cookies([dict(name="__Host-topomare-csrf", value="browser-fixture", url="https://review.test/", secure=True, sameSite="Strict")])
        context.route("**/*", fixture.route)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(15000)
        try:
            page.goto("https://review.test/?legacy=1")
            page.get_by_role("button", name="Review", exact=True).click()
            page.get_by_text("Review tools across sources", exact=True).click()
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

            before_catalog = len(fixture.mutations)
            page.get_by_role("button", name="Route 1", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            drawer.get_by_role("tab", name="Catalog submission", exact=True).click()
            catalog = drawer.get_by_role("combobox", name="Update an existing Catalog entity (optional)", exact=True)
            catalog.click()
            catalog.fill("Route")
            popup = page.locator(".ant-select-dropdown:visible")
            options = popup.locator(".ant-select-item-option-content")
            expect(options.first).to_contain_text("Historical route alias")
            expect(options.first).to_contain_text("Previously accepted")
            expect(options.nth(1)).to_contain_text("Synthetic Boulder › Route 1")
            expect(options.nth(2)).to_contain_text("Different Boulder › Route 1")
            expect(drawer.get_by_text("Accepted Catalog version", exact=False)).to_have_count(0)
            expect(catalog.locator("xpath=ancestor::div[contains(@class, 'ant-select-selector')][1]").locator(".ant-select-selection-item")).to_have_count(0)
            assert len(fixture.mutations) == before_catalog
            assert any(r["path"].endswith(f"/{C1}/catalog-accepted-targets") for r in fixture.requests)
            results.append("accepted-target hint ranks above name and owner search rank without automatic selection")

            popup.get_by_role("button", name="Load more Catalog matches", exact=True).click()
            expect(popup.get_by_role("button", name="Load more Catalog matches", exact=True)).to_have_count(0)
            assert any(r["path"].endswith("/catalog/search") and parse_qs(r["query"]).get("offset") == ["20"] for r in fixture.requests)
            expect(drawer.get_by_text("Accepted Catalog version", exact=False)).to_have_count(0)
            popup.locator(".rc-virtual-list-holder").evaluate("element => { element.scrollTop = element.scrollHeight; }")
            expect(popup.get_by_text("Synthetic Boulder › Last Catalog candidate", exact=True)).to_be_visible()
            popup.locator(".rc-virtual-list-holder").evaluate("element => { element.scrollTop = 0; }")
            popup.locator(".ant-select-item-option").filter(has_text="Historical route alias").click()
            expect(drawer.get_by_text("Accepted Catalog version 7", exact=True)).to_be_visible()
            boulder = drawer.get_by_role("combobox", name="Accepted boulder", exact=True)
            boulder.click()
            boulder.fill("Boulder")
            page.locator(".ant-select-dropdown:visible").get_by_text("Synthetic Boulder", exact=True).click()
            expect(drawer.get_by_text("Accepted Catalog version 2", exact=True)).to_be_visible()
            assert len(fixture.mutations) == before_catalog
            drawer.get_by_role("button", name="Preview exact Catalog proposal", exact=True).click()
            expect(drawer.get_by_role("button", name="Seal and submit", exact=True)).to_be_disabled()
            previews = fixture.mutations[before_catalog:]
            assert len(previews) == 1 and previews[0]["path"].endswith("/publication-preview")
            assert previews[0]["body"]["selection"]["target"] == dict(kind="CATALOG", catalogEntityId=CATALOG_ACCEPTED, catalogVersion=7)
            assert previews[0]["body"]["finalStampId"] == fixture.subjects[C1]["stamp"]["id"]
            capture(page, output / "reviewer-catalog-explicit-selection.png", screenshot_retries)
            close_drawer(page)
            results.append("Catalog pagination retains explicit selection and previews the current searched version only after a click")

            before_catalog = len(fixture.mutations)
            page.get_by_role("button", name="Route 2", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            drawer.get_by_role("tab", name="Catalog submission", exact=True).click()
            catalog = drawer.get_by_role("combobox", name="Update an existing Catalog entity (optional)", exact=True)
            catalog.click()
            catalog.fill("Route 2")
            popup = page.locator(".ant-select-dropdown:visible")
            expect(popup.locator(".ant-select-item-option-content").first).to_contain_text("Synthetic Boulder › Roúte 2")
            expect(popup.locator(".ant-select-item-option-content").first).to_contain_text("hueco_boulder V8")
            expect(popup.locator(".ant-select-item-option-content").nth(1)).to_contain_text("Synthetic Boulder › Route 2")
            expect(popup.locator(".ant-select-item-option-content").nth(1)).to_contain_text("hueco_boulder V9")
            expect(popup.locator(".ant-select-item-option-content").nth(2)).to_contain_text("Different route alias")
            expect(popup.get_by_text("Previously accepted", exact=True)).to_have_count(0)
            expect(drawer.get_by_text("Accepted Catalog version", exact=False)).to_have_count(0)
            drawer.locator(".ant-drawer-title").click()
            close_drawer(page)
            assert len(fixture.mutations) == before_catalog
            results.append("diacritic-normalized name and final same-system grade display tie-break leave Catalog matches unselected without grade search or mutations")

            page.get_by_role("tab", name="Source evidence", exact=True).click()
            choose(page, "Evidence review kind", "Extracted photo evidence")
            page.get_by_role("button", name="Synthetic topo A", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            image = drawer.get_by_role("img", name="Source image and extracted evidence").first
            expect(image).to_be_visible()
            expect(drawer.get_by_text("Draw line", exact=True)).to_have_count(0)
            expect(drawer.get_by_text("Label box", exact=True)).to_have_count(0)
            original_geometry = copy.deepcopy(fixture.subjects[TOPO]["payload"]["features"][0]["polylines"])
            drawer.get_by_role("textbox", name="Observed feature label").fill("10 corrected")
            page.once("dialog", lambda dialog: dialog.dismiss())
            page.evaluate("history.back()")
            expect(page).to_have_url("https://review.test/?view=review&legacy=1")
            expect(drawer.get_by_role("textbox", name="Observed feature label")).to_have_value("10 corrected")
            drawer.get_by_role("tab", name="Final Stamp", exact=True).click()
            expect(drawer.get_by_text("Save or discard the current edits before reviewing a Final Stamp.", exact=True)).to_be_visible()
            drawer.get_by_role("tab", name="Interpretation", exact=True).click()
            drawer.get_by_role("textbox", name="Evidence revision reason").fill("Synthetic label correction")
            drawer.get_by_role("button", name="Save evidence revision", exact=True).click()
            expect(drawer.get_by_text("Revision 2", exact=True)).to_be_visible()
            saved = fixture.subjects[TOPO]["payload"]["features"][0]
            assert saved["displayLabel"] == "10 corrected" and saved["polylines"] == original_geometry
            assert saved["target"]["clusterId"] == C1
            results.append("photo review has no drawing tools, preserves extracted geometry and identity, and blocks stamping unsaved drafts")

            drawer.get_by_text("Compare source interpretations", exact=True).click()
            compare = drawer.get_by_role("combobox", name="Evidence source to compare", exact=True)
            compare.press("ArrowDown")
            page.locator(".ant-select-dropdown:visible").get_by_text("Synthetic topo B", exact=False).click()
            expect(drawer.get_by_role("img", name="Source image and extracted evidence")).to_have_count(3)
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

            before_comparison = len(fixture.mutations)
            original_comparison = copy.deepcopy(fixture.subjects[OBS_COMPARE])
            page.get_by_role("button", name="Synthetic walking comparison", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            compare_button = drawer.get_by_role("button", name="Compare this observation across sources", exact=True)
            compare_button.click()
            table = drawer.get_by_role("table")
            expect(table.locator(".ant-table-row")).to_have_count(10)
            equivalent = table.locator(".ant-table-row").filter(has_text="Comparison guidebook 1.pdf")
            conflict = table.locator(".ant-table-row").filter(has_text="Comparison guidebook 2.pdf")
            unknown = table.locator(".ant-table-row").filter(has_text="Comparison guidebook 3.pdf")
            expect(equivalent.get_by_text("equivalent", exact=True)).to_be_visible()
            expect(equivalent.get_by_text("1.5 horas", exact=True)).to_be_visible()
            expect(equivalent.get_by_text("Reference 90 min; compared 90 min · physical-units-v1", exact=True)).to_be_visible()
            expect(conflict.get_by_text("conflict", exact=True)).to_be_visible()
            expect(conflict.get_by_text("120 min", exact=True)).to_be_visible()
            expect(unknown.get_by_text("Unknown min", exact=True)).to_be_visible()
            expect(unknown.get_by_text("not comparable", exact=True)).to_be_visible()
            expect(unknown.get_by_text("unsupported physical units or value", exact=True)).to_be_visible()
            expect(table.get_by_text("Same source work and edition", exact=True)).to_be_visible()
            equivalent.get_by_text("Show all wording", exact=True).click()
            expect(equivalent.get_by_text("FULL-WORDING-END", exact=False)).to_be_visible()
            equivalent.get_by_role("button", name="Expand row", exact=True).click()
            drawer.get_by_text("Complete observations, source citations, alternatives and legend", exact=True).click()
            complete = drawer.locator("pre.json-evidence").filter(has_text="comparison-citation-1")
            expect(complete).to_contain_text("FULL-WORDING-END")
            expect(complete).to_contain_text("one and a half hours")
            expect(complete).to_contain_text("Publisher estimate retained")
            assert len(fixture.mutations) == before_comparison
            results.append("strict source comparison shows physical equivalence, conflicts and unknown values with full citations and wording")

            drawer.get_by_role("button", name="Load more source comparisons", exact=True).click()
            expect(table.locator(".ant-table-row")).to_have_count(12)
            expect(drawer.get_by_role("button", name="Load more source comparisons", exact=True)).to_have_count(0)
            expect(table.locator(".ant-table-row").filter(has_text="Comparison guidebook 12.pdf").get_by_text("stale review dependencies", exact=True)).to_be_visible()
            keys = table.locator(".ant-table-row").evaluate_all("rows => rows.map(row => row.dataset.rowKey)")
            assert len(set(keys)) == 12
            comparison_requests = [r for r in fixture.requests if r["path"].endswith("/comparisons")]
            assert len(comparison_requests) == 2
            continued = parse_qs(comparison_requests[-1]["query"])
            assert continued["expectedRevision"] == ["1"] and continued["afterObservationId"] == ["comparison-10"] and continued["generationSha256"] == [DIGEST]
            assert fixture.subjects[OBS_COMPARE] == original_comparison and len(fixture.mutations) == before_comparison
            capture(page, output / "reviewer-place-comparison.png", screenshot_retries)
            results.append("source comparison pagination binds the exact revision and generation without changing observations or stamps")

            drawer.get_by_role("textbox", name="Exact source wording", exact=True).fill("Unsaved source correction")
            expect(compare_button).to_be_disabled()
            expect(table).to_have_count(0)
            drawer.get_by_role("button", name="Discard unsaved edits", exact=True).click()
            expect(compare_button).to_be_enabled()
            fixture.stale_comparison_once = True
            compare_button.click()
            expect(drawer.get_by_text("Source review evidence changed; restart the comparison", exact=True)).to_be_visible()
            expect(table).to_have_count(0)
            fixture.wrong_comparison_revision_once = True
            compare_button.click()
            expect(drawer.get_by_text("Comparison belongs to a different source revision; reload the current evidence.", exact=True)).to_be_visible()
            expect(table).to_have_count(0)
            assert fixture.subjects[OBS_COMPARE] == original_comparison and len(fixture.mutations) == before_comparison
            close_drawer(page)
            results.append("unsaved edits disable comparison and a stale generation clears previously displayed results")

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

            choose(page, "Evidence review kind", "Place observations")
            page.get_by_role("button", name="Synthetic visual rock observation", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            before_visual = len(fixture.mutations)
            original_visual_payload = copy.deepcopy(fixture.subjects[OBS_VISUAL]["payload"])
            expect(drawer.get_by_text("Current Asset Stamp required", exact=True)).to_be_visible()
            drawer.get_by_role("tab", name="Final Stamp", exact=True).click()
            drawer.get_by_role("checkbox", name="I checked this revision against its source evidence.", exact=True).check()
            expect(drawer.get_by_role("button", name="Final Stamp", exact=True)).to_be_disabled()
            assert len(fixture.mutations) == before_visual
            drawer.get_by_role("tab", name="Interpretation", exact=True).click()
            drawer.get_by_role("button", name="Choose Asset Stamp for image 1", exact=True).click()
            choose(page, "Asset Stamp for visual image 1", "Synthetic verified OCR crop · revision 1 · 00000000")
            expect(drawer.get_by_text("Asset Stamp · revision 1", exact=True)).to_be_visible()
            assert len(fixture.mutations) == before_visual
            drawer.get_by_role("textbox", name="Evidence revision reason").fill("Bind exact synthetic source raster approval")
            drawer.get_by_role("button", name="Save evidence revision", exact=True).click()
            expect(drawer.get_by_text("Revision 2", exact=True)).to_be_visible()
            assert fixture.subjects[OBS_VISUAL]["payload"] == original_visual_payload
            assert fixture.subjects[OBS_VISUAL]["dependencies"] == [dict(subjectId=ASSET_SUBJECT, revision=1, stampId=ASSET_STAMP)]
            assert len(fixture.mutations) == before_visual + 1
            results.append("visual evidence blocks approval until the reviewer explicitly binds and saves the exact Asset Stamp without changing source facts")
            close_drawer(page)
            original_asset = copy.deepcopy(fixture.subjects[ASSET_SUBJECT])
            fixture.subjects[ASSET_SUBJECT]["stamp"].update(id=ident(972), decision="return")
            fixture.subjects[OBS_VISUAL].update(stale=True, staleReasons=["dependency_stamp:" + ASSET_SUBJECT])
            page.get_by_role("button", name="Synthetic visual rock observation", exact=True).click()
            drawer = page.locator(".ant-drawer:visible")
            expect(drawer.get_by_text("Current Asset Stamp required", exact=True)).to_be_visible()
            expect(drawer.get_by_text("This evidence needs a fresh review", exact=True)).to_be_visible()
            drawer.get_by_role("tab", name="Final Stamp", exact=True).click()
            drawer.get_by_role("checkbox", name="I checked this revision against its source evidence.", exact=True).check()
            expect(drawer.get_by_role("button", name="Final Stamp", exact=True)).to_be_disabled()
            assert fixture.subjects[OBS_VISUAL]["dependencies"] == [dict(subjectId=ASSET_SUBJECT, revision=1, stampId=ASSET_STAMP)]
            assert len(fixture.mutations) == before_visual + 1
            close_drawer(page)
            fixture.subjects[ASSET_SUBJECT] = original_asset
            results.append("returned source Asset Stamps remain stale without silently replacing the interpretation dependency")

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
            built_assets = {str(file.relative_to(dist)): hashlib.sha256(file.read_bytes()).hexdigest() for file in sorted(dist.rglob("*")) if file.is_file()}
            (output / "reviewer-browser-report.json").write_text(json.dumps(dict(results=results, pageErrors=errors, screenshotRetries=screenshot_retries, unexpected=fixture.unexpected, requests=fixture.requests, mutations=fixture.mutations,
                syntheticEvidence=True, fixtureSha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), builtAssets=built_assets, elapsedSeconds=round(time.monotonic() - started, 2), browserVersion=browser.version), indent=2))
            browser.close()
    print(json.dumps(dict(passed=len(results), results=results)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, default=Path("apps/web/dist"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    run(args.dist, args.output)

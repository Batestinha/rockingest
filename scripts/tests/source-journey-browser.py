#!/usr/bin/env python3
"""Exercise the built source journey using isolated, synthetic API responses."""
import argparse
import os
import copy
import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

spec = importlib.util.spec_from_file_location("reviewer_fixture", Path(__file__).with_name("reviewer-browser.py"))
fixture_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture_module)
DOC, DOC2, PAGE, USER, NOW = (getattr(fixture_module, key) for key in ("DOC", "DOC2", "PAGE", "USER", "NOW"))
PROPOSAL, PROPOSAL2 = fixture_module.ident(950), fixture_module.ident(951)


def proposal(pid, document_id, name):
    candidate_id = fixture_module.ident(960 if document_id == DOC else 961)
    citation = dict(sourceDocumentId=document_id, sourcePageId=PAGE, pageNumber=1, sourceText=name, confidence=1)
    return dict(id=pid, candidateId=candidate_id, status="proposed", requestedDecision="approved", appliedDecision=None,
        proposedDecision=dict(candidateId=candidate_id, decision="approved"), editedPayload=None, rationale="The source names this area.",
        checkedCitations=True, riskClass="low", requiresHuman=True, confidence=1, safetyReport={}, reviewerName="Codex reviewer",
        refusalAction=None, refusalPrompt=None, createdAt=NOW, finalizedAt=None, submissionReceipt=None,
        candidate=dict(id=candidate_id, sourceDocumentId=document_id, sourcePageId=PAGE, entityType="area", displayName=name,
            rawPayload=dict(entityType="area", name=dict(value=name, citation=citation)), normalizedPayload={}, sourceCitations=[citation],
            confidence=1, reviewState="pending", sourceDocument=dict(id=document_id, originalFilename=f"{name}.pdf", mediaType="application/pdf", status="processed"),
            sourcePage=dict(id=PAGE, pageNumber=1, imageUrl=f"/api/workspace/v1/source-pages/{PAGE}/image", textPreview=name, artifact={})))


class JourneyFixture(fixture_module.Fixture):
    def __init__(self, dist):
        super().__init__(dist)
        self.proposals = [proposal(PROPOSAL, DOC, "First area"), proposal(PROPOSAL2, DOC2, "Second area")]
        self.grants = {"review", "operate", "submit", "configure"}
        self.submission_fails = True
        self.workflow_action = "final_stamp"
        self.latest_document = DOC
        self.page_count = 0
        self.run_error = None

    def workflow(self, document_id, selected_document=None):
        current = next(item for item in self.proposals if item["candidate"]["sourceDocumentId"] == document_id)
        stamped = current["status"] == "applied"
        submitted = current["submissionReceipt"] is not None
        return dict(sourceId=document_id, documentId=selected_document or (self.latest_document if document_id == DOC else document_id), latestDocumentId=self.latest_document if document_id == DOC else document_id, sourceKind="file", displayName=current["candidate"]["sourceDocument"]["originalFilename"], sourceUrl=None,
            phases=dict(capture="complete", parse="complete", codex="complete", humanReview="complete" if stamped else "awaiting_action", submission="complete" if submitted else "awaiting_action" if stamped else "not_started"),
            counts=dict(pages=self.page_count, candidates=1, codexQueued=0, codexRunning=0, awaitingFinalStamp=0 if stamped else 1, finalStamped=1 if stamped else 0, submissions=1 if submitted else 0),
            currentActivity="complete" if submitted else "ready_to_submit" if stamped else "awaiting_final_stamp", errorCode=None,
            nextAction="inspect_receipt" if submitted else "map_and_submit" if stamped else self.workflow_action, active=False, pollAfterMs=30000,
            timestamps=dict(createdAt=NOW, updatedAt=NOW, lastActivityAt=NOW, nextScheduledAt=None))

    def route(self, route):
        request = route.request
        url = urlparse(request.url)
        path, query = url.path, parse_qs(url.query)
        reply, status = None, 200
        if path.endswith("-authorization"):
            name = path.rsplit("/", 1)[-1].replace("-authorization", "")
            permission = dict(operation="operate", submission="submit", configuration="configure").get(name, name)
            if permission not in self.grants:
                route.fulfill(status=403, content_type="application/json", body=json.dumps(dict(error="not_authorized")))
                return
        if path.endswith("/workflow-status"):
            values = [self.workflow(document_id, query.get("documentId", [None])[0]) for document_id in (DOC, DOC2)]
            if query.get("sourceId"):
                values = [item for item in values if item["sourceId"] == query["sourceId"][0]]
            reply = dict(sources=values, active=False, pagination=dict(limit=int(query.get("limit", [20])[0]), offset=0, total=len(values)), pollAfterMs=30000)
        elif path.endswith("/review/proposals"):
            values = self.proposals
            if query.get("sourceId"):
                values = [item for item in values if item["candidate"]["sourceDocumentId"] == query["sourceId"][0]]
            if query.get("sourceDocumentId"):
                values = [item for item in values if item["candidate"]["sourceDocumentId"] == query["sourceDocumentId"][0]]
            if query.get("q"):
                values = [item for item in values if item["id"] == query["q"][0]]
            if query.get("status", ["all"])[0] != "all":
                values = [item for item in values if item["status"] == query["status"][0]]
            reply = dict(proposals=values, pagination=dict(limit=int(query["limit"][0]), offset=0, total=len(values)))
        elif path.endswith("/final-stamp"):
            assert request.post_data_json == dict(action="approve")
            assert request.headers.get("x-topomare-csrf") == "browser-fixture"
            current = next(item for item in self.proposals if item["id"] == path.split("/")[-2])
            current.update(status="applied", appliedDecision="approved", finalizedAt=NOW)
            reply = dict(proposalId=current["id"], action="approve", result=dict(status="applied", appliedDecision="approved", decisionId=fixture_module.ident(970)))
        elif path.endswith("/submit"):
            assert request.post_data_json == dict(selection=dict(visibility="MEMBERS"))
            if self.submission_fails:
                status, reply = 503, dict(error="catalog_unavailable", message="Synthetic Catalog unavailable. Retry preserves the sealed proposal.")
                self.submission_fails = False
            else:
                current = next(item for item in self.proposals if item["id"] == path.split("/")[-2])
                replayed = current["submissionReceipt"] is not None
                current["submissionReceipt"] = dict(snapshotId=fixture_module.ident(971), centralProposalId=fixture_module.ident(972), centralState="SUBMITTED",
                    envelopeSha256="a" * 64, centralPayloadSha256="a" * 64, centralCreated=True, submittedAt=NOW)
                reply = dict(snapshotId=fixture_module.ident(971), centralProposalId=fixture_module.ident(972), centralState="SUBMITTED", envelopeSha256="a" * 64, replayed=replayed)
        elif path.endswith("/pages"):
            offset, limit = int(query.get("offset", [0])[0]), int(query.get("limit", [20])[0])
            run_id = fixture_module.ident(980)
            pages = [dict(id=fixture_module.ident(2000 + number), sourceDocumentId=DOC, ingestionRunId=run_id, pageNumber=number,
                imageUrl=None, textPreview=f"Evidence on page {number}", artifact={}, renderedTables=[], createdAt=NOW)
                for number in range(offset + 1, min(offset + limit, self.page_count) + 1)]
            reply = dict(ingestionRun=dict(id=run_id, status="failed" if self.run_error else "completed", createdAt=NOW, errorMessage=self.run_error),
                pages=pages, pagination=dict(limit=limit, offset=offset, total=self.page_count))
        if reply is None:
            return super().route(route)
        self.requests.append(dict(method=request.method, path=path, query=url.query))
        route.fulfill(status=status, content_type="application/json", body=json.dumps(reply))


def run(dist, output):
    fixture = JourneyFixture(dist)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'),headless=True, args=["--disable-dev-shm-usage", "--disable-gpu", "--renderer-process-limit=2"])
        context = browser.new_context(viewport=dict(width=1440, height=1000), service_workers="block")
        context.add_cookies([dict(name="__Host-topomare-csrf", value="browser-fixture", url="https://review.test/", secure=True, sameSite="Strict")])
        context.route("**/*", fixture.route)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(15000)
        try:
            page.goto(f"https://review.test/?view=source&source={DOC}&stage=stamp&item={PROPOSAL}&legacy=1")
            expect(page.get_by_role("heading", name="First area", exact=True)).to_be_visible()
            expect(page.get_by_role("heading", name="Second area", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Apply approved final stamp", exact=True).click()
            page.get_by_role("dialog").get_by_role("button", name="Apply approved final stamp", exact=True).click()
            expect(page).to_have_url(f"https://review.test/?view=source&source={DOC}&stage=submit&item={PROPOSAL}&document={DOC}&legacy=1")
            expect(page.get_by_text("Catalog mapping and submission", exact=True)).to_be_visible()
            page.reload()
            expect(page.get_by_text("Catalog mapping and submission", exact=True)).to_be_visible()
            fixture_module.choose(page, "Catalog visibility", "Private")
            fixture.latest_document = fixture_module.ident(981)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_text("A newer capture is available", exact=True)).to_be_visible()
            expect(page.locator(".ant-select-selection-item").filter(has_text="Private")).to_be_visible()
            fixture_module.choose(page, "Catalog visibility", "Members")
            page.get_by_role("button", name="Submit immutable proposal", exact=True).click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_role("button", name="Submit proposal", exact=True).click()
            expect(page.get_by_text("Synthetic Catalog unavailable. Retry preserves the sealed proposal.", exact=True)).to_be_visible()
            dialog.get_by_role("button", name="Submit proposal", exact=True).click()
            expect(dialog).not_to_be_visible()
            expect(page.get_by_text("Immutable Catalog submission receipt", exact=True)).to_be_visible()
            page.reload()
            expect(page.get_by_text("Immutable Catalog submission receipt", exact=True)).to_be_visible()
            fixture.latest_document = fixture_module.ident(981)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_text("A newer capture is available", exact=True)).to_be_visible()
            expect(page.get_by_text("Immutable Catalog submission receipt", exact=True)).to_be_visible()
            page.reload()
            expect(page.get_by_text("Immutable Catalog submission receipt", exact=True)).to_be_visible()
            page.get_by_text("Codex review", exact=True).first.click()
            expect(page).to_have_url(f"https://review.test/?view=source&source={DOC}&stage=codex&document={DOC}&legacy=1")
            page.go_back()
            expect(page.get_by_text("Immutable Catalog submission receipt", exact=True)).to_be_visible()
            page.go_forward()
            expect(page.get_by_text("Codex review is required", exact=True)).to_be_visible()
            page.screenshot(path=str(output / "source-journey.png"), full_page=True)

            # A foreign proposal ID in a source URL must never display another source's facts.
            page.goto(f"https://review.test/?view=source&source={DOC2}&stage=stamp&item={PROPOSAL}&legacy=1")
            expect(page.get_by_role("heading", name="First area", exact=True)).to_have_count(0)
            expect(page.get_by_text("No Codex proposals match this filter.", exact=False)).to_be_visible()
            page.get_by_role("button", name="Show all proposals for this source", exact=True).click()
            expect(page.get_by_role("heading", name="Second area", exact=True)).to_be_visible()
            page.get_by_role("button", name="Inspect Second area", exact=True).click()
            expect(page).to_have_url(f"https://review.test/?view=source&source={DOC2}&stage=stamp&item={PROPOSAL2}&document={DOC2}&legacy=1")
            page.go_back()
            expect(page.get_by_label("Search review proposals", exact=True)).to_have_value("")
            expect(page.get_by_role("button", name="Show all proposals for this source", exact=True)).to_have_count(0)

            fixture.latest_document = DOC
            page.goto(f"https://review.test/?view=source&source={DOC}&stage=intake&legacy=1")
            expect(page.get_by_text("Pages appear as extraction progresses.", exact=True)).to_be_visible()
            fixture.page_count = 201
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_text("Page 1", exact=True)).to_be_visible()
            page.locator(".ant-pagination-item-11").click()
            expect(page.get_by_text("Page 201", exact=True)).to_be_visible()
            fixture.run_error = "Synthetic parser could not read its qualified layout model"
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.get_by_text(fixture.run_error, exact=True)).to_be_visible()

            # Polling a new URL snapshot must preserve an open evidence draft.
            page.goto(f"https://review.test/?view=source&source={DOC}&stage=evidence&subject={fixture_module.TOPO}&document={DOC}&legacy=1")
            drawer = page.locator(".ant-drawer:visible")
            drawer.get_by_role("textbox", name="Observed feature label").fill("Retain my source review draft")
            fixture.latest_document = fixture_module.ident(981)
            page.wait_for_timeout(31000)
            expect(page.get_by_text("A newer capture is available", exact=True)).to_be_visible()
            expect(drawer.get_by_role("textbox", name="Observed feature label")).to_have_value("Retain my source review draft")
            drawer.get_by_role("button", name="Discard unsaved edits", exact=True).click()
            page.reload()
            expect(page.locator(".ant-drawer:visible").get_by_role("textbox", name="Observed feature label")).to_have_value("10")

            # Independent grants: reviewing a source never requires operational authority.
            fixture.grants = {"review"}
            page.goto(f"https://review.test/?view=source&source={DOC2}&stage=stamp&legacy=1")
            expect(page.get_by_role("heading", name="Second area", exact=True)).to_be_visible()
            assert any(item["path"].endswith("/review/workflow-status") for item in fixture.requests)
            expect(page.get_by_role("button", name="Operations", exact=True)).to_have_count(0)
            assert not fixture.unexpected, fixture.unexpected
            assert not errors, errors
        except Exception:
            page.screenshot(path=str(output / "source-journey-failure.png"), full_page=True)
            (output / "source-journey-failure.html").write_text(page.content())
            raise
        finally:
            (output / "source-journey-report.json").write_text(json.dumps(dict(pageErrors=errors, unexpected=fixture.unexpected, requests=fixture.requests, syntheticEvidence=True), indent=2))
            browser.close()
    print("Source journey passed: source isolation, Final Stamp handoff, submission retry, persistent receipt, refresh/back/forward, review-only access")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    run(args.dist, args.output)

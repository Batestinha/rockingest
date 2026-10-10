from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from climbing_web_capture.capture import CaptureFailure, CaptureYield, CaptureLimits, WebCaptureEngine
from climbing_web_capture.config import WebCaptureConfig
from climbing_web_capture.models import CheckJob, PreviousPage
from climbing_web_capture.storage import ContentAddressedStore, canonical_json_bytes


FIXTURES = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)


class FixtureSite:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.root_variant = "index.html"
        self.deny_cdn_robots = False
        self.root_redirect_to_asset = False
        self.root_redirect_to_page_host = False
        self.root_redirect_to_www = False
        self.cross_origin_next = False
        self.deny_pages_robots = False
        self.repeat_asset_on_second_page = False
        self.wix_bad_rendition = False
        self.wix_second_rendition = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        path = urlsplit(str(request.url)).path
        if host == "pages.example" and path == "/robots.txt":
            policy = b"User-agent: *\nDisallow: /\n" if self.deny_pages_robots else b"User-agent: *\nAllow: /\n"
            return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=policy)
        if host == "pages.example" and path in {"/page/2", "/page/3"}:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=f"<main><h1>Cross-origin {path}</h1></main>".encode(),
            )
        if host == "cdn.example" and path == "/robots.txt":
            if self.deny_cdn_robots:
                return httpx.Response(403, headers={"Content-Type": "text/plain"}, content=b"forbidden")
            return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"User-agent: *\nAllow: /\n")
        if host == "cdn.example" and path == "/topo-external.jpg":
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"external-topo-v1")
        if host == "static.wixstatic.com" and path == "/robots.txt":
            return httpx.Response(403, headers={"Content-Type": "text/plain"}, content=b"Forbidden")
        if host == "static.wixstatic.com" and path == "/media/demo~mv2.jpg/v1/fit/w_100/demo.jpg":
            return httpx.Response(400, headers={"Content-Type": "text/plain"}, content=b"bad rendition")
        if host == "static.wixstatic.com" and path == "/media/demo~mv2.jpg/v1/fit/w_200/demo.jpg":
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"usable Wix rendition")
        if host == "static.wixstatic.com" and path == "/media/demo~mv2.jpg":
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"original Wix media evidence")
        if host == "cdn.example" and path == "/redirected-page":
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"<main>Asset host page</main>")
        if host == "guide.example" and path == "/" and self.root_redirect_to_asset:
            return httpx.Response(302, headers={"Location": "https://cdn.example/redirected-page"})
        if host == "guide.example" and path == "/" and self.root_redirect_to_page_host:
            return httpx.Response(302, headers={"Location": "https://pages.example/page/2"})
        if host == "guide.example" and path == "/" and self.root_redirect_to_www:
            return httpx.Response(301, headers={"Location": "https://www.guide.example/"})
        if host == "guide.example" and path == "/" and self.cross_origin_next:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=(
                    b"<html><head>"
                    b'<link rel="next" href="https://pages.example/page/2">'
                    b'<link rel="next" href="https://pages.example/page/3">'
                    b"</head><body><main><h1>Root sector</h1></main></body></html>"
                ),
            )
        fixtures = {
            "/robots.txt": ("robots.txt", "text/plain; charset=utf-8", None),
            "/sitemap.xml": ("sitemap.xml", "application/xml", None),
            "/pages.xml": ("pages.xml", "application/xml", None),
            "/": (self.root_variant, "text/html; charset=utf-8", '"root-v1"'),
            "/page/2": ("page2.html", "text/html; charset=utf-8", '"page2-v1"'),
        }
        if path == "/topo.jpg":
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"topo-image-v1")
        if path == "/history.pdf":
            return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF fixture")
        if path == "/page/2" and self.repeat_asset_on_second_page:
            return httpx.Response(200, headers={"Content-Type": "text/html"},
                                  content=b'<main><h1>More routes</h1><img src="/topo.jpg"></main>')
        if path == "/" and self.wix_bad_rendition:
            second = (b'<img src="https://static.wixstatic.com/media/demo~mv2.jpg/v1/fit/w_200/demo.jpg">'
                      if self.wix_second_rendition else b"")
            return httpx.Response(200, headers={"Content-Type": "text/html"},
                                  content=b'<main><h1>Wix topo</h1><img src="https://static.wixstatic.com/media/demo~mv2.jpg/v1/fit/w_100/demo.jpg">'+second+b'</main>')
        if path not in fixtures:
            return httpx.Response(404, headers={"Content-Type": "text/plain"}, content=b"missing")
        filename, content_type, etag = fixtures[path]
        if etag and request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        headers = {"Content-Type": content_type}
        if etag:
            headers["ETag"] = etag
        return httpx.Response(200, headers=headers, content=(FIXTURES / filename).read_bytes())


def previous_pages_from(result: object) -> list[PreviousPage]:
    pages = []
    for index, page in enumerate(result.pages, start=1):
        pages.append(
            PreviousPage(
                page_version_id=f"page-version-{index}",
                requested_url=page.requested_url,
                normalized_url=page.normalized_url,
                final_url=page.final_url,
                canonical_url=page.canonical_url,
                title=page.title,
                media_type=page.media_type,
                http_status=page.http_status,
                content_sha256=page.raw_sha256,
                content_storage_path=page.raw_storage_path,
                semantic_sha256_value=page.semantic_sha256,
                relevant_asset_sha256s=page.relevant_asset_sha256s,
                change_fingerprint_sha256=page.change_fingerprint_sha256,
                response_headers=page.response_headers,
                capture_metadata={
                    "semanticSha256": page.semantic_sha256,
                    "normalizedHtmlStoragePath": str(page.normalized_storage_path),
                    "safetySensitive": page.safety_sensitive,
                },
                safety_sensitive=page.safety_sensitive,
            )
        )
    return pages


class CaptureTests(unittest.TestCase):
    def checkpoint_engine(self,progress,clock):
        return WebCaptureEngine(config=replace(self.config,work_quantum_seconds=120),
            store=ContentAddressedStore(self.storage_dir),client_factory=lambda _policy:self.client,
            resolver=lambda _host,_port:['93.184.216.34'],now=lambda:FIXED_NOW,sleeper=lambda _seconds:None,
            monotonic=clock,checkpoint_load=lambda _job:progress.get('value'),
            checkpoint_save=lambda _job,value:progress.update(value=value))

    def test_checkpoint_continues_after_restart_without_recapturing_completed_pages(self):
        progress={};times=iter([0.0,61.0])
        with self.assertRaises(CaptureYield):self.checkpoint_engine(progress,lambda:next(times)).capture(self.job,[])
        first=progress['value']['pages'][0]
        self.assertEqual(first['normalized_url'],'https://guide.example/')
        self.site.requests.clear()
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual([p.normalized_url for p in result.pages],['https://guide.example/','https://guide.example/page/2'])
        self.assertEqual(result.pages[0].screenshot_sha256,first['screenshot_sha256'])
        self.assertFalse(any(str(request.url)=='https://guide.example/' for request in self.site.requests))

    def test_transient_http_failure_remains_in_frontier_and_recovers_without_recapturing_good_pages(self):
        unavailable=True
        def site(request):
            if unavailable and request.url.path=='/page/2':
                self.site.requests.append(request)
                return httpx.Response(503,headers={'Content-Type':'text/plain'},content=b'temporary upstream failure')
            return self.site(request)
        self.client.close()
        self.client=httpx.Client(transport=httpx.MockTransport(site),follow_redirects=False)
        progress={}
        with self.assertRaises(CaptureYield) as interrupted:
            self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(interrupted.exception.retry_seconds,60)
        self.assertEqual(interrupted.exception.classification,'working')
        self.assertIn('https://guide.example/page/2',progress['value']['queue'])
        self.assertNotIn('https://guide.example/page/2',progress['value']['visited'])
        self.assertEqual(len(progress['value']['pages']),1)
        unavailable=False
        self.site.requests.clear()
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(result.status,'completed')
        self.assertEqual(len(result.pages),2)
        self.assertFalse(any(request.url.path=='/' for request in self.site.requests))

    def test_failed_sitemap_cannot_seal_and_newly_discovered_pages_join_saved_frontier(self):
        unavailable=True
        def site(request):
            if request.url.path=='/pages.xml':
                if unavailable:
                    return httpx.Response(503,content=b'temporary discovery outage')
                return httpx.Response(200,headers={'Content-Type':'application/xml'},content=b'<urlset><url><loc>https://guide.example/only-in-sitemap</loc></url></urlset>')
            if request.url.path=='/only-in-sitemap':
                return httpx.Response(200,headers={'Content-Type':'text/html'},content=b'<main><h1>Climbing sector</h1></main>')
            return self.site(request)
        self.client.close()
        self.client=httpx.Client(transport=httpx.MockTransport(site),follow_redirects=False)
        progress={}
        with self.assertRaises(CaptureYield) as interrupted:
            self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(interrupted.exception.classification,'working')
        self.assertEqual(len(progress['value']['pages']),2)
        unavailable=False
        self.site.requests.clear()
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(result.status,'completed')
        self.assertEqual(len(result.pages),3)
        self.assertIn('https://guide.example/only-in-sitemap',[p.normalized_url for p in result.pages])
        self.assertFalse(any(request.url.path=='/' for request in self.site.requests))

    def test_rendering_failure_is_defective_retry_work_and_cannot_seal_discovery(self):
        from unittest.mock import patch
        from climbing_web_capture.visual_evidence import render
        def render_page(page,store):
            if page.normalized_url.endswith('/page/2'):
                raise ValueError('injected layout failure')
            return render(page,store)
        progress={}
        with patch('climbing_web_capture.visual_evidence.render',side_effect=render_page):
            with self.assertRaises(CaptureYield) as interrupted:
                self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(interrupted.exception.classification,'defective')
        self.assertEqual(progress['value']['queue'],['https://guide.example/page/2'])
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertEqual(result.status,'completed')
        self.assertEqual(len(result.pages),2)

    def test_corrupt_checkpoint_is_recaptured_without_accepting_substituted_evidence(self):
        progress={};times=iter([0.0,61.0])
        with self.assertRaises(CaptureYield):self.checkpoint_engine(progress,lambda:next(times)).capture(self.job,[])
        corrupt=progress['value']['pages'][0];corrupt['raw_sha256']='0'*64
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertNotEqual(result.pages[0].raw_sha256,corrupt['raw_sha256'])
        self.assertEqual(len(result.pages),2)

    def test_restart_reuses_verified_assets_on_subsequent_pages(self):
        self.site.repeat_asset_on_second_page = True
        progress={};times=iter([0.0,61.0])
        with self.assertRaises(CaptureYield):
            self.checkpoint_engine(progress,lambda:next(times)).capture(self.job,[])
        self.site.requests.clear()
        result=self.checkpoint_engine(progress,lambda:0.0).capture(self.job,[])
        self.assertFalse(any(urlsplit(str(request.url)).path == '/topo.jpg' for request in self.site.requests))
        self.assertIn(result.pages[1].relevant_assets[0].sha256,result.pages[0].relevant_asset_sha256s)

    def test_section_scope_keeps_neighboring_sitemap_pages_outside_review(self):
        job=replace(self.job,start_url='https://guide.example/page/2',normalized_url='https://guide.example/page/2',
                    crawl_config={'scope':'section','captureAssets':False})
        result=self.engine.capture(job,[])
        self.assertEqual([p.normalized_url for p in result.pages],['https://guide.example/page/2'])
        self.assertFalse(any(str(request.url)=='https://guide.example/' for request in self.site.requests))

    def test_default_limits_cover_large_guides_and_respect_worker_overrides(self) -> None:
        config = WebCaptureConfig(database_url="postgresql://unused", storage_dir=Path("/unused"))
        limits = CaptureLimits.from_job(config, {})
        self.assertEqual(limits.max_pages, 500)
        self.assertEqual(limits.max_response_bytes, 8 * 1024 * 1024)
        self.assertEqual(limits.max_assets_per_page, 128)
        self.assertEqual(limits.max_asset_bytes, 128 * 1024 * 1024)
        self.assertEqual(limits.max_total_bytes, 2 * 1024 * 1024 * 1024)
        self.assertEqual(limits.max_total_asset_bytes, 1920 * 1024 * 1024)
        self.assertFalse(limits.allow_unavailable_asset_robots)
        bounded = CaptureLimits.from_job(replace(config, max_pages=100, max_response_bytes=1024 * 1024,
            max_total_bytes=32 * 1024 * 1024), {"maxPages":5000,"maxAssetBytes":134217728,"maxTotalBytes":2147483648})
        self.assertEqual(bounded.max_pages, 100)
        self.assertEqual(bounded.max_asset_bytes, 1024 * 1024)
        self.assertEqual(bounded.max_total_bytes, 32 * 1024 * 1024)
        self.assertEqual(bounded.max_total_asset_bytes, 32 * 1024 * 1024)

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self.temporary.name)
        self.site = FixtureSite()
        self.client = httpx.Client(transport=httpx.MockTransport(self.site), follow_redirects=False)
        self.config = WebCaptureConfig(
            database_url="postgresql://unused",
            storage_dir=self.storage_dir,
            minimum_request_interval_seconds=0,
            max_pages=20,
            max_sitemaps=5,
            max_sitemap_depth=2,
            max_response_bytes=1024 * 1024,
            max_total_bytes=8 * 1024 * 1024,
        )
        self.engine = WebCaptureEngine(
            config=self.config,
            store=ContentAddressedStore(self.storage_dir),
            client_factory=lambda _policy: self.client,
            resolver=lambda _host, _port: ["93.184.216.34"],
            now=lambda: FIXED_NOW,
            sleeper=lambda _seconds: None,
        )
        self.job = CheckJob(
            check_id="11111111-1111-1111-1111-111111111111",
            source_id="22222222-2222-2222-2222-222222222222",
            display_name="Fixture Guide",
            start_url="https://guide.example/",
            normalized_url="https://guide.example/",
            trigger_kind="manual",
            crawl_config={"captureAssets": True},
            source_rights="personal_use",
            check_interval_minutes=1440,
        )

    def tearDown(self) -> None:
        self.client.close()
        self.temporary.cleanup()

    def test_captures_sitemap_rel_next_assets_and_immutable_archive(self) -> None:
        result = self.engine.capture(self.job, [])

        self.assertTrue(result.changed)
        self.assertEqual(result.status, "completed")
        self.assertTrue(any("Referenced asset host is not explicitly allowed" in warning
                            for warning in result.warnings))
        self.assertEqual([page.normalized_url for page in result.pages], [
            "https://guide.example/",
            "https://guide.example/page/2",
        ])
        self.assertTrue(all(change["changeType"] == "added" for change in result.changes))
        self.assertTrue(all(change["safetySensitive"] for change in result.changes))
        self.assertEqual(len(result.pages[0].relevant_assets), 2)
        self.assertNotIn("/private/operator", [urlsplit(str(request.url)).path for request in self.site.requests])

        evidence_payload = {
            "schemaVersion": "web-capture-evidence-v1",
            "sourceUrl": "https://guide.example/",
            "pages": sorted(
                [
                    {
                        "normalizedHtmlSha256": page.normalized_sha256,
                        "rawHtmlSha256": page.raw_sha256,
                        "url": page.normalized_url,
                    }
                    for page in result.pages
                ],
                key=lambda item: item["url"],
            ),
        }
        self.assertEqual(
            result.snapshot_sha256,
            hashlib.sha256(canonical_json_bytes(evidence_payload)).hexdigest(),
        )
        self.assertIsNotNone(result.archive_storage_path)
        self.assertEqual(
            hashlib.sha256(result.archive_storage_path.read_bytes()).hexdigest(),
            result.archive_sha256,
        )
        with zipfile.ZipFile(result.archive_storage_path) as archive:
            names = set(archive.namelist())
            self.assertIn("manifest.json", names)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["schemaVersion"], "web-capture-v1")
            self.assertEqual(manifest["snapshotSha256"], result.snapshot_sha256)
            for page in manifest["pages"]:
                self.assertIn(page["rawHtml"]["storagePath"], names)
                self.assertIn(page["normalizedHtml"]["storagePath"], names)

    def test_conditional_304_and_volatile_raw_html_do_not_create_changes(self) -> None:
        first = self.engine.capture(self.job, [])
        previous = previous_pages_from(first)

        second = self.engine.capture(self.job, previous)
        self.assertFalse(second.changed)
        self.assertIsNotNone(second.manifest_storage_path)
        self.assertTrue(second.manifest_storage_path.is_file())
        self.assertIsNone(second.archive_sha256)
        self.assertIsNone(second.archive_storage_path)
        manifest = json.loads(second.manifest_storage_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["snapshotSha256"], second.snapshot_sha256)
        for page in manifest["pages"]:
            self.assertTrue((self.storage_dir / "web-capture" / page["rawHtml"]["storagePath"]).is_file())
            self.assertTrue(
                (self.storage_dir / "web-capture" / page["normalizedHtml"]["storagePath"]).is_file()
            )
        page_requests = [
            request
            for request in self.site.requests
            if urlsplit(str(request.url)).path in {"/", "/page/2"}
        ]
        self.assertTrue(any(request.headers.get("if-none-match") == '"root-v1"' for request in page_requests))

        self.site.root_variant = "index_semantically_same.html"
        previous[0].response_headers.pop("etag", None)
        third = self.engine.capture(self.job, previous)
        self.assertFalse(third.changed)
        self.assertNotEqual(third.pages[0].raw_sha256, first.pages[0].raw_sha256)
        self.assertEqual(third.pages[0].semantic_sha256, first.pages[0].semantic_sha256)
        self.assertIsNone(third.archive_storage_path)

    def test_purged_snapshot_is_compared_from_retained_fingerprints(self) -> None:
        first = self.engine.capture(self.job, [])
        previous = previous_pages_from(first)
        for page in previous:
            page.content_storage_path.unlink()
        second = self.engine.capture(self.job, previous)
        self.assertFalse(second.changed)
        self.assertEqual([page.semantic_sha256 for page in second.pages],
                         [page.semantic_sha256 for page in first.pages])
        self.assertTrue(all(page.content_storage_path.is_file() for page in previous))

    def test_removed_page_inherits_prior_safety_classification(self) -> None:
        first = self.engine.capture(self.job, [])
        previous = replace(
            previous_pages_from(first)[0],
            normalized_url="https://guide.example/ordinary-page",
            requested_url="https://guide.example/ordinary-page",
            final_url="https://guide.example/ordinary-page",
            canonical_url="https://guide.example/ordinary-page",
            title="Ordinary page",
            safety_sensitive=True,
        )

        changes = self.engine._changes(
            {previous.normalized_url: previous},
            {},
            include_removals=True,
        )

        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["changeType"], "removed")
        self.assertTrue(changes[0]["safetySensitive"])
        self.assertEqual(changes[0]["riskClass"], "high")

    def test_explicit_cross_origin_asset_host_gets_robots_check_and_is_archived(self) -> None:
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "captureAssets": True,
                    "allowedAssetHosts": ["cdn.example"],
                },
            }
        )
        result = self.engine.capture(job, [])

        root_page = result.pages[0]
        self.assertEqual(len(root_page.relevant_assets), 3)
        self.assertIn("cdn.example", {urlsplit(asset.url).hostname for asset in root_page.relevant_assets})
        cdn_paths = [
            urlsplit(str(request.url)).path
            for request in self.site.requests
            if request.url.host == "cdn.example"
        ]
        self.assertEqual(cdn_paths.count("/robots.txt"), 1)
        self.assertIn("/topo-external.jpg", cdn_paths)
        self.assertNotIn("/not-a-page", cdn_paths)
        self.assertTrue(
            any("outside the configured capture scope" in warning for warning in result.warnings),
            result.warnings,
        )
        self.assertTrue(
            any(
                artifact.kind == "asset_robots" and urlsplit(artifact.url).hostname == "cdn.example"
                for artifact in result.discovery_artifacts
            )
        )

    def test_capture_finishes_a_partial_snapshot_at_the_host_time_slice(self) -> None:
        times = iter([0.0, 31.0])
        engine = WebCaptureEngine(
            config=WebCaptureConfig(
                **{**self.config.__dict__, "work_quantum_seconds": 60},
            ),
            store=ContentAddressedStore(self.storage_dir),
            client_factory=lambda _policy: self.client,
            resolver=lambda _host, _port: ["93.184.216.34"],
            now=lambda: FIXED_NOW,
            sleeper=lambda _seconds: None,
            monotonic=lambda: next(times),
        )

        result = engine.capture(self.job, [])

        self.assertEqual(result.status, "partial")
        self.assertEqual([page.normalized_url for page in result.pages], ["https://guide.example/"])
        self.assertTrue(any("Capture time slice reached" in warning for warning in result.warnings))

    def test_page_asset_warnings_are_promoted_to_the_check_summary(self) -> None:
        self.site.deny_cdn_robots = True
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "captureAssets": True,
                    "allowedAssetHosts": ["cdn.example"],
                },
            }
        )

        progress={}
        with self.assertRaises(CaptureYield) as stopped:
            self.checkpoint_engine(progress,lambda:0.0).capture(job,[])
        self.assertEqual(stopped.exception.classification,'external')
        self.assertTrue(any('https://guide.example/' in warning and 'robots-disallowed' in warning
                            for warning in progress['value']['warnings']))
        self.assertIn('https://guide.example/',progress['value']['queue'])
        self.assertNotIn('https://guide.example/',progress['value']['visited'])

    def test_explicit_rfc_unavailable_asset_robots_allows_403(self) -> None:
        self.site.deny_cdn_robots = True
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "captureAssets": True,
                    "allowedAssetHosts": ["cdn.example"],
                    "allowUnavailableAssetRobots": True,
                },
            }
        )
        result = self.engine.capture(job, [])
        self.assertIn(
            "https://cdn.example/topo-external.jpg",
            [asset.url for asset in result.pages[0].relevant_assets],
        )
        self.assertTrue(result.manifest["capture"]["allowUnavailableAssetRobots"])

    def test_repeated_asset_url_is_fetched_once_but_bound_to_both_pages(self) -> None:
        self.site.repeat_asset_on_second_page = True
        result = self.engine.capture(self.job, [])
        self.assertEqual(
            sum(urlsplit(str(request.url)).path == "/topo.jpg" for request in self.site.requests),
            1,
        )
        self.assertIn(
            next(asset.sha256 for asset in result.pages[0].relevant_assets if asset.url.endswith("/topo.jpg")),
            result.pages[1].relevant_asset_sha256s,
        )

    def _capture_fit_variants(self, largest_unavailable=False):
        import io
        from PIL import Image
        png=io.BytesIO();Image.new('RGB',(20,20),'red').save(png,format='PNG')
        base='https://static.wixstatic.com/media/topo.png/v1/fit/'
        urls=[f'{base}w_{size},h_{size},q_90/topo.png' for size in (100,500,1000,2000)]
        requests=[]
        def site(request):
            url=str(request.url);requests.append(url)
            if request.url.host=='static.wixstatic.com' and request.url.path=='/robots.txt':
                return httpx.Response(200,headers={'Content-Type':'text/plain'},content=b'User-agent: *\nAllow: /\n')
            if url in urls:
                if largest_unavailable and url==urls[-1]:return httpx.Response(404)
                size=50000 if url==urls[0] else 700000
                return httpx.Response(200,headers={'Content-Type':'image/png'},content=png.getvalue()+b'\0'*(size-len(png.getvalue())))
            if url=='https://guide.example/':
                html=f'<main><h1>Topo</h1><img src="{urls[0]}" srcset="'+', '.join(f'{u} {i+1}x' for i,u in enumerate(urls))+'"></main>'
                return httpx.Response(200,headers={'Content-Type':'text/html'},content=html.encode())
            return self.site(request)
        with httpx.Client(transport=httpx.MockTransport(site)) as client:
            engine=WebCaptureEngine(config=self.config,store=ContentAddressedStore(self.storage_dir),
                client_factory=lambda _policy:client,resolver=lambda _host,_port:['93.184.216.34'],
                now=lambda:FIXED_NOW,sleeper=lambda _seconds:None)
            job=replace(self.job,crawl_config={'discoveryMode':'single','followNext':False,'captureAssets':True,
                'allowedAssetHosts':['static.wixstatic.com'],'maxTotalBytes':1048576,'maxAssetsPerPage':3 if largest_unavailable else 2})
            return engine.capture(job,[]),requests,urls

    def test_equivalent_srcset_variants_do_not_exhaust_asset_or_byte_limits(self):
        result,requests,urls=self._capture_fit_variants()
        self.assertEqual(result.status,'completed')
        self.assertEqual([url for url in requests if url in urls],[urls[0],urls[-1]])
        self.assertEqual({asset.url for asset in result.pages[0].relevant_assets},{urls[0],urls[-1]})
        self.assertEqual({link['url'] for link in result.pages[0].asset_links},set(urls))

    def test_unavailable_largest_fit_still_fetches_the_next_equivalent_rendition(self):
        result,requests,urls=self._capture_fit_variants(largest_unavailable=True)
        self.assertEqual(result.status,'completed')
        self.assertEqual([url for url in requests if url in urls],[urls[0],urls[-1],urls[-2]])
        self.assertEqual({asset.url for asset in result.pages[0].relevant_assets},{urls[0],urls[-2]})

    def test_explicit_wix_original_fallback_records_both_urls_and_status(self) -> None:
        self.site.wix_bad_rendition = True
        job = CheckJob(**{**self.job.__dict__, "crawl_config": {
            "discoveryMode": "single", "followNext": False, "captureAssets": True,
            "allowedAssetHosts": ["static.wixstatic.com"],
            "allowUnavailableAssetRobots": True, "wixOriginalFallback": True}})
        result = self.engine.capture(job, [])
        self.assertEqual(result.status, "completed")
        asset = result.pages[0].relevant_assets[0]
        self.assertEqual(asset.retrieval_method, "wix_original_media_fallback_v1")
        self.assertEqual(asset.source_status_code, 400)
        self.assertEqual(asset.final_url, "https://static.wixstatic.com/media/demo~mv2.jpg")
        self.assertEqual(result.manifest["pages"][0]["relevantAssets"][0]["url"], asset.url)

    def test_one_usable_wix_rendition_covers_the_same_media_object(self) -> None:
        self.site.wix_bad_rendition = True
        self.site.wix_second_rendition = True
        job = CheckJob(**{**self.job.__dict__, "crawl_config": {
            "discoveryMode": "single", "followNext": False, "captureAssets": True,
            "allowedAssetHosts": ["static.wixstatic.com"], "allowUnavailableAssetRobots": True}})
        result = self.engine.capture(job, [])
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.pages[0].relevant_assets), 1)
        self.assertTrue(any("returned HTTP 400" in warning for warning in result.warnings))

    def test_asset_only_host_cannot_receive_a_page_redirect(self) -> None:
        self.site.root_redirect_to_asset = True
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "discoveryMode": "single",
                    "followNext": False,
                    "captureAssets": False,
                    "allowedAssetHosts": ["cdn.example"],
                },
            }
        )

        with self.assertRaises(CaptureFailure):
            self.engine.capture(job, [])

        self.assertNotIn(
            ("cdn.example", "/redirected-page"),
            {(request.url.host, urlsplit(str(request.url)).path) for request in self.site.requests},
        )

    def test_apex_redirect_to_exact_www_host_is_captured_after_robots_check(self) -> None:
        self.site.root_redirect_to_www = True
        job = CheckJob(**{**self.job.__dict__, "crawl_config": {
            "discoveryMode": "single", "followNext": False, "captureAssets": False}})
        result = self.engine.capture(job, [])
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.pages[0].final_url, "https://www.guide.example/")
        requests = [(request.url.host, urlsplit(str(request.url)).path) for request in self.site.requests]
        self.assertLess(requests.index(("www.guide.example", "/robots.txt")),
                        requests.index(("www.guide.example", "/")))

    def test_cross_origin_pages_use_cached_origin_specific_robots_rules(self) -> None:
        self.site.cross_origin_next = True
        self.site.deny_pages_robots = True
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "discoveryMode": "single",
                    "followNext": True,
                    "captureAssets": False,
                    "allowedHosts": ["pages.example"],
                },
            }
        )

        result = self.engine.capture(job, [])

        self.assertEqual([page.normalized_url for page in result.pages], ["https://guide.example/"])
        pages_requests = [
            urlsplit(str(request.url)).path
            for request in self.site.requests
            if request.url.host == "pages.example"
        ]
        self.assertEqual(pages_requests.count("/robots.txt"), 1)
        self.assertNotIn("/page/2", pages_requests)
        self.assertNotIn("/page/3", pages_requests)
        self.assertEqual(
            sum(artifact.kind == "page_robots" for artifact in result.discovery_artifacts),
            1,
        )
        self.assertEqual(
            sum("Skipped robots-disallowed page https://pages.example/page/" in warning for warning in result.warnings),
            2,
        )

    def test_allowed_cross_origin_page_redirect_checks_target_robots_before_following(self) -> None:
        self.site.root_redirect_to_page_host = True
        self.site.deny_pages_robots = True
        job = CheckJob(
            **{
                **self.job.__dict__,
                "crawl_config": {
                    "discoveryMode": "single",
                    "followNext": False,
                    "captureAssets": False,
                    "allowedHosts": ["pages.example"],
                },
            }
        )

        with self.assertRaises(CaptureFailure):
            self.engine.capture(job, [])

        pages_requests = [
            urlsplit(str(request.url)).path
            for request in self.site.requests
            if request.url.host == "pages.example"
        ]
        self.assertEqual(pages_requests, ["/robots.txt"])


if __name__ == "__main__":
    unittest.main()

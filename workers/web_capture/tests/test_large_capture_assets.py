from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

import httpx

from climbing_web_capture.capture import WebCaptureEngine
from climbing_web_capture.config import WebCaptureConfig
from climbing_web_capture.models import CheckJob
from climbing_web_capture.storage import ContentAddressedStore


class LargeCaptureTests(unittest.TestCase):
    def test_large_original_and_112_assets_are_retained_with_their_exact_bytes(self) -> None:
        # Cabo's largest asset is 97,868,435 bytes; its busiest page has 112 links.
        original = os.urandom(97_868_435)
        expected_sha = hashlib.sha256(original).hexdigest()
        html = ('<main><h1>Bounded large guide</h1>' + ''.join(
            f'<img src="/image-{index}.jpg">' for index in range(112)) + '</main>').encode()

        def site(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/robots.txt":
                return httpx.Response(200, headers={"Content-Type":"text/plain"}, content=b"User-agent: *\nAllow: /\n")
            if path == "/":
                return httpx.Response(200, headers={"Content-Type":"text/html"}, content=html)
            content = original if path == "/image-0.jpg" else path.encode()
            return httpx.Response(200, headers={"Content-Type":"image/jpeg"}, content=content)

        with tempfile.TemporaryDirectory() as directory, httpx.Client(transport=httpx.MockTransport(site)) as client:
            config = WebCaptureConfig(database_url="postgresql://unused", storage_dir=Path(directory), minimum_request_interval_seconds=0)
            engine = WebCaptureEngine(config=config, store=ContentAddressedStore(Path(directory)),
                client_factory=lambda _policy:client, resolver=lambda _host,_port:["93.184.216.34"])
            job = CheckJob(check_id="11111111-1111-4111-8111-111111111111", source_id="22222222-2222-4222-8222-222222222222",
                display_name="Isolated large guide", start_url="https://guide.example/", normalized_url="https://guide.example/",
                trigger_kind="manual", crawl_config={"discoveryMode":"single"}, source_rights="personal_use", check_interval_minutes=43200)
            result = engine.capture(job, [])
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.warnings, [])
            assets = result.pages[0].relevant_assets
            self.assertEqual(len(assets), 112)
            large = next(asset for asset in assets if asset.url.endswith("/image-0.jpg"))
            self.assertEqual(large.sha256, expected_sha)
            self.assertEqual(large.size_bytes, len(original))
            self.assertEqual(result.manifest["capture"]["maxAssetBytes"], 134217728)
            with zipfile.ZipFile(result.archive_storage_path) as archive:
                with archive.open(f"blobs/sha256/{expected_sha[:2]}/{expected_sha}") as stream:
                    digest = hashlib.sha256()
                    while chunk := stream.read(1024*1024):
                        digest.update(chunk)
                    self.assertEqual(digest.hexdigest(), expected_sha)


if __name__ == "__main__":
    unittest.main()

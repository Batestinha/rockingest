from __future__ import annotations

import unittest

import httpx

from climbing_web_capture.fetcher import ResponseTooLargeError, SafeHttpFetcher
from climbing_web_capture.url_safety import UnsafeUrlError, UrlPolicy


class FetcherTests(unittest.TestCase):
    def test_default_client_only_advertises_decodable_content_encodings(self) -> None:
        policy = UrlPolicy.for_start_url(
            "https://guide.example/",
            resolver=lambda _host, _port: ["93.184.216.34"],
        )
        fetcher = SafeHttpFetcher(
            policy=policy,
            user_agent="fixture-agent",
            max_response_bytes=1024,
            max_redirects=1,
            minimum_request_interval_seconds=0,
        )
        try:
            self.assertEqual(fetcher.client.headers["accept-encoding"], "gzip, deflate")
        finally:
            fetcher.close()

    def test_revalidates_redirect_target_and_rejects_private_dns(self) -> None:
        def resolver(host: str, _port: int) -> list[str]:
            return ["10.0.0.10"] if host == "internal.example" else ["93.184.216.34"]

        policy = UrlPolicy.for_start_url(
            "https://guide.example/",
            ["internal.example"],
            resolver=resolver,
        )
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(302, headers={"Location": "http://internal.example/secret"})
            )
        )
        fetcher = SafeHttpFetcher(
            policy=policy,
            user_agent="FixtureCapture/1",
            max_response_bytes=1024,
            max_redirects=3,
            minimum_request_interval_seconds=0,
            client=client,
        )
        try:
            with self.assertRaises(UnsafeUrlError):
                fetcher.fetch("https://guide.example/")
        finally:
            client.close()

    def test_rejects_declared_and_streamed_oversized_responses(self) -> None:
        policy = UrlPolicy.for_start_url(
            "https://guide.example/",
            resolver=lambda _host, _port: ["93.184.216.34"],
        )
        for response in (
            httpx.Response(200, headers={"Content-Length": "2048"}, content=b""),
            httpx.Response(200, content=b"x" * 2048),
        ):
            with self.subTest(headers=dict(response.headers)):
                client = httpx.Client(transport=httpx.MockTransport(lambda _request, value=response: value))
                fetcher = SafeHttpFetcher(
                    policy=policy,
                    user_agent="FixtureCapture/1",
                    max_response_bytes=1024,
                    max_redirects=0,
                    minimum_request_interval_seconds=0,
                    client=client,
                )
                try:
                    with self.assertRaises(ResponseTooLargeError):
                        fetcher.fetch("https://guide.example/")
                finally:
                    client.close()


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest

from climbing_web_capture.url_safety import UnsafeUrlError, UrlPolicy, canonicalize_url


PUBLIC_RESOLVER = lambda _host, _port: ["93.184.216.34"]


class UrlSafetyTests(unittest.TestCase):
    def test_canonicalizes_without_tracking_or_fragment(self) -> None:
        self.assertEqual(
            canonicalize_url("HTTPS://Guide.Example:443/a/../sector/?utm_source=x&b=2&a=1#top"),
            "https://guide.example/sector/?a=1&b=2",
        )
        self.assertEqual(
            canonicalize_url("https://guide.example/a%2fb/%7Etopo"),
            "https://guide.example/a%2Fb/~topo",
        )
        self.assertEqual(
            canonicalize_url("https://[2606:2800:220:1:248:1893:25c8:1946]/"),
            "https://[2606:2800:220:1:248:1893:25c8:1946]/",
        )

    def test_rejects_non_http_credentials_and_nonstandard_ports(self) -> None:
        for value in (
            "file:///etc/passwd",
            "https://user:password@guide.example/",
            "http://guide.example:8080/",
        ):
            with self.subTest(value=value), self.assertRaises(UnsafeUrlError):
                canonicalize_url(value)

    def test_policy_rejects_private_dns_and_out_of_scope_hosts(self) -> None:
        private_policy = UrlPolicy.for_start_url(
            "https://guide.example/",
            resolver=lambda _host, _port: ["127.0.0.1"],
        )
        with self.assertRaises(UnsafeUrlError):
            private_policy.validate("https://guide.example/")

        scoped_policy = UrlPolicy.for_start_url("https://guide.example/", resolver=PUBLIC_RESOLVER)
        with self.assertRaises(UnsafeUrlError):
            scoped_policy.validate("https://other.example/")

    def test_policy_accepts_all_public_answers_only(self) -> None:
        policy = UrlPolicy.for_start_url(
            "https://guide.example/",
            resolver=lambda _host, _port: ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
        )
        self.assertEqual(policy.validate("https://guide.example/"), "https://guide.example/")


if __name__ == "__main__":
    unittest.main()

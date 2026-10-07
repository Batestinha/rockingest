from __future__ import annotations

import ipaddress
import posixpath
import re
import socket
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
}
PERCENT_ESCAPE_RE = re.compile(r"%([0-9a-fA-F]{2})")
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


class UnsafeUrlError(ValueError):
    pass


def canonicalize_url(url: str) -> str:
    value = url.strip()
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeUrlError("Only http and https URLs are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlError("URLs containing credentials are not allowed.")
    if not parsed.hostname:
        raise UnsafeUrlError("URL must contain a hostname.")

    try:
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as error:
        raise UnsafeUrlError("URL hostname is invalid.") from error

    try:
        port = parsed.port
    except ValueError as error:
        raise UnsafeUrlError("URL port is invalid.") from error
    if port is not None and port not in {80, 443}:
        raise UnsafeUrlError("Only standard HTTP and HTTPS ports are allowed.")
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    host_for_netloc = f"[{host}]" if ":" in host else host
    netloc = host_for_netloc if port is None else f"{host_for_netloc}:{port}"

    raw_path = parsed.path or "/"
    without_escapes = PERCENT_ESCAPE_RE.sub("", raw_path)
    if "%" in without_escapes:
        raise UnsafeUrlError("URL path contains an invalid percent escape.")

    def normalize_escape(match: re.Match[str]) -> str:
        value = int(match.group(1), 16)
        character = chr(value)
        return character if character in UNRESERVED else f"%{value:02X}"

    decoded_unreserved_path = PERCENT_ESCAPE_RE.sub(normalize_escape, raw_path)
    normalized_path = posixpath.normpath(decoded_unreserved_path)
    if decoded_unreserved_path.endswith("/") and not normalized_path.endswith("/"):
        normalized_path += "/"
    if not normalized_path.startswith("/"):
        normalized_path = f"/{normalized_path}"
    if normalized_path == "//":
        normalized_path = "/"
    encoded_path = quote(normalized_path, safe="/%:@!$&'()*+,;=-._~")

    query_items = []
    for key, item_value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.casefold()
        if lowered.startswith("utm_") or lowered in TRACKING_QUERY_KEYS:
            continue
        query_items.append((key, item_value))
    query_items.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(query_items, doseq=True)
    return urlunsplit((scheme, netloc, encoded_path, query, ""))


def _default_resolver(hostname: str, port: int) -> Iterable[str]:
    results = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    return {result[4][0] for result in results}


def is_public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_global


@dataclass(frozen=True)
class UrlPolicy:
    allowed_hosts: frozenset[str]
    resolver: Callable[[str, int], Iterable[str]] = _default_resolver

    @classmethod
    def for_start_url(
        cls,
        start_url: str,
        extra_hosts: Iterable[str] = (),
        resolver: Callable[[str, int], Iterable[str]] = _default_resolver,
    ) -> "UrlPolicy":
        normalized = canonicalize_url(start_url)
        hostname = urlsplit(normalized).hostname
        assert hostname is not None
        hosts = {hostname.lower().rstrip(".")}
        for value in extra_hosts:
            host = value.strip().lower().rstrip(".")
            if host:
                hosts.add(host.encode("idna").decode("ascii"))
        return cls(frozenset(hosts), resolver)

    def validate(self, url: str) -> str:
        normalized = canonicalize_url(url)
        parsed = urlsplit(normalized)
        hostname = parsed.hostname
        assert hostname is not None
        if hostname.lower().rstrip(".") not in self.allowed_hosts:
            raise UnsafeUrlError(f"Host {hostname!r} is outside the configured capture scope.")

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addresses = list(self.resolver(hostname, port))
        except OSError as error:
            raise UnsafeUrlError(f"Could not resolve {hostname!r}.") from error
        if not addresses:
            raise UnsafeUrlError(f"Hostname {hostname!r} did not resolve.")
        unsafe = [address for address in addresses if not is_public_address(address)]
        if unsafe:
            raise UnsafeUrlError(f"Hostname {hostname!r} resolves to a non-public address.")
        return normalized

    def validate_peer(self, peer_address: str | None) -> None:
        if peer_address is not None and not is_public_address(peer_address):
            raise UnsafeUrlError("The connected peer address is not public.")

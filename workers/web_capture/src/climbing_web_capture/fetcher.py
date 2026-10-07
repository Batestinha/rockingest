from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import httpx

from .models import FetchResult
from .url_safety import UnsafeUrlError, UrlPolicy

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
SAFE_RESPONSE_HEADERS = {
    "cache-control",
    "content-language",
    "content-length",
    "content-type",
    "date",
    "etag",
    "expires",
    "last-modified",
    "link",
    "location",
    "retry-after",
    "server",
    "vary",
    "x-content-type-options",
    "x-robots-tag",
}


class FetchError(RuntimeError):
    pass


class ResponseTooLargeError(FetchError):
    pass


def safe_response_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    return {
        str(name).lower(): str(value)
        for name, value in headers.items()
        if str(name).lower() in SAFE_RESPONSE_HEADERS
    }


class SafeHttpFetcher:
    def __init__(
        self,
        *,
        policy: UrlPolicy,
        user_agent: str,
        max_response_bytes: int,
        max_redirects: int,
        minimum_request_interval_seconds: float,
        connect_timeout_seconds: float = 10.0,
        read_timeout_seconds: float = 30.0,
        write_timeout_seconds: float = 10.0,
        pool_timeout_seconds: float = 10.0,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        max_fetch_seconds: float | None = None,
        retain_cookies: bool = True,
    ) -> None:
        self.policy = policy
        self.user_agent = user_agent
        self.max_response_bytes = max_response_bytes
        self.max_redirects = max_redirects
        self.minimum_request_interval_seconds = minimum_request_interval_seconds
        self.clock = clock
        self.sleeper = sleeper
        self._last_request_at: float | None = None
        self.max_fetch_seconds = max_fetch_seconds
        self.retain_cookies = retain_cookies
        self._owns_client = client is None
        self.client = client or httpx.Client(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                connect=connect_timeout_seconds,
                read=read_timeout_seconds,
                write=write_timeout_seconds,
                pool=pool_timeout_seconds,
            ),
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml,text/xml,text/plain;q=0.9,*/*;q=0.1",
                # Only advertise encodings available in the base Python image.
                # Advertising Brotli without a decoder stores compressed bytes as
                # HTML on servers (including Wix) that prefer `br`.
                "Accept-Encoding": "gzip, deflate",
                "User-Agent": user_agent,
            },
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> "SafeHttpFetcher":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _throttle(self, extra_delay_seconds: float) -> None:
        delay = max(self.minimum_request_interval_seconds, extra_delay_seconds)
        if self._last_request_at is not None and delay > 0:
            elapsed = self.clock() - self._last_request_at
            if elapsed < delay:
                self.sleeper(delay - elapsed)

    def _validate_connected_peer(self, response: httpx.Response) -> None:
        stream = response.extensions.get("network_stream")
        if stream is None or not hasattr(stream, "get_extra_info"):
            return
        peer = stream.get_extra_info("server_addr") or stream.get_extra_info("peername")
        address: str | None = None
        if isinstance(peer, tuple) and peer:
            address = str(peer[0])
        elif isinstance(peer, str):
            address = peer
        self.policy.validate_peer(address)

    def fetch(
        self,
        url: str,
        *,
        conditional_headers: dict[str, str] | None = None,
        extra_delay_seconds: float = 0.0,
        max_response_bytes: int | None = None,
        redirect_validator: Callable[[str], float | None] | None = None,
        response_observer: Callable[[dict[str, object]], None] | None = None,
    ) -> FetchResult:
        requested_url = self.policy.validate(url)
        current_url = requested_url
        current_delay_seconds = extra_delay_seconds
        redirect_chain: list[str] = []
        request_headers = dict(conditional_headers or {})
        limit = min(self.max_response_bytes, max_response_bytes or self.max_response_bytes)
        started_at = self.clock()

        def require_time() -> None:
            if self.max_fetch_seconds is not None and self.clock() - started_at > self.max_fetch_seconds:
                raise FetchError("Bounded capture deadline exceeded.")

        for redirect_number in range(self.max_redirects + 1):
            require_time()
            self._throttle(current_delay_seconds)
            if not self.retain_cookies:
                self.client.cookies.clear()
            try:
                with self.client.stream("GET", current_url, headers=request_headers) as response:
                    self._last_request_at = self.clock()
                    self._validate_connected_peer(response)
                    headers = safe_response_headers(response.headers)
                    if response_observer is not None:
                        response_observer({"url":current_url,"status":response.status_code,"headers":headers})
                    if response.status_code in REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(f"Redirect from {current_url} did not include Location.")
                        if redirect_number >= self.max_redirects:
                            raise FetchError(f"Redirect limit exceeded for {requested_url}.")
                        next_url = self.policy.validate(urljoin(current_url, location))
                        if redirect_validator is not None:
                            redirect_delay = redirect_validator(next_url)
                            if redirect_delay is not None:
                                current_delay_seconds = max(0.0, float(redirect_delay))
                        if urlsplit(next_url).hostname != urlsplit(current_url).hostname:
                            request_headers = {}
                        redirect_chain.append(current_url)
                        current_url = next_url
                        continue

                    declared_length = response.headers.get("content-length")
                    if declared_length:
                        try:
                            if int(declared_length) > limit:
                                raise ResponseTooLargeError(f"Response from {current_url} exceeds {limit} bytes.")
                        except ValueError:
                            pass

                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        require_time()
                        size += len(chunk)
                        if size > limit:
                            raise ResponseTooLargeError(f"Response from {current_url} exceeds {limit} bytes.")
                        chunks.append(chunk)
                    return FetchResult(
                        requested_url=requested_url,
                        final_url=self.policy.validate(str(response.url)),
                        status_code=response.status_code,
                        headers=headers,
                        content=b"".join(chunks),
                        redirect_chain=tuple(redirect_chain),
                    )
            except UnsafeUrlError:
                raise
            except (httpx.HTTPError, OSError) as error:
                raise FetchError(f"Could not fetch {current_url}: {error}") from error

        raise FetchError(f"Redirect limit exceeded for {requested_url}.")

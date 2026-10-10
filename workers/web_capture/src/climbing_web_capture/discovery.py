from __future__ import annotations

import gzip
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import Entry, RobotFileParser

from .fetcher import FetchError, SafeHttpFetcher
from .models import FetchResult
from .url_safety import UnsafeUrlError, canonicalize_url


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _parse_robots_lines(url: str, lines: list[str]) -> RobotFileParser:
    """Parse robots rules with RFC longest-match precedence on every Python version.

    Python 3.12's ``RobotFileParser`` evaluates rule lines in source order.  A
    common and valid policy such as ``Allow: /`` followed by
    ``Disallow: /private`` therefore permits the private path.  Later Python
    versions corrected parts of this behavior, but the capture image is
    release-pinned to Python 3.12.  Sorting each selected group by path length
    makes the result deterministic and follows the robots exclusion rule that
    the most specific match wins; an allow rule wins an equal-specificity tie.
    """

    parser = RobotFileParser()
    parser.set_url(url)
    parser.parse(lines)

    def sort_entry(entry: Entry | None) -> None:
        if entry is None:
            return
        entry.rulelines.sort(
            key=lambda rule: (len(rule.path), bool(rule.allowance)),
            reverse=True,
        )

    for entry in parser.entries:
        sort_entry(entry)
    sort_entry(parser.default_entry)
    return parser


@dataclass(frozen=True)
class RobotsRules:
    url: str
    result: FetchResult
    parser: RobotFileParser
    user_agent_token: str

    @property
    def crawl_delay_seconds(self) -> float:
        delay = self.parser.crawl_delay(self.user_agent_token)
        return max(0.0, float(delay or 0.0))

    @property
    def sitemap_urls(self) -> list[str]:
        return sorted(set(self.parser.site_maps() or []))

    def can_fetch(self, url: str) -> bool:
        return self.parser.can_fetch(self.user_agent_token, url)


def robots_url_for(start_url: str) -> str:
    parsed = urlsplit(canonicalize_url(start_url))
    return f"{parsed.scheme}://{parsed.netloc}/robots.txt"


def fetch_robots(
    fetcher: SafeHttpFetcher,
    start_url: str,
    user_agent_token: str,
    *,
    allow_unavailable_4xx: bool = False,
) -> RobotsRules:
    url = robots_url_for(start_url)
    result = fetcher.fetch(url, max_response_bytes=min(fetcher.max_response_bytes, 1024 * 1024))
    if result.status_code >= 500:
        raise FetchError(f"Robots policy at {url} is temporarily unavailable ({result.status_code}).")

    if result.status_code in {401, 403} and not allow_unavailable_4xx:
        lines = ["User-agent: *", "Disallow: /"]
    elif 400 <= result.status_code < 500:
        lines = ["User-agent: *", "Allow: /"]
    elif 200 <= result.status_code < 300:
        lines = result.content.decode("utf-8", errors="replace").splitlines()
    else:
        lines = ["User-agent: *", "Allow: /"]
    parser = _parse_robots_lines(url, lines)
    return RobotsRules(url=url, result=result, parser=parser, user_agent_token=user_agent_token)


@dataclass(frozen=True)
class SitemapDocument:
    result: FetchResult
    sitemap_urls: tuple[str, ...]
    page_urls: tuple[str, ...]


def parse_sitemap(result: FetchResult) -> SitemapDocument:
    content = result.content
    if result.final_url.casefold().endswith(".gz") or result.media_type in {"application/gzip", "application/x-gzip"}:
        try:
            content = gzip.decompress(content)
        except (OSError, EOFError) as error:
            raise FetchError(f"Invalid gzip sitemap at {result.final_url}.") from error
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise FetchError(f"Invalid XML sitemap at {result.final_url}.") from error

    root_name = _local_name(root.tag)
    sitemap_urls: list[str] = []
    page_urls: list[str] = []
    if root_name == "sitemapindex":
        for child in root:
            if _local_name(child.tag) != "sitemap":
                continue
            location = next((item.text for item in child if _local_name(item.tag) == "loc"), None)
            if location:
                sitemap_urls.append(urljoin(result.final_url, location.strip()))
    elif root_name == "urlset":
        for child in root:
            if _local_name(child.tag) != "url":
                continue
            location = next((item.text for item in child if _local_name(item.tag) == "loc"), None)
            if location:
                page_urls.append(urljoin(result.final_url, location.strip()))
    else:
        raise FetchError(f"Unsupported sitemap root {root_name!r} at {result.final_url}.")
    return SitemapDocument(result, tuple(sitemap_urls), tuple(page_urls))


def discover_sitemaps(
    *,
    fetcher: SafeHttpFetcher,
    robots: RobotsRules,
    start_url: str,
    max_sitemaps: int,
    max_depth: int,
    robots_for_url: Callable[[str], RobotsRules] | None = None,
    on_incomplete: Callable[[str, str], None] | None = None,
) -> tuple[list[str], list[FetchResult], list[str]]:
    warnings: list[str] = []
    incomplete=on_incomplete or (lambda reason,classification:None)
    initial = list(robots.sitemap_urls)
    if not initial:
        parsed = urlsplit(canonicalize_url(start_url))
        initial = [f"{parsed.scheme}://{parsed.netloc}/sitemap.xml"]

    queue: list[tuple[str, int]] = [(value, 0) for value in initial]
    visited: set[str] = set()
    page_urls: list[str] = []
    documents: list[FetchResult] = []

    def rules_for(url: str) -> RobotsRules:
        return robots_for_url(url) if robots_for_url is not None else robots

    def validate_redirect(url: str) -> float:
        redirect_rules = rules_for(url)
        if not redirect_rules.can_fetch(url):
            raise FetchError(f"Robots policy disallows redirected sitemap URL {url}.")
        return redirect_rules.crawl_delay_seconds

    while queue and len(visited) < max_sitemaps:
        candidate, depth = queue.pop(0)
        try:
            normalized = fetcher.policy.validate(candidate)
        except UnsafeUrlError as error:
            warnings.append(f"Skipped out-of-scope sitemap {candidate}: {error}")
            continue
        if normalized in visited:
            continue
        visited.add(normalized)
        try:
            sitemap_robots = rules_for(normalized)
        except (FetchError, UnsafeUrlError, ValueError) as error:
            warnings.append(f"Could not establish robots policy for sitemap {normalized}: {error}")
            incomplete("sitemap_robots_unavailable","working")
            continue
        if not sitemap_robots.can_fetch(normalized):
            warnings.append(f"Skipped robots-disallowed sitemap {normalized}.")
            continue
        try:
            result = fetcher.fetch(
                normalized,
                extra_delay_seconds=sitemap_robots.crawl_delay_seconds,
                redirect_validator=validate_redirect,
            )
            if result.status_code == 404:
                continue
            if not 200 <= result.status_code < 300:
                warnings.append(f"Sitemap {normalized} returned HTTP {result.status_code}.")
                incomplete("sitemap_http_error","working" if result.status_code==429 or result.status_code>=500 else "external")
                continue
            document = parse_sitemap(result)
        except (FetchError, UnsafeUrlError, ValueError) as error:
            warnings.append(str(error))
            incomplete("sitemap_capture_failed","working" if isinstance(error,FetchError) else "defective")
            continue
        documents.append(result)
        for page_url in document.page_urls:
            try:
                normalized_page = fetcher.policy.validate(page_url)
                page_robots = rules_for(normalized_page)
            except (FetchError, UnsafeUrlError, ValueError) as error:
                warnings.append(f"Skipped out-of-scope sitemap URL {page_url}: {error}")
                continue
            if page_robots.can_fetch(normalized_page):
                page_urls.append(normalized_page)
            else:
                warnings.append(f"Skipped robots-disallowed sitemap page {normalized_page}.")
        if depth < max_depth:
            queue.extend((value, depth + 1) for value in document.sitemap_urls)
        elif document.sitemap_urls:
            warnings.append(f"Sitemap depth limit reached at {normalized}.")
            incomplete("sitemap_depth_limit","defective")

    if queue:
        warnings.append(f"Sitemap count limit ({max_sitemaps}) reached.")
        incomplete("sitemap_count_limit","defective")
    return list(dict.fromkeys(page_urls)), documents, warnings

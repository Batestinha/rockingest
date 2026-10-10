from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

import httpx

from .config import WebCaptureConfig
from .discovery import RobotsRules, discover_sitemaps, fetch_robots
from .fetcher import FetchError, SafeHttpFetcher
from .html_extract import ExtractedHtml, extract_html
from .models import (
    WEB_SNAPSHOT_EVIDENCE_SCHEMA_VERSION,
    WEB_SNAPSHOT_SCHEMA_VERSION,
    CaptureResult,
    CapturedAsset,
    CapturedPage,
    CheckJob,
    DiscoveryArtifact,
    PreviousPage,
    has_safety_sensitive_content,
    utc_now,
)
from .storage import ContentAddressedStore, StoredContent, canonical_json_bytes, sha256_bytes
from .url_safety import UnsafeUrlError, UrlPolicy, canonicalize_url

logger = logging.getLogger("climbing_web_capture")
HTML_MEDIA_TYPES = {"text/html", "application/xhtml+xml"}


def _image_resource_key(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "static.wixstatic.com" and parsed.path.startswith("/media/"):
        return "wix-media:" + parsed.path.split("/", 3)[2]
    return url


def _wix_original_media_url(url: str) -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "static.wixstatic.com":
        return None
    pieces = parsed.path.split("/")
    if len(pieces) < 5 or pieces[1] != "media" or pieces[3] != "v1":
        return None
    media_id = pieces[2]
    if not media_id or not media_id.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        return None
    return f"https://static.wixstatic.com/media/{media_id}"


def _bounded_integer(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return min(maximum, max(minimum, parsed))


def _boolean(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


@dataclass(frozen=True)
class CaptureLimits:
    discovery_mode: str
    follow_next: bool
    capture_assets: bool
    allow_unavailable_asset_robots: bool
    wix_original_fallback: bool
    max_pages: int
    max_sitemaps: int
    max_sitemap_depth: int
    max_response_bytes: int
    max_total_bytes: int
    max_assets_per_page: int
    max_asset_bytes: int
    max_total_asset_bytes: int

    @classmethod
    def from_job(cls, config: WebCaptureConfig, crawl_config: dict[str, Any]) -> "CaptureLimits":
        discovery_mode = str(crawl_config.get("discoveryMode") or "sitemap").strip().lower()
        if discovery_mode not in {"single", "sitemap"}:
            discovery_mode = "sitemap"
        return cls(
            discovery_mode=discovery_mode,
            follow_next=_boolean(crawl_config.get("followNext"), True),
            capture_assets=_boolean(crawl_config.get("captureAssets"), True),
            allow_unavailable_asset_robots=_boolean(crawl_config.get("allowUnavailableAssetRobots"), False),
            wix_original_fallback=_boolean(crawl_config.get("wixOriginalFallback"), False),
            max_pages=_bounded_integer(crawl_config.get("maxPages"), min(500, config.max_pages), 1, config.max_pages),
            max_sitemaps=_bounded_integer(
                crawl_config.get("maxSitemaps"),
                config.max_sitemaps,
                1,
                config.max_sitemaps,
            ),
            max_sitemap_depth=_bounded_integer(
                crawl_config.get("maxSitemapDepth"),
                config.max_sitemap_depth,
                0,
                config.max_sitemap_depth,
            ),
            max_response_bytes=_bounded_integer(
                crawl_config.get("maxResponseBytes"),
                min(8 * 1024 * 1024, config.max_response_bytes),
                64 * 1024,
                config.max_response_bytes,
            ),
            max_total_bytes=_bounded_integer(
                crawl_config.get("maxTotalBytes"),
                config.max_total_bytes,
                1024 * 1024,
                config.max_total_bytes,
            ),
            max_assets_per_page=_bounded_integer(crawl_config.get("maxAssetsPerPage"), 128, 0, 200),
            max_asset_bytes=_bounded_integer(
                crawl_config.get("maxAssetBytes"),
                min(128 * 1024 * 1024, config.max_response_bytes),
                64 * 1024,
                max(config.max_response_bytes, 64 * 1024),
            ),
            max_total_asset_bytes=_bounded_integer(
                crawl_config.get("maxTotalAssetBytes"),
                min(1920 * 1024 * 1024, config.max_total_bytes),
                0,
                config.max_total_bytes,
            ),
        )


class CaptureFailure(RuntimeError):
    def __init__(self,message,*,reason='web_capture_failed',classification='defective'):
        super().__init__(message)
        self.reason=reason
        self.classification=classification


class CaptureYield(RuntimeError):
    """A saved capture will resume in the next bounded work quantum."""

    def __init__(self, reason: str, *, retry_seconds: int = 0, classification: str = 'working'):
        super().__init__(reason)
        self.retry_seconds = retry_seconds
        self.classification = classification


class WebCaptureEngine:
    def __init__(
        self,
        *,
        config: WebCaptureConfig,
        store: ContentAddressedStore,
        client_factory: Callable[[UrlPolicy], httpx.Client | None] | None = None,
        resolver: Callable[[str, int], Iterable[str]] | None = None,
        now: Callable[[], datetime] = utc_now,
        sleeper: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        checkpoint_load: Callable[[CheckJob], dict[str,Any] | None] | None = None,
        checkpoint_save: Callable[[CheckJob,dict[str,Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.client_factory = client_factory
        self.resolver = resolver
        self.now = now
        self.sleeper = sleeper
        self.monotonic = monotonic
        self.checkpoint_load,self.checkpoint_save=checkpoint_load,checkpoint_save

    def capture(self, job: CheckJob, previous_pages: list[PreviousPage]) -> CaptureResult:
        deadline = self.monotonic() + self.config.work_quantum_seconds
        limits = CaptureLimits.from_job(self.config, job.crawl_config)
        start_url = canonicalize_url(job.start_url)
        page_extra_hosts = self._configured_hosts(job.crawl_config.get("allowedHosts"))
        asset_extra_hosts = self._configured_hosts(
            job.crawl_config.get("allowedAssetHosts") or job.crawl_config.get("assetHosts")
        )
        start_host = urlsplit(start_url).hostname
        assert start_host is not None
        # A site's HTTPS apex and exact www host are one common canonical
        # redirect pair. Each destination still passes DNS and robots checks.
        canonical_pair = {start_host}
        if start_host.startswith("www.") and start_host.count(".") >= 2:
            canonical_pair.add(start_host[4:])
        elif "." in start_host and not start_host.startswith("www."):
            canonical_pair.add(f"www.{start_host}")
        page_hosts = frozenset({*canonical_pair, *page_extra_hosts})
        # Asset hosts are intentionally distinct: authorizing a CDN must not
        # expand the set of pages or sitemaps that the crawler may traverse.
        asset_hosts = frozenset({*canonical_pair, *asset_extra_hosts})
        policy_kwargs: dict[str, Any] = {}
        if self.resolver is not None:
            policy_kwargs["resolver"] = self.resolver
        page_policy = UrlPolicy.for_start_url(start_url, sorted(page_hosts), **policy_kwargs)
        asset_policy = UrlPolicy.for_start_url(start_url, sorted(asset_hosts), **policy_kwargs)
        page_fetcher = self._fetcher(page_policy, limits)
        asset_fetcher = self._fetcher(asset_policy, limits, asset=True)
        try:
            return self._capture_with_fetcher(
                job,
                start_url,
                limits,
                page_fetcher,
                asset_fetcher,
                previous_pages,
                deadline=deadline,
                page_hosts=page_hosts,
                asset_hosts=asset_hosts,
            )
        finally:
            page_fetcher.close()
            asset_fetcher.close()

    def _fetcher(self, policy: UrlPolicy, limits: CaptureLimits, *, asset: bool = False) -> SafeHttpFetcher:
        client = self.client_factory(policy) if self.client_factory else None
        fetcher_kwargs: dict[str, Any] = {}
        if self.sleeper is not None:
            fetcher_kwargs["sleeper"] = self.sleeper
        return SafeHttpFetcher(
            policy=policy,
            user_agent=self.config.user_agent,
            max_response_bytes=limits.max_asset_bytes if asset else limits.max_response_bytes,
            max_redirects=self.config.max_redirects,
            minimum_request_interval_seconds=self.config.minimum_request_interval_seconds,
            connect_timeout_seconds=self.config.connect_timeout_seconds,
            read_timeout_seconds=self.config.read_timeout_seconds,
            write_timeout_seconds=self.config.write_timeout_seconds,
            pool_timeout_seconds=self.config.pool_timeout_seconds,
            client=client,
            **fetcher_kwargs,
        )

    def _capture_with_fetcher(
        self,
        job: CheckJob,
        start_url: str,
        limits: CaptureLimits,
        page_fetcher: SafeHttpFetcher,
        asset_fetcher: SafeHttpFetcher,
        previous_pages: list[PreviousPage],
        *,
        deadline: float,
        page_hosts: frozenset[str],
        asset_hosts: frozenset[str],
    ) -> CaptureResult:
        retrieved_at = self.now()
        checkpoint=self.checkpoint_load(job) if self.checkpoint_load else None
        warnings: list[str] = []
        total_bytes = 0
        total_asset_bytes = 0
        captured_assets_by_url: dict[str, CapturedAsset] = {}
        discovery_artifacts: list[DiscoveryArtifact] = []
        scope_complete = True
        scope=job.crawl_config.get('scope','website')
        section=urlsplit(start_url).path.rstrip('/') or '/'
        if '.' in section.rsplit('/',1)[-1]:section=section.rsplit('/',1)[0] or '/'
        def in_scope(url):
            path=urlsplit(canonicalize_url(url)).path.rstrip('/') or '/'
            return scope!='section' or section=='/' or path==section or path.startswith(section+'/')
        user_agent_token = self.config.user_agent.split("/", 1)[0].split(" ", 1)[0]

        robots_by_origin: dict[str, RobotsRules] = {}

        def page_robots_for_url(url: str) -> RobotsRules:
            nonlocal total_bytes
            origin = self._origin(url)
            existing = robots_by_origin.get(origin)
            if existing is not None:
                return existing
            rules = fetch_robots(page_fetcher, url, user_agent_token)
            robots_by_origin[origin] = rules
            stored = self.store.put_blob(rules.result.content)
            artifact_kind = "robots" if origin == self._origin(start_url) else "page_robots"
            discovery_artifacts.append(self._discovery_artifact(artifact_kind, rules.result, stored))
            total_bytes += len(rules.result.content)
            return rules

        def validate_page_redirect(url: str) -> float:
            if not in_scope(url):raise CaptureFailure('Page redirect escaped the selected section')
            redirect_robots = page_robots_for_url(url)
            if not redirect_robots.can_fetch(url):
                raise FetchError(f"Robots policy disallows redirected page URL {url}.")
            return redirect_robots.crawl_delay_seconds

        robots = page_robots_for_url(start_url)
        if not robots.can_fetch(start_url):
            raise CaptureFailure(f"robots.txt disallows the configured start URL {start_url}.")

        discovery_blocks: list[tuple[str,str]]=[]
        page_urls: list[str] = [start_url]
        if limits.discovery_mode == "sitemap":
            discovered, sitemap_results, discovery_warnings = discover_sitemaps(
                fetcher=page_fetcher,
                robots=robots,
                start_url=start_url,
                max_sitemaps=limits.max_sitemaps,
                max_depth=limits.max_sitemap_depth,
                robots_for_url=page_robots_for_url,
                on_incomplete=lambda reason,classification:discovery_blocks.append((reason,classification)),
            )
            page_urls.extend(discovered)
            warnings.extend(discovery_warnings)
            if any("limit" in warning.casefold() or "invalid" in warning.casefold() for warning in discovery_warnings):
                scope_complete = False
            for result in sitemap_results:
                stored = self.store.put_blob(result.content)
                discovery_artifacts.append(self._discovery_artifact("sitemap", result, stored))
                total_bytes += len(result.content)

        scoped_page_urls: list[str] = []
        for page_url in dict.fromkeys(page_urls):
            if not in_scope(page_url):continue
            if urlsplit(page_url).hostname not in page_hosts:
                warnings.append(f"Skipped sitemap page outside allowed page hosts: {page_url}")
                continue
            scoped_page_urls.append(page_url)
        page_urls = scoped_page_urls
        if len(page_urls) > limits.max_pages:
            warnings.append(f"Page count limit ({limits.max_pages}) reached during sitemap discovery.")
            page_urls = page_urls[: limits.max_pages]
            scope_complete = False

        previous_by_url = {page.normalized_url: page for page in previous_pages}
        pages: list[CapturedPage] = []
        visited: set[str] = set()
        queue = list(page_urls)
        from .checkpoint import pack_page,unpack_page
        if checkpoint:
            try:
                recovered=[unpack_page(page,self.store.root) for page in checkpoint['pages']]
                recovered_queue=list(checkpoint['queue']);recovered_visited=set(checkpoint['visited'])
                recovered_bytes=int(checkpoint['totalBytes']);recovered_assets=int(checkpoint['totalAssetBytes'])
                recovered_at=datetime.fromisoformat(checkpoint['retrievedAt'])
                if len(recovered)>limits.max_pages or not 0<=recovered_assets<=recovered_bytes<=limits.max_total_bytes:
                    raise ValueError('Checkpoint exceeded capture bounds')
            except (OSError,ValueError,KeyError,TypeError):
                # A checkpoint is resumable work, not published source evidence.
                # Recreate damaged/missing work automatically from the source;
                # never accept substituted bytes or rewrite a prior snapshot.
                pass
            else:
                pages=recovered;visited=recovered_visited
                queue=list(dict.fromkeys(recovered_queue+[url for url in page_urls if url not in visited]))
                total_bytes=recovered_bytes;total_asset_bytes=recovered_assets
                # Re-evaluate discovery on every allocation. A prior temporary
                # discovery error must not permanently mark good captured pages partial.
                warnings.extend(checkpoint['warnings'])
                retrieved_at=recovered_at
                captured_assets_by_url={asset.url:asset for page in recovered for asset in page.relevant_assets}
        saved_page_count=len(pages)
        retry_urls: set[str] = set()
        retry_classification = 'working'
        last_page_completed_at=(checkpoint or {}).get('lastPageCompletedAt')
        def save_progress():
            nonlocal saved_page_count,last_page_completed_at
            if len(pages)>saved_page_count:
                last_page_completed_at=datetime.now(timezone.utc).isoformat()
                saved_page_count=len(pages)
            if self.checkpoint_save:self.checkpoint_save(job,{'pages':[pack_page(page) for page in pages],
                'queue':list(dict.fromkeys(queue+sorted(retry_urls))),'visited':sorted(visited-retry_urls),'totalBytes':total_bytes,'totalAssetBytes':total_asset_bytes,
                'scopeComplete':scope_complete,'warnings':warnings,'retrievedAt':retrieved_at.isoformat(),
                'lastPageCompletedAt':last_page_completed_at})
        while queue and len(visited) < limits.max_pages:
            requested_url = queue.pop(0)
            try:
                normalized_url = page_fetcher.policy.validate(requested_url)
            except UnsafeUrlError as error:
                warnings.append(f"Skipped unsafe page URL {requested_url}: {error}")
                scope_complete = False
                continue
            if normalized_url in visited:
                continue
            if not in_scope(normalized_url):continue
            if urlsplit(normalized_url).hostname not in page_hosts:
                warnings.append(f"Skipped pagination URL outside allowed page hosts: {normalized_url}")
                continue
            visited.add(normalized_url)
            try:
                page_robots = page_robots_for_url(normalized_url)
            except (FetchError, UnsafeUrlError, ValueError) as error:
                warnings.append(f"Could not establish robots policy for page {normalized_url}: {error}")
                retry_urls.add(normalized_url)
                if not isinstance(error,FetchError):retry_classification='defective'
                save_progress()
                continue
            if not page_robots.can_fetch(normalized_url):
                warnings.append(f"Skipped robots-disallowed page {normalized_url}.")
                continue
            previous = previous_by_url.get(normalized_url)
            # A completed snapshot may have been purged after RockDB copied
            # its prepared archive. The retained fingerprints still compare
            # captures, but a 304 needs bytes, so request a fresh response.
            conditional_headers = self._conditional_headers(previous) if previous and previous.content_storage_path.is_file() else {}
            try:
                result = page_fetcher.fetch(
                    normalized_url,
                    conditional_headers=conditional_headers,
                    extra_delay_seconds=page_robots.crawl_delay_seconds,
                    redirect_validator=validate_page_redirect,
                )
                if urlsplit(result.final_url).hostname not in page_hosts:
                    raise CaptureFailure(
                        f"Page redirect escaped allowed page hosts: {normalized_url} -> {result.final_url}."
                    )
                if result.status_code == 304:
                    if previous is None:
                        raise CaptureFailure(f"Received 304 for {normalized_url} without prior evidence.")
                    if not previous.content_storage_path.is_file():
                        result = page_fetcher.fetch(
                            normalized_url,
                            extra_delay_seconds=page_robots.crawl_delay_seconds,
                            redirect_validator=validate_page_redirect,
                        )
                        if result.status_code == 304:
                            raise CaptureFailure(f"Unconditional refetch returned 304 for {normalized_url}.")
                        if result.status_code != 200:
                            raise CaptureFailure(f"Could not refetch purged prior page {normalized_url}.")
                        page = self._page_from_result(result, normalized_url, retrieved_at, previous)
                    else:
                        page = self._page_from_previous(previous, result, retrieved_at)
                elif result.status_code in {404, 410}:
                    warnings.append(f"Page {normalized_url} returned HTTP {result.status_code}.")
                    continue
                elif not 200 <= result.status_code < 300:
                    warnings.append(f"Page {normalized_url} returned HTTP {result.status_code}.")
                    retry_urls.add(normalized_url)
                    save_progress()
                    continue
                elif result.media_type not in HTML_MEDIA_TYPES:
                    warnings.append(
                        f"Skipped non-HTML sitemap page {normalized_url} with media type {result.media_type}."
                    )
                    continue
                else:
                    page = self._page_from_result(result, normalized_url, retrieved_at, previous)
                    total_bytes += len(result.content)

                if limits.capture_assets and limits.max_assets_per_page:
                    assets, asset_bytes, discovery_bytes, asset_warnings, asset_blocks = self._capture_assets(
                        page,
                        asset_fetcher,
                        robots_by_origin,
                        discovery_artifacts,
                        user_agent_token,
                        asset_hosts,
                        limits,
                        captured_assets_by_url,
                        remaining_total_bytes=max(
                            0,
                            min(
                                limits.max_total_bytes - total_bytes,
                                limits.max_total_asset_bytes - total_asset_bytes,
                            ),
                        ),
                    )
                    page.relevant_assets = assets
                    total_bytes += asset_bytes
                    total_bytes += discovery_bytes
                    total_asset_bytes += asset_bytes
                    page.warnings.extend(asset_warnings)
                    captured_urls = {asset.url for asset in assets}
                    required_images = {_image_resource_key(link["url"]) for link in page.asset_links
                                       if link["kind"] == "image" and urlsplit(link['url']).hostname in asset_hosts}
                    captured_images = {_image_resource_key(asset.url) for asset in assets
                                       if asset.kind == "image"}
                    required_docs = {link["url"] for link in page.asset_links if
                                     link["kind"] == "document" and
                                     urlsplit(link["url"]).hostname in asset_hosts and
                                     not any(item.get('url')==link['url'] and
                                       item.get('inspection')=='excluded_before_download'
                                       for item in page.attachment_assessments)}
                    if required_images - captured_images or required_docs - captured_urls:
                        warnings.extend(f'{normalized_url}: {message}' for message in asset_warnings)
                        classification=('defective' if 'defective' in asset_blocks else
                                        'external' if 'external' in asset_blocks else 'working')
                        raise CaptureFailure('Required page assets are not yet captured',
                            reason='web_asset_capture_pending',classification=classification)
                from .visual_evidence import render as render_visual_evidence
                render_visual_evidence(page,self.store)
                total_bytes += page.visual_size_bytes
                pages.append(page)
                if limits.follow_next:
                    for next_url in page.next_links:
                        if next_url not in visited and next_url not in queue:
                            queue.append(next_url)
            except (FetchError, CaptureFailure, OSError, ValueError) as error:
                warnings.append(f"Could not capture {normalized_url}: {error}")
                retry_urls.add(normalized_url)
                classification=getattr(error,'classification','working' if isinstance(error,FetchError) else 'defective')
                if retry_classification!='defective' and classification!='working':
                    retry_classification=classification

            save_progress()
            if queue and self.monotonic() >= deadline - 60:
                if self.checkpoint_save:
                    raise CaptureYield('capture_quantum_complete')
                warnings.append("Capture time slice reached; remaining pages will be checked on a later run.")
                scope_complete = False
                break

            if total_bytes > limits.max_total_bytes:
                warnings.append(f"Total capture byte limit ({limits.max_total_bytes}) reached.")
                scope_complete = False
                break

        if queue and len(visited) >= limits.max_pages:
            warnings.append(f"Page count limit ({limits.max_pages}) reached while following pagination.")
            scope_complete = False
        if discovery_blocks and self.checkpoint_save:
            save_progress()
            reason,classification=max(discovery_blocks,key=lambda item:{'working':0,'external':1,'defective':2}[item[1]])
            raise CaptureYield(reason,retry_seconds=60,classification=classification)
        if discovery_blocks:
            scope_complete=False
        if retry_urls and self.checkpoint_save:
            save_progress()
            raise CaptureYield('capture_retry_pending',retry_seconds=60,classification=retry_classification)
        if retry_urls:
            scope_complete=False
        if not pages:
            raise CaptureFailure("Capture produced no reviewable HTML pages.")

        # Page-scoped asset and evidence warnings must also be visible in the
        # check summary; otherwise an operator can see a clean check even when
        # referenced PDFs or topo images were deliberately skipped.
        warnings.extend(
            f"{page.normalized_url}: {warning}"
            for page in pages
            for warning in page.warnings
        )
        warnings = list(dict.fromkeys(warnings))

        current_by_url = {page.normalized_url: page for page in pages}
        changes = self._changes(previous_by_url, current_by_url, include_removals=scope_complete)
        snapshot_sha256 = self._snapshot_sha256(start_url, pages)
        semantic_sha256 = self._source_semantic_sha256(start_url, pages)
        canonical_url = next(
            (
                page.canonical_url
                for page in pages
                if page.normalized_url == start_url and page.canonical_url
            ),
            pages[0].canonical_url or pages[0].final_url,
        )
        status = "completed" if scope_complete else "partial"
        capture_result = CaptureResult(
            source_url=start_url,
            canonical_url=canonical_url,
            retrieved_at=retrieved_at,
            pages=pages,
            discovery_artifacts=discovery_artifacts,
            changes=changes,
            snapshot_sha256=snapshot_sha256,
            semantic_sha256=semantic_sha256,
            status=status,
            warnings=warnings,
        )
        self._finalize_files(capture_result, job, limits)
        return capture_result

    @staticmethod
    def _conditional_headers(previous: PreviousPage | None) -> dict[str, str]:
        if previous is None:
            return {}
        headers: dict[str, str] = {}
        etag = previous.response_headers.get("etag")
        last_modified = previous.response_headers.get("last-modified")
        if isinstance(etag, str) and etag:
            headers["If-None-Match"] = etag
        if isinstance(last_modified, str) and last_modified:
            headers["If-Modified-Since"] = last_modified
        return headers

    def _page_from_result(
        self,
        result: Any,
        normalized_url: str,
        captured_at: datetime,
        previous: PreviousPage | None,
    ) -> CapturedPage:
        raw = self.store.put_blob(result.content)
        extracted = extract_html(result.content, result.final_url, self._encoding(result.headers))
        normalized = self.store.put_blob(extracted.normalized_html)
        return self._captured_page(
            result=result,
            normalized_url=normalized_url,
            captured_at=captured_at,
            extracted=extracted,
            raw=raw,
            normalized=normalized,
            previous=previous,
        )

    def _page_from_previous(
        self,
        previous: PreviousPage,
        result: Any,
        captured_at: datetime,
    ) -> CapturedPage:
        content = previous.content_storage_path.read_bytes()
        if sha256_bytes(content) != previous.content_sha256:
            raise CaptureFailure(f"Stored prior evidence failed SHA-256 validation for {previous.normalized_url}.")
        extracted = extract_html(content, previous.final_url, self._encoding(previous.response_headers))
        normalized = self.store.put_blob(extracted.normalized_html)
        raw = StoredContent(
            previous.content_sha256,
            previous.content_storage_path,
            len(content),
            f"blobs/sha256/{previous.content_sha256[:2]}/{previous.content_sha256}",
        )
        combined_headers = {str(key): str(value) for key, value in previous.response_headers.items()}
        combined_headers.update(result.headers)
        reused_result = type(result)(
            requested_url=result.requested_url,
            final_url=previous.final_url,
            status_code=previous.http_status,
            headers=combined_headers,
            content=content,
            redirect_chain=result.redirect_chain,
        )
        return self._captured_page(
            result=reused_result,
            normalized_url=previous.normalized_url,
            captured_at=captured_at,
            extracted=extracted,
            raw=raw,
            normalized=normalized,
            previous=previous,
        )

    @staticmethod
    def _captured_page(
        *,
        result: Any,
        normalized_url: str,
        captured_at: datetime,
        extracted: ExtractedHtml,
        raw: StoredContent,
        normalized: StoredContent,
        previous: PreviousPage | None,
    ) -> CapturedPage:
        return CapturedPage(
            requested_url=result.requested_url,
            normalized_url=normalized_url,
            final_url=result.final_url,
            canonical_url=extracted.canonical_url,
            title=extracted.title,
            locale=extracted.locale,
            hreflang=extracted.hreflang,
            http_status=result.status_code,
            media_type=result.media_type,
            response_headers=result.headers,
            raw_sha256=raw.sha256,
            raw_storage_path=raw.storage_path,
            raw_size_bytes=raw.size_bytes,
            normalized_sha256=normalized.sha256,
            normalized_storage_path=normalized.storage_path,
            normalized_size_bytes=normalized.size_bytes,
            normalized_text=extracted.normalized_text,
            text_blocks=extracted.text_blocks,
            tables=extracted.tables,
            next_links=extracted.next_links,
            asset_links=extracted.asset_links,
            semantic_sha256=extracted.semantic_sha256,
            captured_at=captured_at,
            previous_page_version_id=previous.page_version_id if previous else None,
        )

    def _capture_assets(
        self,
        page: CapturedPage,
        fetcher: SafeHttpFetcher,
        robots_by_origin: dict[str, RobotsRules],
        discovery_artifacts: list[DiscoveryArtifact],
        user_agent_token: str,
        allowed_asset_hosts: frozenset[str],
        limits: CaptureLimits,
        captured_assets_by_url: dict[str, CapturedAsset],
        *,
        remaining_total_bytes: int,
    ) -> tuple[list[CapturedAsset], int, int, list[str], list[str]]:
        from .html_extract import _wix_fit_dimensions
        assets: list[CapturedAsset] = []
        warnings: list[str] = []
        used_bytes = 0
        discovery_bytes = 0
        blocks: list[str] = []
        # Keep every discovered URL in evidence. Fetch the largest equivalent
        # whole-image fit first; skip smaller variants only after success.
        # Displayed src URLs, crops, effects and other formats stay independent.
        coverage: dict[tuple, list[tuple[int,int,CapturedAsset]]] = {}
        def remember(asset):
            spec=_wix_fit_dimensions(asset.url)
            if spec:
                key,width,height=spec
                coverage.setdefault(key,[]).append((width,height,asset))
        for asset in captured_assets_by_url.values():remember(asset)
        def priority(link):
            spec=_wix_fit_dimensions(link['url']) if link['kind']=='image' else None
            return (link['kind'],link.get('displayed')!='true',-spec[1]*spec[2] if spec else 0,link['url'])
        requests=0

        def asset_robots_for_url(url: str) -> RobotsRules:
            nonlocal discovery_bytes
            origin = self._origin(url)
            existing = robots_by_origin.get(origin)
            if existing is not None:
                return existing
            rules = fetch_robots(
                fetcher,
                url,
                user_agent_token,
                allow_unavailable_4xx=limits.allow_unavailable_asset_robots,
            )
            robots_by_origin[origin] = rules
            stored_robots = self.store.put_blob(rules.result.content)
            discovery_artifacts.append(
                self._discovery_artifact("asset_robots", rules.result, stored_robots)
            )
            discovery_bytes += len(rules.result.content)
            return rules

        def validate_asset_redirect(url: str) -> float:
            redirect_robots = asset_robots_for_url(url)
            if not redirect_robots.can_fetch(url):
                raise FetchError(f"Robots policy disallows redirected asset URL {url}.")
            return redirect_robots.crawl_delay_seconds

        for asset_link in sorted(page.asset_links,key=priority):
            asset_url = asset_link["url"]
            from .attachment_relevance import excluded_pdf_link
            excluded = excluded_pdf_link(page, asset_link)
            if excluded:
                if not any(item.get('url')==asset_url and item.get('inspection')=='excluded_before_download'
                           for item in page.attachment_assessments):
                    page.attachment_assessments.append(excluded)
                continue
            spec=_wix_fit_dimensions(asset_url) if asset_link['kind']=='image' else None
            if spec and asset_link.get('displayed')!='true':
                key,width,height=spec
                covering=next((asset for w,h,asset in coverage.get(key,[]) if w>=width and h>=height),None)
                if covering:
                    if not any(asset.url==covering.url for asset in assets):
                        if len(assets)>=limits.max_assets_per_page:
                            warnings.append(f"Referenced assets exceed the per-page capture limit ({limits.max_assets_per_page}).")
                            break
                        assets.append(covering)
                    continue
            cached_asset = captured_assets_by_url.get(asset_url)
            if cached_asset is not None:
                if any(asset.url==cached_asset.url for asset in assets):continue
                if len(assets)>=limits.max_assets_per_page:
                    warnings.append(f"Referenced assets exceed the per-page capture limit ({limits.max_assets_per_page}).")
                    break
                assets.append(cached_asset)
                continue
            if requests >= limits.max_assets_per_page or len(assets)>=limits.max_assets_per_page:
                warnings.append(f"Referenced assets exceed the per-page capture limit ({limits.max_assets_per_page}).")
                blocks.append('defective')
                break
            asset_host = urlsplit(asset_url).hostname
            if asset_host not in allowed_asset_hosts:
                warnings.append(f"Referenced asset host is not explicitly allowed: {asset_url}")
                continue
            try:
                asset_robots = asset_robots_for_url(asset_url)
            except (FetchError, UnsafeUrlError, ValueError) as error:
                warnings.append(f"Could not establish robots policy for asset {asset_url}: {error}")
                blocks.append('working' if isinstance(error,FetchError) else 'defective')
                continue
            if not asset_robots.can_fetch(asset_url):
                warnings.append(f"Referenced asset is robots-disallowed: {asset_url}")
                blocks.append('external')
                continue
            if used_bytes >= remaining_total_bytes:
                warnings.append("Asset capture stopped at the total capture byte limit.")
                blocks.append('defective')
                break
            try:
                requests+=1
                result = fetcher.fetch(
                    asset_url,
                    extra_delay_seconds=asset_robots.crawl_delay_seconds,
                    max_response_bytes=min(limits.max_asset_bytes, remaining_total_bytes - used_bytes),
                    redirect_validator=validate_asset_redirect,
                )
                retrieval_method = "direct"
                source_status_code = None
                if result.status_code == 400 and asset_link["kind"] == "image" and limits.wix_original_fallback:
                    original_url = _wix_original_media_url(asset_url)
                    if original_url:
                        source_status_code = result.status_code
                        result = fetcher.fetch(
                            original_url,
                            extra_delay_seconds=asset_robots.crawl_delay_seconds,
                            max_response_bytes=min(limits.max_asset_bytes, remaining_total_bytes - used_bytes),
                            redirect_validator=validate_asset_redirect,
                        )
                        retrieval_method = "wix_original_media_fallback_v1"
                if urlsplit(result.final_url).hostname not in allowed_asset_hosts:
                    raise FetchError(
                        f"Asset redirect escaped allowed asset hosts: {asset_url} -> {result.final_url}."
                    )
                if not 200 <= result.status_code < 300:
                    warnings.append(f"Asset {asset_url} returned HTTP {result.status_code}.")
                    blocks.append('working' if result.status_code>=500 or result.status_code==429 else 'external')
                    continue
                if not (
                    result.media_type.startswith("image/")
                    or result.media_type
                    in {"application/pdf", "application/vnd.google-earth.kml+xml", "application/vnd.google-earth.kmz"}
                ):
                    warnings.append(f"Asset {asset_url} has unsupported media type {result.media_type}.")
                    blocks.append('external')
                    continue
                stored = self.store.put_blob(result.content)
                used_bytes += len(result.content)
                captured_asset = CapturedAsset(
                        kind=asset_link["kind"],
                        url=asset_url,
                        final_url=result.final_url,
                        media_type=result.media_type,
                        sha256=stored.sha256,
                        storage_path=stored.storage_path,
                        size_bytes=stored.size_bytes,
                        response_headers=result.headers,
                        retrieval_method=retrieval_method,
                        source_status_code=source_status_code,
                    )
                assets.append(captured_asset)
                captured_assets_by_url[asset_url] = captured_asset
                remember(captured_asset)
                if retrieval_method != "direct":
                    warnings.append(
                        f"Asset rendition {asset_url} returned HTTP {source_status_code}; "
                        f"captured original Wix media object at {result.final_url}."
                    )
            except (FetchError, UnsafeUrlError, ValueError) as error:
                warnings.append(f"Could not capture asset {asset_url}: {error}")
                blocks.append('working' if isinstance(error,FetchError) else 'defective')
        return assets, used_bytes, discovery_bytes, warnings, blocks

    @staticmethod
    def _configured_hosts(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        hosts: list[str] = []
        for item in value:
            host = str(item).strip().lower().rstrip(".")
            if not host:
                continue
            try:
                hosts.append(host.encode("idna").decode("ascii"))
            except UnicodeError:
                continue
        return list(dict.fromkeys(hosts))

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlsplit(canonicalize_url(url))
        return f"{parsed.scheme}://{parsed.netloc}"

    @staticmethod
    def _encoding(headers: dict[str, Any]) -> str:
        content_type = str(headers.get("content-type") or "")
        for part in content_type.split(";")[1:]:
            key, separator, value = part.strip().partition("=")
            if separator and key.casefold() == "charset" and value.strip():
                return value.strip().strip('"\'')
        return "utf-8"

    @staticmethod
    def _discovery_artifact(kind: str, result: Any, stored: StoredContent) -> DiscoveryArtifact:
        return DiscoveryArtifact(
            kind=kind,
            url=result.final_url,
            status_code=result.status_code,
            media_type=result.media_type,
            sha256=stored.sha256,
            storage_path=stored.storage_path,
            size_bytes=stored.size_bytes,
            headers=result.headers,
        )

    @staticmethod
    def _snapshot_sha256(source_url: str, pages: list[CapturedPage]) -> str:
        payload = {
            "schemaVersion": WEB_SNAPSHOT_EVIDENCE_SCHEMA_VERSION,
            "sourceUrl": source_url,
            "pages": sorted(
                (
                    {
                        "normalizedHtmlSha256": page.normalized_sha256,
                        "rawHtmlSha256": page.raw_sha256,
                        "url": page.normalized_url,
                    }
                    for page in pages
                ),
                key=lambda item: item["url"],
            ),
        }
        return sha256_bytes(canonical_json_bytes(payload))

    @staticmethod
    def _source_semantic_sha256(source_url: str, pages: list[CapturedPage]) -> str:
        payload = {
            "sourceUrl": source_url,
            "pages": sorted(
                (
                    {
                        "changeFingerprintSha256": page.change_fingerprint_sha256,
                        "url": page.normalized_url,
                    }
                    for page in pages
                ),
                key=lambda item: item["url"],
            ),
        }
        return sha256_bytes(canonical_json_bytes(payload))

    @staticmethod
    def _is_safety_sensitive(page: CapturedPage) -> bool:
        return page.safety_sensitive

    def _changes(
        self,
        previous_by_url: dict[str, PreviousPage],
        current_by_url: dict[str, CapturedPage],
        *,
        include_removals: bool,
    ) -> list[dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        for url in sorted(current_by_url):
            current = current_by_url[url]
            previous = previous_by_url.get(url)
            previous_fingerprint = previous.change_fingerprint_sha256 if previous else None
            if previous is None:
                change_type = "added"
            elif previous_fingerprint == current.change_fingerprint_sha256:
                continue
            else:
                change_type = "modified"
            safety_sensitive = self._is_safety_sensitive(current)
            changes.append(
                {
                    "normalizedUrl": url,
                    "changeType": change_type,
                    "previousPageVersionId": previous.page_version_id if previous else None,
                    "previousSemanticSha256": previous.semantic_sha256 if previous else None,
                    "previousChangeFingerprintSha256": previous_fingerprint,
                    "currentSemanticSha256": current.semantic_sha256,
                    "currentChangeFingerprintSha256": current.change_fingerprint_sha256,
                    "safetySensitive": safety_sensitive,
                    "riskClass": "high" if safety_sensitive else "low",
                }
            )
        if include_removals:
            for url in sorted(set(previous_by_url) - set(current_by_url)):
                previous = previous_by_url[url]
                safety_sensitive = previous.safety_sensitive or has_safety_sensitive_content(
                    url,
                    previous.title,
                )
                changes.append(
                    {
                        "normalizedUrl": url,
                        "changeType": "removed",
                        "previousPageVersionId": previous.page_version_id,
                        "previousSemanticSha256": previous.semantic_sha256,
                        "previousChangeFingerprintSha256": previous.change_fingerprint_sha256,
                        "currentSemanticSha256": None,
                        "currentChangeFingerprintSha256": None,
                        "safetySensitive": safety_sensitive,
                        "riskClass": "high" if safety_sensitive else "low",
                    }
                )
        return changes

    def _finalize_files(self, result: CaptureResult, job: CheckJob, limits: CaptureLimits) -> None:
        manifest = self._manifest(result, job, limits)
        manifest_stored = self.store.put_manifest(manifest)
        result.manifest = manifest
        result.manifest_sha256 = manifest_stored.sha256
        result.manifest_storage_path = manifest_stored.storage_path

        # Unchanged observations remain first-class immutable snapshots, but do
        # not need another ZIP containing the same content-addressed evidence.
        # The standalone manifest and page-version metadata retain references
        # to the discovery, HTML, normalized HTML, and asset blobs.
        if not result.changed:
            return

        evidence: dict[str, StoredContent] = {}
        for item in result.discovery_artifacts:
            stored = StoredContent(
                item.sha256,
                item.storage_path,
                item.size_bytes,
                f"blobs/sha256/{item.sha256[:2]}/{item.sha256}",
            )
            evidence[stored.archive_path] = stored
        for page in result.pages:
            if page.screenshot_sha256 and page.screenshot_storage_path:
                digest=page.screenshot_sha256
                evidence[f'blobs/sha256/{digest[:2]}/{digest}']=StoredContent(digest,page.screenshot_storage_path,
                    page.visual_size_bytes,f'blobs/sha256/{digest[:2]}/{digest}')
            for sha256, path, size in (
                (page.raw_sha256, page.raw_storage_path, page.raw_size_bytes),
                (page.normalized_sha256, page.normalized_storage_path, page.normalized_size_bytes),
            ):
                stored = StoredContent(sha256, path, size, f"blobs/sha256/{sha256[:2]}/{sha256}")
                evidence[stored.archive_path] = stored
            for asset in page.relevant_assets:
                stored = StoredContent(
                    asset.sha256,
                    asset.storage_path,
                    asset.size_bytes,
                    f"blobs/sha256/{asset.sha256[:2]}/{asset.sha256}",
                )
                evidence[stored.archive_path] = stored
        archive = self.store.put_archive(manifest_content=manifest_stored, evidence=evidence.values())
        result.archive_sha256 = archive.sha256
        result.archive_storage_path = archive.storage_path

    def _manifest(self, result: CaptureResult, job: CheckJob, limits: CaptureLimits) -> dict[str, Any]:
        from .attachment_relevance import assess_pdf_attachments
        assess_pdf_attachments(result.pages)
        return {
            "schemaVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
            "sourceUrl": result.source_url,
            "canonicalUrl": result.canonical_url,
            "retrievedAt": result.retrieved_at.isoformat(),
            "snapshotSha256": result.snapshot_sha256,
            "semanticSha256": result.semantic_sha256,
            "status": result.status,
            "capture": {
                "renderer": "http-ssr",
                "userAgent": self.config.user_agent,
                "discoveryMode": limits.discovery_mode,
                "followNext": limits.follow_next,
                "captureAssets": limits.capture_assets,
                "imageCoverageMethod": "wix-media-object-v1",
                "renditionSelection": "wix-fit-dominance-v1",
                "allowUnavailableAssetRobots": limits.allow_unavailable_asset_robots,
                "wixOriginalFallback": limits.wix_original_fallback,
                "maxPages": limits.max_pages,
                "maxResponseBytes": limits.max_response_bytes,
                "maxTotalBytes": limits.max_total_bytes,
                "maxTotalAssetBytes": limits.max_total_asset_bytes,
                "maxAssetsPerPage": limits.max_assets_per_page,
                "maxAssetBytes": limits.max_asset_bytes,
                "maxSitemaps": limits.max_sitemaps,
                "maxSitemapDepth": limits.max_sitemap_depth,
                "allowedHosts": self._configured_hosts(job.crawl_config.get("allowedHosts")),
                "allowedAssetHosts": self._configured_hosts(job.crawl_config.get("allowedAssetHosts")),
            },
            "rights": {"classification": job.source_rights},
            "discoveryArtifacts": [self._manifest_discovery(item) for item in result.discovery_artifacts],
            "pages": [self._manifest_page(index, page) for index, page in enumerate(result.pages, start=1)],
            "changes": result.changes,
            "warnings": result.warnings,
        }

    @staticmethod
    def _manifest_discovery(item: DiscoveryArtifact) -> dict[str, Any]:
        return {
            "kind": item.kind,
            "url": item.url,
            "statusCode": item.status_code,
            "mediaType": item.media_type,
            "sha256": item.sha256,
            "sizeBytes": item.size_bytes,
            "storagePath": f"blobs/sha256/{item.sha256[:2]}/{item.sha256}",
            "responseHeaders": item.headers,
        }

    @staticmethod
    def _manifest_page(page_number: int, page: CapturedPage) -> dict[str, Any]:
        return {
            "pageNumber": page_number,
            "pageKey": page.page_key,
            "url": page.requested_url,
            "normalizedUrl": page.normalized_url,
            "finalUrl": page.final_url,
            "canonicalUrl": page.canonical_url,
            "sourceTitle": page.title,
            "locale": page.locale,
            "hreflang": page.hreflang,
            "statusCode": page.http_status,
            "contentType": page.media_type,
            "capturedAt": page.captured_at.isoformat(),
            "etag": page.response_headers.get("etag"),
            "lastModified": page.response_headers.get("last-modified"),
            "responseHeaders": page.response_headers,
            "rawHtml": {
                "mediaType": page.media_type,
                "sha256": page.raw_sha256,
                "sizeBytes": page.raw_size_bytes,
                "storagePath": f"blobs/sha256/{page.raw_sha256[:2]}/{page.raw_sha256}",
            },
            "normalizedHtml": {
                "mediaType": "text/html; profile=semantic-normalized-v1",
                "sha256": page.normalized_sha256,
                "sizeBytes": page.normalized_size_bytes,
                "storagePath": f"blobs/sha256/{page.normalized_sha256[:2]}/{page.normalized_sha256}",
            },
            "semanticSha256": page.semantic_sha256,
            "relevantAssetSha256s": page.relevant_asset_sha256s,
            "changeFingerprintSha256": page.change_fingerprint_sha256,
            "normalizedText": page.normalized_text,
            "textBlocks": page.text_blocks,
            "tables": page.tables,
            "links": {"next": page.next_links, "assets": page.asset_links},
            "attachmentAssessments": page.attachment_assessments,
            "relevantAssets": [
                {
                    "kind": asset.kind,
                    "url": asset.url,
                    "finalUrl": asset.final_url,
                    "mediaType": asset.media_type,
                    "sha256": asset.sha256,
                    "sizeBytes": asset.size_bytes,
                    "storagePath": f"blobs/sha256/{asset.sha256[:2]}/{asset.sha256}",
                    "retrievalMethod": asset.retrieval_method,
                    "sourceStatusCode": asset.source_status_code,
                }
                for asset in page.relevant_assets
            ],
            "warnings": page.warnings,
            "visualEvidence": {"renderer":"captured-html-print-v1","mediaType":"image/png",
                "sha256":page.screenshot_sha256,"sizeBytes":page.visual_size_bytes,
                "width":page.visual_width,"height":page.visual_height,
                "locations":page.visual_locations,
                "storagePath":f'blobs/sha256/{page.screenshot_sha256[:2]}/{page.screenshot_sha256}'} if page.screenshot_sha256 else None,
        }

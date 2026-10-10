from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WEB_SNAPSHOT_SCHEMA_VERSION = "web-capture-v1"
WEB_SNAPSHOT_EVIDENCE_SCHEMA_VERSION = "web-capture-evidence-v1"
WEB_SNAPSHOT_MEDIA_TYPE = "application/vnd.climbing-guide.web-snapshot+zip"
SAFETY_TERMS = frozenset({
    "access",
    "acesso",
    "anchor",
    "ancoragem",
    "bolt condition",
    "condição das ancoragens",
    "danger",
    "hazard",
    "perigo",
    "restriction",
    "restrição",
    "restrições",
    "seasonal",
    "safety",
    "segurança",
})


def has_safety_sensitive_content(*values: str | None) -> bool:
    haystack = "\n".join(value or "" for value in values).casefold()
    return any(term in haystack for term in SAFETY_TERMS)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class CheckJob:
    check_id: str
    source_id: str
    display_name: str
    start_url: str
    normalized_url: str
    trigger_kind: str
    crawl_config: dict[str, Any]
    source_rights: str
    check_interval_minutes: int
    lease_token: str = ""
    attempt_count: int = 0
    fresh_processing_run: bool = False


@dataclass(frozen=True)
class PreviousPage:
    page_version_id: str
    requested_url: str
    normalized_url: str
    final_url: str
    canonical_url: str | None
    title: str | None
    media_type: str
    http_status: int
    content_sha256: str
    content_storage_path: Path
    semantic_sha256_value: str
    relevant_asset_sha256s: list[str]
    change_fingerprint_sha256: str
    response_headers: dict[str, Any]
    capture_metadata: dict[str, Any]
    safety_sensitive: bool = False

    @property
    def semantic_sha256(self) -> str | None:
        value = self.semantic_sha256_value or self.capture_metadata.get("semanticSha256")
        return value if isinstance(value, str) and value else None


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    content: bytes
    redirect_chain: tuple[str, ...] = ()

    @property
    def media_type(self) -> str:
        return self.headers.get("content-type", "application/octet-stream").split(";", 1)[0].strip().lower()


@dataclass
class CapturedPage:
    requested_url: str
    normalized_url: str
    final_url: str
    canonical_url: str | None
    title: str | None
    locale: str | None
    hreflang: list[dict[str, str]]
    http_status: int
    media_type: str
    response_headers: dict[str, str]
    raw_sha256: str
    raw_storage_path: Path
    raw_size_bytes: int
    normalized_sha256: str
    normalized_storage_path: Path
    normalized_size_bytes: int
    normalized_text: str
    text_blocks: list[dict[str, Any]]
    tables: list[dict[str, Any]]
    next_links: list[str]
    asset_links: list[dict[str, str]]
    semantic_sha256: str
    captured_at: datetime
    relevant_assets: list[CapturedAsset] = field(default_factory=list)
    attachment_assessments: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    previous_page_version_id: str | None = None
    page_version_id: str | None = None
    screenshot_sha256: str | None = None
    screenshot_storage_path: Path | None = None
    visual_width: int | None = None
    visual_height: int | None = None
    visual_size_bytes: int = 0
    visual_locations: dict[str, Any] | None = None

    @property
    def page_key(self) -> str:
        import hashlib

        return hashlib.sha256(self.normalized_url.encode("utf-8")).hexdigest()

    @property
    def relevant_asset_sha256s(self) -> list[str]:
        return sorted({asset.sha256 for asset in self.relevant_assets})

    @property
    def safety_sensitive(self) -> bool:
        return has_safety_sensitive_content(self.normalized_url, self.title, self.normalized_text)

    @property
    def change_fingerprint_sha256(self) -> str:
        import hashlib
        import json

        payload = {
            "visualEvidenceSha256": self.screenshot_sha256,
            "relevantAssetSha256s": self.relevant_asset_sha256s,
            "semanticSha256": self.semantic_sha256,
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class DiscoveryArtifact:
    kind: str
    url: str
    status_code: int
    media_type: str
    sha256: str
    storage_path: Path
    size_bytes: int
    headers: dict[str, str]


@dataclass(frozen=True)
class CapturedAsset:
    kind: str
    url: str
    final_url: str
    media_type: str
    sha256: str
    storage_path: Path
    size_bytes: int
    response_headers: dict[str, str]
    retrieval_method: str = "direct"
    source_status_code: int | None = None


@dataclass
class CaptureResult:
    source_url: str
    canonical_url: str
    retrieved_at: datetime
    pages: list[CapturedPage]
    discovery_artifacts: list[DiscoveryArtifact]
    changes: list[dict[str, Any]]
    snapshot_sha256: str
    semantic_sha256: str
    status: str
    warnings: list[str]
    manifest: dict[str, Any] | None = None
    manifest_sha256: str | None = None
    manifest_storage_path: Path | None = None
    archive_sha256: str | None = None
    archive_storage_path: Path | None = None

    @property
    def changed(self) -> bool:
        return bool(self.changes)

"""Parser input records shared by the historical worker and the v3 engine.

Importing a deterministic parser must not require a live worker's database,
settings, credentials, or optional OCR runtime.
"""
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IngestionJob:
    run_id: str
    source_document_id: str
    storage_path: str
    media_type: str
    original_filename: str
    source_sha256: str | None = None
    service_class: str = "foreground"
    next_page_number: int = 1


@dataclass(frozen=True)
class PageArtifact:
    page_number: int
    width: int | None
    height: int | None
    image_storage_path: str | None
    text_content: str | None
    artifact: dict[str, Any]
    source_page_id: str | None = None

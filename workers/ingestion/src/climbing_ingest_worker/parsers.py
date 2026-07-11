from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image


@dataclass(frozen=True)
class PageArtifact:
    page_number: int
    width: int | None
    height: int | None
    text_content: str | None
    artifact: dict[str, Any]


class DocumentParser(Protocol):
    name: str

    def can_parse(self, media_type: str, path: Path) -> bool:
        ...

    def parse(self, media_type: str, path: Path) -> list[PageArtifact]:
        ...


class ImageMetadataParser:
    name = "image-metadata"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return media_type.startswith("image/")

    def parse(self, media_type: str, path: Path) -> list[PageArtifact]:
        with Image.open(path) as image:
            width, height = image.size
            return [
                PageArtifact(
                    page_number=1,
                    width=width,
                    height=height,
                    text_content=None,
                    artifact={
                        "parser": self.name,
                        "mediaType": media_type,
                        "regions": [],
                        "textBlocks": [],
                        "tables": [],
                        "imageRegions": [
                            {
                                "kind": "source_image",
                                "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1},
                            }
                        ],
                        "confidence": 0.4,
                    },
                )
            ]


class PdfPlaceholderParser:
    name = "pdf-placeholder"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return media_type == "application/pdf" or path.suffix.lower() == ".pdf"

    def parse(self, media_type: str, path: Path) -> list[PageArtifact]:
        return [
            PageArtifact(
                page_number=1,
                width=None,
                height=None,
                text_content=None,
                artifact={
                    "parser": self.name,
                    "mediaType": media_type,
                    "regions": [],
                    "textBlocks": [],
                    "tables": [],
                    "imageRegions": [],
                    "warnings": [
                        "PDF parser integration is not enabled yet. Wire Docling, pdfplumber, OCRmyPDF, or Tesseract here."
                    ],
                    "confidence": 0.1,
                },
            )
        ]


class FallbackParser:
    name = "fallback"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return True

    def parse(self, media_type: str, path: Path) -> list[PageArtifact]:
        return [
            PageArtifact(
                page_number=1,
                width=None,
                height=None,
                text_content=None,
                artifact={
                    "parser": self.name,
                    "mediaType": media_type,
                    "regions": [],
                    "textBlocks": [],
                    "tables": [],
                    "imageRegions": [],
                    "warnings": ["No parser recognized this file. Stored a placeholder artifact."],
                    "confidence": 0.05,
                },
            )
        ]


def default_parsers() -> list[DocumentParser]:
    return [
        ImageMetadataParser(),
        PdfPlaceholderParser(),
        FallbackParser(),
    ]

def parse_document(media_type: str, path: Path) -> list[PageArtifact]:
    for parser in default_parsers():
        if parser.can_parse(media_type, path):
            return parser.parse(media_type, path)
    raise RuntimeError(f"No parser available for {media_type} at {path}")


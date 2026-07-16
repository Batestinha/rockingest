from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class PageArtifact:
    page_number: int
    width: int | None
    height: int | None
    image_storage_path: str | None
    text_content: str | None
    artifact: dict[str, Any]


class DocumentParser(Protocol):
    name: str

    def can_parse(self, media_type: str, path: Path) -> bool:
        ...

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
        ...


def normalize_bbox(left: float, top: float, width: float, height: float, page_width: float, page_height: float) -> dict[str, float]:
    if page_width <= 0 or page_height <= 0:
        return {"x": 0, "y": 0, "width": 0, "height": 0}

    return {
        "x": max(0, min(1, left / page_width)),
        "y": max(0, min(1, top / page_height)),
        "width": max(0, min(1, width / page_width)),
        "height": max(0, min(1, height / page_height)),
    }


def page_image_path(storage_dir: Path, source_document_id: str, page_number: int) -> Path:
    page_dir = storage_dir / "pages" / source_document_id
    page_dir.mkdir(parents=True, exist_ok=True)
    return page_dir / f"page-{page_number:04d}.png"


def ocr_image(image: Any, *, page_width: int, page_height: int) -> tuple[str, list[dict[str, Any]], float | None]:
    import pytesseract
    from pytesseract import Output

    data = pytesseract.image_to_data(image, output_type=Output.DICT)
    line_map: dict[tuple[int, int, int], dict[str, Any]] = {}

    for index, raw_text in enumerate(data.get("text", [])):
        text = str(raw_text).strip()
        if not text:
            continue

        try:
            confidence = float(data["conf"][index])
        except (TypeError, ValueError):
            confidence = -1

        left = int(data["left"][index])
        top = int(data["top"][index])
        width = int(data["width"][index])
        height = int(data["height"][index])
        key = (
            int(data["block_num"][index]),
            int(data["par_num"][index]),
            int(data["line_num"][index]),
        )

        entry = line_map.setdefault(
            key,
            {
                "kind": "ocr_line",
                "words": [],
                "confidences": [],
                "left": left,
                "top": top,
                "right": left + width,
                "bottom": top + height,
            },
        )
        entry["words"].append(text)
        if confidence >= 0:
            entry["confidences"].append(confidence / 100)
        entry["left"] = min(entry["left"], left)
        entry["top"] = min(entry["top"], top)
        entry["right"] = max(entry["right"], left + width)
        entry["bottom"] = max(entry["bottom"], top + height)

    text_blocks: list[dict[str, Any]] = []
    confidence_values: list[float] = []
    for entry in line_map.values():
        confidence = (
            sum(entry["confidences"]) / len(entry["confidences"])
            if entry["confidences"]
            else None
        )
        if confidence is not None:
            confidence_values.append(confidence)

        text_blocks.append(
            {
                "kind": "ocr_line",
                "text": " ".join(entry["words"]),
                "boundingBox": normalize_bbox(
                    entry["left"],
                    entry["top"],
                    entry["right"] - entry["left"],
                    entry["bottom"] - entry["top"],
                    page_width,
                    page_height,
                ),
                "confidence": confidence,
            }
        )

    text_blocks.sort(key=lambda block: (block["boundingBox"]["y"], block["boundingBox"]["x"]))
    text_content = "\n".join(block["text"] for block in text_blocks)
    average_confidence = sum(confidence_values) / len(confidence_values) if confidence_values else None
    return text_content, text_blocks, average_confidence


def group_pdf_words(words: list[dict[str, Any]], page_width: float, page_height: float) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for word in words:
        text = str(word.get("text", "")).strip()
        if not text:
            continue

        top = float(word.get("top", 0))
        matching_line = next((line for line in lines if abs(line["top"] - top) <= 3), None)
        if matching_line is None:
            matching_line = {
                "kind": "pdf_text_line",
                "words": [],
                "top": top,
                "left": float(word.get("x0", 0)),
                "right": float(word.get("x1", 0)),
                "bottom": float(word.get("bottom", top)),
            }
            lines.append(matching_line)

        matching_line["words"].append(
            {
                "text": text,
                "x0": float(word.get("x0", 0)),
                "x1": float(word.get("x1", 0)),
                "top": top,
                "bottom": float(word.get("bottom", top)),
                "upright": bool(word.get("upright", True)),
                "direction": word.get("direction"),
            }
        )
        matching_line["left"] = min(matching_line["left"], float(word.get("x0", 0)))
        matching_line["right"] = max(matching_line["right"], float(word.get("x1", 0)))
        matching_line["bottom"] = max(matching_line["bottom"], float(word.get("bottom", top)))

    text_blocks: list[dict[str, Any]] = []
    for line in lines:
        line["words"].sort(key=lambda word: word["x0"])
        text_blocks.append(
            {
                "kind": "pdf_text_line",
                "text": " ".join(word["text"] for word in line["words"]),
                "boundingBox": normalize_bbox(
                    line["left"],
                    line["top"],
                    line["right"] - line["left"],
                    line["bottom"] - line["top"],
                    page_width,
                    page_height,
                ),
                "confidence": 0.98,
                "words": [
                    {
                        "text": word["text"],
                        "boundingBox": normalize_bbox(
                            word["x0"],
                            word["top"],
                            word["x1"] - word["x0"],
                            word["bottom"] - word["top"],
                            page_width,
                            page_height,
                        ),
                        "upright": word["upright"],
                        "direction": word["direction"],
                    }
                    for word in line["words"]
                ],
            }
        )

    text_blocks.sort(key=lambda block: (block["boundingBox"]["y"], block["boundingBox"]["x"]))
    return text_blocks


class ImageMetadataParser:
    name = "image-tesseract"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return media_type.startswith("image/")

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            width, height = image.size
            text_content, text_blocks, ocr_confidence = ocr_image(image, page_width=width, page_height=height)
            return [
                PageArtifact(
                    page_number=1,
                    width=width,
                    height=height,
                    image_storage_path=str(path),
                    text_content=text_content,
                    artifact={
                        "parser": self.name,
                        "mediaType": media_type,
                        "regions": [],
                        "textBlocks": text_blocks,
                        "tables": [],
                        "imageRegions": [
                            {
                                "kind": "source_image",
                                "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1},
                            }
                        ],
                        "confidence": ocr_confidence if ocr_confidence is not None else 0.35,
                    },
                )
            ]


class PdfTextAndOcrParser:
    name = "pdfplumber-tesseract"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return media_type == "application/pdf" or path.suffix.lower() == ".pdf"

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
        import pdfplumber
        from pdf2image import convert_from_path

        artifacts: list[PageArtifact] = []
        with pdfplumber.open(path) as pdf:
            rendered_pages = convert_from_path(path, dpi=180, fmt="png")
            for index, page in enumerate(pdf.pages):
                page_number = index + 1
                page_width = float(page.width)
                page_height = float(page.height)
                rendered_image = rendered_pages[index].convert("RGB") if index < len(rendered_pages) else None
                rendered_path = page_image_path(storage_dir, source_document_id, page_number)
                if rendered_image is not None:
                    rendered_image.save(rendered_path)

                warnings: list[str] = []
                words = page.extract_words() or []
                text_blocks = group_pdf_words(words, page_width, page_height)
                text_content = "\n".join(block["text"] for block in text_blocks)
                extractor_mode = "pdf_text"
                confidence = 0.95 if text_blocks else 0.35

                if not text_blocks and rendered_image is not None:
                    text_content, text_blocks, ocr_confidence = ocr_image(
                        rendered_image,
                        page_width=rendered_image.width,
                        page_height=rendered_image.height,
                    )
                    extractor_mode = "ocr_rendered_page"
                    confidence = ocr_confidence if ocr_confidence is not None else 0.35

                if rendered_image is None:
                    warnings.append("Could not render PDF page image with Poppler.")

                artifacts.append(
                    PageArtifact(
                        page_number=page_number,
                        width=int(rendered_image.width) if rendered_image else int(page_width),
                        height=int(rendered_image.height) if rendered_image else int(page_height),
                        image_storage_path=str(rendered_path) if rendered_image else None,
                        text_content=text_content,
                        artifact={
                            "parser": self.name,
                            "mode": extractor_mode,
                            "mediaType": media_type,
                            "regions": [],
                            "textBlocks": text_blocks,
                            "tables": [],
                            "imageRegions": [
                                {
                                    "kind": "rendered_page",
                                    "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1},
                                }
                            ]
                            if rendered_image
                            else [],
                            "warnings": warnings,
                            "confidence": confidence,
                        },
                    )
                )

        return artifacts


class FallbackParser:
    name = "fallback"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return True

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
        return [
            PageArtifact(
                page_number=1,
                width=None,
                height=None,
                image_storage_path=None,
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
        PdfTextAndOcrParser(),
        FallbackParser(),
    ]

def parse_document(media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
    for parser in default_parsers():
        if parser.can_parse(media_type, path):
            return parser.parse(media_type, path, storage_dir, source_document_id)
    raise RuntimeError(f"No parser available for {media_type} at {path}")

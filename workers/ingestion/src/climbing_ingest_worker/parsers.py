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


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace("\n", " ").split())


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _obj_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _page_number_from_item(item: Any) -> int:
    provenance = _obj_value(item, "prov", [])
    if isinstance(provenance, list) and provenance:
        page_no = _number(_obj_value(provenance[0], "page_no"))
        if page_no is not None and page_no >= 1:
            return int(page_no)
    return 1


def _page_size(page: Any) -> tuple[int | None, int | None]:
    size = _obj_value(page, "size")
    width = _number(_obj_value(size, "width"))
    height = _number(_obj_value(size, "height"))
    return (
        int(round(width)) if width is not None and width > 0 else None,
        int(round(height)) if height is not None and height > 0 else None,
    )


def _bbox_from_docling(value: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    if page_width is None or page_height is None:
        return None

    left = _number(_obj_value(value, "l"))
    top = _number(_obj_value(value, "t"))
    right = _number(_obj_value(value, "r"))
    bottom = _number(_obj_value(value, "b"))
    if left is None or top is None or right is None or bottom is None:
        return None

    origin = str(_obj_value(value, "coord_origin", "TOPLEFT")).upper()
    if "BOTTOMLEFT" in origin:
        top, bottom = page_height - bottom, page_height - top

    return normalize_bbox(left, top, right - left, bottom - top, page_width, page_height)


def _item_bbox(item: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    provenance = _obj_value(item, "prov", [])
    if not isinstance(provenance, list) or not provenance:
        return None
    return _bbox_from_docling(_obj_value(provenance[0], "bbox"), page_width=page_width, page_height=page_height)


def _row_bbox(cells: list[dict[str, Any]]) -> dict[str, float] | None:
    boxes = [cell.get("boundingBox") for cell in cells if isinstance(cell.get("boundingBox"), dict)]
    if not boxes:
        return None
    left = min(float(box.get("x") or 0) for box in boxes)
    top = min(float(box.get("y") or 0) for box in boxes)
    right = max(float(box.get("x") or 0) + float(box.get("width") or 0) for box in boxes)
    bottom = max(float(box.get("y") or 0) + float(box.get("height") or 0) for box in boxes)
    return {
        "x": max(0, min(1, left)),
        "y": max(0, min(1, top)),
        "width": max(0, min(1, right - left)),
        "height": max(0, min(1, bottom - top)),
    }


def _table_cell_text(cell: Any) -> str:
    for key in ("text", "content", "value"):
        text = _clean_text(_obj_value(cell, key))
        if text:
            return text
    return ""


def _table_cell_bbox(cell: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    return _bbox_from_docling(_obj_value(cell, "bbox"), page_width=page_width, page_height=page_height)


def _table_cells(item: Any) -> list[Any]:
    data = _obj_value(item, "data")
    cells = _obj_value(data, "table_cells")
    if isinstance(cells, list):
        return cells
    cells = _obj_value(data, "grid")
    if isinstance(cells, list):
        flattened: list[Any] = []
        for row in cells:
            if isinstance(row, list):
                flattened.extend(row)
        return flattened
    return []


def _cell_index(cell: Any, *keys: str) -> int | None:
    for key in keys:
        value = _number(_obj_value(cell, key))
        if value is not None and value >= 0:
            return int(value)
    return None


def _table_rows_from_cells(item: Any, *, page_width: int | None, page_height: int | None) -> list[dict[str, Any]]:
    rows: dict[int, list[dict[str, Any]]] = {}
    for index, cell in enumerate(_table_cells(item)):
        text = _table_cell_text(cell)
        row_index = _cell_index(cell, "start_row_offset_idx", "row", "row_index")
        column_index = _cell_index(cell, "start_col_offset_idx", "col", "column_index")
        if row_index is None:
            row_index = index
        if column_index is None:
            column_index = 0
        normalized_cell: dict[str, Any] = {
            "rowIndex": row_index,
            "columnIndex": column_index,
            "text": text,
        }
        bbox = _table_cell_bbox(cell, page_width=page_width, page_height=page_height)
        if bbox is not None:
            normalized_cell["boundingBox"] = bbox
        rows.setdefault(row_index, []).append(normalized_cell)

    normalized_rows: list[dict[str, Any]] = []
    for row_index in sorted(rows):
        cells = sorted(rows[row_index], key=lambda cell: int(cell.get("columnIndex") or 0))
        row_text = " ".join(cell["text"] for cell in cells if cell.get("text"))
        row: dict[str, Any] = {
            "rowIndex": row_index,
            "text": row_text,
            "cells": cells,
        }
        bbox = _row_bbox(cells)
        if bbox is not None:
            row["boundingBox"] = bbox
        normalized_rows.append(row)
    return normalized_rows


def _dataframe_rows(item: Any, document: Any) -> list[dict[str, Any]]:
    try:
        dataframe = item.export_to_dataframe(doc=document)
    except Exception:
        return []

    try:
        values = dataframe.fillna("").astype(str).values.tolist()
    except Exception:
        return []

    rows: list[dict[str, Any]] = []
    for row_index, values_row in enumerate(values):
        cells = [
            {
                "rowIndex": row_index,
                "columnIndex": column_index,
                "text": _clean_text(value),
            }
            for column_index, value in enumerate(values_row)
        ]
        rows.append(
            {
                "rowIndex": row_index,
                "text": " ".join(cell["text"] for cell in cells if cell["text"]),
                "cells": cells,
            }
        )
    return rows


def _exported_document(document: Any) -> dict[str, Any]:
    try:
        exported = document.export_to_dict()
    except Exception:
        return {}
    return exported if isinstance(exported, dict) else {}


def _exported_markdown(document: Any) -> str | None:
    try:
        markdown = document.export_to_markdown()
    except Exception:
        return None
    return markdown if isinstance(markdown, str) else None


def _docling_error_summary(errors: Any) -> list[str]:
    if not isinstance(errors, list):
        return []
    warnings: list[str] = []
    for error in errors:
        message = _clean_text(_obj_value(error, "message") or error)
        if message:
            warnings.append(message)
    return warnings


class DoclingParser:
    name = "docling"
    supported_suffixes = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}

    def can_parse(self, media_type: str, path: Path) -> bool:
        return (
            media_type == "application/pdf"
            or media_type.startswith("image/")
            or path.suffix.lower() in self.supported_suffixes
        )

    def _converter(self) -> Any:
        try:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
            from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

            pipeline_options = PdfPipelineOptions()
            pipeline_options.do_ocr = True
            pipeline_options.do_table_structure = True
            pipeline_options.generate_page_images = True
            pipeline_options.generate_picture_images = True
            pipeline_options.images_scale = 2.0
            if hasattr(pipeline_options, "table_structure_options"):
                pipeline_options.table_structure_options.mode = TableFormerMode.ACCURATE
            try:
                from docling.datamodel.pipeline_options import TesseractCliOcrOptions

                pipeline_options.ocr_options = TesseractCliOcrOptions(lang=["eng", "por"])
            except Exception:
                pass

            format_options: dict[Any, Any] = {}
            allowed_formats: list[Any] = []
            pdf_format = getattr(InputFormat, "PDF", None)
            image_format = getattr(InputFormat, "IMAGE", None)
            if pdf_format is not None:
                allowed_formats.append(pdf_format)
                format_options[pdf_format] = PdfFormatOption(pipeline_options=pipeline_options)
            if image_format is not None:
                allowed_formats.append(image_format)
                format_options[image_format] = ImageFormatOption(pipeline_options=pipeline_options)
            return DocumentConverter(allowed_formats=allowed_formats or None, format_options=format_options or None)
        except ModuleNotFoundError as error:
            raise RuntimeError("Docling is required for ingestion. Install workers/ingestion with the docling dependency.") from error
        except Exception:
            from docling.document_converter import DocumentConverter

            return DocumentConverter()

    def _page_items(self, document: Any) -> dict[int, Any]:
        pages = _obj_value(document, "pages", {})
        if isinstance(pages, dict):
            indexed: dict[int, Any] = {}
            for page_no, page in pages.items():
                try:
                    normalized_page_no = int(page_no)
                except (TypeError, ValueError):
                    continue
                if normalized_page_no >= 1:
                    indexed[normalized_page_no] = page
            return indexed
        if isinstance(pages, list):
            indexed: dict[int, Any] = {}
            for index, page in enumerate(pages, start=1):
                page_no = _number(_obj_value(page, "page_no"))
                indexed[int(page_no) if page_no else index] = page
            return indexed
        return {1: None}

    def _save_page_image(
        self,
        page: Any,
        *,
        storage_dir: Path,
        source_document_id: str,
        page_number: int,
    ) -> tuple[str | None, int | None, int | None]:
        image = _obj_value(page, "image")
        pil_image = _obj_value(image, "pil_image")
        if pil_image is None:
            return None, None, None

        rendered_path = page_image_path(storage_dir, source_document_id, page_number)
        pil_image.save(rendered_path, format="PNG")
        width, height = getattr(pil_image, "size", (None, None))
        return str(rendered_path), int(width) if width else None, int(height) if height else None

    def _docling_version(self) -> str | None:
        try:
            import docling
        except Exception:
            return None
        version = getattr(docling, "__version__", None)
        return str(version) if version else None

    def _item_metadata(self, item: Any, level: int) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "doclingType": type(item).__name__,
            "level": level,
        }
        label = _obj_value(item, "label")
        if label is not None:
            metadata["label"] = str(label)
        self_ref = _obj_value(item, "self_ref")
        if isinstance(self_ref, str):
            metadata["selfRef"] = self_ref
        return metadata

    def _collect_items(self, document: Any) -> tuple[dict[int, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
        text_blocks_by_page: dict[int, list[dict[str, Any]]] = {}
        tables_by_page: dict[int, list[dict[str, Any]]] = {}
        page_sizes = {page_no: _page_size(page) for page_no, page in self._page_items(document).items()}

        try:
            iterator = document.iterate_items()
        except Exception:
            iterator = []

        for item, level in iterator:
            page_number = _page_number_from_item(item)
            page_width, page_height = page_sizes.get(page_number, (None, None))
            type_name = type(item).__name__

            if type_name == "TableItem" or _table_cells(item):
                rows = _table_rows_from_cells(item, page_width=page_width, page_height=page_height)
                if not rows:
                    rows = _dataframe_rows(item, document)
                table_text = "\n".join(row["text"] for row in rows if row.get("text"))
                table_index = len(tables_by_page.setdefault(page_number, []))
                table: dict[str, Any] = {
                    "kind": "docling_table",
                    "renderedTableKey": f"docling-page-{page_number}-table-{table_index}",
                    "extractor": self.name,
                    "extractorVersion": self._docling_version(),
                    "tableIndex": table_index,
                    "rows": rows,
                    "text": table_text,
                    "confidence": 0.86 if rows else 0.35,
                    **self._item_metadata(item, level),
                }
                bbox = _item_bbox(item, page_width=page_width, page_height=page_height)
                if bbox is not None:
                    table["boundingBox"] = bbox
                tables_by_page[page_number].append(table)
                continue

            text = _clean_text(_obj_value(item, "text"))
            if not text:
                continue
            block: dict[str, Any] = {
                "kind": "docling_text",
                "text": text,
                "confidence": 0.9,
                **self._item_metadata(item, level),
            }
            bbox = _item_bbox(item, page_width=page_width, page_height=page_height)
            if bbox is not None:
                block["boundingBox"] = bbox
            text_blocks_by_page.setdefault(page_number, []).append(block)

        for blocks in text_blocks_by_page.values():
            blocks.sort(key=lambda block: (block.get("boundingBox", {}).get("y", 0), block.get("boundingBox", {}).get("x", 0)))

        return text_blocks_by_page, tables_by_page

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
        converter = self._converter()
        result = converter.convert(path)
        document = getattr(result, "document", None)
        if document is None:
            raise RuntimeError("Docling conversion did not return a document.")

        exported = _exported_document(document)
        markdown = _exported_markdown(document)
        warnings = _docling_error_summary(getattr(result, "errors", []))
        status = getattr(result, "status", None)
        page_items = self._page_items(document)
        text_blocks_by_page, tables_by_page = self._collect_items(document)
        page_numbers = sorted(set(page_items) | set(text_blocks_by_page) | set(tables_by_page) or {1})

        artifacts: list[PageArtifact] = []
        for page_number in page_numbers:
            page = page_items.get(page_number)
            width, height = _page_size(page)
            image_storage_path, image_width, image_height = self._save_page_image(
                page,
                storage_dir=storage_dir,
                source_document_id=source_document_id,
                page_number=page_number,
            )
            if image_storage_path is None and media_type.startswith("image/") and page_number == 1:
                image_storage_path = str(path)
            width = width or image_width
            height = height or image_height

            text_blocks = text_blocks_by_page.get(page_number, [])
            tables = tables_by_page.get(page_number, [])
            text_content = "\n".join(block["text"] for block in text_blocks if block.get("text"))
            if not text_content and markdown and page_number == 1:
                text_content = markdown
                text_blocks = [
                    {
                        "kind": "docling_markdown",
                        "text": markdown,
                        "confidence": 0.65,
                    }
                ]

            image_regions = [
                {
                    "kind": "docling_page_image",
                    "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1},
                }
            ] if image_storage_path else []

            artifacts.append(
                PageArtifact(
                    page_number=page_number,
                    width=width,
                    height=height,
                    image_storage_path=image_storage_path,
                    text_content=text_content or None,
                    artifact={
                        "parser": self.name,
                        "mode": "docling_document",
                        "mediaType": media_type,
                        "regions": [],
                        "textBlocks": text_blocks,
                        "tables": tables,
                        "imageRegions": image_regions,
                        "warnings": warnings,
                        "confidence": 0.9 if text_blocks or tables else 0.3,
                        "docling": {
                            "version": self._docling_version(),
                            "status": str(status) if status is not None else None,
                            "pageCount": len(page_numbers),
                            "exportKeys": sorted(exported.keys()),
                        },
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
        DoclingParser(),
        FallbackParser(),
    ]


def parse_document(media_type: str, path: Path, storage_dir: Path, source_document_id: str) -> list[PageArtifact]:
    for parser in default_parsers():
        if parser.can_parse(media_type, path):
            return parser.parse(media_type, path, storage_dir, source_document_id)
    raise RuntimeError(f"No parser available for {media_type} at {path}")

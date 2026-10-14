from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .url_safety import UnsafeUrlError, canonicalize_url

SPACE_RE = re.compile(r"\s+")
BLOCK_TAGS = {
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "li",
    "dt",
    "dd",
    "blockquote",
    "figcaption",
    "caption",
    "pre",
}
SERIALIZED_TAGS = {
    "a",
    "abbr",
    "article",
    "b",
    "blockquote",
    "br",
    "caption",
    "code",
    "dd",
    "details",
    "div",
    "dl",
    "dt",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "li",
    "main",
    "mark",
    "ol",
    "p",
    "pre",
    "q",
    "s",
    "section",
    "small",
    "span",
    "strong",
    "sub",
    "summary",
    "sup",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "time",
    "tr",
    "u",
    "ul",
}
VOID_TAGS = {"br", "hr", "img"}
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "nav",
    "footer",
    "form",
    "[role='navigation']",
    "[role='search']",
    # Hidden carousel slides and collapsed sections are source content. Their
    # visibility is an interaction state, not permission to discard evidence.
)


def normalize_text(value: str) -> str:
    return SPACE_RE.sub(" ", value.replace("\xa0", " ")).strip()


def _http_url(base_url: str, value: str | None) -> str | None:
    if not value:
        return None
    try:
        return canonicalize_url(urljoin(base_url, value.strip()))
    except (UnsafeUrlError, ValueError, UnicodeError):
        return None


def _rel_values(tag: Tag) -> set[str]:
    raw = tag.get("rel", [])
    values = raw if isinstance(raw, list) else str(raw).split()
    return {str(value).strip().casefold() for value in values if str(value).strip()}


def dom_path(tag: Tag) -> str:
    parts: list[str] = []
    current: Tag | None = tag
    while current is not None and current.name not in {"[document]", "html"}:
        if not isinstance(current.parent, Tag):
            break
        siblings = [sibling for sibling in current.parent.find_all(current.name, recursive=False)]
        try:
            index = siblings.index(current) + 1
        except ValueError:
            index = 1
        parts.append(f"{current.name}:nth-of-type({index})")
        current = current.parent
    parts.reverse()
    return " > ".join(parts)


def _stable_attributes(tag: Tag, base_url: str) -> list[tuple[str, str]]:
    attributes: list[tuple[str, str]] = []
    for name in ("alt", "colspan", "datetime", "lang", "rowspan", "scope", "title"):
        value = tag.get(name)
        if value is not None:
            attributes.append((name, normalize_text(str(value))))
    if tag.name == "a":
        href = _http_url(base_url, str(tag.get("href") or ""))
        if href:
            attributes.append(("href", href))
        rel = sorted(_rel_values(tag))
        if rel:
            attributes.append(("rel", " ".join(rel)))
    elif tag.name == "img":
        source = _http_url(base_url, str(tag.get("data-src") or tag.get("src") or ""))
        if source:
            attributes.append(("src", source))
    return sorted(attributes)


def _serialize_node(node: Tag | NavigableString, base_url: str) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        # Inline emphasis must not concatenate adjacent words in the rendered
        # evidence. Preserve collapsed boundary whitespace as well as the text.
        value = SPACE_RE.sub(" ", str(node).replace("\xa0", " "))
        if not value.strip():
            inline={'a','abbr','b','code','em','i','mark','q','s','small','span','strong','sub','sup','time','u'}
            neighbours=(node.previous_sibling,node.next_sibling)
            return ' ' if all(isinstance(item,Tag) and item.name in inline and item.get_text(strip=True) for item in neighbours) else ''
        return html.escape(value, quote=False)
    if not isinstance(node, Tag):
        return ""

    children = "".join(_serialize_node(child, base_url) for child in node.children)
    if node.name not in SERIALIZED_TAGS:
        return children
    attributes = "".join(
        f' {name}="{html.escape(value, quote=True)}"'
        for name, value in _stable_attributes(node, base_url)
        if value
    )
    if node.name in VOID_TAGS:
        return f"<{node.name}{attributes}>"
    return f"<{node.name}{attributes}>{children}</{node.name}>"


def _content_root(soup: BeautifulSoup) -> Tag:
    root = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.find("article") or soup.body
    if isinstance(root, Tag):
        return root
    return soup


def _extract_text_blocks(root: Tag) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for tag in root.find_all(BLOCK_TAGS):
        if tag.find_parent("table") is not None and tag.name != "caption":
            continue
        if tag.find_parent(BLOCK_TAGS) is not None:
            continue
        text = normalize_text(tag.get_text(" ", strip=True))
        if not text:
            continue
        blocks.append(
            {
                "kind": "html_text",
                "tag": tag.name,
                "text": text,
                "domPath": dom_path(tag),
            }
        )
    return blocks


def _extract_tables(root: Tag) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    for table_index, table in enumerate(root.find_all("table")):
        row_values: list[dict[str, Any]] = []
        for row_index, row in enumerate(table.find_all("tr")):
            cells: list[dict[str, Any]] = []
            for column_index, cell in enumerate(row.find_all(["th", "td"], recursive=False)):
                text = normalize_text(cell.get_text(" ", strip=True))
                cells.append(
                    {
                        "columnIndex": column_index,
                        "text": text,
                        "header": cell.name == "th",
                        "colSpan": max(1, int(cell.get("colspan", 1))) if str(cell.get("colspan", 1)).isdigit() else 1,
                        "rowSpan": max(1, int(cell.get("rowspan", 1))) if str(cell.get("rowspan", 1)).isdigit() else 1,
                        "domPath": dom_path(cell),
                    }
                )
            if cells:
                row_values.append(
                    {
                        "rowIndex": row_index,
                        "text": " | ".join(cell["text"] for cell in cells),
                        "cells": cells,
                        "domPath": dom_path(row),
                    }
                )
        if not row_values:
            continue
        first_header_row = next(
            (row for row in row_values if any(cell["header"] for cell in row["cells"])),
            None,
        )
        headers = [cell["text"] for cell in first_header_row["cells"]] if first_header_row else []
        caption_tag = table.find("caption")
        caption = normalize_text(caption_tag.get_text(" ", strip=True)) if caption_tag else None
        tables.append(
            {
                "kind": "html_table",
                "tableIndex": table_index,
                "caption": caption,
                "headers": headers,
                "rows": row_values,
                "text": "\n".join(row["text"] for row in row_values),
                "domPath": dom_path(table),
            }
        )
    return tables


def _metadata(soup: BeautifulSoup, base_url: str) -> tuple[str | None, str | None, str | None, list[dict[str, str]]]:
    title = normalize_text(soup.title.get_text(" ", strip=True)) if soup.title else None
    html_tag = soup.find("html")
    locale = normalize_text(str(html_tag.get("lang"))) if isinstance(html_tag, Tag) and html_tag.get("lang") else None
    if not locale:
        locale_meta = soup.find("meta", attrs={"property": "og:locale"})
        if isinstance(locale_meta, Tag) and locale_meta.get("content"):
            locale = normalize_text(str(locale_meta.get("content")))

    canonical_url: str | None = None
    hreflang: list[dict[str, str]] = []
    for link in soup.find_all("link"):
        rel = _rel_values(link)
        target = _http_url(base_url, str(link.get("href") or ""))
        if not target:
            continue
        if "canonical" in rel and canonical_url is None:
            canonical_url = target
        language = normalize_text(str(link.get("hreflang") or ""))
        if "alternate" in rel and language:
            hreflang.append({"language": language, "url": target})
    hreflang.sort(key=lambda item: (item["language"], item["url"]))
    return title, locale, canonical_url, hreflang


def _next_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    values: set[str] = set()
    for tag in soup.find_all(["a", "link"]):
        if "next" not in _rel_values(tag):
            continue
        target = _http_url(base_url, str(tag.get("href") or ""))
        if target:
            values.add(target)
    return sorted(values)


def _srcset_urls(base_url: str, value: str) -> Iterable[str]:
    # Commas are legal inside URLs (Wix transformation paths use them). A
    # candidate URL ends at whitespace; the following descriptor ends at a
    # comma. Splitting the attribute on commas creates bogus relative URLs.
    position = 0
    while position < len(value):
        while position < len(value) and (value[position].isspace() or value[position] == ","):
            position += 1
        begin = position
        while position < len(value) and not value[position].isspace():
            position += 1
        candidate = value[begin:position].rstrip(",")
        while position < len(value) and value[position] != ",":
            position += 1
        if position < len(value):
            position += 1
        target = _http_url(base_url, candidate)
        if target:
            yield target


def _wix_fit_dimensions(url: str) -> tuple[tuple, int, int] | None:
    """Only compare documented whole-image resizes with identical other options.

    https://dev.wix.com/docs/api-reference/assets/media/media-manager/url-image-transformation
    Crops, query variants and unknown transformations remain separate evidence.
    """
    parsed = urlsplit(url)
    parts = parsed.path.split('/')
    if (parsed.scheme != 'https' or parsed.netloc != 'static.wixstatic.com' or parsed.query
            or len(parts) != 7 or parts[1] != 'media' or parts[3:5] != ['v1', 'fit']):
        return None
    options = parts[5].split(',')
    widths = [value[2:] for value in options if value.startswith('w_')]
    heights = [value[2:] for value in options if value.startswith('h_')]
    if len(widths) != 1 or len(heights) != 1 or not widths[0].isdigit() or not heights[0].isdigit():
        return None
    width, height = int(widths[0]), int(heights[0])
    if not 1 <= width <= 5000 or not 1 <= height <= 5000:
        return None
    other = tuple(sorted(value for value in options if not value.startswith(('w_', 'h_'))))
    return (parts[2], other, parts[6].rsplit('.', 1)[-1].lower()), width, height


def _asset_links(soup: BeautifulSoup, base_url: str) -> list[dict[str, str]]:
    values: dict[tuple[str, str], dict[str, str]] = {}
    for image in soup.find_all("img"):
        source = _http_url(base_url, str(image.get("src") or image.get("data-src") or ""))
        if source:
            item = {"kind": "image", "url": source, "displayed": "true"}
            if image.get("alt"):
                item["alt"] = normalize_text(str(image.get("alt")))
            if image.get("title"):
                item["title"] = normalize_text(str(image.get("title")))
            values[("image", source)] = item
        for attribute in ("srcset", "data-srcset"):
            for source in _srcset_urls(base_url, str(image.get(attribute) or "")):
                values.setdefault(("image", source), {"kind": "image", "url": source})
    for source_tag in soup.find_all("source"):
        for source in _srcset_urls(base_url, str(source_tag.get("srcset") or "")):
            values.setdefault(("image", source), {"kind": "image", "url": source})
    for anchor in soup.find_all("a"):
        target = _http_url(base_url, str(anchor.get("href") or ""))
        if not target:
            continue
        lowered_path = target.casefold().split("?", 1)[0]
        if lowered_path.endswith((".pdf", ".kml", ".kmz", ".gpx")):
            kind = "document" if lowered_path.endswith(".pdf") else "map"
            label = normalize_text(' '.join([anchor.get_text(' ', strip=True),
                str(anchor.get('title') or ''), str(anchor.get('aria-label') or ''),
                *[str(image.get('alt') or '') for image in anchor.find_all('img')]]))[:600]
            context = ''
            for parent in list(anchor.parents)[:5]:
                if not isinstance(parent, Tag) or parent.name in {'body', 'html', '[document]'}:
                    break
                text = normalize_text(parent.get_text(' ', strip=True))
                if len(text) > 1200:
                    break
                if len(text) > len(label) + 8:
                    context = text
                    break
            item = {'kind': kind, 'url': target, 'text': label, 'context': context,
                'contextVersion': 'link-context-v1', 'placement': 'navigation' if
                anchor.find_parent(['nav', 'footer']) or anchor.find_parent(attrs={'role': 'navigation'}) else 'content'}
            previous = values.get((kind, target))
            if previous is None or (previous.get('placement') == 'navigation' and item['placement'] == 'content'):
                values[(kind, target)] = item
            elif item['placement'] == previous.get('placement'):
                for key in ('text', 'context'):
                    previous[key] = normalize_text(previous.get(key, '') + ' ' + item[key])[:1200]
    return sorted(values.values(), key=lambda item: (item["kind"], item["url"]))


@dataclass(frozen=True)
class ExtractedHtml:
    normalized_html: bytes
    normalized_text: str
    text_blocks: list[dict[str, Any]]
    tables: list[dict[str, Any]]
    title: str | None
    locale: str | None
    canonical_url: str | None
    hreflang: list[dict[str, str]]
    next_links: list[str]
    asset_links: list[dict[str, str]]
    semantic_sha256: str


def extract_html(content: bytes, base_url: str, encoding: str = "utf-8") -> ExtractedHtml:
    decoded = content.decode(encoding, errors="replace")
    soup = BeautifulSoup(decoded, "html.parser")
    title, locale, canonical_url, hreflang = _metadata(soup, base_url)
    next_links = _next_links(soup, base_url)
    asset_links = _asset_links(soup, base_url)

    for selector in NOISE_SELECTORS:
        for element in soup.select(selector):
            element.decompose()
    root = _content_root(soup)
    normalized = _serialize_node(root, base_url)
    normalized_bytes = normalized.encode("utf-8")
    normalized_text = normalize_text(root.get_text(" ", strip=True))
    text_blocks = _extract_text_blocks(root)
    tables = _extract_tables(root)
    semantic_payload = {
        "canonicalUrl": canonical_url,
        "hreflang": hreflang,
        "locale": locale,
        "normalizedHtmlSha256": hashlib.sha256(normalized_bytes).hexdigest(),
        "title": title,
    }
    semantic_sha256 = hashlib.sha256(
        json.dumps(
            semantic_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return ExtractedHtml(
        normalized_html=normalized_bytes,
        normalized_text=normalized_text,
        text_blocks=text_blocks,
        tables=tables,
        title=title,
        locale=locale,
        canonical_url=canonical_url,
        hreflang=hreflang,
        next_links=next_links,
        asset_links=asset_links,
        semantic_sha256=semantic_sha256,
    )

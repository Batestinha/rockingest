"""Verify the frozen Cabo inventory against each immutable captured HTML blob.

Run inside the web-capture image with the capture blobs mounted read-only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from climbing_web_capture.html_extract import extract_html


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--blob-root', type=Path, required=True)
    parser.add_argument('--pdf', type=Path)
    parser.add_argument('--pdf-sha256')
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding='utf-8'))
    assert inventory['schemaVersion'] == 1
    assert len(inventory['pages']) == 121, 'Frozen site inventory must contain 121 pages'
    urls: set[str] = set()
    route_rows = 0
    for page in inventory['pages']:
        assert page['url'] not in urls, f"Duplicate captured URL: {page['url']}"
        urls.add(page['url'])
        sha = page['sha256']
        blob = args.blob_root / sha[:2] / sha
        data = blob.read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha, f"Blob hash mismatch: {page['url']}"
        extracted = extract_html(data, page['url'])
        headings = [block['text'] for block in extracted.text_blocks if block.get('tag') in {
            'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}]
        expected_headings = [re.sub(r'\s+', ' ', value).strip() for value in page['headings']]
        actual_headings = [re.sub(r'\s+', ' ', value).strip() for value in headings]
        position = 0
        for actual in actual_headings:
            if position < len(expected_headings) and actual == expected_headings[position]:
                position += 1
        assert position == len(expected_headings), f"Heading mismatch: {page['url']}"
        assert all(re.sub(r'\s+', ' ', block['text']).strip() in expected_headings
                   for block in extracted.text_blocks if block.get('tag') == 'h1'), (
            f"Primary page heading missing from inventory: {page['url']}")
        assert len(extracted.tables) == len(page['tables']), f"Table count mismatch: {page['url']}"
        for expected, actual in zip(page['tables'], extracted.tables, strict=True):
            assert expected['headers'] == actual['headers'], f"Table headers mismatch: {page['url']}"
            actual_rows = [row for row in actual['rows'] if not any(cell['header'] for cell in row['cells'])]
            assert len(expected['rows']) == len(actual_rows), f"Route row count mismatch: {page['url']}"
            route_rows += len(actual_rows)
            for expected_row, actual_row in zip(expected['rows'], actual_rows, strict=True):
                actual_fields = {header: cell['text'] for header, cell in zip(actual['headers'], actual_row['cells'])}
                def visible(value: str) -> str:
                    return re.sub(r'\s+', ' ', value).strip()
                assert {key: visible(value) for key, value in expected_row['fields'].items()} == {
                    key: visible(value) for key, value in actual_fields.items()}, (f"Printed row differs: {page['url']} row {expected_row['rowIndex']}: "
                    f"{expected_row['fields']!r} != {actual_fields!r}")
    assert route_rows == 862, f'Expected 862 captured route rows, found {route_rows}'
    if args.pdf or args.pdf_sha256:
        assert args.pdf and args.pdf_sha256, 'PDF path and SHA-256 must be supplied together'
        assert hashlib.sha256(args.pdf.read_bytes()).hexdigest() == args.pdf_sha256, 'Frozen PDF hash mismatch'
    print(json.dumps({'verifiedPages': len(urls), 'verifiedRouteRows': route_rows,
                      'pdfBytesVerified': bool(args.pdf)}, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Read-only live capture check for an apex-to-www source registration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from climbing_web_capture.capture import WebCaptureEngine
from climbing_web_capture.config import WebCaptureConfig
from climbing_web_capture.models import CheckJob
from climbing_web_capture.storage import ContentAddressedStore


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--storage", required=True)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--output")
    args = parser.parse_args()
    storage = Path(args.storage)
    storage.mkdir(parents=True, exist_ok=True)
    config = WebCaptureConfig(database_url="postgresql://unused", storage_dir=storage,
                              max_pages=500 if args.full else 1, minimum_request_interval_seconds=0.25)
    job = CheckJob(check_id="11111111-1111-1111-1111-111111111111",
                   source_id="22222222-2222-2222-2222-222222222222",
                   display_name="Cabo da Roca apex redirect qualification",
                   start_url="https://cabodaroca.pt", normalized_url="https://cabodaroca.pt/",
                   trigger_kind="manual", crawl_config={"discoveryMode": "sitemap" if args.full else "single",
                   "followNext": args.full, "captureAssets": False, "maxPages": 500 if args.full else 1},
                   source_rights="personal_use", check_interval_minutes=1440)
    result = WebCaptureEngine(config=config, store=ContentAddressedStore(storage)).capture(job, [])
    if args.output:
        Path(args.output).write_text(json.dumps({"status": result.status,
            "urls": [page.normalized_url for page in result.pages], "warnings": result.warnings},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result.status, "pages": len(result.pages),
                      "finalUrl": result.pages[0].final_url, "warnings": result.warnings}))


if __name__ == "__main__":
    main()

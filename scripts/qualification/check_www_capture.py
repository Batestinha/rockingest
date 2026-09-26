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
    parser.add_argument("--capture-assets", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--rfc9309-unavailable-asset-robots", action="store_true")
    parser.add_argument("--wix-original-fallback", action="store_true")
    parser.add_argument("--asset-host", action="append", default=[])
    parser.add_argument("--max-assets-per-page", type=int, default=24)
    parser.add_argument("--max-total-mib", type=int, default=256)
    parser.add_argument("--max-asset-mib", type=int, default=8)
    parser.add_argument("--work-quantum-seconds", type=int, default=780)
    parser.add_argument("--output")
    args = parser.parse_args()
    storage = Path(args.storage)
    storage.mkdir(parents=True, exist_ok=True)
    if (not 1 <= args.max_assets_per_page <= 200 or not 1 <= args.max_total_mib <= 2048 or
        not 1 <= args.max_asset_mib <= 128 or not 120 <= args.work_quantum_seconds <= 14400):
        parser.error("Asset, byte, and time limits are outside the bounded qualification range")
    config = WebCaptureConfig(database_url="postgresql://unused", storage_dir=storage,
                              max_pages=500 if args.full else 1, minimum_request_interval_seconds=0.25,
                              max_total_bytes=args.max_total_mib * 1024 * 1024,
                              max_response_bytes=args.max_asset_mib * 1024 * 1024,
                              read_timeout_seconds=180 if args.max_asset_mib > 64 else 30,
                              work_quantum_seconds=args.work_quantum_seconds)
    job = CheckJob(check_id="11111111-1111-1111-1111-111111111111",
                   source_id="22222222-2222-2222-2222-222222222222",
                   display_name="Cabo da Roca apex redirect qualification",
                   start_url="https://cabodaroca.pt", normalized_url="https://cabodaroca.pt/",
                   trigger_kind="manual", crawl_config={"discoveryMode": "sitemap" if args.full else "single",
                   "followNext": args.full, "captureAssets": args.capture_assets,
                   "allowUnavailableAssetRobots": args.rfc9309_unavailable_asset_robots,
                   "wixOriginalFallback": args.wix_original_fallback,
                   "maxAssetsPerPage": args.max_assets_per_page,
                   "maxResponseBytes": args.max_asset_mib * 1024 * 1024,
                   "maxAssetBytes": args.max_asset_mib * 1024 * 1024,
                   "maxTotalBytes": args.max_total_mib * 1024 * 1024,
                   "maxTotalAssetBytes": max(0, args.max_total_mib - 16) * 1024 * 1024,
                   "allowedAssetHosts": args.asset_host, "maxPages": 500 if args.full else 1},
                   source_rights="personal_use", check_interval_minutes=1440)
    result = WebCaptureEngine(config=config, store=ContentAddressedStore(storage)).capture(job, [])
    summary = {"status": result.status, "pages": len(result.pages),
               "capturedAssets": sum(len(page.relevant_assets) for page in result.pages),
               "manifestSha256": result.manifest_sha256,
               "manifestPath": str(result.manifest_storage_path),
               "archiveSha256": result.archive_sha256,
               "archivePath": str(result.archive_storage_path) if result.archive_storage_path else None,
               "warningCount": len(result.warnings), "finalUrl": result.pages[0].final_url}
    if args.output:
        Path(args.output).write_text(json.dumps({**summary,
            "urls": [page.normalized_url for page in result.pages], "warnings": result.warnings},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()

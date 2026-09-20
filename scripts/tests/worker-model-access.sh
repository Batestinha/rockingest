#!/usr/bin/env bash
set -euo pipefail

[[ $# == 1 && ( $1 == *@sha256:* || $1 == sha256:* ) ]] || {
  echo 'usage: worker-model-access.sh IMAGE@sha256:DIGEST|sha256:IMAGE_ID' >&2
  exit 64
}

docker run --rm --network none --read-only --memory 512m --memory-swap 512m \
  --pids-limit 64 --user 62005:62005 --entrypoint python "$1" -c \
  'from climbing_ingest_worker.model_provenance import qualified_model_manifest; manifest=qualified_model_manifest(); assert len(manifest["models"]) == 2; print("worker can read exact pinned Docling models")'

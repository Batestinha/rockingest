#!/usr/bin/env bash
set -euo pipefail

api_image="${CLIMBING_INGEST_API_IMAGE:?Set CLIMBING_INGEST_API_IMAGE to the exact built API image}"
worker_image="${CLIMBING_INGEST_WORKER_IMAGE:?Set CLIMBING_INGEST_WORKER_IMAGE to the exact built ingestion-worker image}"
automation_image="${CLIMBING_INGEST_AUTOMATION_IMAGE:?Set CLIMBING_INGEST_AUTOMATION_IMAGE to the exact built automation image}"
temp_root="$(mktemp -d /tmp/climbing-ingest-storage-smoke.XXXXXX)"
test_storage="$temp_root/storage"
host_uid="$(id -u)"
host_gid="$(id -g)"
mkdir "$test_storage"
setfacl -m 'u:0:rx,u:10001:rwx,m:rwx,d:u:0:rx,d:u:10001:rwx,d:m:rwx' "$test_storage"

cleanup() {
  docker run --rm --user 0:0 --network none -v "$test_storage:/storage:z" "$api_image" \
    sh -c "rm -rf /storage/probe; chown $host_uid:$host_gid /storage" >/dev/null 2>&1 || true
  rmdir "$test_storage" "$temp_root" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run --rm --user 0:0 --network none -v "$test_storage:/storage:z" "$api_image" \
  sh -eu -c 'chown 10001:10001 /storage; chmod 0770 /storage'

docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:size=16m,mode=1777 -v "$test_storage:/storage:z" "$api_image" \
  sh -eu -c 'test "$(id -u):$(id -g)" = 10001:10001; mkdir -p /storage/probe/source; printf uploaded > /storage/probe/source/document.bin'

docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:size=32m,mode=1777 -v "$test_storage:/storage:z" "$worker_image" \
  sh -eu -c 'test "$(id -u):$(id -g)" = 10001:10001; test -r /storage/probe/source/document.bin; mkdir -p /storage/probe/pages/document; printf rendered > /storage/probe/pages/document/page-1.png'

docker run --rm --user 0:0 --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=16m,mode=1777 -v "$test_storage:/storage:ro,z" "$automation_image" \
  sh -eu -c 'test -r /storage/probe/pages/document/page-1.png; test "$(cat /storage/probe/pages/document/page-1.png)" = rendered'

docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:size=16m,mode=1777 -v "$test_storage:/storage:z" "$api_image" \
  sh -eu -c 'test "$(cat /storage/probe/pages/document/page-1.png)" = rendered; rm -f /storage/probe/pages/document/page-1.png /storage/probe/source/document.bin; rmdir /storage/probe/pages/document /storage/probe/pages /storage/probe/source /storage/probe'

echo "API/worker write-delete and capability-free review-controller read storage authority passed."

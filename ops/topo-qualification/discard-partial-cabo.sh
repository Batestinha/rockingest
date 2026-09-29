#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 1
case "$1" in check|enqueue|finalize) ;; *) exit 1 ;; esac
stage=/root/rockingest-partial-cabo-maintenance-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
for name in check-partial-cabo-maintenance.mjs discard-partial-cabo.sql; do
  test ! -L "$stage/$name"
  test "$(stat -c '%u:%g:%a' "$stage/$name")" = 0:0:400
done
test "$(sha256sum "$stage/check-partial-cabo-maintenance.mjs" | cut -d' ' -f1)" = c1b2de2d3902ddff294b114212d453ef58cd392a3ed9d827ab4343c68f929028
test "$(sha256sum "$stage/discard-partial-cabo.sql" | cut -d' ' -f1)" = 83b5ce8d3107189666289860f373639af641477e10cdfbab85f05b4962c10308
exec 8>/run/lock/rockingest-direct-release.lock
flock --exclusive --wait 30 8
test "$(docker inspect --format '{{.Image}}' rockingest-api-1)" = sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756
test "$(readlink -f /opt/topomare/rockingest/direct-current)" = /opt/topomare/rockingest/releases/44251f4192187d9a418fd3f58258fb3c67bac45e
scratch=$(docker exec rockingest-api-1 mktemp -d /tmp/partial-cabo-maintenance-20260929.XXXXXX)
case "$scratch" in /tmp/partial-cabo-maintenance-20260929.*) ;; *) exit 1 ;; esac
cleanup() {
  docker exec rockingest-api-1 rm -f -- "$scratch/check-partial-cabo-maintenance.mjs" >/dev/null || true
  docker exec rockingest-api-1 rmdir -- "$scratch" >/dev/null || true
}
trap cleanup EXIT
docker exec -i rockingest-api-1 sh -c 'umask 077; cat > "$1"' sh "$scratch/check-partial-cabo-maintenance.mjs" < "$stage/check-partial-cabo-maintenance.mjs"
timeout --signal=TERM --kill-after=5s 210s docker exec rockingest-api-1 node "$scratch/check-partial-cabo-maintenance.mjs"
case "$1" in
check) exit 0 ;;
enqueue)
  docker exec -i rockingest-database-1 psql -X -q -U climbing -d climbing_guide_ingest -v ON_ERROR_STOP=1 < "$stage/discard-partial-cabo.sql"
  ;;
finalize)
  docker exec rockingest-database-1 psql -X -qAt -U climbing -d climbing_guide_ingest -v ON_ERROR_STOP=1 -c "
  BEGIN;
  SET LOCAL statement_timeout='10s';
  SET LOCAL lock_timeout='5s';
  DO \$\$ BEGIN
    IF NOT EXISTS(SELECT 1 FROM source_purge_receipts p JOIN source_snapshot_maintenance_discards m
      ON m.source_document_id=p.source_document_id WHERE m.snapshot_id='58701b9a-1163-4526-bc9c-9c2ba31a2367'
      AND m.source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb'
      AND m.retained_snapshot_id='0587ff71-3153-45eb-b1f2-ca70e419a07e'
      AND m.retained_document_id='862f3dfa-b0c0-4d60-9716-3f63a608f3ad'
      AND p.reason='maintenance_discarded' AND p.actor_user_id IS NULL)
    THEN RAISE EXCEPTION 'native partial purge receipt is not ready'; END IF;
  END \$\$;
  UPDATE web_snapshots SET source_document_id=NULL WHERE id='58701b9a-1163-4526-bc9c-9c2ba31a2367'
    AND source_document_id='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb';
  DO \$\$ BEGIN
    IF (SELECT source_document_id FROM web_snapshots WHERE web_source_id='dc6996da-9767-4c42-a62e-4ff7fb78e6e3'
      AND source_document_id IS NOT NULL ORDER BY captured_at DESC,id DESC LIMIT 1)
      IS DISTINCT FROM '862f3dfa-b0c0-4d60-9716-3f63a608f3ad'::uuid
    THEN RAISE EXCEPTION 'retained complete capture did not become the default'; END IF;
  END \$\$;
  SELECT jsonb_build_object('schemaVersion','rockingest.partial-cabo-cleanup.v1','completedAt',clock_timestamp(),
    'partialSnapshotId',m.snapshot_id,'partialDocumentId',m.source_document_id,'purgeReceiptId',p.id,
    'purgeReason',p.reason,'actorKind',m.actor_kind,'platformActorId',p.actor_user_id,
    'deletedFiles',(SELECT count(*) FROM jsonb_array_elements(p.deletion->'files') f WHERE f->>'state'='deleted'),
    'sharedFilesPreserved',(SELECT count(*) FROM jsonb_array_elements(p.deletion->'files') f WHERE f->>'state'='shared'),
    'defaultDocumentId',(SELECT source_document_id FROM web_snapshots WHERE web_source_id=m.web_source_id
      AND source_document_id IS NOT NULL ORDER BY captured_at DESC,id DESC LIMIT 1),
    'retainedSnapshotId',keep.id,'retainedDocumentId',keep.source_document_id,'retainedPages',keep.page_count,
    'retainedArchiveSha256',keep.archive_sha256,'monitorIntervalMinutes',w.check_interval_minutes,
    'nextCaptureAt',w.next_check_at,'humanActions',0,'canonicalCatalogWrites',0)
  FROM source_snapshot_maintenance_discards m JOIN source_purge_receipts p ON p.source_document_id=m.source_document_id
  JOIN web_snapshots keep ON keep.id=m.retained_snapshot_id JOIN web_sources w ON w.id=m.web_source_id
  WHERE m.snapshot_id='58701b9a-1163-4526-bc9c-9c2ba31a2367';
  COMMIT;"
  ;;
esac

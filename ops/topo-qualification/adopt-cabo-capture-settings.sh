#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 1
case "$1" in check|apply) ;; *) exit 1 ;; esac
stage=/root/rockingest-cabo-capture-settings-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
for name in cabo-capture-settings.mjs adopt-cabo-capture-settings.mjs; do
  test ! -L "$stage/$name"
  test "$(stat -c '%u:%g:%a' "$stage/$name")" = 0:0:400
done
test "$(sha256sum "$stage/cabo-capture-settings.mjs" | cut -d' ' -f1)" = 330cb733d2f9990be70c8111b0d596ab9e30395ae65b64532031dfda810185df
test "$(sha256sum "$stage/adopt-cabo-capture-settings.mjs" | cut -d' ' -f1)" = 574f79145ba271d22b7f5528210ae6cd88c2fce493c3958a40a28841bce9e7b8
exec 8>/run/lock/rockingest-direct-release.lock
flock --exclusive --wait 30 8
test "$(docker inspect --format '{{.Image}}' rockingest-api-1)" = sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756
test "$(readlink -f /opt/topomare/rockingest/direct-current)" = /opt/topomare/rockingest/releases/44251f4192187d9a418fd3f58258fb3c67bac45e
scratch=$(docker exec rockingest-api-1 mktemp -d /tmp/cabo-capture-settings-20260929.XXXXXX)
case "$scratch" in /tmp/cabo-capture-settings-20260929.*) ;; *) exit 1 ;; esac
cleanup() {
  docker exec rockingest-api-1 rm -f -- "$scratch/cabo-capture-settings.mjs" "$scratch/adopt-cabo-capture-settings.mjs" >/dev/null || true
  docker exec rockingest-api-1 rmdir -- "$scratch" >/dev/null || true
}
trap cleanup EXIT
for name in cabo-capture-settings.mjs adopt-cabo-capture-settings.mjs; do
  docker exec -i rockingest-api-1 sh -c 'umask 077; cat > "$1"' sh "$scratch/$name" < "$stage/$name"
done
timeout --signal=TERM --kill-after=5s 40s docker exec rockingest-api-1 node "$scratch/adopt-cabo-capture-settings.mjs" "$1"

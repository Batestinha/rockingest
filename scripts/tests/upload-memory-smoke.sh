#!/usr/bin/env bash
# Host orchestration only. The upload runs in the exact API image, without
# network access, on a disposable filesystem with a fixed disk capacity.
set -Eeuo pipefail
umask 077

valid_upload_image() {
  [[ $1 =~ ^(169\.254\.74\.1|127\.0\.0\.1):[0-9]+/topomare/rockingest-api@sha256:[a-f0-9]{64}$ ]]
}
valid_upload_parent() {
  [[ $1 =~ ^/srv/topomare-data/release-authority/artifacts/release-([a-f0-9]{40}|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})/logs$ ]]
}
valid_upload_reserve() {
  [[ $1 =~ ^[1-9][0-9]{1,3}$ ]] && (( $1 >= 30 && $1 <= 4096 ))
}
has_upload_capacity() {
  [[ $1 =~ ^(0|[1-9][0-9]{0,17})$ && $3 =~ ^(0|12)$ ]] || return 1
  valid_upload_reserve "$2" || return 1
  (( $1 >= ($2 + $3) * 1024 * 1024 * 1024 ))
}
remove_upload_container() {
  local container=$1 owner=$2 found observed
  # A successful empty list proves absence. A daemon error proves nothing.
  found=$(timeout --kill-after=5s 15s docker container ls --all \
    --filter "name=^/${container}$" --format '{{.ID}}') || return 1
  [[ -n "$found" ]] || return 0
  [[ "$found" =~ ^[a-f0-9]{12,64}$ ]] || return 1
  observed=$(timeout --kill-after=5s 15s docker inspect \
    --format '{{index .Config.Labels "topomare.rockingest.upload-check"}}' "$found") || return 1
  [[ "$observed" == "$owner" ]] || return 1
  timeout --kill-after=5s 30s docker rm -f "$found" >/dev/null
}

run_upload_memory_check() (
  [[ $# == 3 ]] || exit 64
  local image=$1 parent=$2 minimum_free_gib=$3
  valid_upload_image "$image" && valid_upload_parent "$parent" && valid_upload_reserve "$minimum_free_gib" || exit 65
  [[ $(id -u) == 0 && $(readlink -e "$parent") == "$parent" && $(stat -c %u "$parent") == 0 ]] || exit 65
  local mode
  mode=$(stat -c %a "$parent")
  (( (8#$mode & 0022) == 0 )) || exit 65
  local work mount_dir disk container owner available loop_device='' loop_bdi='' original_ratio='' original_strict='' attempted_container=0
  work=$(mktemp -d "$parent/.upload-memory.XXXXXXXX")
  owner=${work##*.}
  mount_dir=$work/storage
  disk=$work/storage.ext4
  container=rockingest-upload-memory-$owner
  cleanup_upload() {
    local status=$? loops device
    trap - EXIT INT TERM
    if (( attempted_container )) && ! remove_upload_container "$container" "$owner"; then
      echo "Upload test container termination is unconfirmed; preserving $work" >&2
      exit 1
    fi
    if mountpoint -q "$mount_dir"; then
      timeout --kill-after=5s 30s umount "$mount_dir" || { echo "Upload test scratch could not be unmounted: $work" >&2; exit 1; }
    fi
    loops=$(timeout --kill-after=5s 15s losetup --list --noheadings --output NAME --associated "$disk") || exit 1
    for device in $loops; do
      [[ "$device" =~ ^/dev/loop[0-9]+$ ]] || exit 1
      if [[ "$device" == "$loop_device" && -n "$original_ratio" && -n "$original_strict" ]]; then
        printf '%s\n' "$original_ratio" > "$loop_bdi/max_ratio_fine"
        printf '%s\n' "$original_strict" > "$loop_bdi/strict_limit"
      fi
      timeout --kill-after=5s 15s losetup --detach "$device" || exit 1
    done
    loops=$(timeout --kill-after=5s 15s losetup --list --noheadings --output NAME --associated "$disk") || exit 1
    [[ -z "$loops" ]] || { echo "Upload test loop device is still in use; preserving $work" >&2; exit 1; }
    rm -rf -- "$work"
    exit "$status"
  }
  trap cleanup_upload EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  mkdir "$mount_dir"
  # A 12 GiB loop filesystem bounds total output. A tmpfs large enough for the
  # 10 GB fixture would incorrectly count all file bytes against API memory.
  available=$(df -B1 --output=avail "$parent" | awk 'NR == 2 { print $1 }')
  has_upload_capacity "$available" "$minimum_free_gib" 12 || { echo 'Insufficient upload-test disk reserve' >&2; exit 75; }
  fallocate -l 12G "$disk"
  available=$(df -B1 --output=avail "$parent" | awk 'NR == 2 { print $1 }')
  has_upload_capacity "$available" "$minimum_free_gib" 0 || { echo 'Upload-test allocation crossed disk reserve' >&2; exit 75; }
  # Do not discard the reserved backing blocks while formatting.
  mkfs.ext4 -q -F -E nodiscard,lazy_itable_init=0,lazy_journal_init=0 "$disk"
  # A 4 KiB logical sector permits direct I/O on the encrypted backing volume.
  # This avoids duplicate loop-file cache charges while preserving ordinary
  # buffered I/O for the application upload itself.
  loop_device=$(losetup --find --show --sector-size 4096 --direct-io=on "$disk")
  [[ "$loop_device" =~ ^/dev/loop[0-9]+$ && $(losetup --noheadings --output DIO "$loop_device") == 1 ]] || exit 1
  [[ $(losetup --noheadings --output BACK-FILE "$loop_device") == "$disk" ]] || exit 1
  loop_bdi=/sys/class/bdi/$(cat "/sys/class/block/${loop_device##*/}/dev")
  [[ "$loop_bdi" =~ ^/sys/class/bdi/7:[0-9]+$ ]] || exit 1
  original_ratio=$(cat "$loop_bdi/max_ratio_fine")
  original_strict=$(cat "$loop_bdi/strict_limit")
  # Loop devices do not throttle dirty pages to this container's cgroup limit.
  # Bound only this test device's write-back cache; preserve global host policy.
  printf '67108864\n' > "$loop_bdi/max_bytes"
  printf '1\n' > "$loop_bdi/strict_limit"
  mount -o nosuid,nodev,noexec "$loop_device" "$mount_dir"
  chown 62005:62005 "$mount_dir"
  chmod 0700 "$mount_dir"
  attempted_container=1
  timeout --kill-after=10s 900 docker run --rm --pull=never --name "$container" \
    --label "topomare.rockingest.upload-check=$owner" \
    --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --user 62005:62005 --memory 512m --memory-swap 512m --cpus 1 --pids-limit 64 \
    --tmpfs /tmp:rw,nosuid,nodev,size=32m,mode=1777 \
    --mount "type=bind,source=$mount_dir,target=/upload-storage,bind-propagation=rprivate" \
    --env ROCKINGEST_TEST_STORAGE_ROOT=/upload-storage \
    --env ROCKINGEST_RUN_UPLOAD_LOAD_ACCEPTANCE=1 \
    --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
    --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    "$image" node --test apps/api/dist/documentUpload.load.test.js
)

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then run_upload_memory_check "$@"; fi

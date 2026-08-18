#!/bin/sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH= cd -- "$script_dir/../.." && pwd)
storage_root=${STORAGE_DIR:-"$repo_root/storage"}
capture_root="$storage_root/web-capture"

if [ -L "$storage_root" ] || { [ -e "$storage_root" ] && [ ! -d "$storage_root" ]; }; then
  echo "Storage root must be a real directory: $storage_root" >&2
  exit 1
fi
if [ -L "$capture_root" ] || { [ -e "$capture_root" ] && [ ! -d "$capture_root" ]; }; then
  echo "Capture storage must be a real directory: $capture_root" >&2
  exit 1
fi

mkdir -p -- "$capture_root"
owner=$(stat -c '%u:%g' "$capture_root")
owner_uid=${owner%%:*}
owner_gid=${owner##*:}
if [ "$owner_uid" -eq 0 ] || [ "$owner_gid" -eq 0 ]; then
  echo "Capture storage has root ownership ($owner): $capture_root" >&2
  echo "Assign only this subtree to a non-root service owner before starting web_capture." >&2
  exit 1
fi
if [ ! -w "$capture_root" ] || [ ! -x "$capture_root" ]; then
  echo "Capture storage is not writable by its preparing user: $capture_root ($owner)" >&2
  exit 1
fi

echo "web_capture storage ready: $capture_root ($owner)"

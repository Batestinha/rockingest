#!/usr/bin/env bash
set -euo pipefail

apply=false
[[ ${1:-} == --apply ]] && { apply=true; shift; }
[[ $# == 0 ]] || { printf 'usage: cleanup-workspace-caches.sh [--apply]\n' >&2; exit 64; }
root=$(git rev-parse --show-toplevel)
[[ $root == /home/sidecar/rockingest || $(git -C "$root" remote get-url origin) == *Batestinha/rockingest.git ]] || {
  printf 'refused non-Rockingest workspace\n' >&2
  exit 65
}

remove_target() {
  local target=$1
  [[ -e $target || -L $target ]] || return 0
  case "$target" in
    "$root/node_modules"|\
    "$root/apps/api/node_modules"|"$root/apps/api/dist"|"$root/apps/api/"*.tsbuildinfo|\
    "$root/apps/web/node_modules"|"$root/apps/web/dist"|"$root/apps/web/"*.tsbuildinfo|\
    "$root/apps/development-mobile/node_modules"|"$root/apps/development-mobile/dist"|"$root/apps/development-mobile/"*.tsbuildinfo|\
    "$root/packages/core/node_modules"|"$root/packages/core/dist"|"$root/packages/core/"*.tsbuildinfo|\
    "$root/workers/ingestion/src/"*/__pycache__|"$root/workers/ingestion/tests/"*/__pycache__|\
    "$root/workers/ingestion/src/__pycache__"|"$root/workers/ingestion/tests/__pycache__"|\
    "$root/workers/web_capture/src/"*/__pycache__|"$root/workers/web_capture/tests/"*/__pycache__|\
    "$root/workers/web_capture/src/__pycache__"|"$root/workers/web_capture/tests/__pycache__") ;;
    *) printf 'refused non-cache workspace target: %s\n' "$target" >&2; exit 65 ;;
  esac
  printf '%s %s\n' "$($apply && printf remove || printf would-remove)" "$target"
  $apply && rm -rf -- "$target"
}

for package_root in \
  "$root/apps/api" "$root/apps/web" "$root/apps/development-mobile" "$root/packages/core"; do
  remove_target "$package_root/node_modules"
  remove_target "$package_root/dist"
  while IFS= read -r -d '' target; do remove_target "$target"; done < <(
    find "$package_root" -maxdepth 1 -type f -name '*.tsbuildinfo' -print0
  )
done
remove_target "$root/node_modules"
for python_root in \
  "$root/workers/ingestion/src" "$root/workers/ingestion/tests" \
  "$root/workers/web_capture/src" "$root/workers/web_capture/tests"; do
  [[ -d $python_root ]] || continue
  while IFS= read -r -d '' target; do remove_target "$target"; done < <(
    find "$python_root" -xdev -type d -name __pycache__ -print0
  )
done

printf 'Source, .git, environment examples, and configuration were outside the cleanup allowlist.\n'

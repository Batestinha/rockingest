#!/bin/sh
set -eu

services="${AUTO_PATCH_DEPLOY_SERVICES:-worker auto_patch codex_runtime_review}"
profile="${AUTO_PATCH_DEPLOY_PROFILE:-auto-patch}"
base_branch="${AUTO_PATCH_BASE_BRANCH:-main}"
release_manifest="${CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST:?Set the external exact-image release manifest path}"
release_manifest_sha256="${CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256:?Set the detached sha256 release manifest digest}"
release_mode="${CLIMBING_INGEST_RELEASE_MODE:-production}"

if [ -n "$(git status --porcelain)" ]; then
  echo "Refusing to deploy with a dirty git worktree." >&2
  git status --short >&2
  exit 1
fi

git fetch origin "$base_branch"
current_branch="$(git rev-parse --abbrev-ref HEAD)"
if [ "$current_branch" != "$base_branch" ]; then
  git checkout "$base_branch"
fi
git pull --ff-only origin "$base_branch"

# Release images are built, tested, recorded, and verified before this cutover.
# shellcheck disable=SC2086
python3 ops/release/image_manifest.py run \
  --manifest "$release_manifest" \
  --manifest-sha256 "$release_manifest_sha256" \
  --mode "$release_mode" \
  --repo-root . \
  -- docker compose --profile "$profile" up -d --no-build --pull never --remove-orphans $services

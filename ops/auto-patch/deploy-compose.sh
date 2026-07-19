#!/bin/sh
set -eu

services="${AUTO_PATCH_DEPLOY_SERVICES:-worker auto_patch codex_runtime_review}"
profile="${AUTO_PATCH_DEPLOY_PROFILE:-auto-patch}"
base_branch="${AUTO_PATCH_BASE_BRANCH:-main}"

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

# shellcheck disable=SC2086
docker compose --profile "$profile" up -d --build $services

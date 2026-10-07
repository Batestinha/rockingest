#!/usr/bin/env bash
# Build and exercise one fresh, isolated QA project. Retain its data on exit.
set -euo pipefail
qa_prepare_only=0
if [[ ${1:-} == --prepare-only && $# == 1 ]]; then
  qa_prepare_only=1
elif [[ $# != 0 ]]; then
  printf 'Usage: run-ui-e2e.sh [--prepare-only]\n' >&2
  exit 2
fi

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd "$repo_root"
if [[ -n $(git status --porcelain) ]]; then
  printf 'UI E2E requires a clean Rockingest checkout.\n' >&2
  exit 2
fi
if [[ $qa_prepare_only == 0 ]] && ! docker info --format '{{.ServerVersion}}'; then
  printf 'Docker access for this QA run is denied; no browser/database tests started.\n' >&2
  exit 2
fi

umask 077
qa_runs_root=${QA_UI_RUNS_ROOT:-/home/sidecar/rockingest-qa-ui-runs}
mkdir -p -m 0700 "$qa_runs_root"
qa_root=$(mktemp -d "$qa_runs_root/run-XXXXXXXX")
qa_slug=$(basename "$qa_root" | tr '[:upper:]' '[:lower:]')
export QA_PROJECT_NAME="rockingest-${qa_slug}"
export QA_IMAGE_PREFIX="$QA_PROJECT_NAME"
export QA_UI_SOURCE_COMMIT=$(git rev-parse HEAD)
export QA_STORAGE_ROOT="$qa_root/storage"
export QA_SOURCE_CONTEXT_ROOT="$qa_root/source-context"
export QA_REVIEW_STATE_ROOT="$qa_root/review-state"
export QA_UI_RESULTS_ROOT="$qa_root/ui-results"
export QA_UI_FIXTURES_ROOT="$qa_root/real-fixtures"
export QA_UI_WEB_DIST_ROOT="$qa_root/compiled-web"
export ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR="$qa_root/synthetic-auth"
export QA_BROWSER_NETWORK_NAME="${QA_PROJECT_NAME}-browser-control"
export QA_RUNTIME_REVIEW_FAULT_ARGUMENT='--fail-first-state /run/qa-review-state/first-failure.marker'
qa_octet=$(shuf -i 10-230 -n 1)
export QA_CAPTURE_SUBNET="11.242.${qa_octet}.0/24"
export QA_CAPTURE_FIXTURE_IP="11.242.${qa_octet}.2"
qa_port=${QA_BROWSER_PORT:-$(shuf -i 44000-49000 -n 1)}
export QA_BROWSER_PORT="$qa_port"
export QA_API_PORT="$((qa_port + 1))"
export QA_WEB_PORT="$((qa_port + 2))"
export POSTGRES_BOOTSTRAP_PASSWORD=$(openssl rand -hex 24)
export CLIMBING_INGEST_MIGRATOR_PASSWORD=$(openssl rand -hex 24)
export CLIMBING_INGEST_RUNTIME_PASSWORD=$(openssl rand -hex 24)
export CLIMBING_INGEST_BACKUP_PASSWORD=$(openssl rand -hex 24)
export CLIMBING_INGEST_API_PASSWORD=$(openssl rand -hex 24)

mkdir -p -m 0700 "$QA_SOURCE_CONTEXT_ROOT" "$ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR" \
  "$QA_UI_RESULTS_ROOT" "$QA_UI_FIXTURES_ROOT" "$QA_UI_WEB_DIST_ROOT"
mkdir -p -m 0777 "$QA_STORAGE_ROOT" "$QA_REVIEW_STATE_ROOT"
chmod 0777 "$QA_STORAGE_ROOT" "$QA_REVIEW_STATE_ROOT"
cp -- '/home/sidecar/mint-home-restore/Syncthing Shared/Escalada/Topos/Baía do Mexilhoeiro 2007.pdf' \
  "$QA_UI_FIXTURES_ROOT/baia-2007.pdf"
cp -- '/home/sidecar/mint-home-restore/Syncthing Shared/Escalada/Topos/Baia do Mexilhoeiro 2020.pdf' \
  "$QA_UI_FIXTURES_ROOT/baia-2020.pdf"
cp -- '/home/sidecar/mint-home-restore/Syncthing Shared/Escalada/Topos/Mito Alentejano/mito-alentejano-croqui-ocr.pdf' \
  "$QA_UI_FIXTURES_ROOT/mito-ocr.pdf"
(cd "$QA_UI_FIXTURES_ROOT" && printf '%s\n' \
  'b67f0e641e5d3a60d16ab06dd7e23bf3b320cfe7b1f3fe1262e450fd1012eac7  baia-2007.pdf' \
  'e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c  baia-2020.pdf' \
  '97a1f62d110a252ff083d2655f3002d2b2929f3256b50a5cead1d37aa251018e  mito-ocr.pdf' \
  | sha256sum --check -)
(cd "$QA_UI_FIXTURES_ROOT" && sha256sum baia-2007.pdf baia-2020.pdf mito-ocr.pdf > checksums.sha256)
# The QA parser workspace expects a main ref. Build it in a separate local
# clone; never move main in the source/release repository.
git clone --quiet --no-hardlinks --no-checkout "$repo_root" "$qa_root/source-bundle-repo"
git -C "$qa_root/source-bundle-repo" branch --force main "$QA_UI_SOURCE_COMMIT"
git -C "$qa_root/source-bundle-repo" bundle create "$QA_SOURCE_CONTEXT_ROOT/source.bundle" refs/heads/main
git bundle verify "$QA_SOURCE_CONTEXT_ROOT/source.bundle" >/dev/null
cat > "$qa_root/qa.env" <<EOF
QA_PROJECT_NAME=$QA_PROJECT_NAME
QA_IMAGE_PREFIX=$QA_IMAGE_PREFIX
QA_UI_SOURCE_COMMIT=$QA_UI_SOURCE_COMMIT
QA_STORAGE_ROOT=$QA_STORAGE_ROOT
QA_SOURCE_CONTEXT_ROOT=$QA_SOURCE_CONTEXT_ROOT
QA_REVIEW_STATE_ROOT=$QA_REVIEW_STATE_ROOT
QA_UI_RESULTS_ROOT=$QA_UI_RESULTS_ROOT
QA_UI_FIXTURES_ROOT=$QA_UI_FIXTURES_ROOT
QA_UI_WEB_DIST_ROOT=$QA_UI_WEB_DIST_ROOT
ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR=$ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR
QA_BROWSER_NETWORK_NAME=$QA_BROWSER_NETWORK_NAME
QA_RUNTIME_REVIEW_FAULT_ARGUMENT=$QA_RUNTIME_REVIEW_FAULT_ARGUMENT
QA_CAPTURE_SUBNET=$QA_CAPTURE_SUBNET
QA_CAPTURE_FIXTURE_IP=$QA_CAPTURE_FIXTURE_IP
QA_BROWSER_PORT=$QA_BROWSER_PORT
QA_API_PORT=$QA_API_PORT
QA_WEB_PORT=$QA_WEB_PORT
POSTGRES_BOOTSTRAP_PASSWORD=$POSTGRES_BOOTSTRAP_PASSWORD
CLIMBING_INGEST_MIGRATOR_PASSWORD=$CLIMBING_INGEST_MIGRATOR_PASSWORD
CLIMBING_INGEST_RUNTIME_PASSWORD=$CLIMBING_INGEST_RUNTIME_PASSWORD
CLIMBING_INGEST_BACKUP_PASSWORD=$CLIMBING_INGEST_BACKUP_PASSWORD
CLIMBING_INGEST_API_PASSWORD=$CLIMBING_INGEST_API_PASSWORD
EOF
chmod 0600 "$qa_root/qa.env"
if [[ $qa_prepare_only == 1 ]]; then
  printf 'Prepared isolated QA evidence: %s\nQA environment: %s\n' "$qa_root" "$qa_root/qa.env"
  exit 0
fi

compose=(docker compose -f compose.development.yaml -f tests/e2e/compose.yaml)
"${compose[@]}" config --quiet
printf 'Isolated QA evidence: %s\n' "$qa_root"
qa_web_build_image=${QA_UI_WEB_BUILD_IMAGE:-${QA_IMAGE_PREFIX}-web-build:local}
if [[ -n ${QA_UI_WEB_BUILD_IMAGE:-} ]]; then
  docker image inspect "$qa_web_build_image" >/dev/null
else
  docker build --target build --tag "$qa_web_build_image" --file apps/web/Dockerfile .
fi
qa_web_artifact_container=$(docker create --label "topomare.rockingest.ui-e2e=$QA_PROJECT_NAME" \
  "$qa_web_build_image")
docker cp "$qa_web_artifact_container:/app/apps/web/dist/." "$QA_UI_WEB_DIST_ROOT/"
# The static server drops DAC override. Expose only its public bundle inside
# the bind mount; the enclosing QA run directory remains private (0700).
chmod 0755 "$QA_UI_WEB_DIST_ROOT"
docker rm "$qa_web_artifact_container" >/dev/null
"${compose[@]}" build codex_runtime_review ui-browser

# The fixture command never calls OpenAI. It still exercises the runtime's
# strict auth mount/owner checks with a root-owned synthetic, unusable cache.
docker run --rm --user 0:0 --entrypoint /bin/sh \
  --volume "$ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR:/qa-auth:rw,z" \
  --volume "$QA_STORAGE_ROOT:/qa-storage:rw,z" \
  "${QA_IMAGE_PREFIX}-automation:local" -euc \
  'umask 077; printf '\''{"auth_mode":"chatgpt","tokens":{"account_id":"rockingest-ui-e2e-invalid"}}\n'\'' > /qa-auth/auth.json; chmod 0400 /qa-auth/auth.json; chown 0:0 /qa-auth/auth.json; chown 62005:62005 /qa-storage'

docker run --rm --network none --read-only --user 1000:1000 \
  --cpus 1 --memory 256m --pids-limit 32 --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --volume "$QA_UI_FIXTURES_ROOT:/fixtures:rw,z" \
  --volume "$repo_root/tests/e2e/services/proposal_fixture.py:/fixture.py:ro,z" \
  "${QA_IMAGE_PREFIX}-ingestion:local" python /fixture.py

docker run --rm --network none --read-only --user 1000:1000 \
  --cpus 1 --memory 256m --pids-limit 32 --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --volume "$QA_UI_FIXTURES_ROOT:/fixtures:rw,z" \
  --volume "$repo_root/tests/e2e/fixtures/guide.pdf:/source/guide.pdf:ro,z" \
  --volume "$repo_root/tests/e2e/services/transport_fixtures.py:/fixture.py:ro,z" \
  "${QA_IMAGE_PREFIX}-ingestion:local" python /fixture.py

cleanup() {
  if [[ ${QA_UI_KEEP_RUNNING:-0} != 1 ]]; then
    "${compose[@]}" stop codex_runtime_review codex_candidate_review >/dev/null 2>&1 || true
    "${compose[@]}" stop >/dev/null 2>&1 || true
    rm -f -- "$ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR/auth.json"
  fi
  printf 'QA project: %s\nQA evidence: %s\n' "$QA_PROJECT_NAME" "$qa_root"
}
trap cleanup EXIT
"${compose[@]}" up -d --build
"${compose[@]}" up -d codex_runtime_review codex_candidate_review
qa_tls_container=$("${compose[@]}" ps -q browser-tls)
docker cp "$qa_tls_container:/data/caddy/certificates/local/rockingest.topomare.de/rockingest.topomare.de.crt" "$qa_root/qa-public-tls.crt"
# Trust only this disposable gateway's public certificate in Chromium. This
# avoids its flaky per-context exception handling for local certificates.
export QA_TLS_SPKI=$(openssl x509 -in "$qa_root/qa-public-tls.crt" -pubkey -noout \
  | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64 -A)
"${compose[@]}" --profile ui-test run --rm ui-browser node tests/e2e/ui_intake_recovery.mjs
"${compose[@]}" --profile ui-test run --rm ui-browser node tests/e2e/ui_proposal_stamps.mjs
"${compose[@]}" stop codex_runtime_review codex_candidate_review
"${compose[@]}" --profile ui-test run --rm ui-browser node tests/e2e/ui_source_formats.mjs
"${compose[@]}" --profile ui-test run --rm \
  -e QA_SYNTHETIC_FORMATS=1 -e QA_UI_OUTPUT_DIR=/results/transport-formats \
  ui-browser node tests/e2e/ui_source_formats.mjs

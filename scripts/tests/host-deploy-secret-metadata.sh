#!/usr/bin/env bash
set -euo pipefail

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
deploy_script=$repository_root/ops/production/host-deploy-release.sh
test_root=

cleanup() {
  [[ -z ${test_root:-} ]] || rm -rf -- "$test_root"
}
trap cleanup EXIT

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

make_fixture() {
  cleanup
  test_root=$(mktemp -d /tmp/rockingest-host-deploy-secrets.XXXXXX)
  secrets_root=$test_root/secrets
  environment_path=$test_root/environment
  harness=$test_root/preflight.sh
  install -d -o 0 -g 0 -m 0700 -- "$secrets_root"
  : >"$environment_path"

  local key secret_path
  for key in \
    ROCKINGEST_BOOTSTRAP_PASSWORD_FILE \
    ROCKINGEST_MIGRATOR_PASSWORD_FILE \
    ROCKINGEST_RUNTIME_PASSWORD_FILE \
    ROCKINGEST_BACKUP_PASSWORD_FILE \
    ROCKINGEST_API_PASSWORD_FILE \
    ROCKINGEST_MIGRATOR_DATABASE_URL_FILE \
    ROCKINGEST_RUNTIME_DATABASE_URL_FILE \
    ROCKINGEST_API_DATABASE_URL_FILE \
    ROCKINGEST_BACKUP_DATABASE_URL_FILE \
    ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE \
    ROCKINGEST_RESTIC_PASSWORD_FILE \
    ROCKINGEST_RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE \
    ROCKINGEST_RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE \
    ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE \
    ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE \
    ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE \
    ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE; do
    secret_path=$secrets_root/$key
    printf 'fixture-%s\n' "$key" >"$secret_path"
    chown 0:0 -- "$secret_path"
    chmod 0400 -- "$secret_path"
    printf '%s=%s\n' "$key" "$secret_path" >>"$environment_path"
  done

  for key in \
    ROCKINGEST_MIGRATOR_DATABASE_URL_FILE \
    ROCKINGEST_RUNTIME_DATABASE_URL_FILE \
    ROCKINGEST_API_DATABASE_URL_FILE \
    ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE; do
    chown 62005:62005 -- "$secrets_root/$key"
  done
  for key in \
    ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE \
    ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE \
    ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE \
    ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE; do
    chown 0:62005 -- "$secrets_root/$key"
    chmod 0440 -- "$secrets_root/$key"
  done

  {
    printf 'set -euo pipefail\n'
    printf 'cutover_phase=evidence_review\n'
    printf 'secrets_root=%q\n' "$secrets_root"
    printf 'environment_path=%q\n' "$environment_path"
    awk '/^environment_file_path\(\) \{/{inside=1} inside {print} inside && /^}$/ {exit}' "$deploy_script"
    awk '/^secret_path_keys=\(/{inside=1} inside && /^codex_auth_directory=/ {exit} inside {print}' "$deploy_script"
  } >"$harness"
  chmod 0700 -- "$harness"
}

run_preflight() {
  bash "$harness" >/dev/null 2>"$test_root/stderr"
}

expect_accepts() {
  run_preflight || fail "consumer rejected valid controlled secret metadata: $(<"$test_root/stderr")"
}

expect_rejects() {
  if run_preflight; then
    fail "consumer accepted invalid controlled secret metadata"
  fi
  [[ $(<"$test_root/stderr") == *'release secret file must be '* ]] ||
    fail "consumer did not reject at its secret preflight: $(<"$test_root/stderr")"
}

make_fixture
expect_accepts

make_fixture
chown 0:62005 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
chmod 0440 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
expect_rejects

make_fixture
chown 62005:0 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
expect_rejects

make_fixture
chown 0:0 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
chmod 0440 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
chown 62005:62005 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
expect_rejects

make_fixture
mv -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE" "$test_root/secret-target"
ln -s "$test_root/secret-target" "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
expect_rejects

make_fixture
chown 0:0 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
ln -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE" "$secrets_root/extra-hard-link"
chown 62005:62005 -- "$secrets_root/ROCKINGEST_RUNTIME_DATABASE_URL_FILE"
expect_rejects

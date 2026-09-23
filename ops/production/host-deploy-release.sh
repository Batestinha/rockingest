#!/usr/bin/env bash
set -euo pipefail
umask 077

# Coordinated activation belongs exclusively to the local release authority.
# Keep the historical activation body below for migration provenance only.
[[ $# == 2 && $2 == --stage-only ]] || {
  printf 'standalone activation is retired; use the local release authority\n' >&2; exit 64;
}
readonly release_source=${1:-}
readonly deployment_operation=${2:-activate}
[[ $# -le 2 && ( $deployment_operation == activate || $deployment_operation == --stage-only ) ]] || exit 64
readonly release_root=/opt/topomare/rockingest/releases
readonly state_root=/opt/topomare/rockingest
readonly config_root=/etc/topomare/rockingest
readonly secrets_root=$config_root/secrets
readonly static_environment=$config_root/runtime.env
readonly recovery_executor_contract=$config_root/recovery-executor.json
readonly environment_root=$config_root/environments
readonly current_link=$state_root/current
readonly previous_link=$state_root/previous
readonly current_environment_link=$config_root/production.env
readonly previous_environment_link=$config_root/previous.env
readonly previous_retirement=$state_root/previous-retired-at
readonly cutover_acceptance_root=$state_root/cutover-acceptance
readonly platform_contract_receipt=$config_root/platform-contract.commit
readonly rockdb_contract_receipt=$config_root/rockdb-contract.commit
readonly cosign=/usr/local/bin/cosign
readonly ssh=/usr/bin/ssh
readonly ssh_keygen=/usr/bin/ssh-keygen
readonly cleanup=/usr/local/libexec/topomare-rockingest-cleanup
readonly signer='https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main'
readonly issuer='https://token.actions.githubusercontent.com'
readonly predeployment_backup_attempts=21
readonly predeployment_backup_retry_seconds=15
release_staging=
environment_staging=
compatibility_container=
previous_retirement_staging=
registry_auth_dir=
retirement_static_staging=

cleanup_staging() {
  if [[ -n ${release_staging:-} ]]; then
    case "$release_staging" in
      "$release_root"/.staging-[a-f0-9]*) rm -rf -- "$release_staging" ;;
      *) printf 'refused unsafe release staging cleanup\n' >&2 ;;
    esac
  fi
  if [[ -n ${environment_staging:-} ]]; then
    case "$environment_staging" in
      "$environment_root"/.staging-[a-f0-9]*.env) rm -f -- "$environment_staging" ;;
      *) printf 'refused unsafe environment staging cleanup\n' >&2 ;;
    esac
  fi
  if [[ ${compatibility_container:-} =~ ^[a-f0-9]{12,64}$ ]]; then
    /usr/bin/docker rm --force "$compatibility_container" >/dev/null 2>&1 || true
  fi
  if [[ -n ${previous_retirement_staging:-} ]]; then
    case "$previous_retirement_staging" in
      "$state_root"/.previous-retired-at.[0-9]*) rm -f -- "$previous_retirement_staging" ;;
      *) printf 'refused unsafe retirement-marker staging cleanup\n' >&2 ;;
    esac
  fi
  if [[ -n ${registry_auth_dir:-} ]]; then
    case "$registry_auth_dir" in
      /run/topomare-rockingest-deploy-registry.*)
        [[ ! -e $registry_auth_dir/config.json || -f $registry_auth_dir/config.json ]] || {
          printf 'refused unsafe registry-auth cleanup\n' >&2
          return
        }
        [[ ! -e $registry_auth_dir/config.json ]] ||
          unlink -- "$registry_auth_dir/config.json"
        rmdir -- "$registry_auth_dir"
        ;;
      *) printf 'refused unsafe registry-auth cleanup\n' >&2 ;;
    esac
  fi
  if [[ -n ${retirement_static_staging:-} ]]; then
    case "$retirement_static_staging" in
      "$config_root"/.static-retirement.*) rm -f -- "$retirement_static_staging" ;;
      *) printf 'refused unsafe retired-config staging cleanup\n' >&2 ;;
    esac
  fi
}
trap cleanup_staging EXIT

run_predeployment_backup() {
  local attempt status
  for (( attempt = 1; attempt <= predeployment_backup_attempts; attempt++ )); do
    if /usr/local/libexec/topomare-rockingest-container-launcher backup; then
      return 0
    else
      status=$?
    fi
    [[ $status == 75 ]] || return "$status"
    if (( attempt == predeployment_backup_attempts )); then
      printf 'pre-deployment backup remained pressure- or lease-paused after bounded retries\n' >&2
      return 75
    fi
    printf 'pre-deployment backup pressure- or lease-paused; idling before retry\n' >&2
    sleep "$predeployment_backup_retry_seconds"
  done
}

[[ $(id -u) == 0 ]] || { printf 'deployment requires root\n' >&2; exit 77; }
case "$release_source" in
  "$state_root"/incoming/validation.*/release) ;;
  *) printf 'release source is outside validated incoming storage\n' >&2; exit 64 ;;
esac
[[ -d $release_source && ! -L $release_source ]] || {
  printf 'validated release or static configuration is unavailable\n' >&2
  exit 69
}
if [[ $deployment_operation != --stage-only ]]; then
  [[ -x $cleanup ]] || { printf 'reviewed Rockingest cleanup is unavailable\n' >&2; exit 69; }
fi
[[ -x $ssh && -x $ssh_keygen ]] || { printf 'reviewed OpenSSH client is unavailable\n' >&2; exit 69; }
if [[ $deployment_operation == --stage-only ]]; then
  local_verifier=/usr/local/libexec/topomare-rockingest-local-release-signature
  [[ -f $local_verifier && ! -L $local_verifier && $(stat -c '%u:%g:%h:%a' "$local_verifier") == 0:0:1:555 ]] || exit 77
  source "$local_verifier"
  verify_local_release_blob "$release_source/inventory.json" "${release_source%/release}/inventory.bundle"
else
[[ -f $static_environment && ! -L $static_environment ]] || exit 69
static_mode=$(stat -c %a -- "$static_environment")
[[ $(stat -c %u -- "$static_environment") == 0 && $static_mode =~ ^[0-7]{3,4}$ &&
   $(( 8#$static_mode & 8#022 )) == 0 ]] || {
  printf 'static environment must be root-owned and non-writable by group/other\n' >&2
  exit 77
}
if grep -Eq '^ROCKINGEST_((DATABASE|API|WEB|GATEWAY|INGESTION|WEB_CAPTURE|AUTOMATION)_IMAGE|AUTOMATION_GIT_VOLUME|RELEASE_(COMMIT|TREE)|MIGRATION_CEILING|CUTOVER_PHASE)=' "$static_environment"; then
  printf 'static configuration must not override release image, source, or automation Git identities\n' >&2
  exit 65
fi
fi

inventory=$release_source/inventory.json
commit=$(jq -er '.source.commit | select(test("^[a-f0-9]{40}$"))' "$inventory")
tree=$(jq -er '.source.tree | select(test("^[a-f0-9]{40}$"))' "$inventory")
inventory_schema=$(jq -er '.schemaVersion' "$inventory")
local_registry=
case "$inventory_schema" in
  rockingest.oci-release-inventory.v3) ;;
  rockingest.oci-release-inventory.v4)
    [[ $deployment_operation == --stage-only ]] || exit 65
    /usr/bin/node /usr/local/libexec/topomare-rockingest-release/scripts/validate-local-release.mjs "$inventory" "$release_source/verification.json"
    local_registry=$(jq -er .registry "$inventory")
    ;;
  *) exit 65 ;;
esac
[[ $(jq -er '.codexCliVersion' "$inventory") == 0.153.4 ]] || exit 65
[[ $(jq -er '.providerContracts.browserBoundaryVersion' "$inventory") == 3 ]] || exit 65
[[ $(jq '.artifacts | length' "$inventory") == 7 ]] || exit 65
cutover_phase=$(jq -er '.cutoverPhase' "$inventory")
migration_ceiling=$(jq -er '.migrationCeiling' "$inventory")
case "$cutover_phase:$migration_ceiling" in
  subscription_additive:027_workspace_and_codex_subscription.sql) ;;
  api_control_retirement:029_immutable_source_artifacts.sql) ;;
  local_parser_releases:030_local_parser_releases.sql) [[ $inventory_schema == rockingest.oci-release-inventory.v4 ]] || exit 65 ;;
  evidence_review:044_ocr_processing_generations.sql) [[ $inventory_schema == rockingest.oci-release-inventory.v4 ]] || exit 65 ;;
  evidence_review:045_source_queue_workflow.sql) [[ $inventory_schema == rockingest.oci-release-inventory.v4 ]] || exit 65 ;;
  evidence_review:043_required_document_review.sql) [[ $inventory_schema == rockingest.oci-release-inventory.v4 ]] || exit 65 ;;
  evidence_review:039_codex_account_login.sql) [[ $inventory_schema == rockingest.oci-release-inventory.v4 ]] || exit 65 ;;
  *) printf 'signed cutover phase and migration ceiling do not match\n' >&2; exit 65 ;;
esac
expected_catalog_proposal_version=1
if [[ $cutover_phase == evidence_review ]]; then expected_catalog_proposal_version=2; fi
[[ $(jq -er '.providerContracts.catalogProposalVersion' "$inventory") == "$expected_catalog_proposal_version" ]] || exit 65
release_artifact_specs=(
  database:ROCKINGEST_DATABASE_IMAGE:ghcr.io/batestinha/rockingest-database
  api:ROCKINGEST_API_IMAGE:ghcr.io/batestinha/rockingest-api
  web:ROCKINGEST_WEB_IMAGE:ghcr.io/batestinha/rockingest-web
  gateway:ROCKINGEST_GATEWAY_IMAGE:ghcr.io/batestinha/rockingest-gateway
  ingestion:ROCKINGEST_INGESTION_IMAGE:ghcr.io/batestinha/rockingest-ingestion
  web-capture:ROCKINGEST_WEB_CAPTURE_IMAGE:ghcr.io/batestinha/rockingest-web-capture
  automation:ROCKINGEST_AUTOMATION_IMAGE:ghcr.io/batestinha/rockingest-automation
)
if [[ -n $local_registry ]]; then
  for index in "${!release_artifact_specs[@]}"; do
    spec=${release_artifact_specs[$index]}
    release_artifact_specs[$index]=${spec/ghcr.io\/batestinha/$local_registry}
  done
fi
mapfile -t runtime_image_lines <"$release_source/runtime-images.env"
[[ ${#runtime_image_lines[@]} == 7 ]] || exit 65
artifact_index=0
for artifact_spec in "${release_artifact_specs[@]}"; do
  role=${artifact_spec%%:*}
  remaining_spec=${artifact_spec#*:}
  runtime_key=${remaining_spec%%:*}
  repository=${remaining_spec#*:}
  jq -e --argjson index "$artifact_index" --arg role "$role" \
    --arg runtimeKey "$runtime_key" --arg repository "$repository" '
      .artifacts[$index] as $artifact
      | $artifact.role == $role
        and $artifact.runtimeKey == $runtimeKey
        and ($artifact.digest | test("^sha256:[a-f0-9]{64}$"))
        and $artifact.reference == ($repository + "@" + $artifact.digest)
    ' "$inventory" >/dev/null
  expected_reference=$(jq -er --argjson index "$artifact_index" '.artifacts[$index].reference' "$inventory")
  [[ ${runtime_image_lines[$artifact_index]} == "$runtime_key=$expected_reference" ]] || exit 65
  artifact_index=$((artifact_index + 1))
done

if [[ $deployment_operation != --stage-only ]]; then
for contract_spec in \
  "$platform_contract_receipt:$(jq -er .providerContracts.platformCommit "$inventory")" \
  "$rockdb_contract_receipt:$(jq -er .providerContracts.rockdbCommit "$inventory")"; do
  receipt_path=${contract_spec%%:*}
  expected_commit=${contract_spec##*:}
  [[ -f $receipt_path && ! -L $receipt_path && $(stat -c %u -- "$receipt_path") == 0 \
     && $(stat -c %a -- "$receipt_path") =~ ^[0-7]{3,4}$ ]] || {
    printf 'provider deployment receipt is missing or unsafe: %s\n' "$receipt_path" >&2
    exit 69
  }
  receipt_mode=$(stat -c %a -- "$receipt_path")
  [[ $(( 8#$receipt_mode & 8#022 )) == 0 && $(<"$receipt_path") == "$expected_commit" ]] || {
    printf 'deployed provider commit does not match the signed Rockingest inventory\n' >&2
    exit 65
  }
done
fi

compose_sha=$(sha256sum "$release_source/ops/production/compose.yaml" | awk '{print $1}')
[[ $compose_sha == $(jq -er .composeSha256 "$inventory") ]] || exit 65

release_path=$release_root/$commit
environment_path=$environment_root/$commit.env
install -d -o 0 -g 0 -m 0755 -- "$release_root" "$state_root"
install -d -o 0 -g 0 -m 0700 -- "$environment_root"
if [[ ! -e $release_path ]]; then
  release_staging=$release_root/.staging-$commit
  [[ ! -e $release_staging ]] || { printf 'stale release staging exists\n' >&2; exit 65; }
  install -d -o 0 -g 0 -m 0755 -- "$release_staging"
  cp -a -- "$release_source/." "$release_staging/"
  (cd "$release_staging" && sha256sum --check --strict SHA256SUMS >/dev/null)
  mv -- "$release_staging" "$release_path"
  release_staging=
fi
[[ -d $release_path && ! -L $release_path \
   && $(stat -c %u -- "$release_path") == 0 \
   && $(stat -c %g -- "$release_path") == 0 ]] || exit 65
(cd "$release_path" && sha256sum --check --strict SHA256SUMS >/dev/null)
[[ -z $(find "$release_path" -type l -print -quit) \
   && -z $(find "$release_path" \! -type d \! -type f -print -quit) \
   && -z $(find "$release_path" \! -user root -print -quit) \
   && -z $(find "$release_path" -perm /022 -print -quit) ]] || {
  printf 'retained release contains unsafe ownership, permissions, or node types\n' >&2
  exit 65
}
mapfile -t incoming_release_entries < <(
  cd "$release_source"
  find . -mindepth 1 -printf '%y %P\n' | LC_ALL=C sort
)
mapfile -t retained_release_entries < <(
  cd "$release_path"
  find . -mindepth 1 -printf '%y %P\n' | LC_ALL=C sort
)
[[ ${#incoming_release_entries[@]} == ${#retained_release_entries[@]} \
   && ${incoming_release_entries[*]} == "${retained_release_entries[*]}" ]] || {
  printf 'retained release shape differs from the reverified signed bundle\n' >&2
  exit 65
}
while IFS= read -r relative_file; do
  cmp --silent -- "$release_source/$relative_file" "$release_path/$relative_file" || {
    printf 'retained release bytes differ from the reverified signed bundle\n' >&2
    exit 65
  }
done < <(cd "$release_source" && find . -type f -printf '%P\n' | LC_ALL=C sort)

verify_release_images() {
  local reference role receipt local_principal local_api
  local -a image_references=()
  mapfile -t image_references < <(jq -er '.artifacts[].reference' "$inventory")
  for reference in "${image_references[@]}"; do
    [[ $reference =~ ^ghcr\.io/batestinha/rockingest-[a-z-]+@sha256:[a-f0-9]{64}$ || ( -n $local_registry && $reference == "$local_registry"/rockingest-*@sha256:* ) ]] || return 65
    role=$(jq -er --arg ref "$reference" '.artifacts[] | select(.reference == $ref) | .role' "$inventory") || return
    receipt="$release_source/publication/$role.publication.json"
    local_api=false
    if [[ $deployment_operation == --stage-only && $(jq -er .schemaVersion "$receipt") == rockingest.local-image.v1 ]]; then
      local_principal=$(jq -er '.security.localReleaseSigner.principal' /etc/topomare/host-profile.json) || return
      verify_local_image_receipt "$receipt" "$inventory" "$role" "$local_principal" || return
      local_api=true
    elif [[ $deployment_operation == --stage-only && $(jq -er .schemaVersion "$receipt") == rockingest.local-browser-image.v1 ]]; then
      local_principal=$(jq -er '.security.localReleaseSigner.principal' /etc/topomare/host-profile.json) || return
      verify_local_browser_image_receipt "$receipt" "$inventory" "$role" "$local_principal" || return
      local_api=true
    elif [[ $deployment_operation == --stage-only && $(jq -er .schemaVersion "$receipt") == rockingest.local-api-probe-image.v1 ]]; then
      # Inventory and complete bundle have already crossed the same trusted
      # local signature boundary; retain exact source/repository/digest checks.
      local_principal=$(jq -er '.security.localReleaseSigner.principal' /etc/topomare/host-profile.json) || return
      verify_local_api_image_receipt "$receipt" "$inventory" "$role" "$local_principal" || return
      local_api=true
    else
      /usr/bin/node /usr/local/libexec/topomare-rockingest-release/scripts/validate-retained-release.mjs \
        "$inventory" "$receipt" "$role" || return
      local_api=true
    fi
    # Historical references identify cached authenticated bytes. They must
    # never cause an online GitHub/GHCR request during stage or rollback.
    if [[ -n $local_registry ]]; then /usr/bin/docker pull "$reference" || return; fi
    [[ $(/usr/bin/docker image inspect "$reference" --format '{{json .RepoDigests}}') == *\"$reference\"* \
       && $(/usr/bin/docker image inspect "$reference" --format '{{.Os}}/{{.Architecture}}') == linux/amd64 ]] || return 65
    if $local_api; then
      [[ $(/usr/bin/docker image inspect "$reference" --format '{{.Id}}') == $(jq -er .imageId "$receipt") ]] || return 65
      if [[ $(jq -er .schemaVersion "$receipt") == rockingest.local-browser-image.v1 || $(jq -er .schemaVersion "$receipt") == rockingest.local-image.v1 ]]; then
        [[ $(/usr/bin/docker image inspect "$reference" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') == $(jq -er .source.commit "$receipt") \
           && $(/usr/bin/docker image inspect "$reference" --format '{{index .Config.Labels "de.topomare.source.tree"}}') == $(jq -er .source.tree "$receipt") ]] || return 65
      fi
    fi
  done
}
if [[ $deployment_operation == --stage-only ]]; then
  # Delivery only. Runtime/provider/data checks remain mandatory at activation.
  verify_release_images
  printf 'verified signed release staged: %s\n' "$release_path"
  exit 0
fi
environment_staging=$environment_root/.staging-$commit.env
[[ ! -e $environment_staging && ! -L $environment_staging ]] || {
  printf 'stale environment staging exists\n' >&2
  exit 65
}
install -o 0 -g 0 -m 0600 /dev/null "$environment_staging"
awk '
  !/^ROCKINGEST_MODEL_/ &&
  !/^ROCKINGEST_OPENAI_/ &&
  !/^OPENAI_API_/ &&
  !/^ROCKINGEST_(PRICE|PRICING|MONETARY|BUDGET)_/ &&
  !/^ROCKINGEST_(RELEASE_COMMIT|RELEASE_TREE|AUTOMATION_GIT_VOLUME|CUTOVER_PHASE|MIGRATION_CEILING)=/
' "$static_environment" >>"$environment_staging"
printf '\n' >>"$environment_staging"
cat "$release_path/runtime-images.env" >>"$environment_staging"
printf 'ROCKINGEST_RELEASE_COMMIT=%s\n' "$commit" >>"$environment_staging"
printf 'ROCKINGEST_RELEASE_TREE=%s\n' "$tree" >>"$environment_staging"
printf 'ROCKINGEST_AUTOMATION_GIT_VOLUME=topomare-rockingest-automation-git-v1\n' >>"$environment_staging"
printf 'ROCKINGEST_CUTOVER_PHASE=%s\n' "$cutover_phase" >>"$environment_staging"
printf 'ROCKINGEST_MIGRATION_CEILING=%s\n' "$migration_ceiling" >>"$environment_staging"
if [[ -e $environment_path || -L $environment_path ]]; then
  [[ -f $environment_path && ! -L $environment_path \
     && $(stat -c %u -- "$environment_path") == 0 \
     && $(stat -c %g -- "$environment_path") == 0 \
     && $(stat -c %a -- "$environment_path") == 600 ]] || {
    printf 'retained release environment metadata is unsafe\n' >&2
    exit 65
  }
  cmp --silent -- "$environment_staging" "$environment_path" || {
    printf 'retained release environment differs from its immutable inputs\n' >&2
    exit 65
  }
  rm -f -- "$environment_staging"
  environment_staging=
else
  mv -- "$environment_staging" "$environment_path"
  environment_staging=
fi

compose=(/usr/bin/docker compose --env-file "$environment_path" --file "$release_path/ops/production/compose.yaml")

environment_value() {
  local key=$1 line
  local -a matching_lines=()
  # OCI references need slash-separated repositories and an at-sign digest separator.
  # Every caller subsequently compares the result with one exact release-owned value.
  mapfile -t matching_lines < <(grep -E "^${key}=[A-Za-z0-9._/@:-]+$" "$environment_path" || true)
  [[ ${#matching_lines[@]} == 1 ]] || {
    printf 'release environment has no single safe %s value\n' "$key" >&2
    exit 65
  }
  line=${matching_lines[0]}
  printf '%s' "${line#*=}"
}

environment_file_path() {
  local key=$1 line value
  local -a matching_lines=()
  mapfile -t matching_lines < <(grep -E "^${key}=/[A-Za-z0-9._/-]+$" "$environment_path" || true)
  [[ ${#matching_lines[@]} == 1 ]] || {
    printf 'release environment has no single safe absolute path for %s\n' "$key" >&2
    exit 65
  }
  line=${matching_lines[0]}
  value=${line#*=}
  [[ $value != / && $value != *//* && $value != */./* && $value != */../* \
     && $value != */. && $value != */.. ]] || {
    printf 'release environment path is not normalized for %s\n' "$key" >&2
    exit 65
  }
  printf '%s' "$value"
}

single_line_file_value() {
  local path=$1 key=$2 value byte_count value_bytes
  value=$(<"$path")
  byte_count=$(stat -c %s -- "$path")
  value_bytes=${#value}
  [[ -n $value && ! $value =~ [[:space:]] \
     && ( $byte_count -eq $value_bytes || $byte_count -eq $((value_bytes + 1)) ) ]] || {
    printf 'private file is not one non-empty single-line value for %s\n' "$key" >&2
    exit 65
  }
  printf '%s' "$value"
}

# BEGIN ROCKINGEST_ENVIRONMENT_FILE_VALIDATOR
if ! awk '
  /^$/ || /^#/ { next }
  {
    separator = index($0, "=")
    key = substr($0, 1, separator - 1)
    value = substr($0, separator + 1)
    if (separator <= 1 || key !~ /^[A-Z][A-Z0-9_]*$/ || value == "" || value ~ /^[[:space:]]/ || value ~ /[[:space:]]$/ || seen[key]++) {
      invalid = 1
      exit
    }
  }
  END { exit invalid }
' "$environment_path"; then
  printf 'release environment syntax or key uniqueness is invalid\n' >&2
  exit 65
fi
# END ROCKINGEST_ENVIRONMENT_FILE_VALIDATOR

artifact_index=0
for artifact_spec in "${release_artifact_specs[@]}"; do
  remaining_spec=${artifact_spec#*:}
  runtime_key=${remaining_spec%%:*}
  expected_reference=$(jq -er --argjson index "$artifact_index" '.artifacts[$index].reference' "$inventory")
  [[ $(environment_value "$runtime_key") == "$expected_reference" ]] || {
    printf 'release environment image differs from the signed inventory: %s\n' "$runtime_key" >&2
    exit 65
  }
  artifact_index=$((artifact_index + 1))
done

mapfile -t restic_repository_lines < <(
  grep -E '^ROCKINGEST_RESTIC_REPOSITORY=' "$environment_path" || true
)
[[ ${#restic_repository_lines[@]} == 1 ]] || {
  printf 'release environment has no single Restic repository\n' >&2
  exit 65
}
restic_repository=${restic_repository_lines[0]#*=}
[[ $restic_repository == /var/lib/topomare/rockingest/restic-repository ]] || {
  printf 'Restic repository must be the exact reviewed local volume path\n' >&2
  exit 65
}

secret_path_keys=(
  ROCKINGEST_BOOTSTRAP_PASSWORD_FILE
  ROCKINGEST_MIGRATOR_PASSWORD_FILE
  ROCKINGEST_RUNTIME_PASSWORD_FILE
  ROCKINGEST_BACKUP_PASSWORD_FILE
  ROCKINGEST_API_PASSWORD_FILE
  ROCKINGEST_MIGRATOR_DATABASE_URL_FILE
  ROCKINGEST_RUNTIME_DATABASE_URL_FILE
  ROCKINGEST_API_DATABASE_URL_FILE
  ROCKINGEST_BACKUP_DATABASE_URL_FILE
  ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE
  ROCKINGEST_RESTIC_PASSWORD_FILE
  ROCKINGEST_RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE
  ROCKINGEST_RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE
)
if [[ $cutover_phase == evidence_review ]]; then
  secret_path_keys+=(ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE
    ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE)
fi
declare -A service_owned_secret_keys=(
  [ROCKINGEST_MIGRATOR_DATABASE_URL_FILE]=1
  [ROCKINGEST_RUNTIME_DATABASE_URL_FILE]=1
  [ROCKINGEST_API_DATABASE_URL_FILE]=1
  [ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE]=1
)
declare -A catalog_service_readable_secret_keys=(
  [ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE]=1
  [ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE]=1
  [ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE]=1
  [ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE]=1
)
[[ -d $secrets_root && ! -L $secrets_root \
   && $(stat -c %u -- "$secrets_root") == 0 \
   && $(stat -c %g -- "$secrets_root") == 0 \
   && $(stat -c %a -- "$secrets_root") == 700 ]] || {
  printf 'Rockingest secret directory must be root:root mode 0700\n' >&2
  exit 65
}
declare -A host_secret_paths=()
declare -A observed_secret_paths=()
for secret_key in "${secret_path_keys[@]}"; do
  secret_path=$(environment_file_path "$secret_key")
  [[ $(dirname -- "$secret_path") == "$secrets_root" ]] || {
    printf 'release secret file must be a direct child of %s: %s\n' "$secrets_root" "$secret_key" >&2
    exit 65
  }
  [[ -z ${observed_secret_paths[$secret_path]+present} ]] || {
    printf 'release secret paths must be pairwise distinct\n' >&2
    exit 65
  }
  observed_secret_paths[$secret_path]=$secret_key
  host_secret_paths[$secret_key]=$secret_path
  expected_secret_uid=0
  expected_secret_gid=0
  expected_secret_mode=400
  if [[ -n ${service_owned_secret_keys[$secret_key]+present} ]]; then
    expected_secret_uid=62005
    expected_secret_gid=62005
  elif [[ -n ${catalog_service_readable_secret_keys[$secret_key]+present} ]]; then
    expected_secret_gid=62005
    expected_secret_mode=440
  fi
  [[ -f $secret_path && ! -L $secret_path \
     && $(stat -c %u -- "$secret_path") == "$expected_secret_uid" \
     && $(stat -c %g -- "$secret_path") == "$expected_secret_gid" \
     && $(stat -c %a -- "$secret_path") == "$expected_secret_mode" \
     && $(stat -c %h -- "$secret_path") == 1 \
     && $(stat -c %s -- "$secret_path") -gt 0 \
     && $(stat -c %s -- "$secret_path") -le 16384 ]] || {
    printf 'release secret file must be %s:%s mode 0%s with one link: %s\n' \
      "$expected_secret_uid" "$expected_secret_gid" "$expected_secret_mode" "$secret_key" >&2
    exit 65
  }
done

codex_auth_directory=$(environment_file_path ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR)
codex_auth_file=$codex_auth_directory/auth.json
[[ $codex_auth_directory == "$secrets_root/codex-subscription" \
   && -d $codex_auth_directory && ! -L $codex_auth_directory \
   && $(realpath -e -- "$codex_auth_directory") == "$codex_auth_directory" \
   && $(stat -c '%u:%g:%a' -- "$codex_auth_directory") == 0:0:700 \
   && $(find "$codex_auth_directory" -mindepth 1 -maxdepth 1 -printf '%f\n') == auth.json \
   && -f $codex_auth_file && ! -L $codex_auth_file \
   && $(realpath -e -- "$codex_auth_file") == "$codex_auth_file" \
   && $(stat -c '%u:%g:%a:%h' -- "$codex_auth_file") == 0:0:400:1 \
   && $(stat -c %s -- "$codex_auth_file") -gt 0 \
   && $(stat -c %s -- "$codex_auth_file") -le 1048576 ]] || {
  printf 'installed Codex subscription authentication is unavailable or unsafe\n' >&2
  exit 65
}
jq -e '
  type == "object"
  and .auth_mode == "chatgpt"
  and ((.OPENAI_API_KEY // "") == "")
  and (.tokens | type == "object")
  and (.tokens.account_id | type == "string" and length >= 1 and length <= 200)
  and (.tokens.account_id | test("^[!-~]+$"))
' "$codex_auth_file" >/dev/null || {
  printf 'installed Codex authentication is not one bounded ChatGPT cache\n' >&2
  exit 65
}

legacy_secret_keys=(
  ROCKINGEST_MODEL_PROXY_PASSWORD_FILE
  ROCKINGEST_MODEL_PROXY_DATABASE_URL_FILE
  ROCKINGEST_MODEL_CREDENTIAL_PUBLIC_KEY_FILE
  ROCKINGEST_MODEL_CREDENTIAL_PRIVATE_KEY_FILE
  ROCKINGEST_MODEL_PROXY_CONTROL_TOKEN_FILE
  ROCKINGEST_MODEL_PROXY_CLIENT_TOKEN_FILE
  ROCKINGEST_OPENAI_API_KEY_FILE
)
declare -a legacy_secret_paths=()
if [[ $cutover_phase == api_control_retirement ]]; then
  declare -A observed_legacy_secret_paths=()
  for legacy_secret_key in "${legacy_secret_keys[@]}"; do
    mapfile -t legacy_path_lines < <(
      grep -E "^${legacy_secret_key}=/[A-Za-z0-9._/-]+$" "$static_environment" || true
    )
    [[ ${#legacy_path_lines[@]} -le 1 ]] || {
      printf 'legacy secret path is ambiguous: %s\n' "$legacy_secret_key" >&2
      exit 65
    }
    [[ ${#legacy_path_lines[@]} == 1 ]] || continue
    legacy_secret_path=${legacy_path_lines[0]#*=}
    [[ $(dirname -- "$legacy_secret_path") == "$secrets_root" \
       && -z ${observed_legacy_secret_paths[$legacy_secret_path]+present} ]] || {
      printf 'legacy secret cleanup target is outside the exact Rockingest secret directory\n' >&2
      exit 65
    }
    observed_legacy_secret_paths[$legacy_secret_path]=1
    if [[ -e $legacy_secret_path || -L $legacy_secret_path ]]; then
      [[ -f $legacy_secret_path && ! -L $legacy_secret_path \
         && $(stat -c %u -- "$legacy_secret_path") == 0 \
         && $(stat -c %h -- "$legacy_secret_path") == 1 \
         && $(( 8#$(stat -c %a -- "$legacy_secret_path") & 8#022 )) == 0 ]] || {
        printf 'legacy secret cleanup target is unsafe: %s\n' "$legacy_secret_key" >&2
        exit 65
      }
      legacy_secret_paths+=("$legacy_secret_path")
    fi
  done
fi

[[ -f $recovery_executor_contract && ! -L $recovery_executor_contract \
   && $(stat -c '%u:%g:%a:%h' -- "$recovery_executor_contract") == 0:0:644:1 ]] || {
  printf 'recovery executor contract is not the root-owned Platform render\n' >&2
  exit 65
}
jq -e '
  keys == ["endpoint", "forcedCommand", "hostKeyFile", "mode", "port", "schemaVersion", "user"]
  and .schemaVersion == "topomare.recovery-executor.v1"
  and (.mode == "local" or .mode == "pinned-ssh")
  and (.endpoint | type == "string" and test("^[0-9]{1,3}(\\.[0-9]{1,3}){3}$"))
  and (.port | type == "number" and floor == . and . >= 1 and . <= 65535)
  and .user == "topomare-recovery-executor"
  and .hostKeyFile == "/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-known-hosts"
  and .forcedCommand == "topomare-rockingest-recovery-executor-ssh"
  and (if .mode == "local" then .endpoint == "127.0.0.1" else .port >= 1024 end)
' "$recovery_executor_contract" >/dev/null || {
  printf 'recovery executor contract is outside topomare.recovery-executor.v1\n' >&2
  exit 65
}

compute_mode=$(environment_value ROCKINGEST_RECOVERY_EXECUTOR_MODE)
compute_host=$(environment_value ROCKINGEST_RECOVERY_EXECUTOR_HOST)
compute_port=$(environment_value ROCKINGEST_RECOVERY_EXECUTOR_PORT)
compute_user=$(environment_value ROCKINGEST_RECOVERY_EXECUTOR_USER)
[[ $compute_mode =~ ^(local|pinned-ssh)$ && $compute_host =~ ^[A-Za-z0-9.-]{1,253}$ \
   && $compute_port =~ ^[0-9]{1,5}$ && $compute_port -ge 1 && $compute_port -le 65535 \
   && $compute_user == topomare-recovery-executor \
   && $compute_mode == "$(jq -er .mode "$recovery_executor_contract")" \
   && $compute_host == "$(jq -er .endpoint "$recovery_executor_contract")" \
   && $compute_port == "$(jq -er .port "$recovery_executor_contract")" \
   && $compute_user == "$(jq -er .user "$recovery_executor_contract")" ]] || {
  printf 'recovery executor configuration is outside the portable interface\n' >&2
  exit 65
}
compute_private_key=${host_secret_paths[ROCKINGEST_RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE]}
compute_known_hosts=${host_secret_paths[ROCKINGEST_RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE]}
[[ $compute_known_hosts == "$(jq -er .hostKeyFile "$recovery_executor_contract")" ]] || {
  printf 'recovery executor known-hosts path differs from the signed host contract\n' >&2
  exit 65
}
if [[ $compute_mode == pinned-ssh ]]; then
  [[ $("$ssh_keygen" -y -f "$compute_private_key" | awk '{print $1}') == ssh-ed25519 ]] || {
    printf 'recovery executor SSH identity is not an Ed25519 private key\n' >&2
    exit 65
  }
  mapfile -t compute_host_key_lines <"$compute_known_hosts"
  known_host_token=$compute_host
  [[ $compute_port == 22 ]] || known_host_token=[$compute_host]:$compute_port
  IFS=' ' read -r known_host_name known_host_algorithm known_host_key known_host_extra \
    <<<"${compute_host_key_lines[0]:-}"
  [[ ${#compute_host_key_lines[@]} == 1 && $known_host_name == "$known_host_token" \
     && $known_host_algorithm == ssh-ed25519 && -z ${known_host_extra:-} \
     && $known_host_key =~ ^[A-Za-z0-9+/]+={0,2}$ ]] || {
    printf 'recovery executor known-hosts file is not one endpoint-bound Ed25519 host key\n' >&2
    exit 65
  }
fi
jq -e '
  keys == ["auths"]
  and (.auths | keys == ["ghcr.io"])
  and (.auths["ghcr.io"] | keys == ["auth"])
  and (.auths["ghcr.io"].auth | type == "string" and test("^[A-Za-z0-9+/]+={0,2}$"))
' "$compute_registry_config" >/dev/null || {
  printf 'recovery executor registry configuration is not the exact GHCR-only shape\n' >&2
  exit 65
}
registry_auth_dir=$(mktemp -d /run/topomare-rockingest-deploy-registry.XXXXXXXX)
[[ -d $registry_auth_dir && ! -L $registry_auth_dir \
   && $(stat -c '%u:%g:%a:%h' -- "$registry_auth_dir") == 0:0:700:2 ]] || {
  printf 'ephemeral deployment registry-auth directory is unsafe\n' >&2
  exit 65
}
install -o 0 -g 0 -m 0400 -- "$compute_registry_config" "$registry_auth_dir/config.json"
[[ -f $registry_auth_dir/config.json && ! -L $registry_auth_dir/config.json \
   && $(stat -c '%u:%g:%a:%h' -- "$registry_auth_dir/config.json") == 0:0:400:1 \
   && $(sha256sum "$registry_auth_dir/config.json" | awk '{print $1}') == \
      $(sha256sum "$compute_registry_config" | awk '{print $1}') ]] || {
  printf 'ephemeral deployment registry auth differs from its root-only source\n' >&2
  exit 65
}
export DOCKER_CONFIG=$registry_auth_dir

declare -A database_passwords=()
declare -A observed_database_passwords=()
bootstrap_password=$(single_line_file_value \
  "${host_secret_paths[ROCKINGEST_BOOTSTRAP_PASSWORD_FILE]}" \
  ROCKINGEST_BOOTSTRAP_PASSWORD_FILE)
[[ $bootstrap_password =~ ^[A-Za-z0-9_-]{32,}$ && $bootstrap_password != replace-* ]]
observed_database_passwords[$bootstrap_password]=climbing
for database_spec in \
  ROCKINGEST_MIGRATOR_PASSWORD_FILE:ROCKINGEST_MIGRATOR_DATABASE_URL_FILE:climbing_migrator \
  ROCKINGEST_RUNTIME_PASSWORD_FILE:ROCKINGEST_RUNTIME_DATABASE_URL_FILE:climbing_runtime \
  ROCKINGEST_API_PASSWORD_FILE:ROCKINGEST_API_DATABASE_URL_FILE:climbing_api \
  ROCKINGEST_BACKUP_PASSWORD_FILE:ROCKINGEST_BACKUP_DATABASE_URL_FILE:climbing_backup; do
  password_key=${database_spec%%:*}
  remaining_spec=${database_spec#*:}
  url_key=${remaining_spec%%:*}
  role=${remaining_spec##*:}
  password=$(single_line_file_value "${host_secret_paths[$password_key]}" "$password_key")
  [[ $password =~ ^[A-Za-z0-9_-]{32,}$ && $password != replace-* \
     && -z ${observed_database_passwords[$password]+present} ]] || {
    printf 'database passwords must be valid and pairwise distinct\n' >&2
    exit 65
  }
  observed_database_passwords[$password]=$role
  database_passwords[$role]=$password
  database_url=$(single_line_file_value "${host_secret_paths[$url_key]}" "$url_key")
  [[ $database_url == "postgresql://$role:$password@database:5432/climbing_guide_ingest" ]] || {
    printf 'database URL does not bind the matching role and password: %s\n' "$role" >&2
    exit 65
  }
done

if [[ $cutover_phase == evidence_review ]]; then
  catalog_evidence_token=$(single_line_file_value "${host_secret_paths[ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE]}" ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE)
  catalog_source_token=$(single_line_file_value "${host_secret_paths[ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE]}" ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE)
  internal_mutation_token=$(single_line_file_value "${host_secret_paths[ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE]}" ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE)
  [[ $catalog_evidence_token =~ ^[A-Za-z0-9_-]{32,512}$ && $catalog_source_token =~ ^[A-Za-z0-9_-]{32,512}$ \
     && $catalog_evidence_token != "$catalog_source_token" && $catalog_evidence_token != "$internal_mutation_token" \
     && $catalog_source_token != "$internal_mutation_token" ]] || {
    printf 'Catalog provider credentials must be valid, paired, and separate from internal mutation\n' >&2
    exit 65
  }
  unset catalog_evidence_token catalog_source_token internal_mutation_token
fi

automation_git_volume=topomare-rockingest-automation-git-v1
if ! /usr/bin/docker volume inspect "$automation_git_volume" >/dev/null 2>&1; then
  /usr/bin/docker volume create \
    --label topomare.owner=rockingest \
    --label "topomare.release=$commit" \
    "$automation_git_volume" >/dev/null
fi
[[ $(/usr/bin/docker volume inspect "$automation_git_volume" --format '{{index .Labels "topomare.owner"}}') == rockingest \
   && $(/usr/bin/docker volume inspect "$automation_git_volume" --format '{{index .Labels "topomare.release"}}') == "$commit" ]] || {
  printf 'release-specific automation Git volume is absent or has unsafe ownership\n' >&2
  exit 65
}

[[ $(environment_value ROCKINGEST_AUTOMATION_GIT_VOLUME) == "$automation_git_volume" ]] || {
  printf 'release environment does not bind automation Git metadata to its commit\n' >&2
  exit 65
}
[[ $(environment_value ROCKINGEST_RELEASE_COMMIT) == "$commit" \
   && $(environment_value ROCKINGEST_RELEASE_TREE) == "$tree" ]] || {
  printf 'release environment does not bind the signed source identity\n' >&2
  exit 65
}
[[ $(environment_value ROCKINGEST_CUTOVER_PHASE) == "$cutover_phase" \
   && $(environment_value ROCKINGEST_MIGRATION_CEILING) == "$migration_ceiling" ]] || {
  printf 'release environment does not bind the signed cutover ceiling\n' >&2
  exit 65
}

evidence_host_path=/srv/topomare-data/apps/rockingest/evidence
restore_host_path=/var/lib/topomare/rockingest/backup-scratch
repository_host_path=/var/lib/topomare/rockingest/restic-repository
/usr/bin/mountpoint -q -- /srv/topomare-data || {
  printf 'encrypted Rockingest data mount is unavailable\n' >&2
  exit 69
}
evidence_acl=$(/usr/bin/getfacl -cpn -- "$evidence_host_path")
restore_acl=$(/usr/bin/getfacl -cpn -- "$restore_host_path")
repository_acl=$(/usr/bin/getfacl -cpn -- "$repository_host_path")
expected_evidence_acl=$'user::rwx\nuser:0:r-x\ngroup::r-x\nmask::r-x\nother::---\ndefault:user::rwx\ndefault:user:0:r-x\ndefault:group::r-x\ndefault:mask::r-x\ndefault:other::---'
expected_restore_acl=$'user::rwx\ngroup::---\nother::---'
expected_repository_acl=$'user::rwx\ngroup::---\nother::---'
[[ -d $evidence_host_path && ! -L $evidence_host_path \
   && $(stat -c %u -- "$evidence_host_path") == 62005 \
   && $(stat -c %g -- "$evidence_host_path") == 62005 \
   && $(stat -c %a -- "$evidence_host_path") == 750 \
   && -d $restore_host_path && ! -L $restore_host_path \
   && $(stat -c %u -- "$restore_host_path") == 0 \
   && $(stat -c %g -- "$restore_host_path") == 0 \
     && $(stat -c %a -- "$restore_host_path") == 700 \
   && -d $repository_host_path && ! -L $repository_host_path \
   && $(stat -c %u -- "$repository_host_path") == 0 \
   && $(stat -c %g -- "$repository_host_path") == 0 \
   && $(stat -c %a -- "$repository_host_path") == 700 ]] \
   && [[ $evidence_acl == "$expected_evidence_acl" \
      && $restore_acl == "$expected_restore_acl" \
      && $repository_acl == "$expected_repository_acl" ]] || {
  printf 'Rockingest evidence, restore-scratch, or repository host boundary drifted\n' >&2
  exit 65
}

for resource_spec in \
  ROCKINGEST_DATABASE_VOLUME:topomare-rockingest-postgres-v1 \
  ROCKINGEST_EVIDENCE_VOLUME:topomare-rockingest-evidence-v1 \
  ROCKINGEST_AUTOMATION_WORK_VOLUME:topomare-rockingest-automation-work-v1 \
  ROCKINGEST_BACKUP_SCRATCH_VOLUME:topomare-rockingest-backup-scratch-v1 \
  ROCKINGEST_BACKUP_REPOSITORY_VOLUME:topomare-rockingest-restic-v1 \
  ROCKINGEST_APP_NETWORK:rockingest-app-v1 \
  ROCKINGEST_DATABASE_NETWORK:rockingest-database-network-v1 \
  ROCKINGEST_PROVIDER_NETWORK:topomare-providers-v1 \
  ROCKINGEST_EDGE_NETWORK:rockingest-edge-v1 \
  ROCKINGEST_CAPTURE_EGRESS_NETWORK:rockingest-capture-egress-v1 \
  ROCKINGEST_CODEX_SUBSCRIPTION_EGRESS_NETWORK:rockingest-codex-subscription-egress-v1 \
  ROCKINGEST_AUTOMATION_EGRESS_NETWORK:rockingest-automation-egress-v1 \
  ROCKINGEST_RECOVERY_EGRESS_NETWORK:rockingest-recovery-egress-v1; do
  resource_key=${resource_spec%%:*}
  expected_resource=${resource_spec#*:}
  [[ $(environment_value "$resource_key") == "$expected_resource" ]] || {
    printf 'release resource identity drifted: %s\n' "$resource_key" >&2
    exit 65
  }
done

for volume_key in ROCKINGEST_DATABASE_VOLUME ROCKINGEST_AUTOMATION_WORK_VOLUME; do
  volume_name=$(environment_value "$volume_key")
  [[ $(/usr/bin/docker volume inspect "$volume_name" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{.Driver}}') == local \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{.Scope}}') == local ]] || {
    printf 'Rockingest named volume is missing or drifted: %s\n' "$volume_name" >&2
    exit 65
  }
done
for bind_volume_spec in \
  ROCKINGEST_EVIDENCE_VOLUME:$evidence_host_path \
  ROCKINGEST_BACKUP_SCRATCH_VOLUME:$restore_host_path \
  ROCKINGEST_BACKUP_REPOSITORY_VOLUME:$repository_host_path; do
  volume_key=${bind_volume_spec%%:*}
  expected_device=${bind_volume_spec#*:}
  volume_name=$(environment_value "$volume_key")
  [[ $(/usr/bin/docker volume inspect "$volume_name" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{.Driver}}') == local \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{.Scope}}') == local \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{index .Options "type"}}') == none \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{index .Options "o"}}') == bind \
     && $(/usr/bin/docker volume inspect "$volume_name" --format '{{index .Options "device"}}') == "$expected_device" ]] || {
    printf 'Rockingest bind-backed volume is missing or drifted: %s\n' "$volume_name" >&2
    exit 65
  }
done

for network_spec in \
  ROCKINGEST_APP_NETWORK:true \
  ROCKINGEST_DATABASE_NETWORK:true \
  ROCKINGEST_EDGE_NETWORK:false; do
  network_key=${network_spec%%:*}
  expected_internal=${network_spec##*:}
  network_name=$(environment_value "$network_key")
  [[ $(/usr/bin/docker network inspect "$network_name" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{.Driver}}') == bridge \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{.Scope}}') == local \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{.Internal}}') == "$expected_internal" \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{.Attachable}}') == false \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{.Ingress}}') == false ]] || {
    printf 'Rockingest private network is absent or drifted: %s\n' "$network_name" >&2
    exit 65
  }
done
/usr/bin/docker network inspect "$(environment_value ROCKINGEST_PROVIDER_NETWORK)" >/dev/null

for network_spec in \
  ROCKINGEST_CAPTURE_EGRESS_NETWORK:capture \
  ROCKINGEST_CODEX_SUBSCRIPTION_EGRESS_NETWORK:codex-subscription \
  ROCKINGEST_AUTOMATION_EGRESS_NETWORK:automation \
  ROCKINGEST_RECOVERY_EGRESS_NETWORK:recovery; do
  network_key=${network_spec%%:*}
  policy_class=${network_spec##*:}
  network_name=$(environment_value "$network_key")
  [[ $(/usr/bin/docker network inspect "$network_name" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{index .Labels "topomare.network-policy"}}') == restricted-egress-v1 \
     && $(/usr/bin/docker network inspect "$network_name" --format '{{index .Labels "topomare.egress-class"}}') == "$policy_class" ]] || {
    printf 'restricted egress policy is absent or drifted: %s\n' "$network_name" >&2
    exit 65
  }
done
codex_egress_network=$(environment_value ROCKINGEST_CODEX_SUBSCRIPTION_EGRESS_NETWORK)
[[ $(/usr/bin/docker network inspect "$codex_egress_network" --format '{{index .Labels "topomare.allowed-tls-hosts"}}') == auth.openai.com,chatgpt.com \
   && $(/usr/bin/docker network inspect "$codex_egress_network" --format '{{index .Labels "topomare.denied-tls-hosts"}}') == api.openai.com \
   && $(/usr/bin/docker network inspect "$codex_egress_network" --format '{{index .Labels "topomare.default-action"}}') == deny \
   && $(/usr/bin/docker network inspect "$codex_egress_network" --format '{{index .Labels "topomare.telemetry"}}') == deny \
   && $(/usr/bin/docker network inspect "$codex_egress_network" --format '{{index .Labels "topomare.updates"}}') == deny ]] || {
  printf 'Codex subscription egress hostname policy is absent or drifted\n' >&2
  exit 65
}
automation_egress_network=$(environment_value ROCKINGEST_AUTOMATION_EGRESS_NETWORK)
[[ $(/usr/bin/docker network inspect "$automation_egress_network" --format '{{index .Labels "topomare.allowed-tls-hosts"}}') == auth.openai.com,chatgpt.com \
   && $(/usr/bin/docker network inspect "$automation_egress_network" --format '{{index .Labels "topomare.denied-tls-hosts"}}') == api.openai.com \
   && $(/usr/bin/docker network inspect "$automation_egress_network" --format '{{index .Labels "topomare.default-action"}}') == deny \
   && $(/usr/bin/docker network inspect "$automation_egress_network" --format '{{index .Labels "topomare.telemetry"}}') == deny \
   && $(/usr/bin/docker network inspect "$automation_egress_network" --format '{{index .Labels "topomare.updates"}}') == deny ]] || {
  printf 'automation egress hostname policy is absent or drifted\n' >&2
  exit 65
}
ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS="$compute_host" \
  /bin/bash "$release_path/ops/production/provision-recovery-egress.sh" --check >/dev/null
verify_release_images

compute_ssh_arguments=(
  -T -F /dev/null
  -i "$compute_private_key"
  -p "$compute_port"
  -o BatchMode=yes
  -o IdentitiesOnly=yes
  -o IdentityAgent=none
  -o PreferredAuthentications=publickey
  -o PasswordAuthentication=no
  -o KbdInteractiveAuthentication=no
  -o GSSAPIAuthentication=no
  -o StrictHostKeyChecking=yes
  -o "UserKnownHostsFile=$compute_known_hosts"
  -o GlobalKnownHostsFile=/dev/null
  -o HostKeyAlgorithms=ssh-ed25519
  -o UpdateHostKeys=no
  -o CheckHostIP=yes
  -o ConnectTimeout=10
  -o ConnectionAttempts=1
  -o ClearAllForwardings=yes
  -o ForwardAgent=no
  -o RequestTTY=no
  -o PermitLocalCommand=no
  -o ControlMaster=no
  -o ControlPath=none
  -o LogLevel=ERROR
)
compute_ssh() {
  local original_command=$1
  "$ssh" "${compute_ssh_arguments[@]}" \
    "$compute_user@$compute_host" "$original_command"
}

database_reference=$(environment_value ROCKINGEST_DATABASE_IMAGE)
if [[ $compute_mode == pinned-ssh ]]; then
  expected_outer_sha=$(sha256sum \
    "$release_path/ops/production/recovery-executor-ssh" | awk '{print $1}')
  expected_launcher_sha=$(sha256sum \
    "$release_path/ops/production/recovery-executor-launcher" | awk '{print $1}')
  expected_helper_sha=$(sha256sum \
    "$release_path/ops/production/local-recovery-image.py" | awk '{print $1}')
  compute_status=$(compute_ssh "boundary-status $database_reference" </dev/null)
  expected_status_prefix=$'outer_sha256='"$expected_outer_sha"$'\nlauncher_sha256='"$expected_launcher_sha"$'\nimage_helper_sha256='"$expected_helper_sha"$'\nstaged_image='
  [[ $compute_status == "${expected_status_prefix}${database_reference}" ]] || {
    printf 'recovery executor does not retain the exact signed database image and reviewed consumer\n' >&2
    exit 65
  }
fi
"${compose[@]}" --file ops/production/compose.heavy.yaml --profile migration \
  --profile runtime-access --profile heavy --profile backup config --quiet

prior_release=
prior_environment=
if [[ -L $current_link ]]; then
  prior_release=$(readlink -e -- "$current_link")
fi
if [[ -L $current_environment_link ]]; then
  prior_environment=$(readlink -e -- "$current_environment_link")
fi
if [[ -n $prior_release || -n $prior_environment ]]; then
  [[ -n $prior_release && -n $prior_environment ]] || {
    printf 'current release and environment links must exist as one pair\n' >&2
    exit 65
  }
  prior_commit=${prior_release##*/}
  [[ $prior_commit =~ ^[a-f0-9]{40}$ \
     && $prior_release == "$release_root/$prior_commit" \
     && $prior_environment == "$environment_root/$prior_commit.env" \
     && -d $prior_release && ! -L $prior_release \
     && -f $prior_environment && ! -L $prior_environment \
     && $(stat -c %u -- "$current_link") == 0 \
     && $(stat -c %u -- "$current_environment_link") == 0 \
     && $(stat -c %u -- "$prior_release") == 0 \
     && $(stat -c %u -- "$prior_environment") == 0 \
     && $(stat -c %a -- "$prior_environment") == 600 \
     && $(jq -er .source.commit "$prior_release/inventory.json") == "$prior_commit" ]] || {
    printf 'current release links do not resolve to one reviewed Rockingest release\n' >&2
    exit 65
  }
  (cd "$prior_release" && sha256sum --check --strict SHA256SUMS >/dev/null)
fi

prior_previous_release=
prior_previous_environment=
if [[ -L $previous_link && -L $previous_environment_link ]]; then
  prior_previous_release=$(readlink -e -- "$previous_link")
  prior_previous_environment=$(readlink -e -- "$previous_environment_link")
  prior_previous_commit=${prior_previous_release##*/}
  [[ $prior_previous_commit =~ ^[a-f0-9]{40}$ \
     && $prior_previous_release == "$release_root/$prior_previous_commit" \
     && $prior_previous_environment == "$environment_root/$prior_previous_commit.env" \
     && -d $prior_previous_release && ! -L $prior_previous_release \
     && -f $prior_previous_environment && ! -L $prior_previous_environment ]] || {
    printf 'previous release links do not resolve to one reviewed Rockingest release\n' >&2
    exit 65
  }
elif [[ -e $previous_link || -L $previous_link \
     || -e $previous_environment_link || -L $previous_environment_link ]]; then
  printf 'previous release and environment links must exist as one pair\n' >&2
  exit 65
fi

cutover_acceptance=
if [[ $cutover_phase == api_control_retirement ]]; then
  rollback_baseline_release=
  if [[ -n $prior_release \
     && $(jq -er '.cutoverPhase // "legacy"' "$prior_release/inventory.json") == subscription_additive ]]; then
    rollback_baseline_release=$prior_release
  elif [[ $prior_release == "$release_path" && -n $prior_previous_release \
       && $(jq -er '.cutoverPhase // "legacy"' "$prior_previous_release/inventory.json") == subscription_additive ]]; then
    rollback_baseline_release=$prior_previous_release
  fi
  [[ -n $rollback_baseline_release ]] || {
    printf 'API-control retirement requires the additive subscription release as the rollback baseline\n' >&2
    exit 65
  }
  rollback_baseline_commit=${rollback_baseline_release##*/}
  cutover_acceptance=$cutover_acceptance_root/$rollback_baseline_commit.json
  [[ -f $cutover_acceptance && ! -L $cutover_acceptance \
     && $(stat -c '%u:%g:%a:%h' -- "$cutover_acceptance") == 0:0:400:1 \
     && $(stat -c %s -- "$cutover_acceptance") -gt 0 \
     && $(stat -c %s -- "$cutover_acceptance") -le 16384 ]] || {
    printf 'retirement requires a root-owned acceptance receipt for the additive rollback baseline\n' >&2
    exit 65
  }
  jq -e --arg baseline "$rollback_baseline_commit" '
    keys == ["baselineCommit", "baselineDeploymentReceiptId", "fileFlow", "recordedAt", "schemaVersion", "urlFlow"]
    and .schemaVersion == "rockingest.subscription-cutover-acceptance.v1"
    and .baselineCommit == $baseline
    and (.baselineDeploymentReceiptId | type == "string" and test("^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"))
    and (.recordedAt | type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T"))
    and (.fileFlow | keys == ["codexJobId", "snapshotId"])
    and (.urlFlow | keys == ["codexJobId", "snapshotId"])
    and ([.fileFlow.snapshotId, .fileFlow.codexJobId, .urlFlow.snapshotId, .urlFlow.codexJobId]
      | all(type == "string" and test("^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")))
  ' "$cutover_acceptance" >/dev/null || {
    printf 'subscription cutover acceptance receipt is malformed or bound to another baseline\n' >&2
    exit 65
  }
fi

prior_previous_retirement_present=false
prior_previous_retirement_value=
if [[ -e $previous_retirement || -L $previous_retirement ]]; then
  [[ -f $previous_retirement && ! -L $previous_retirement \
     && $(stat -c %u -- "$previous_retirement") == 0 \
     && $(( 8#$(stat -c %a -- "$previous_retirement") & 8#022 )) == 0 ]] || {
    printf 'previous release retirement marker is unsafe\n' >&2
    exit 65
  }
  prior_previous_retirement_value=$(<"$previous_retirement")
  [[ $prior_previous_retirement_value =~ ^[a-f0-9]{40}$ ]] || exit 65
  prior_previous_retirement_present=true
fi
[[ -n $prior_release \
   || ( -z $prior_previous_release && $prior_previous_retirement_present == false ) ]] || {
  printf 'previous release state cannot exist without a current release\n' >&2
  exit 65
}

state_transition_started=false
touch /run/topomare/rockingest-ingress-disabled

rollback() {
  local status=$?
  trap - ERR
  if [[ -n $prior_release && -n $prior_environment ]]; then
    ln -sfn -- "$prior_release" "$current_link"
    ln -sfn -- "$prior_environment" "$current_environment_link"
    if /usr/bin/docker compose --env-file "$prior_environment" \
      --file "$prior_release/ops/production/compose.yaml" \
      up -d --no-build --pull never database api web gateway; then
      prior_gateway_ready=false
      for _rollback_attempt in $(seq 1 30); do
        if curl --fail --silent --show-error \
          --header 'Host: rockingest.topomare.de' \
          http://127.0.0.1:3350/ >/dev/null 2>&1; then
          prior_gateway_ready=true
          break
        fi
        sleep 1
      done
      if [[ $prior_gateway_ready == true ]]; then
        rm -f -- /run/topomare/rockingest-ingress-disabled
      fi
    fi
  else
    touch /run/topomare/rockingest-ingress-disabled
    "${compose[@]}" --file "$release_path/ops/production/compose.heavy.yaml" \
      --profile heavy stop || true
  fi
  if [[ $state_transition_started == true ]]; then
    if [[ -n $prior_previous_release && -n $prior_previous_environment ]]; then
      ln -sfn -- "$prior_previous_release" "$previous_link"
      ln -sfn -- "$prior_previous_environment" "$previous_environment_link"
    else
      rm -f -- "$previous_link" "$previous_environment_link"
    fi
    if [[ $prior_previous_retirement_present == true ]]; then
      previous_retirement_staging=$state_root/.previous-retired-at.$$
      printf '%s\n' "$prior_previous_retirement_value" >"$previous_retirement_staging"
      chmod 0600 "$previous_retirement_staging"
      mv -f -- "$previous_retirement_staging" "$previous_retirement"
      previous_retirement_staging=
    else
      rm -f -- "$previous_retirement"
    fi
  fi
  printf 'deployment failed; applied migrations were not reversed\n' >&2
  exit "$status"
}
trap rollback ERR

if [[ -n $prior_release ]]; then
  run_predeployment_backup
  /usr/bin/docker compose --env-file "$prior_environment" \
    --file "$prior_release/ops/production/compose.yaml" \
    --profile heavy stop
fi
# The subscription release never shares a network namespace with the retired
# API proxy. Exact Compose labels bound this cleanup to Rockingest's one former
# service; retained phase-one secret files remain untouched for rollback.
mapfile -t retired_proxy_containers < <(/usr/bin/docker ps -aq \
  --filter label=com.docker.compose.project=rockingest \
  --filter label=com.docker.compose.service=model-budget-proxy)
for retired_proxy_container in "${retired_proxy_containers[@]}"; do
  [[ $retired_proxy_container =~ ^[a-f0-9]{12,64}$ \
     && $(/usr/bin/docker inspect "$retired_proxy_container" --format '{{index .Config.Labels "com.docker.compose.project"}}') == rockingest \
     && $(/usr/bin/docker inspect "$retired_proxy_container" --format '{{index .Config.Labels "com.docker.compose.service"}}') == model-budget-proxy ]] || {
    printf 'refused to detach an ambiguously identified retired proxy container\n' >&2
    false
  }
  /usr/bin/docker rm --force "$retired_proxy_container" >/dev/null
done
"${compose[@]}" up -d --no-build --pull never database
database_ready=false
for _database_attempt in $(seq 1 60); do
  if "${compose[@]}" exec -T database \
    pg_isready -h 127.0.0.1 -U climbing -d climbing_guide_ingest >/dev/null 2>&1; then
    database_ready=true
    break
  fi
  sleep 1
done
[[ $database_ready == true ]] || { printf 'database did not become ready for role reconciliation\n' >&2; false; }
if [[ -n $cutover_acceptance ]]; then
  baseline_receipt_id=$(jq -er .baselineDeploymentReceiptId "$cutover_acceptance")
  file_snapshot_id=$(jq -er .fileFlow.snapshotId "$cutover_acceptance")
  file_codex_job_id=$(jq -er .fileFlow.codexJobId "$cutover_acceptance")
  url_snapshot_id=$(jq -er .urlFlow.snapshotId "$cutover_acceptance")
  url_codex_job_id=$(jq -er .urlFlow.codexJobId "$cutover_acceptance")
  acceptance_valid=$("${compose[@]}" exec -T database psql -XqAt -v ON_ERROR_STOP=1 \
    -U climbing -d climbing_guide_ingest \
    -v baseline_commit="$rollback_baseline_commit" \
    -v baseline_receipt="$baseline_receipt_id" \
    -v file_snapshot="$file_snapshot_id" -v file_job="$file_codex_job_id" \
    -v url_snapshot="$url_snapshot_id" -v url_job="$url_codex_job_id" <<'SQL'
WITH baseline AS (
  SELECT health_gate_completed_at
  FROM deployment_receipts
  WHERE id = :'baseline_receipt'::uuid
    AND source_commit = :'baseline_commit'
    AND status = 'successful'
), validated_flows AS (
  SELECT document.source_kind, snapshot.id
  FROM catalog_proposal_snapshots snapshot
  JOIN catalog_proposal_submission_receipts receipt ON receipt.snapshot_id = snapshot.id
  JOIN codex_candidate_decision_proposals proposal
    ON proposal.id = snapshot.final_stamp_proposal_id
  JOIN candidate_entities candidate ON candidate.id = snapshot.candidate_entity_id
  JOIN source_documents document ON document.id = snapshot.source_document_id
  JOIN codex_jobs job ON job.id = CASE document.source_kind
    WHEN 'file_upload' THEN :'file_job'::uuid
    WHEN 'web_snapshot' THEN :'url_job'::uuid
    ELSE NULL
  END
  CROSS JOIN baseline
  WHERE snapshot.id = CASE document.source_kind
    WHEN 'file_upload' THEN :'file_snapshot'::uuid
    WHEN 'web_snapshot' THEN :'url_snapshot'::uuid
    ELSE NULL
  END
    AND job.workload = 'candidate_review'
    AND job.resource_type = 'ingestion_run'
    AND job.resource_id = candidate.ingestion_run_id
    AND job.state = 'succeeded'
    AND job.started_at >= baseline.health_gate_completed_at
    AND proposal.created_at >= baseline.health_gate_completed_at
    AND proposal.created_at BETWEEN job.started_at AND job.finished_at
    AND job.finished_at >= baseline.health_gate_completed_at
    AND receipt.submitted_at >= baseline.health_gate_completed_at
    AND (
      document.source_kind = 'file_upload'
      OR (document.source_kind = 'web_snapshot' AND EXISTS (
        SELECT 1 FROM web_snapshots web_snapshot
        WHERE web_snapshot.source_document_id = document.id
      ))
    )
)
SELECT count(*) = 2 AND count(*) FILTER (WHERE source_kind = 'file_upload') = 1
  AND count(*) FILTER (WHERE source_kind = 'web_snapshot') = 1
FROM validated_flows;
SQL
  )
  [[ $acceptance_valid == t ]] || {
    printf 'retirement acceptance receipt no longer resolves to successful post-baseline file and URL flows\n' >&2
    false
  }
fi
"${compose[@]}" exec -T database \
  /docker-entrypoint-initdb.d/010-rockingest-roles.sh
"${compose[@]}" --profile migration run --rm migration
"${compose[@]}" --profile runtime-access run --rm runtime-access
if [[ -n $prior_release && -n $prior_environment ]]; then
  compatibility_container=$(/usr/bin/docker compose --env-file "$prior_environment" \
    --file "$prior_release/ops/production/compose.yaml" \
    run -d --no-deps -e TRAINING_CAMPAIGN_AUTONOMY_DISABLED=true api)
  compatibility_ready=false
  for _compatibility_attempt in $(seq 1 30); do
    if /usr/bin/docker exec "$compatibility_container" node -e \
      "fetch('http://127.0.0.1:4100/health').then(r=>{if(!r.ok)throw Error('health')}).catch(()=>process.exit(1))" \
      >/dev/null 2>&1; then
      compatibility_ready=true
      break
    fi
    sleep 1
  done
  if [[ $compatibility_ready != true ]]; then
    /usr/bin/docker logs "$compatibility_container" >&2 || true
    /usr/bin/docker rm --force "$compatibility_container" >/dev/null 2>&1 || true
    false
  fi
  /usr/bin/docker rm --force "$compatibility_container" >/dev/null
  compatibility_container=
fi
"${compose[@]}" up -d --no-build --pull never --remove-orphans \
  database api web gateway

gateway_status() {
  local path=$1
  shift
  /usr/bin/curl --silent --show-error --connect-timeout 3 --max-time 10 \
    --output /dev/null --write-out '%{http_code}' \
    "$@" "http://127.0.0.1:3350$path"
}

require_gateway_status() {
  local expected=$1 path=$2 actual
  shift 2
  actual=$(gateway_status "$path" "$@" || true)
  [[ $actual == "$expected" ]] || {
    printf 'live browser boundary probe expected %s but received %s for %s\n' \
      "$expected" "${actual:-transport-failure}" "$path" >&2
    return 1
  }
}

gateway_ready=false
for _gateway_attempt in $(seq 1 30); do
  if [[ $(gateway_status / --header 'Host: rockingest.topomare.de' || true) == 200 ]]; then
    gateway_ready=true
    break
  fi
  sleep 1
done
[[ $gateway_ready == true ]] || {
  printf 'canonical Rockingest gateway did not become ready for boundary probes\n' >&2
  false
}
for denied_host in \
  climbing-ingest.topomare.de \
  climbing-guide-ingest.topomare.de \
  rockingest.tailnet \
  127.0.0.1:3350; do
  require_gateway_status 421 / --header "Host: $denied_host"
done
require_gateway_status 400 /api/v1/auth/session \
  --header 'Host: rockingest.topomare.de' \
  --header 'Authorization: Bearer forbidden-browser-probe'
require_gateway_status 404 /api/admin/model-credentials/openai/revoke \
  --request POST \
  --header 'Host: rockingest.topomare.de' \
  --header 'Origin: https://rockingest.topomare.de' \
  --header 'Content-Type: application/json' \
  --data '{}'
require_gateway_status 401 /api/v1/auth/session \
  --header 'Host: rockingest.topomare.de'
require_gateway_status 401 /api/v1/integrations/climbing-ingest/configuration-authorization \
  --header 'Host: rockingest.topomare.de'
require_gateway_status 401 /api/workspace/v1/summary \
  --header 'Host: rockingest.topomare.de'
require_gateway_status 404 /api/v1/catalog/tree \
  --header 'Host: rockingest.topomare.de'
require_gateway_status 404 /api/not-part-of-browser-boundary \
  --header 'Host: rockingest.topomare.de'

gate_started=$(date -u +%Y-%m-%dT%H:%M:%S.%6NZ)
declare -A restart_baseline=()
for container in $("${compose[@]}" ps -q database api web gateway); do
  restart_baseline[$container]=$(/usr/bin/docker inspect "$container" --format '{{.RestartCount}}')
done
for _gate_iteration in $(seq 1 60); do
  curl --fail --silent --show-error http://127.0.0.1:3351/ready >/dev/null
  for container in "${!restart_baseline[@]}"; do
    [[ $(/usr/bin/docker inspect "$container" --format '{{.State.Status}}') == running ]] || false
    health=$(/usr/bin/docker inspect "$container" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}')
    [[ $health == healthy || $health == none ]] || false
    [[ $(/usr/bin/docker inspect "$container" --format '{{.RestartCount}}') == "${restart_baseline[$container]}" ]] || false
  done
  sleep 10
done
gate_completed=$(date -u +%Y-%m-%dT%H:%M:%S.%6NZ)

inventory_sha=$(sha256sum "$inventory" | awk '{print $1}')
parser_version=$(sed -n 's/^DETERMINISTIC_PARSER_VERSION = "\([^"]*\)"$/\1/p' \
  "$release_path/workers/ingestion/src/climbing_ingest_worker/parser_version.py")
[[ -n $parser_version ]] || exit 65
images_json=$(jq -c '[.artifacts[] | {key:.runtimeKey,value:.reference}] | from_entries' "$inventory")
receipt_json=$(jq -cn --arg inventory "$inventory_sha" --arg commit "$commit" --arg parser "$parser_version" \
  --arg compose "$compose_sha" --arg deployed "$gate_started" --arg completed "$gate_completed" \
  --argjson images "$images_json" \
  '{inventorySha256:$inventory,sourceCommit:$commit,parserVersion:$parser,imageDigests:$images,composeSha256:$compose,deployedAt:$deployed,healthGateCompletedAt:$completed,status:"successful"}')
receipt_sha=$(printf '%s' "$receipt_json" | sha256sum | awk '{print $1}')

state_transition_started=true
if [[ -n $prior_release && $prior_release != "$release_path" ]]; then
  ln -sfn -- "$prior_release" "$previous_link"
  ln -sfn -- "$prior_environment" "$previous_environment_link"
  prior_commit=${prior_release##*/}
  [[ $prior_commit =~ ^[a-f0-9]{40}$ ]] || exit 65
  previous_retirement_staging=$state_root/.previous-retired-at.$$
  printf '%s\n' "$prior_commit" >"$previous_retirement_staging"
  chmod 0600 "$previous_retirement_staging"
  mv -f -- "$previous_retirement_staging" "$previous_retirement"
  previous_retirement_staging=
fi
ln -sfn -- "$release_path" "$current_link"
ln -sfn -- "$environment_path" "$current_environment_link"

"${compose[@]}" exec -T database psql -Xq -v ON_ERROR_STOP=1 \
  -U climbing -d climbing_guide_ingest \
  -v inventory="$inventory_sha" -v commit="$commit" -v parser="$parser_version" \
  -v images="$images_json" -v compose="$compose_sha" -v deployed="$gate_started" \
  -v completed="$gate_completed" -v receipt="$receipt_sha" <<'SQL'
BEGIN;
WITH inserted_receipt AS (
INSERT INTO deployment_receipts (
  release_inventory_sha256, source_commit, parser_version, image_digests_json,
  compose_sha256, deployed_at, health_gate_completed_at, status, receipt_sha256
) VALUES (
  :'inventory', :'commit', :'parser', :'images'::jsonb,
  :'compose', :'deployed', :'completed', 'successful', :'receipt'
) RETURNING id
)
UPDATE auto_patch_runs
SET deployment_status = 'deployed',
    deployment_requested_at = COALESCE(deployment_requested_at, now()),
    deployment_started_at = COALESCE(deployment_started_at, now()),
    deployment_completed_at = now(),
    deployment_commit_sha = :'commit',
    deployment_receipt_id = (SELECT id FROM inserted_receipt),
    deployment_report_json = deployment_report_json || jsonb_build_object(
      'releaseCommit', :'commit',
      'deploymentReceiptId', (SELECT id FROM inserted_receipt),
      'deploymentRequestRecoveredByReceipt', deployment_status = 'not_requested'
    ),
    updated_at = now()
WHERE status = 'merged'
  AND (
    (deployment_status IN ('queued', 'running') AND deployment_commit_sha = :'commit')
    OR (deployment_status = 'not_requested' AND commit_sha = :'commit')
  );
COMMIT;
SQL

# Keep general ingress closed until the digest-bound receipt transaction is
# durable. This is the point at which the parser version becomes deployed.
trap - ERR
if [[ $cutover_phase == api_control_retirement ]]; then
  retirement_static_staging=$(mktemp "$config_root/.static-retirement.XXXXXXXX")
  [[ -f $retirement_static_staging && ! -L $retirement_static_staging \
     && $(stat -c %u -- "$retirement_static_staging") == 0 ]] || exit 65
  awk '
    !/^ROCKINGEST_MODEL_/ &&
    !/^ROCKINGEST_OPENAI_/ &&
    !/^OPENAI_API_/ &&
    !/^ROCKINGEST_(PRICE|PRICING|MONETARY|BUDGET)_/
  ' "$static_environment" >"$retirement_static_staging"
  chown 0:0 -- "$retirement_static_staging"
  chmod "$static_mode" -- "$retirement_static_staging"
  mv -fT -- "$retirement_static_staging" "$static_environment"
  retirement_static_staging=

  for legacy_secret_path in "${legacy_secret_paths[@]}"; do
    /usr/bin/shred --force --iterations=3 --zero --remove=unlink -- "$legacy_secret_path"
  done
  for retired_network_spec in \
    rockingest-model-client-v1:internal \
    rockingest-model-egress-v1:restricted-egress-v1; do
    retired_network=${retired_network_spec%%:*}
    expected_network_policy=${retired_network_spec##*:}
    if /usr/bin/docker network inspect "$retired_network" >/dev/null 2>&1; then
      [[ $(/usr/bin/docker network inspect "$retired_network" --format '{{index .Labels "topomare.owner"}}') == rockingest \
         && $(/usr/bin/docker network inspect "$retired_network" --format '{{json .Containers}}' | jq 'length') == 0 ]] || {
        printf 'refused to remove an occupied or foreign retired network: %s\n' "$retired_network" >&2
        exit 65
      }
      if [[ $expected_network_policy == internal ]]; then
        [[ $(/usr/bin/docker network inspect "$retired_network" --format '{{.Internal}}') == true ]] || exit 65
      else
        [[ $(/usr/bin/docker network inspect "$retired_network" --format '{{index .Labels "topomare.network-policy"}}') == "$expected_network_policy" ]] || exit 65
      fi
      /usr/bin/docker network rm "$retired_network" >/dev/null
    fi
  done
  ! grep -Eq '^(ROCKINGEST_MODEL_|ROCKINGEST_OPENAI_|OPENAI_API_|ROCKINGEST_(PRICE|PRICING|MONETARY|BUDGET)_).*=' "$static_environment"
  [[ $("${compose[@]}" exec -T database psql -XqAt -v ON_ERROR_STOP=1 \
      -U climbing -d climbing_guide_ingest \
      -c "SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy')") == t ]]
fi
# This is the final activation switch. Every earlier cleanup failure leaves
# the general route closed rather than rolling back an immutable receipt.
rm -f -- /run/topomare/rockingest-ingress-disabled
if ! "$cleanup" --apply; then
  printf 'Rockingest release is current, but scoped post-deployment cleanup failed and requires attention.\n' >&2
fi
printf 'Rockingest release %s passed the ten-minute core-service gate; heavy jobs remain queue-only.\n' "$commit"

#!/usr/bin/env bash
set -euo pipefail

readonly data_mount=/srv/topomare-data
readonly evidence_path=/srv/topomare-data/apps/rockingest/evidence
readonly state_root=/var/lib/topomare/rockingest
readonly database_path=$state_root/postgres
readonly automation_git_path=$state_root/automation-git
readonly automation_work_path=$state_root/automation-work
readonly restore_path=$state_root/backup-scratch
readonly repository_path=$state_root/restic-repository
readonly evidence_volume=topomare-rockingest-evidence-v1
readonly restore_volume=topomare-rockingest-backup-scratch-v1
readonly repository_volume=topomare-rockingest-restic-v1
readonly runtime_environment=/etc/topomare/rockingest/runtime.env
readonly installed_path=/usr/local/libexec/topomare-rockingest-provision-storage
self_path=$(readlink -e -- "$0")
case "$self_path" in
  "$installed_path")
    compute_egress=/usr/local/libexec/topomare-rockingest-recovery-egress
    ;;
  */ops/production/provision-storage.sh)
    production_directory=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    compute_egress=$production_directory/provision-recovery-egress.sh
    ;;
  *)
    printf 'storage provisioner is outside its reviewed source or installed path\n' >&2
    exit 65
    ;;
esac
readonly self_path compute_egress

[[ $(id -u) == 0 ]] || { printf 'run as root\n' >&2; exit 77; }
[[ -f $compute_egress && ! -L $compute_egress && -x $compute_egress ]] || {
  printf 'reviewed recovery-egress provisioner is unavailable\n' >&2
  exit 69
}
mountpoint -q -- "$data_mount" || { printf 'encrypted data mount is unavailable\n' >&2; exit 69; }
available_percent=$(df -P -- "$data_mount" | awk 'NR==2 {gsub(/%/, "", $5); print 100-$5}')
[[ $available_percent =~ ^[0-9]+$ && $available_percent -ge 15 ]] || {
  printf 'encrypted data mount must have at least 15%% free\n' >&2
  exit 75
}

install -d -o 62005 -g 62005 -m 0750 -- "$evidence_path"
install -d -o 0 -g 0 -m 0750 -- "$state_root"
install -d -o 999 -g 999 -m 0750 -- "$database_path"
install -d -o 0 -g 0 -m 0700 -- "$automation_git_path" "$automation_work_path"
install -d -o 0 -g 0 -m 0700 -- /etc/topomare/rockingest/secrets/agent-connections
install -d -o 0 -g 0 -m 0700 -- "$restore_path"
install -d -o 0 -g 0 -m 0700 -- "$repository_path"
# Repair, rather than merely augment, the three reviewed ACLs so a stale named
# principal or inherited default cannot survive reprovisioning.
/usr/bin/setfacl --remove-all --remove-default -- \
  "$evidence_path" "$restore_path" "$repository_path"
chmod 0750 -- "$evidence_path"
chmod 0700 -- "$restore_path"
chmod 0700 -- "$repository_path"
# Review controllers retain UID 0 only long enough to stage immutable evidence
# into a disposable child workspace, but intentionally have no DAC-bypass
# capability. A named ACL grants that controller identity read/traverse access
# without making the evidence tree available to the Codex child UID.
/usr/bin/setfacl --modify user:0:r-x,default:user:0:r-x -- "$evidence_path"
evidence_acl=$(/usr/bin/getfacl -cpn -- "$evidence_path")
restore_acl=$(/usr/bin/getfacl -cpn -- "$restore_path")
repository_acl=$(/usr/bin/getfacl -cpn -- "$repository_path")
expected_evidence_acl=$'user::rwx\nuser:0:r-x\ngroup::r-x\nmask::r-x\nother::---\ndefault:user::rwx\ndefault:user:0:r-x\ndefault:group::r-x\ndefault:mask::r-x\ndefault:other::---'
expected_restore_acl=$'user::rwx\ngroup::---\nother::---'
expected_repository_acl=$'user::rwx\ngroup::---\nother::---'
[[ $evidence_acl == "$expected_evidence_acl" \
   && $restore_acl == "$expected_restore_acl" \
   && $repository_acl == "$expected_repository_acl" ]] || {
  printf 'Rockingest HDD directory ACL drifted\n' >&2
  exit 65
}
[[ $(stat -c %u -- "$evidence_path") == 62005 \
   && $(stat -c %g -- "$evidence_path") == 62005 \
   && $(stat -c %a -- "$evidence_path") == 750 \
   && $(stat -c %u -- "$restore_path") == 0 \
   && $(stat -c %g -- "$restore_path") == 0 \
     && $(stat -c %a -- "$restore_path") == 700 \
   && $(stat -c %u -- "$repository_path") == 0 \
   && $(stat -c %g -- "$repository_path") == 0 \
   && $(stat -c %a -- "$repository_path") == 700 ]] || {
  printf 'Rockingest HDD directory ownership or mode drifted\n' >&2
  exit 65
}

ensure_bind_volume() {
  local volume=$1 source_path=$2
  if ! docker volume inspect "$volume" >/dev/null 2>&1; then
    docker volume create \
      --label topomare.owner=rockingest \
      --driver local \
      --opt type=none \
      --opt "device=$source_path" \
      --opt o=bind \
      "$volume" >/dev/null
  fi
  local actual_device actual_options actual_type owner driver scope
  actual_device=$(docker volume inspect "$volume" --format '{{index .Options "device"}}')
  actual_options=$(docker volume inspect "$volume" --format '{{index .Options "o"}}')
  actual_type=$(docker volume inspect "$volume" --format '{{index .Options "type"}}')
  owner=$(docker volume inspect "$volume" --format '{{index .Labels "topomare.owner"}}')
  driver=$(docker volume inspect "$volume" --format '{{.Driver}}')
  scope=$(docker volume inspect "$volume" --format '{{.Scope}}')
  [[ $actual_device == "$source_path" && $actual_options == bind && $actual_type == none \
     && $owner == rockingest && $driver == local && $scope == local ]] || {
    printf 'existing volume does not match reviewed bind target: %s\n' "$volume" >&2
    exit 65
  }
}

ensure_volume() {
  local volume=$1
  docker volume inspect "$volume" >/dev/null 2>&1 || docker volume create \
    --label topomare.owner=rockingest "$volume" >/dev/null
  [[ $(docker volume inspect "$volume" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(docker volume inspect "$volume" --format '{{.Driver}}') == local \
     && $(docker volume inspect "$volume" --format '{{.Scope}}') == local ]] || {
    printf 'existing named volume is not an owned local Rockingest volume: %s\n' "$volume" >&2
    exit 65
  }
}

ensure_network() {
  local network=$1 internal=$2
  if ! docker network inspect "$network" >/dev/null 2>&1; then
    if [[ $internal == true ]]; then
      docker network create --internal --label topomare.owner=rockingest "$network" >/dev/null
    else
      docker network create --label topomare.owner=rockingest "$network" >/dev/null
    fi
  fi
  [[ $(docker network inspect "$network" --format '{{index .Labels "topomare.owner"}}') == rockingest \
     && $(docker network inspect "$network" --format '{{.Driver}}') == bridge \
     && $(docker network inspect "$network" --format '{{.Scope}}') == local \
     && $(docker network inspect "$network" --format '{{.Internal}}') == "$internal" \
     && $(docker network inspect "$network" --format '{{.Attachable}}') == false \
     && $(docker network inspect "$network" --format '{{.Ingress}}') == false ]] || {
    printf 'existing network does not match the reviewed Rockingest boundary: %s\n' "$network" >&2
    exit 65
  }
}

require_restricted_egress_network() {
  local network=$1 policy_class=$2 owner policy actual_class internal
  docker network inspect "$network" >/dev/null 2>&1 || {
    printf 'Platform-managed restricted egress network is absent: %s\n' "$network" >&2
    exit 69
  }
  owner=$(docker network inspect "$network" --format '{{index .Labels "topomare.owner"}}')
  policy=$(docker network inspect "$network" --format '{{index .Labels "topomare.network-policy"}}')
  actual_class=$(docker network inspect "$network" --format '{{index .Labels "topomare.egress-class"}}')
  internal=$(docker network inspect "$network" --format '{{.Internal}}')
  [[ $owner == rockingest && $policy == restricted-egress-v1 \
     && $actual_class == "$policy_class" && $internal == false ]] || {
    printf 'egress network lacks the reviewed Platform policy labels: %s\n' "$network" >&2
    exit 65
  }
  if [[ $policy_class == codex-subscription ]]; then
    [[ $(docker network inspect "$network" --format '{{index .Labels "topomare.allowed-tls-hosts"}}') == \
       auth.openai.com,chatgpt.com \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.denied-tls-hosts"}}') == \
         api.openai.com \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.default-action"}}') == deny \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.telemetry"}}') == deny \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.updates"}}') == deny ]] || {
      printf 'Codex subscription egress hostname policy is absent or drifted: %s\n' "$network" >&2
      exit 65
    }
  elif [[ $policy_class == automation ]]; then
    [[ $(docker network inspect "$network" --format '{{index .Labels "topomare.allowed-tls-hosts"}}') == \
       auth.openai.com,chatgpt.com \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.denied-tls-hosts"}}') == \
         api.openai.com \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.default-action"}}') == deny \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.telemetry"}}') == deny \
       && $(docker network inspect "$network" --format '{{index .Labels "topomare.updates"}}') == deny ]] || {
      printf 'automation egress hostname policy is absent or drifted: %s\n' "$network" >&2
      exit 65
    }
  fi
}

ensure_bind_volume "$evidence_volume" "$evidence_path"
ensure_bind_volume "$restore_volume" "$restore_path"
ensure_bind_volume "$repository_volume" "$repository_path"
ensure_bind_volume topomare-rockingest-postgres-v1 "$database_path"
ensure_bind_volume topomare-rockingest-automation-git-v1 "$automation_git_path"
ensure_bind_volume topomare-rockingest-automation-work-v1 "$automation_work_path"
for network in rockingest-app-v1 rockingest-database-network-v1; do
  ensure_network "$network" true
done
ensure_network rockingest-edge-v1 false
recovery_executor_address=${ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS:-}
recovery_executor_port=${ROCKINGEST_RECOVERY_EXECUTOR_PORT:-}
if [[ -z $recovery_executor_address && -f $runtime_environment && ! -L $runtime_environment ]]; then
  recovery_executor_address=$(sed -n 's/^ROCKINGEST_RECOVERY_EXECUTOR_HOST=//p' "$runtime_environment")
fi
if [[ -z $recovery_executor_port && -f $runtime_environment && ! -L $runtime_environment ]]; then
  recovery_executor_port=$(sed -n 's/^ROCKINGEST_RECOVERY_EXECUTOR_PORT=//p' "$runtime_environment")
fi
[[ -n $recovery_executor_address && $recovery_executor_address != *$'\n'* ]] || {
  printf 'profile-selected recovery executor endpoint is unavailable\n' >&2
  exit 65
}
[[ $recovery_executor_port =~ ^[1-9][0-9]{0,4}$ && $recovery_executor_port -le 65535 ]] || {
  printf 'profile-selected recovery executor port is unavailable\n' >&2
  exit 65
}
ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS=$recovery_executor_address \
  ROCKINGEST_RECOVERY_EXECUTOR_PORT=$recovery_executor_port \
  "$compute_egress" --prepare
require_restricted_egress_network topomare-rockingest-agent-egress-v1 agent
require_restricted_egress_network topomare-rockingest-capture-egress-v1 capture
require_restricted_egress_network topomare-rockingest-codex-subscription-egress-v1 codex-subscription
require_restricted_egress_network topomare-rockingest-automation-egress-v1 automation
require_restricted_egress_network topomare-rockingest-recovery-egress-v1 recovery
docker network inspect topomare-providers-v1 >/dev/null 2>&1 || {
  printf 'reviewed provider network is absent\n' >&2
  exit 69
}

printf 'Rockingest storage and exact named resources are provisioned.\n'

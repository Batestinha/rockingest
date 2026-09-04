#!/usr/bin/env bash
set -euo pipefail

apply=false
[[ ${1:-} == --apply ]] && { apply=true; shift; }
[[ $# == 0 ]] || { printf 'usage: cleanup-rockingest.sh [--apply]\n' >&2; exit 64; }

readonly state_root=/opt/topomare/rockingest
readonly release_root=$state_root/releases
readonly incoming_root=$state_root/incoming
readonly config_root=/etc/topomare/rockingest
readonly environment_root=$config_root/environments
readonly hold_root=$config_root/incident-holds
readonly previous_retirement=$state_root/previous-retired-at

[[ $(id -u) == 0 ]] || { printf 'cleanup requires root\n' >&2; exit 77; }
for protected in /home/sidecar/climbing-guide-ingest /home/sidecar/climbing-guide-ingest-runtime; do
  [[ $release_root != "$protected"* && $incoming_root != "$protected"* ]] || exit 65
done

remove_path() {
  local target=$1
  printf '%s %s\n' "$($apply && printf remove || printf would-remove)" "$target"
  $apply || return 0
  if [[ $target =~ ^${incoming_root}/(envelope|validation)\.[A-Za-z0-9._-]+$ \
     || $target =~ ^${release_root}/(\.staging-)?[a-f0-9]{40}$ \
     || $target =~ ^${environment_root}/(\.staging-)?[a-f0-9]{40}\.env$ ]]; then
    rm -rf -- "$target"
  else
    printf 'refused unscoped cleanup target\n' >&2
    exit 65
  fi
}

safe_release_commit() {
  [[ $1 =~ ^[a-f0-9]{40}$ ]]
}

active=$(readlink -e -- "$state_root/current" 2>/dev/null || true)
previous=$(readlink -e -- "$state_root/previous" 2>/dev/null || true)
commissioning=$(readlink -e -- "$state_root/commissioning" 2>/dev/null || true)

# The forced-command launcher removes completed validation trees immediately.
# This catches abandoned transfers without racing an active one.
if [[ -d $incoming_root ]]; then
  while IFS= read -r -d '' target; do remove_path "$target"; done < <(
    find "$incoming_root" -mindepth 1 -maxdepth 1 \
      \( -name 'envelope.*' -o -name 'validation.*' \) -mmin +60 -print0
  )
fi
if [[ -d $release_root ]]; then
  while IFS= read -r -d '' target; do remove_path "$target"; done < <(
    find "$release_root" -mindepth 1 -maxdepth 1 -type d \
      -name '.staging-*' -mmin +60 -print0
  )
fi
if [[ -d $environment_root ]]; then
  while IFS= read -r -d '' target; do remove_path "$target"; done < <(
    find "$environment_root" -mindepth 1 -maxdepth 1 -type f \
      -name '.staging-*.env' -mmin +60 -print0
  )
fi

declare -a release_candidates=()
declare -A candidate_paths=()
declare -A candidate_images=()
if [[ -d $release_root ]]; then
  while IFS= read -r -d '' target; do
    [[ $target != "$active" && $target != "$commissioning" ]] || continue
    commit=${target##*/}
    safe_release_commit "$commit" || continue
    [[ ! -e $hold_root/$commit ]] || continue
    if [[ $target == "$previous" ]]; then
      [[ -f $previous_retirement && ! -L $previous_retirement \
         && $(stat -c %u -- "$previous_retirement") == 0 \
         && $(( 8#$(stat -c %a -- "$previous_retirement") & 8#022 )) == 0 \
         && $(<"$previous_retirement") == "$commit" \
         && -z $(find "$previous_retirement" -maxdepth 0 -mtime -7 -print -quit) ]] || continue
    fi
    release_candidates+=("$target")
    candidate_paths["$target"]=1
    if [[ -f $target/inventory.json && ! -L $target/inventory.json ]]; then
      while IFS= read -r reference; do
        [[ $reference =~ ^ghcr\.io/batestinha/rockingest-(database|api|web|gateway|ingestion|web-capture|automation)@sha256:[a-f0-9]{64}$ ]] || continue
        candidate_images["$reference"]=1
      done < <(jq -er '.artifacts[].reference' "$target/inventory.json")
    fi
  done < <(find "$release_root" -mindepth 1 -maxdepth 1 -type d -mtime +7 -print0)
fi

declare -A retained_images=()
if [[ -d $release_root ]]; then
  while IFS= read -r -d '' target; do
    [[ -z ${candidate_paths[$target]+present} ]] || continue
    [[ -f $target/inventory.json && ! -L $target/inventory.json ]] || continue
    while IFS= read -r reference; do
      [[ $reference =~ ^ghcr\.io/batestinha/rockingest-(database|api|web|gateway|ingestion|web-capture|automation)@sha256:[a-f0-9]{64}$ ]] || continue
      retained_images["$reference"]=1
    done < <(jq -er '.artifacts[].reference' "$target/inventory.json")
  done < <(find "$release_root" -mindepth 1 -maxdepth 1 -type d -print0)
fi

for target in "${release_candidates[@]}"; do
  commit=${target##*/}
  environment=$environment_root/$commit.env
  if [[ $target == "$previous" ]]; then
    [[ -L $state_root/previous && $(readlink -e -- "$state_root/previous") == "$target" \
       && -L $config_root/previous.env \
       && $(readlink -e -- "$config_root/previous.env") == "$environment" ]] || {
      printf 'refused to unlink a malformed previous-release pointer\n' >&2
      exit 65
    }
    printf '%s %s\n' "$($apply && printf unlink || printf would-unlink)" "$state_root/previous"
    printf '%s %s\n' "$($apply && printf unlink || printf would-unlink)" "$config_root/previous.env"
    if $apply; then
      rm -f -- "$state_root/previous" "$config_root/previous.env"
      rm -f -- "$previous_retirement"
    fi
  fi
  remove_path "$target"
  [[ -e $environment ]] && remove_path "$environment"
  automation_git_volume=rockingest-automation-git-$commit
  if /usr/bin/docker volume inspect "$automation_git_volume" >/dev/null 2>&1; then
    [[ $(/usr/bin/docker volume inspect "$automation_git_volume" --format '{{index .Labels "topomare.owner"}}') == rockingest \
       && $(/usr/bin/docker volume inspect "$automation_git_volume" --format '{{index .Labels "topomare.release"}}') == "$commit" ]] || {
      printf 'refused to remove an automation Git volume without exact release ownership\n' >&2
      exit 65
    }
    printf '%s volume:%s\n' "$($apply && printf remove || printf would-remove)" "$automation_git_volume"
    $apply && /usr/bin/docker volume rm "$automation_git_volume" >/dev/null
  fi
done

# Remove only immutable Rockingest references from retired inventories, and
# only when no retained release inventory still names the digest.
for reference in "${!candidate_images[@]}"; do
  [[ -z ${retained_images[$reference]+present} ]] || continue
  /usr/bin/docker image inspect "$reference" >/dev/null 2>&1 || continue
  printf '%s image:%s\n' "$($apply && printf remove || printf would-remove)" "$reference"
  $apply && /usr/bin/docker image rm "$reference" >/dev/null
done

mapfile -t exited_one_shots < <(/usr/bin/docker ps -aq \
  --filter label=com.docker.compose.project=rockingest \
  --filter status=exited)
for container in "${exited_one_shots[@]}"; do
  [[ -n $container ]] || continue
  service=$(/usr/bin/docker inspect "$container" --format '{{index .Config.Labels "com.docker.compose.service"}}')
  case "$service" in
    migration|runtime-access|backup)
      printf '%s container:%s:%s\n' "$($apply && printf remove || printf would-remove)" "$service" "$container"
      $apply && /usr/bin/docker rm "$container" >/dev/null
      ;;
  esac
done

printf 'No global Docker, volume, Git, home, or filesystem prune was used.\n'

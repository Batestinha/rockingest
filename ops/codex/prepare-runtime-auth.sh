#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

source_home=${1:?usage: prepare-runtime-auth.sh SOURCE_CODEX_HOME [TARGET_ROOT]}
target_root=${2:-/run/topomare/climbing-ingest}
[[ ${EUID} == 0 ]] || {
  printf 'Codex runtime auth must be staged by root.\n' >&2
  exit 77
}
[[ ${source_home} = /* && ${target_root} = /* && ${target_root} != / ]] || {
  printf 'source and target must be explicit absolute directories; target may not be /.\n' >&2
  exit 78
}
[[ -d ${source_home} && ! -L ${source_home} ]] || {
  printf 'Codex source HOME must be a real directory: %s\n' "${source_home}" >&2
  exit 78
}
[[ $(realpath -e -- "${source_home}") == "${source_home}" ]] || {
  printf 'Codex source HOME may not contain symlinked or non-canonical components.\n' >&2
  exit 78
}
source_auth=${source_home}/auth.json
[[ -f ${source_auth} && ! -L ${source_auth} ]] || {
  printf 'Codex auth input must be a regular non-symlink: %s\n' "${source_auth}" >&2
  exit 78
}
source_auth_mode=$(stat -c '%a' -- "${source_auth}")
[[ $(stat -c '%h' -- "${source_auth}") == 1 ]] \
  && (( (8#${source_auth_mode} & 8#077) == 0 )) || {
  printf 'Codex auth input must have one link and no group/other access.\n' >&2
  exit 78
}
[[ $(stat -c '%s' -- "${source_auth}") -gt 0 \
   && $(stat -c '%s' -- "${source_auth}") -le 16777216 ]] || {
  printf 'Codex auth input has an invalid size.\n' >&2
  exit 78
}

assert_no_symlink_components() {
  local candidate=$1
  local current=
  local component
  IFS='/' read -r -a components <<<"${candidate}"
  for component in "${components[@]}"; do
    [[ -n ${component} ]] || continue
    current=${current}/${component}
    [[ ! -L ${current} ]] || {
      printf 'refusing symlinked Codex auth path component: %s\n' "${current}" >&2
      exit 78
    }
  done
}
assert_no_symlink_components "${target_root}"

for target in "${target_root}" "${target_root}/codex-controller"; do
  [[ ! -L ${target} ]] || {
    printf 'refusing symlinked Codex auth target: %s\n' "${target}" >&2
    exit 78
  }
done

install -d -o 0 -g 0 -m 0700 -- "${target_root}"
install -d -o 0 -g 0 -m 0700 -- "${target_root}/codex-controller"

if find "${target_root}/codex-controller" \
    -mindepth 1 -maxdepth 1 ! -name auth.json -print -quit | grep -q .; then
  printf 'Codex auth target contains an unexpected entry.\n' >&2
  exit 78
fi
for target_file in "${target_root}/codex-controller/auth.json"; do
  if [[ -e ${target_file} ]] \
     && { [[ ! -f ${target_file} || -L ${target_file} ]] \
          || [[ $(stat -c '%h' -- "${target_file}") != 1 ]]; }; then
    printf 'refusing unsafe existing Codex auth target: %s\n' "${target_file}" >&2
    exit 78
  fi
done

install -o 0 -g 0 -m 0400 -- "${source_auth}" "${target_root}/codex-controller/auth.json"

[[ $(stat -c '%u:%g:%a' -- "${target_root}/codex-controller/auth.json") == 0:0:400 ]] || {
  printf 'staged Codex auth ownership or mode is incorrect.\n' >&2
  exit 1
}

printf 'Staged controller-only Codex runtime auth under %s.\n' "${target_root}"

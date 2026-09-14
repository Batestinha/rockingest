#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
secret=/etc/topomare/rockingest/secrets/rockingest-restic-password
repository=/var/lib/topomare/rockingest/restic-repository
[[ -d $repository && ! -L $repository && $(readlink -e "$repository") == "$repository" ]] || exit 65
[[ -d /etc/topomare/rockingest/secrets && $(stat -c '%u:%g:%a' /etc/topomare/rockingest/secrets) == 0:0:700 ]] || exit 65
if [[ -e $secret || -L $secret ]]; then
  [[ -f $secret && ! -L $secret && $(stat -c '%u:%g:%a:%h' "$secret") == 0:0:400:1 ]] || exit 65
else
  [[ ! -e $repository/config && -z $(find "$repository" -mindepth 1 -maxdepth 1 -print -quit) ]] || {
    printf 'existing encrypted repository needs its original password file\n' >&2; exit 65;
  }
  temporary=$(mktemp /etc/topomare/rockingest/secrets/.restic-password.XXXXXXXX)
  openssl rand -hex 48 > "$temporary"
  chmod 0400 "$temporary"
  ln "$temporary" "$secret"
  rm "$temporary"
  sync -f "$secret"
fi
installed=/usr/local/libexec/topomare-rockingest-release
install -o 0 -g 0 -m 0555 "$installed/ops/production/rockingest-container-launcher" \
  /usr/local/libexec/topomare-rockingest-container-launcher
printf 'backup key and reviewed launcher provisioned; initialize through the launcher\n'

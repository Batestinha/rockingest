#!/usr/bin/env bash
# Create only the dedicated recovery transport identity; never replace one.
set -euo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
profile=/etc/topomare/host-profile.json
[[ -f $profile && ! -L $profile && $(stat -c '%u:%g:%h' "$profile") == 0:0:1 ]] || exit 65
jq -e '.recoveryExecutor.mode == "pinned-ssh" and
  .recoveryExecutor.user == "topomare-recovery-executor" and
  .recoveryExecutor.forcedCommand == "topomare-rockingest-recovery-executor-ssh" and
  .recoveryExecutor.hostKeyFile == "/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-known-hosts"' \
  "$profile" >/dev/null
directory=/etc/topomare/rockingest/secrets
key=$directory/rockingest-recovery-executor-ssh-private-key
[[ -d $directory && ! -L $directory && $(stat -c '%u:%g:%a' "$directory") == 0:0:700 ]] || exit 65
if [[ ! -e $key && ! -L $key ]]; then
  pending=$(mktemp -d "$directory/.recovery-key.XXXXXXXX")
  trap 'rm -rf -- "$pending"' EXIT
  ssh-keygen -q -t ed25519 -N '' -C topomare-rockingest-recovery-client -f "$pending/key"
  chmod 0400 "$pending/key" "$pending/key.pub"
  ln "$pending/key" "$key"
  unlink "$pending/key"
  install -m 0400 "$pending/key.pub" "$key.pub"
fi
[[ -f $key && ! -L $key && $(stat -c '%u:%g:%a:%h' "$key") == 0:0:400:1 ]] || exit 65
ssh-keygen -y -P '' -f "$key" | awk '$1 == "ssh-ed25519" {valid=1} END {exit !valid}'
printf 'Dedicated recovery client identity is ready.\n'

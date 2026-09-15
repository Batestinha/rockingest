#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
unset BASH_ENV ENV CDPATH NODE_OPTIONS NODE_PATH
[[ $(id -u) == 0 && $# == 1 && ( $1 == apply || $1 == check ) ]] || exit 64
directory=$(dirname "$(readlink -e "$0")")
scratch=$(mktemp -d /run/rockingest-registry-loopback.XXXXXXXX)
trap 'rm -f "$scratch/addresses.json" "$scratch/rules.json" "$scratch/rules.nft"; rmdir "$scratch"' EXIT
ip -j -4 address show > "$scratch/addresses.json"
if node "$directory/registry-loopback.mjs" address-present < "$scratch/addresses.json"; then
  present=true
else
  status=$?; [[ $status == 3 ]] || exit "$status"
  present=false
fi
# Install the rejecting rule before making the address available. Existing
# unexpected rules are an error; this consumer never flushes another policy.
if nft -j list table inet rockingest_registry_local > "$scratch/rules.json" 2>/dev/null; then
  node "$directory/registry-loopback.mjs" check-rules < "$scratch/rules.json"
else
  [[ $1 == apply ]] || exit 65
  node "$directory/registry-loopback.mjs" rules > "$scratch/rules.nft"
  nft --check --file "$scratch/rules.nft"
  nft --file "$scratch/rules.nft"
fi
if [[ $present == false ]]; then
  [[ $1 == apply ]] || exit 65
  ip address add 169.254.74.1/32 dev lo scope host label lo:rockingest
fi
ip -j -4 address show | node "$directory/registry-loopback.mjs" check-address
nft -j list table inet rockingest_registry_local | node "$directory/registry-loopback.mjs" check-rules

#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
configuration=/etc/topomare/rockingest/local-release.json
[[ -f $configuration && ! -L $configuration && $(stat -c '%u:%g:%h:%a' "$configuration") == 0:0:1:600 ]] || exit 65
builder=$(jq -er .builder "$configuration")
image=$(jq -er .builderImage "$configuration")
memory=$(jq -er .buildMemoryMiB "$configuration")
[[ $builder == rockingest-local && $image =~ ^moby/buildkit@sha256:[a-f0-9]{64}$ \
   && $memory =~ ^[0-9]+$ && $memory -ge 1024 && $memory -le 4096 ]] || exit 65
storage=/srv/topomare-data/release-authority/buildkit
[[ -d $storage && ! -L $storage && $(stat -c '%u:%g:%a' "$storage") == 0:0:700 \
   && $(lsblk -ndo TYPE "$(findmnt -T "$storage" -no SOURCE)") == crypt ]] || exit 65
volume=buildx_buildkit_rockingest-local0_state
if ! docker volume inspect "$volume" >/dev/null 2>&1; then
  docker volume create --driver local --opt type=none --opt o=bind --opt device="$storage" \
    --label topomare.rockingest.local-release=true "$volume" >/dev/null
fi
docker volume inspect "$volume" | jq -e --arg storage "$storage" '
  length == 1 and .[0].Driver == "local" and .[0].Options == {type:"none",o:"bind",device:$storage}
  and .[0].Labels["topomare.rockingest.local-release"] == "true"' >/dev/null
if ! docker buildx inspect "$builder" >/dev/null 2>&1; then
  docker buildx create --name "$builder" --driver docker-container --driver-opt "image=$image" \
    --driver-opt network=host --driver-opt "memory=$((memory*1024*1024))" \
    --buildkitd-flags '--oci-worker-gc-keepstorage 32768' >/dev/null
fi
docker buildx inspect --bootstrap "$builder" >/dev/null
docker update --cpus 1 --pids-limit 512 --memory-swap "$((memory*1024*1024))" buildx_buildkit_rockingest-local0 >/dev/null
docker inspect buildx_buildkit_rockingest-local0 | jq -e --arg image "$image" --arg storage "$volume" \
  --argjson memory "$((memory*1024*1024))" '
    length == 1 and .[0].Config.Image == $image and .[0].HostConfig.Memory == $memory
    and .[0].HostConfig.NanoCpus == 1000000000 and .[0].HostConfig.PidsLimit == 512
    and .[0].HostConfig.NetworkMode == "host"
    and any(.[0].Mounts[]; .Type == "volume" and .Name == $storage and .Destination == "/var/lib/buildkit")' >/dev/null
printf 'dedicated bounded builder uses encrypted bulk storage\n'

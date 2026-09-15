#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
configuration=/etc/topomare/rockingest/local-release.json
[[ -f $configuration && ! -L $configuration && $(stat -c '%u:%g:%h:%a' "$configuration") == 0:0:1:600 ]] || exit 77
registry=$(jq -er .registry "$configuration")
image=$(jq -er .registryImage "$configuration")
storage=$(jq -er .registryStorage "$configuration")
[[ $registry =~ ^(127\.0\.0\.1|169\.254\.74\.1):([1-9][0-9]{0,4})/[a-z0-9][a-z0-9/_-]*$ ]] || exit 65
registry_host=${BASH_REMATCH[1]}
port=${BASH_REMATCH[2]}
[[ $port -le 65535 && $image =~ ^docker\.io/library/registry@sha256:[a-f0-9]{64}$ ]] || exit 65
[[ $storage == /srv/topomare-data/release-authority/registry ]] || exit 65
certificates=/etc/topomare/rockingest/secrets/local-registry
client=/etc/docker/certs.d/$registry_host:$port
directory=$(dirname "$(readlink -e "$0")")
if [[ $registry_host == 169.254.74.1 ]]; then "$directory/registry-loopback.sh" check; fi
lock=/run/rockingest-registry-provision.lock
if [[ -e $lock || -L $lock ]]; then
  [[ -f $lock && ! -L $lock && $(stat -c '%u:%g:%h:%a' "$lock") == 0:0:1:600 ]] || exit 65
fi
exec 9>>"$lock"
flock -w 60 9
for folder in "$certificates" "$client" "$storage"; do
  if [[ -e $folder || -L $folder ]]; then
    [[ -d $folder && ! -L $folder && $(readlink -e "$folder") == "$folder" \
       && $(stat -c '%u:%g:%a' "$folder") == 0:0:700 ]] || exit 65
  else install -d -m 0700 -o 0 -g 0 "$folder"; fi
done
scratch=$(mktemp -d /run/rockingest-registry-pki.XXXXXXXX)
pending_files=()
trap 'for pending in "${pending_files[@]}"; do rm -f -- "$pending"; done; rm -rf -- "$scratch"' EXIT
checked_file() {
  [[ -f $1 && ! -L $1 && $(readlink -e "$1") == "$1" \
     && $(stat -c '%u:%g:%h:%a' "$1") == "0:0:1:$2" \
     && $(stat -c %s "$1") -gt 0 && $(stat -c %s "$1") -le "${3:-16384}" ]] || exit 65
}
# Remove only this consumer's unpublished atomic staging files after an
# interrupted process. Canonical keys/certificates are never removed.
shopt -s nullglob
stale_files=("$certificates"/.registry-pki.???????? "$client"/.registry-pki.????????)
[[ ${#stale_files[@]} -le 32 ]] || exit 65
for pending in "${stale_files[@]}"; do
  [[ -f $pending && ! -L $pending && $(stat -c '%u:%g:%h' "$pending") == 0:0:1 \
     && $(stat -c %s "$pending") -le 262144 && $(stat -c %a "$pending") =~ ^(400|444|600)$ ]] || exit 65
  rm -- "$pending"
done
# Publish a complete file without replacing any existing identity. Interrupted
# key/certificate pairs are resumed from the already published private key.
install_absent() {
  local source=$1 target=$2 mode=$3 maximum=${4:-16384} temporary
  if [[ -e $target || -L $target ]]; then checked_file "$target" "$mode" "$maximum"; return; fi
  temporary=$(mktemp "$(dirname "$target")/.registry-pki.XXXXXXXX")
  pending_files+=("$temporary")
  install -o 0 -g 0 -m "0$mode" "$source" "$temporary"
  mv -T --no-clobber "$temporary" "$target"
  rm -f "$temporary"
  checked_file "$target" "$mode" "$maximum"
}
ensure_key() {
  local key=$1 certificate=$2
  if [[ -e $key || -L $key ]]; then checked_file "$key" 400; return; fi
  [[ ! -e $certificate && ! -L $certificate ]] || exit 65
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$scratch/new.key" >/dev/null 2>&1
  install_absent "$scratch/new.key" "$key" 400
}
checked_pair() {
  openssl x509 -in "$1" -pubkey -noout > "$scratch/certificate.pub"
  openssl pkey -in "$2" -pubout > "$scratch/key.pub" 2>/dev/null
  cmp --silent "$scratch/certificate.pub" "$scratch/key.pub"
}
ensure_leaf() {
  local key=$1 certificate=$2 subject=$3 extensions=$4
  ensure_key "$key" "$certificate"
  if [[ ! -e $certificate && ! -L $certificate ]]; then
    openssl req -new -key "$key" -subj "$subject" -out "$scratch/request.csr" >/dev/null 2>&1
    printf '%s\n' "$extensions" > "$scratch/extensions"
    openssl x509 -req -in "$scratch/request.csr" -CA "$certificates/ca.crt" -CAkey "$certificates/ca.key" \
      -CAserial "$scratch/serial" -CAcreateserial -days 825 -extfile "$scratch/extensions" -out "$scratch/certificate.crt" >/dev/null 2>&1
    install_absent "$scratch/certificate.crt" "$certificate" 600
  fi
  checked_file "$certificate" 600
  checked_pair "$certificate" "$key"
}
ensure_key "$certificates/ca.key" "$certificates/ca.crt"
if [[ ! -e $certificates/ca.crt && ! -L $certificates/ca.crt ]]; then
  openssl req -x509 -new -key "$certificates/ca.key" -days 3650 -subj /CN=Topomare-Local-Registry-CA \
    -out "$scratch/ca.crt" >/dev/null 2>&1
  install_absent "$scratch/ca.crt" "$certificates/ca.crt" 600
fi
checked_file "$certificates/ca.crt" 600
checked_pair "$certificates/ca.crt" "$certificates/ca.key"
old_client=/etc/docker/certs.d/127.0.0.1:$port
if [[ $registry_host == 169.254.74.1 && ( -e $old_client/client.key || -L $old_client/client.key ) ]]; then
  checked_file "$old_client/client.key" 400
  install_absent "$old_client/client.key" "$client/client.key" 400
  cmp --silent "$old_client/client.key" "$client/client.key"
  if [[ -e $old_client/client.cert || -L $old_client/client.cert ]]; then
    checked_file "$old_client/client.cert" 600
    checked_pair "$old_client/client.cert" "$old_client/client.key"
    openssl verify -purpose sslclient -CAfile "$certificates/ca.crt" "$old_client/client.cert" >/dev/null
    install_absent "$old_client/client.cert" "$client/client.cert" 600
  fi
fi
ensure_leaf "$client/client.key" "$client/client.cert" /CN=Topomare-Local-Release-Publisher 'extendedKeyUsage=clientAuth'
install_absent "$certificates/ca.crt" "$client/ca.crt" 444
cmp --silent "$certificates/ca.crt" "$client/ca.crt"
server_cert=$certificates/server.crt
server_key=$certificates/server.key
registry_config=$certificates/config.yml
if [[ $registry_host == 169.254.74.1 ]]; then
  server_cert=$certificates/server.host-loopback.crt
  server_key=$certificates/server.host-loopback.key
  registry_config=$certificates/config.host-loopback.yml
fi
ensure_leaf "$server_key" "$server_cert" /CN=Topomare-Local-Registry "$(printf 'subjectAltName=IP:%s\nextendedKeyUsage=serverAuth' "$registry_host")"
openssl verify -purpose sslserver -verify_ip "$registry_host" -CAfile "$certificates/ca.crt" "$server_cert" >/dev/null
openssl verify -purpose sslclient -CAfile "$certificates/ca.crt" "$client/client.cert" >/dev/null
openssl x509 -in "$server_cert" -noout -checkend 86400 >/dev/null
openssl x509 -in "$client/client.cert" -noout -checkend 86400 >/dev/null
# curl interprets ':' in --cert as a password separator, including directory
# names. Use a second public certificate path; keep the private key in place.
install_absent "$client/client.cert" "$certificates/client.crt" 444
cmp --silent "$client/client.cert" "$certificates/client.crt"
cat > "$scratch/config.yml" <<'YAML'
version: 0.1
log:
  level: warn
storage:
  filesystem:
    rootdirectory: /var/lib/registry
  delete:
    enabled: false
http:
  addr: :5000
  tls:
    certificate: /certs/server.crt
    key: /certs/server.key
    clientcas:
      - /certs/ca.crt
    clientauth: require-and-verify-client-cert
    minimumtls: tls1.2
YAML
install_absent "$scratch/config.yml" "$registry_config" 600
cmp --silent "$scratch/config.yml" "$registry_config"
if docker container inspect topomare-local-registry >/dev/null 2>&1; then
  [[ $(docker inspect topomare-local-registry --format '{{.Config.Image}}') == "$image" ]] || exit 65
  if [[ $registry_host == 169.254.74.1 && $(docker inspect topomare-local-registry --format '{{(index (index .HostConfig.PortBindings "5000/tcp") 0).HostIp}}') == 127.0.0.1 ]]; then
    # This one-time endpoint migration changes only this disposable container.
    # Check the complete old boundary and preserve its inspection for audit.
    old_configuration=$scratch/previous-configuration.json
    jq '.registry |= sub("169.254.74.1:"; "127.0.0.1:")' "$configuration" > "$old_configuration"
    docker container inspect topomare-local-registry | node "$directory/validate-registry.mjs" "$old_configuration"
    rm "$old_configuration"
    docker container inspect topomare-local-registry > "$scratch/container-before.json"
    install_absent "$scratch/container-before.json" "$certificates/container-before-host-loopback.json" 600 262144
    docker stop --time 30 topomare-local-registry >/dev/null
    docker rm topomare-local-registry >/dev/null
  fi
fi
if ! docker container inspect topomare-local-registry >/dev/null 2>&1; then
  docker run -d --name topomare-local-registry --restart unless-stopped \
    --label topomare.local-release-registry=true --publish "$registry_host:$port:5000" \
    --read-only --cap-drop ALL --security-opt no-new-privileges --memory 192m --cpus 0.5 --pids-limit 128 \
    --env OTEL_TRACES_EXPORTER=none --mount "type=bind,source=$storage,target=/var/lib/registry" \
    --mount "type=bind,source=$registry_config,target=/etc/distribution/config.yml,readonly" \
    --mount "type=bind,source=$server_cert,target=/certs/server.crt,readonly" \
    --mount "type=bind,source=$server_key,target=/certs/server.key,readonly" \
    --mount "type=bind,source=$certificates/ca.crt,target=/certs/ca.crt,readonly" "$image" >/dev/null
fi
docker container inspect topomare-local-registry | node "$(dirname "$(readlink -e "$0")")/validate-registry.mjs" "$configuration"
# An interrupted docker run may leave the fully configured container created
# but not started. Reuse it only after the complete boundary above validates.
case $(docker inspect topomare-local-registry --format '{{.State.Status}}') in
  created|exited) docker start topomare-local-registry >/dev/null ;;
  running|restarting) ;;
  *) exit 65 ;;
esac
for attempt in {1..20}; do
  if curl --silent --fail --cacert "$client/ca.crt" --cert "$certificates/client.crt" --key "$client/client.key" \
      "https://$registry_host:$port/v2/" >/dev/null; then
    if curl --silent --fail --max-time 5 --cacert "$client/ca.crt" "https://$registry_host:$port/v2/" >/dev/null 2>&1; then
      printf 'registry accepted an unauthenticated client\n' >&2; exit 65
    fi
    printf 'local registry ready; mutual TLS required\n'
    exit 0
  fi
  sleep 1
done
exit 69

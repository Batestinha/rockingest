#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
configuration=/etc/topomare/rockingest/local-release.json
[[ -f $configuration && ! -L $configuration && $(stat -c '%u:%g:%h:%a' "$configuration") == 0:0:1:600 ]] || exit 77
registry=$(jq -er .registry "$configuration")
image=$(jq -er .registryImage "$configuration")
storage=$(jq -er .registryStorage "$configuration")
[[ $registry =~ ^127\.0\.0\.1:([1-9][0-9]{0,4})/[a-z0-9][a-z0-9/_-]*$ ]] || exit 65
port=${BASH_REMATCH[1]}
[[ $port -le 65535 && $image =~ ^docker\.io/library/registry@sha256:[a-f0-9]{64}$ ]] || exit 65
[[ $storage == /srv/topomare-data/release-authority/registry ]] || exit 65
certificates=/etc/topomare/rockingest/secrets/local-registry
client=/etc/docker/certs.d/127.0.0.1:$port
install -d -m 0700 -o 0 -g 0 "$certificates" "$client" "$storage"
if [[ ! -e $certificates/ca.key ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj /CN=Topomare-Local-Registry-CA \
    -keyout "$certificates/ca.key" -out "$certificates/ca.crt" >/dev/null 2>&1
  openssl req -newkey rsa:3072 -nodes -subj /CN=127.0.0.1 \
    -keyout "$certificates/server.key" -out "$certificates/server.csr" >/dev/null 2>&1
  printf 'subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' > "$certificates/server.ext"
  openssl x509 -req -in "$certificates/server.csr" -CA "$certificates/ca.crt" -CAkey "$certificates/ca.key" \
    -CAcreateserial -days 825 -extfile "$certificates/server.ext" -out "$certificates/server.crt" >/dev/null 2>&1
  openssl req -newkey rsa:3072 -nodes -subj /CN=Topomare-Local-Release-Publisher \
    -keyout "$client/client.key" -out "$certificates/client.csr" >/dev/null 2>&1
  printf 'extendedKeyUsage=clientAuth\n' > "$certificates/client.ext"
  openssl x509 -req -in "$certificates/client.csr" -CA "$certificates/ca.crt" -CAkey "$certificates/ca.key" \
    -CAcreateserial -days 825 -extfile "$certificates/client.ext" -out "$client/client.cert" >/dev/null 2>&1
  install -m 0444 "$certificates/ca.crt" "$client/ca.crt"
  chmod 0400 "$certificates/ca.key" "$certificates/server.key" "$client/client.key"
fi
openssl verify -CAfile "$certificates/ca.crt" "$certificates/server.crt" "$client/client.cert" >/dev/null
# curl interprets ':' in --cert as a password separator, including directory
# names. Use a second public certificate path; keep the private key in place.
install -m 0444 "$client/client.cert" "$certificates/client.crt"
cat > "$certificates/config.yml" <<'YAML'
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
if docker container inspect topomare-local-registry >/dev/null 2>&1; then
  [[ $(docker inspect topomare-local-registry --format '{{.Config.Image}}') == "$image" ]] || exit 65
else
  docker run -d --name topomare-local-registry --restart unless-stopped \
    --label topomare.local-release-registry=true --publish "127.0.0.1:$port:5000" \
    --read-only --cap-drop ALL --security-opt no-new-privileges --memory 192m --cpus 0.5 --pids-limit 128 \
    --env OTEL_TRACES_EXPORTER=none --mount "type=bind,source=$storage,target=/var/lib/registry" \
    --mount "type=bind,source=$certificates/config.yml,target=/etc/distribution/config.yml,readonly" \
    --mount "type=bind,source=$certificates/server.crt,target=/certs/server.crt,readonly" \
    --mount "type=bind,source=$certificates/server.key,target=/certs/server.key,readonly" \
    --mount "type=bind,source=$certificates/ca.crt,target=/certs/ca.crt,readonly" "$image" >/dev/null
fi
docker container inspect topomare-local-registry | node "$(dirname "$(readlink -e "$0")")/validate-registry.mjs" "$configuration"
for attempt in {1..20}; do
  if curl --silent --fail --cacert "$client/ca.crt" --cert "$certificates/client.crt" --key "$client/client.key" \
      "https://127.0.0.1:$port/v2/" >/dev/null; then
    if curl --silent --fail --max-time 5 --cacert "$client/ca.crt" "https://127.0.0.1:$port/v2/" >/dev/null 2>&1; then
      printf 'registry accepted an unauthenticated client\n' >&2; exit 65
    fi
    printf 'local registry ready; mutual TLS required\n'
    exit 0
  fi
  sleep 1
done
exit 69

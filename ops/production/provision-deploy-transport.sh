#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly config_root=/etc/topomare/rockingest/deploy-ssh
readonly sshd_config=$config_root/sshd_config
readonly client_key=$config_root/github-actions-ed25519
readonly client_public_key=$client_key.pub
readonly host_key=$config_root/ssh-host-ed25519
readonly host_public_key=$host_key.pub
readonly authorized_keys=$config_root/authorized_keys
readonly known_hosts=$config_root/github-actions-known-hosts
readonly endpoint_environment=$config_root/github-actions-endpoint.env
readonly tunnel_config=/etc/topomare/gateway/cloudflared.yml
readonly restricted_deployer=/usr/local/libexec/topomare-rockingest-restricted-deploy
readonly cloudflared=/usr/local/bin/cloudflared
readonly service=topomare-rockingest-deploy-ssh.service
readonly public_hostname=deploy.topomare.de
readonly local_port=2222
readonly cloudflared_version=2026.8.3
readonly cloudflared_sha256=f29324fe934d1e100617484c78deef803c4dc2cd351d645bbde42e96b4fccc5e
readonly receipt_root=/var/lib/topomare/rockingest/delivery
readonly receipt=$receipt_root/origin-ready.json
staging_file=
probe_output=

die() { printf 'Rockingest delivery transport provisioning failed: %s\n' "$1" >&2; exit 1; }
cleanup() {
  for temporary in "${staging_file:-}" "${probe_output:-}"; do
    [[ -n $temporary && -f $temporary ]] || continue
    case "$temporary" in "$config_root"/.staging.*|/run/topomare/rockingest/*) unlink -- "$temporary" ;; esac
  done
}
trap cleanup EXIT

[[ $# == 0 ]] || die 'arguments are forbidden'
[[ $(id -u) == 0 ]] || die 'root is required'
for command in awk chmod chown grep install jq mktemp mv realpath sed seq sha256sum \
  sleep sort ss ssh ssh-keygen sshd stat systemctl truncate unlink wc; do
  command -v "$command" >/dev/null 2>&1 || die "missing command: $command"
done
[[ -x $restricted_deployer ]] || die 'the reviewed restricted deployer is unavailable'
[[ -x $cloudflared \
   && $(sha256sum -- "$cloudflared" | awk '{print $1}') == "$cloudflared_sha256" \
   && $($cloudflared --version 2>&1) == "cloudflared version $cloudflared_version "* ]] ||
  die 'cloudflared is not the reviewed 2026.8.3 linux-amd64 binary'
[[ -f $tunnel_config && ! -L $tunnel_config \
   && $(realpath -e -- "$tunnel_config") == "$tunnel_config" ]] ||
  die 'the shared Cloudflare Tunnel configuration is unavailable'

# The centrally rendered, locally managed tunnel must route only this public
# hostname to the dedicated loopback sshd. Its terminal 404 rule is validated
# by the shared gateway contract.
awk -v host="$public_hostname" -v service="ssh://127.0.0.1:$local_port" '
  $0 == "  - hostname: " host { found_host++; pending=1; next }
  pending && $0 == "    service: " service { found_route++; pending=0; next }
  pending && $0 !~ /^[[:space:]]*$/ { pending=0 }
  END { exit !(found_host == 1 && found_route == 1) }
' "$tunnel_config" || die 'the deploy hostname is not bound once to the loopback SSH origin'

install -d -o 0 -g 0 -m 0700 -- "$config_root"
install -d -o topomare-rockingest -g topomare-rockingest -m 0750 -- "$receipt_root"
[[ -f $sshd_config && ! -L $sshd_config \
   && $(stat -c '%u:%g:%a:%h' -- "$sshd_config") == 0:0:600:1 ]] ||
  die 'the installed sshd configuration is unsafe'
grep -qx "Port $local_port" "$sshd_config" || die 'the delivery listener port drifted'
grep -qx 'ListenAddress 127.0.0.1' "$sshd_config" || die 'the delivery listener is not loopback-only'
grep -qx "ForceCommand $restricted_deployer" "$sshd_config" || die 'the delivery ForceCommand drifted'

ensure_key_pair() {
  local private_key=$1 public_key=$2 comment=$3 derived recorded
  if [[ ! -e $private_key && ! -e $public_key ]]; then
    ssh-keygen -q -t ed25519 -N '' -C "$comment" -f "$private_key"
    chown 0:0 -- "$private_key" "$public_key"
    chmod 0400 -- "$private_key"; chmod 0444 -- "$public_key"
  fi
  [[ -f $private_key && ! -L $private_key \
     && $(stat -c '%u:%g:%a:%h' -- "$private_key") == 0:0:400:1 \
     && -f $public_key && ! -L $public_key \
     && $(stat -c '%u:%g:%a:%h' -- "$public_key") == 0:0:444:1 ]] ||
    die "key-pair metadata is unsafe: $private_key"
  derived=$(ssh-keygen -y -f "$private_key" | sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')
  recorded=$(sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p' "$public_key")
  [[ -n $recorded && $derived == "$recorded" ]] || die "key pair does not match: $private_key"
}
ensure_key_pair "$client_key" "$client_public_key" rockingest-production-delivery
ensure_key_pair "$host_key" "$host_public_key" rockingest-production-delivery-host

client_public=$(ssh-keygen -y -f "$client_key" | sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')
host_public=$(ssh-keygen -y -f "$host_key" | sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')

staging_file=$(mktemp "$config_root/.staging.authorized-keys.XXXXXXXX")
printf 'restrict,command="%s" %s rockingest-production-delivery\n' "$restricted_deployer" "$client_public" >"$staging_file"
chown 0:0 -- "$staging_file"; chmod 0600 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$authorized_keys"; staging_file=

staging_file=$(mktemp "$config_root/.staging.known-hosts.XXXXXXXX")
printf '%s %s\n' "$public_hostname" "$host_public" >"$staging_file"
chown 0:0 -- "$staging_file"; chmod 0400 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$known_hosts"; staging_file=

staging_file=$(mktemp "$config_root/.staging.endpoint.XXXXXXXX")
printf 'ROCKINGEST_DEPLOY_HOST=%s\nROCKINGEST_DEPLOY_USER=root\nROCKINGEST_DEPLOY_PORT=22\nROCKINGEST_DEPLOY_PROXY=cloudflared-access-ssh-v1\n' \
  "$public_hostname" >"$staging_file"
chown 0:0 -- "$staging_file"; chmod 0400 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$endpoint_environment"; staging_file=

for generated_file in "$authorized_keys" "$known_hosts" "$endpoint_environment"; do
  [[ -f $generated_file && ! -L $generated_file \
     && $(stat -c '%u:%g:%h' -- "$generated_file") == 0:0:1 ]] ||
    die "generated delivery file metadata is unsafe: $generated_file"
done

if command -v getenforce >/dev/null 2>&1 && [[ $(getenforce) != Disabled ]]; then
  command -v semanage >/dev/null 2>&1 || die 'semanage is required while SELinux is enabled'
  if ! semanage port -l | awk -v port="$local_port" '$1 == "ssh_port_t" && $2 == "tcp" { for(i=3;i<=NF;i++) if($i == port) found=1 } END { exit !found }'; then
    semanage port -a -t ssh_port_t -p tcp "$local_port" 2>/dev/null ||
      semanage port -m -t ssh_port_t -p tcp "$local_port"
  fi
fi

sshd -t -f "$sshd_config"
systemctl daemon-reload
systemctl enable --now "$service"
systemctl is-active --quiet "$service" || die 'the delivery sshd is inactive'
for _listener_attempt in $(seq 1 10); do
  mapfile -t listener_lines < <(ss -H -ltn "sport = :$local_port")
  [[ ${#listener_lines[@]} == 1 && ${listener_lines[0]} == *"127.0.0.1:$local_port"* ]] && break
  sleep 1
done
[[ ${#listener_lines[@]} == 1 && ${listener_lines[0]} == *"127.0.0.1:$local_port"* ]] ||
  die 'the delivery sshd is not bound to its sole loopback listener'

probe_output=$(mktemp /run/topomare/rockingest/deploy-origin-probe.XXXXXXXX)
local_known_hosts=$(mktemp "$config_root/.staging.local-known-hosts.XXXXXXXX")
staging_file=$local_known_hosts
printf '[127.0.0.1]:%s %s\n' "$local_port" "$host_public" >"$local_known_hosts"
chmod 0400 -- "$local_known_hosts"
set +e
printf 'invalid-envelope' | ssh -T -p "$local_port" -i "$client_key" -F /dev/null \
  -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none \
  -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$local_known_hosts" \
  -o GlobalKnownHostsFile=/dev/null -o ClearAllForwardings=yes -o ForwardAgent=no \
  -o RequestTTY=no -o ConnectTimeout=5 root@127.0.0.1 rockingest-deploy >"$probe_output" 2>&1
probe_status=$?
set -e
[[ $probe_status == 65 ]] && grep -q 'deployment envelope could not be decompressed within its fixed limit' "$probe_output" ||
  die 'the loopback forced-command probe failed'
unlink -- "$local_known_hosts"; staging_file=

receipt_staging=$(mktemp "$receipt_root/.origin-ready.XXXXXXXX")
jq -cnS --arg hostname "$public_hostname" --arg origin "ssh://127.0.0.1:$local_port" \
  --arg version "$cloudflared_version" --arg binarySha256 "$cloudflared_sha256" \
  --arg hostKeySha256 "$(ssh-keygen -lf "$host_public_key" -E sha256 | awk '{print $2}')" \
  --arg configuredAt "$(date -u +%Y-%m-%dT%H:%M:%S.%6NZ)" \
  '{schemaVersion:"topomare.rockingest.delivery-origin.v1",hostname:$hostname,origin:$origin,
    cloudflared:{version:$version,sha256:$binarySha256},hostKeySha256:$hostKeySha256,
    loopbackProbe:true,githubProbeRequired:true,configuredAt:$configuredAt}' >"$receipt_staging"
chown topomare-rockingest:topomare-rockingest -- "$receipt_staging"; chmod 0440 -- "$receipt_staging"
mv --no-target-directory -- "$receipt_staging" "$receipt"

printf 'Rockingest delivery origin is ready; the real GitHub Access probe remains mandatory.\n'
printf 'GitHub private-key source: %s\n' "$client_key"
printf 'GitHub known-hosts source: %s\n' "$known_hosts"
printf 'GitHub endpoint source: %s\n' "$endpoint_environment"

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
readonly restricted_deployer=/usr/local/libexec/topomare-rockingest-restricted-deploy
readonly service=topomare-rockingest-deploy-ssh.service
readonly public_port=10000
readonly local_port=2222
readonly selinux_port_type=ssh_port_t
staging_file=
probe_output=

die() {
  printf 'Rockingest delivery transport provisioning failed: %s\n' "$1" >&2
  exit 1
}

cleanup() {
  if [[ -n ${staging_file:-} && -f $staging_file ]]; then
    case "$staging_file" in "$config_root"/.staging.*) unlink -- "$staging_file" ;; esac
  fi
  if [[ -n ${probe_output:-} && -f $probe_output ]]; then
    case "$probe_output" in /run/rockingest-deploy-transport-probe.*) unlink -- "$probe_output" ;; esac
  fi
}
trap cleanup EXIT

[[ $# == 0 ]] || die 'arguments are forbidden'
[[ $(id -u) == 0 ]] || die 'root is required'
for command in awk chmod chown dig grep id install jq mktemp mv openssl realpath sed \
  seq sleep sort ss ssh ssh-keygen sshd stat systemctl tailscale truncate unlink wc; do
  command -v "$command" >/dev/null 2>&1 || die "missing command: $command"
done
[[ -x $restricted_deployer ]] || die 'the reviewed restricted deployer is unavailable'

install -d -o 0 -g 0 -m 0700 -- "$config_root"
[[ -d $config_root && ! -L $config_root \
   && $(realpath -e -- "$config_root") == "$config_root" \
   && $(stat -c '%u:%g:%a' -- "$config_root") == 0:0:700 ]] ||
  die 'the delivery configuration directory is unsafe'
[[ -f $sshd_config && ! -L $sshd_config \
   && $(stat -c '%u:%g:%a:%h' -- "$sshd_config") == 0:0:600:1 ]] ||
  die 'the installed sshd configuration is unsafe'
grep -qx 'Port 2222' "$sshd_config" || die 'the delivery listener port drifted'
grep -qx 'ListenAddress 127.0.0.1' "$sshd_config" ||
  die 'the delivery listener is not loopback-only'
grep -qx "ForceCommand $restricted_deployer" "$sshd_config" ||
  die 'the delivery ForceCommand drifted'

ensure_key_pair() {
  local private_key=$1 public_key=$2 comment=$3 derived recorded
  if [[ ! -e $private_key && ! -e $public_key ]]; then
    ssh-keygen -q -t ed25519 -N '' -C "$comment" -f "$private_key"
    chown 0:0 -- "$private_key" "$public_key"
    chmod 0400 -- "$private_key"
    chmod 0444 -- "$public_key"
  fi
  [[ -f $private_key && ! -L $private_key \
     && $(stat -c '%u:%g:%a:%h' -- "$private_key") == 0:0:400:1 ]] ||
    die "private key metadata is unsafe: $private_key"
  [[ -f $public_key && ! -L $public_key \
     && $(stat -c '%u:%g:%a:%h' -- "$public_key") == 0:0:444:1 ]] ||
    die "public key metadata is unsafe: $public_key"
  derived=$(ssh-keygen -y -f "$private_key" |
    sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')
  recorded=$(sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p' "$public_key")
  [[ -n $recorded && $derived == "$recorded" ]] ||
    die "key pair does not match: $private_key"
}

ensure_key_pair "$client_key" "$client_public_key" rockingest-production-delivery
ensure_key_pair "$host_key" "$host_public_key" rockingest-production-delivery-host

client_public=$(ssh-keygen -y -f "$client_key" |
  sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')
host_public=$(ssh-keygen -y -f "$host_key" |
  sed -n -E 's/^(ssh-ed25519 [A-Za-z0-9+\/]+={0,2})( .*)?$/\1/p')
[[ $client_public == ssh-ed25519\ * && $host_public == ssh-ed25519\ * ]] ||
  die 'only Ed25519 delivery keys are accepted'

staging_file=$(mktemp "$config_root/.staging.authorized-keys.XXXXXXXX")
printf 'restrict,command="%s" %s rockingest-production-delivery\n' \
  "$restricted_deployer" "$client_public" >"$staging_file"
chown 0:0 -- "$staging_file"
chmod 0600 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$authorized_keys"
staging_file=

funnel_dns_name=$(tailscale status --json | jq -er '
  select(.Self.Online == true)
  | .Self.DNSName
  | select(type == "string" and test("^[a-z0-9][a-z0-9-]*\\.[a-z0-9-]+\\.ts\\.net\\.$"))
')
funnel_dns_name=${funnel_dns_name%.}
[[ $funnel_dns_name =~ ^[a-z0-9][a-z0-9-]*\.[a-z0-9-]+\.ts\.net$ ]] ||
  die 'the Tailscale Funnel DNS name is invalid'

staging_file=$(mktemp "$config_root/.staging.known-hosts.XXXXXXXX")
printf '[%s]:%s %s\n' "$funnel_dns_name" "$public_port" "$host_public" >"$staging_file"
chown 0:0 -- "$staging_file"
chmod 0400 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$known_hosts"
staging_file=

staging_file=$(mktemp "$config_root/.staging.endpoint.XXXXXXXX")
printf 'ROCKINGEST_DEPLOY_HOST=%s\nROCKINGEST_DEPLOY_USER=root\nROCKINGEST_DEPLOY_PORT=%s\n' \
  "$funnel_dns_name" "$public_port" >"$staging_file"
chown 0:0 -- "$staging_file"
chmod 0400 -- "$staging_file"
mv --no-target-directory -- "$staging_file" "$endpoint_environment"
staging_file=

for generated_file in "$authorized_keys" "$known_hosts" "$endpoint_environment"; do
  [[ -f $generated_file && ! -L $generated_file \
     && $(stat -c '%u:%g:%h' -- "$generated_file") == 0:0:1 ]] ||
    die "generated delivery file metadata is unsafe: $generated_file"
done
[[ $(stat -c %a -- "$authorized_keys") == 600 \
   && $(stat -c %a -- "$known_hosts") == 400 \
   && $(stat -c %a -- "$endpoint_environment") == 400 ]] ||
  die 'generated delivery file modes are unsafe'
[[ $(wc -l <"$authorized_keys") == 1 && $(wc -l <"$known_hosts") == 1 \
   && $(wc -l <"$endpoint_environment") == 3 ]] ||
  die 'generated delivery files have an invalid shape'

selinux_specific_types_for_port() {
  LC_ALL=C semanage port -l | awk -v requested="$local_port" '
    NR > 1 && $2 == "tcp" && $1 != "unreserved_port_t" {
      type = $1
      for (field = 3; field <= NF; field += 1) {
        token = $field
        gsub(/,/, "", token)
        if (token ~ /^[0-9]+$/ && token + 0 == requested + 0) {
          print type
        } else if (token ~ /^[0-9]+-[0-9]+$/) {
          split(token, bounds, "-")
          if (requested + 0 >= bounds[1] + 0 && requested + 0 <= bounds[2] + 0) {
            print type
          }
        }
      }
    }
  ' | LC_ALL=C sort -u
}

if command -v getenforce >/dev/null 2>&1 && [[ $(getenforce) != Disabled ]]; then
  command -v semanage >/dev/null 2>&1 ||
    die 'semanage is required while SELinux is enabled'
  observed_selinux_types=$(selinux_specific_types_for_port)
  case "$observed_selinux_types" in
    '') semanage port -a -t "$selinux_port_type" -p tcp "$local_port" ;;
    "$selinux_port_type") ;;
    *) die 'the delivery port already has a conflicting SELinux type' ;;
  esac
  [[ $(selinux_specific_types_for_port) == "$selinux_port_type" ]] ||
    die 'the delivery port does not have the exact SSH SELinux type'
fi

sshd -t -f "$sshd_config"
systemctl daemon-reload
systemctl enable "$service"
systemctl restart "$service"
systemctl is-active --quiet "$service"
listener_ready=false
for _listener_attempt in $(seq 1 10); do
  mapfile -t listener_lines < <(ss -H -ltn "sport = :$local_port")
  if [[ ${#listener_lines[@]} == 1 \
     && ${listener_lines[0]} == *"127.0.0.1:$local_port"* ]]; then
    listener_ready=true
    break
  fi
  sleep 1
done
[[ $listener_ready == true ]] ||
  die 'the delivery sshd is not bound to its sole loopback listener'

funnel_status=$(tailscale funnel status --json)
if jq -e 'type == "object" and length == 0' <<<"$funnel_status" >/dev/null; then
  :
elif jq -e --arg port "$public_port" \
  --arg endpoint "$funnel_dns_name:$public_port" \
  --arg target "127.0.0.1:$local_port" \
  --arg tls_name "$funnel_dns_name" '
  (.AllowFunnel | keys) == [$endpoint]
  and (.TCP | keys) == [$port]
  and .AllowFunnel[$endpoint] == true
  and .TCP[$port].TCPForward == $target
  and .TCP[$port].TerminateTLS == $tls_name
' <<<"$funnel_status" >/dev/null; then
  :
elif jq -e --arg port "$public_port" \
  --arg endpoint "$funnel_dns_name:$public_port" \
  --arg target "127.0.0.1:$local_port" '
  (.AllowFunnel | keys) == [$endpoint]
  and (.TCP | keys) == [$port]
  and .AllowFunnel[$endpoint] == true
  and .TCP[$port].TCPForward == $target
  and ((.TCP[$port] | has("TerminateTLS")) == false)
' <<<"$funnel_status" >/dev/null; then
  tailscale funnel --yes --tcp="$public_port" off >/dev/null
else
  die 'an existing Funnel configuration conflicts with the delivery boundary'
fi

tailscale funnel --bg --yes --tls-terminated-tcp="$public_port" \
  "tcp://127.0.0.1:$local_port" >/dev/null
funnel_status=$(tailscale funnel status --json)
jq -e --arg port "$public_port" \
  --arg endpoint "$funnel_dns_name:$public_port" \
  --arg target "127.0.0.1:$local_port" \
  --arg tls_name "$funnel_dns_name" '
  (.AllowFunnel | keys) == [$endpoint]
  and (.TCP | keys) == [$port]
  and .AllowFunnel[$endpoint] == true
  and .TCP[$port].TCPForward == $target
  and .TCP[$port].TerminateTLS == $tls_name
' <<<"$funnel_status" >/dev/null || die 'the public Funnel boundary is not exact'

funnel_public_addresses=()
for public_resolver in 1.1.1.1 8.8.8.8; do
  mapfile -t funnel_public_addresses < <(
    dig +time=2 +tries=1 +short "@$public_resolver" "$funnel_dns_name" A |
      awk -F. '
        NF == 4 {
          valid = 1
          for (octet = 1; octet <= 4; octet += 1) {
            if ($octet !~ /^[0-9]+$/ || $octet + 0 > 255) valid = 0
          }
          if (!valid || $1 + 0 == 0 || $1 + 0 == 10 || $1 + 0 == 127 || $1 + 0 >= 224) next
          if ($1 + 0 == 100 && $2 + 0 >= 64 && $2 + 0 <= 127) next
          if ($1 + 0 == 169 && $2 + 0 == 254) next
          if ($1 + 0 == 172 && $2 + 0 >= 16 && $2 + 0 <= 31) next
          if ($1 + 0 == 192 && $2 + 0 == 168) next
          print
        }
      ' | LC_ALL=C sort -u
  )
  [[ ${#funnel_public_addresses[@]} -gt 0 ]] && break
done
[[ ${#funnel_public_addresses[@]} -gt 0 && ${#funnel_public_addresses[@]} -le 16 ]] ||
  die 'the Funnel name has no bounded public IPv4 answer'
public_address=${funnel_public_addresses[0]}
proxy_command="openssl s_client -quiet -verify_return_error \
-verify_hostname $funnel_dns_name -connect $public_address:$public_port \
-servername $funnel_dns_name"

probe_output=$(mktemp /run/rockingest-deploy-transport-probe.XXXXXXXX)
probe_succeeded=false
for _probe_attempt in $(seq 1 20); do
  truncate -s 0 -- "$probe_output"
  set +e
  printf 'invalid-envelope' | ssh -T -p "$public_port" -i "$client_key" \
    -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=5 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
    -o UserKnownHostsFile="$known_hosts" -o "ProxyCommand=$proxy_command" \
    "root@$funnel_dns_name" rockingest-deploy >"$probe_output" 2>&1
  probe_status=$?
  set -e
  if [[ $probe_status == 65 ]] &&
     grep -q 'deployment envelope could not be decompressed within its fixed limit' \
       "$probe_output"; then
    probe_succeeded=true
    break
  fi
  sleep 2
done
[[ $probe_succeeded == true ]] || die 'the public forced-command probe failed'

printf 'Rockingest delivery transport is active.\n'
printf 'GitHub private-key source: %s\n' "$client_key"
printf 'GitHub known-hosts source: %s\n' "$known_hosts"
printf 'GitHub endpoint source: %s\n' "$endpoint_environment"

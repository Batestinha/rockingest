#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly mode=${1:-}
readonly docker=/usr/bin/docker
readonly nft=/usr/sbin/nft
readonly jq=/usr/bin/jq
readonly systemctl=/usr/bin/systemctl
readonly network=topomare-rockingest-recovery-egress-v1
readonly bridge=rockingest-rec0
readonly subnet=10.252.1.112/28
readonly gateway=10.252.1.113
readonly profile=/etc/topomare/host-profile.json
readonly target=${ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS:-$(jq -er .recoveryExecutor.endpoint "$profile")}
readonly target_port=${ROCKINGEST_RECOVERY_EXECUTOR_PORT:-$(jq -er .recoveryExecutor.port "$profile")}
readonly firewall_family=inet
readonly firewall_table=topomare_rockingest_recovery_egress
readonly runtime_receipt=/run/topomare-rockingest-recovery-egress-firewall.sha256
readonly installed_path=/usr/local/libexec/topomare-rockingest-recovery-egress
readonly firewall_unit=topomare-rockingest-egress-firewall.service
readonly unit_dropin_directory=/etc/systemd/system/topomare-rockingest-egress-firewall.service.d
readonly unit_dropin=$unit_dropin_directory/20-recovery-egress.conf

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

require_root() {
  [[ $EUID == 0 ]] || die 'recovery-egress administration requires root'
  [[ -f $profile && ! -L $profile && $(stat -c '%u:%g:%h' "$profile") == 0:0:1 \
     && $target == "$(jq -er .recoveryExecutor.endpoint "$profile")" \
     && $target_port == "$(jq -er .recoveryExecutor.port "$profile")" ]] || die 'recovery destination differs from the host profile'
  [[ $target =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] ||
    die 'ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS must be the profile-selected IPv4 endpoint'
  IFS=. read -r -a octets <<<"$target"
  for octet in "${octets[@]}"; do
    [[ $octet -le 255 && ! ($octet == 0 && ${#octet} -gt 1) ]] ||
      die 'ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS is not canonical IPv4'
  done
  [[ $target_port =~ ^[1-9][0-9]{0,4}$ && $target_port -le 65535 ]] ||
    die 'ROCKINGEST_RECOVERY_EXECUTOR_PORT must be the profile-selected TCP port'
}

render_policy() {
  cat <<EOF
add table ${firewall_family} ${firewall_table}
delete table ${firewall_family} ${firewall_table}

table ${firewall_family} ${firewall_table} {
  chain constrain_forward {
    type filter hook forward priority -4; policy accept;
    iifname "${bridge}" ip saddr ${subnet} ip daddr ${target} tcp dport ${target_port} ct state new,established counter accept
    iifname "${bridge}" counter drop
    oifname "${bridge}" ip saddr ${target} tcp sport ${target_port} ct state established,related counter accept
    oifname "${bridge}" counter drop
  }

  chain deny_host_input {
    type filter hook input priority -4; policy accept;
    iifname "${bridge}" ct direction reply ct state established,related counter accept
    iifname "${bridge}" counter drop
  }
}
EOF
}

canonical_firewall_hash() {
  "$nft" --json list table "$firewall_family" "$firewall_table" |
    "$jq" -cS '[.nftables[] | select(has("metainfo") | not) |
      walk(if type == "object" then del(.handle, .packets, .bytes) else . end)]' |
    sha256sum | awk '{print $1}'
}

write_runtime_receipt() {
  local digest staging
  digest=$(canonical_firewall_hash)
  staging=$(mktemp /run/topomare-rockingest-recovery-egress-firewall.XXXXXX)
  printf '%s\n' "$digest" >"$staging"
  chown 0:0 "$staging"
  chmod 0600 "$staging"
  mv -f -- "$staging" "$runtime_receipt"
}

apply_firewall() {
  require_root
  local policy status=0
  policy=$(mktemp /tmp/topomare-rockingest-recovery-egress.XXXXXX.nft)
  render_policy >"$policy" || status=$?
  if [[ $status == 0 ]]; then "$nft" --check --file "$policy" || status=$?; fi
  if [[ $status == 0 ]]; then "$nft" --file "$policy" || status=$?; fi
  rm -f -- "$policy"
  [[ $status == 0 ]] || return "$status"
  write_runtime_receipt
}

validate_firewall() {
  require_root
  [[ -f $runtime_receipt && ! -L $runtime_receipt \
     && $(stat -c %u:%g:%a -- "$runtime_receipt") == 0:0:600 ]] ||
    die 'recovery-egress runtime receipt is missing or unsafe'
  local expected actual
  expected=$(<"$runtime_receipt")
  actual=$(canonical_firewall_hash)
  [[ $expected =~ ^[a-f0-9]{64}$ && $actual == "$expected" ]] ||
    die 'live recovery-egress firewall differs from the applied policy'
}

validate_network() {
  "$docker" network inspect "$network" | "$jq" -e \
    --arg name "$network" --arg subnet "$subnet" --arg gateway "$gateway" \
    --arg bridge "$bridge" '
      length == 1 and .[0].Name == $name and .[0].Driver == "bridge"
      and .[0].Scope == "local" and .[0].Internal == false
      and .[0].EnableIPv6 == false and .[0].Attachable == false
      and .[0].Ingress == false
      and .[0].Labels == {
        "topomare.egress-class": "recovery",
        "topomare.network-policy": "restricted-egress-v1",
        "topomare.owner": "rockingest"
      }
      and .[0].Options == {
        "com.docker.network.bridge.enable_icc": "false",
        "com.docker.network.bridge.enable_ip_masquerade": "true",
        "com.docker.network.bridge.host_binding_ipv4": "127.0.0.1",
        "com.docker.network.bridge.name": $bridge
      }
      and .[0].IPAM.Driver == "default" and .[0].IPAM.Options == {}
      and (.[0].IPAM.Config | map(if .IPRange == "" then del(.IPRange) else . end)) == [{"Subnet": $subnet, "Gateway": $gateway}]
    ' >/dev/null || die 'recovery-egress Docker network drifted'
  [[ -d /sys/class/net/$bridge ]] || die 'recovery-egress bridge is absent'
}

ensure_network() {
  if ! "$docker" network inspect "$network" >/dev/null 2>&1; then
    "$docker" network create \
      --driver bridge \
      --subnet "$subnet" \
      --gateway "$gateway" \
      --label topomare.owner=rockingest \
      --label topomare.network-policy=restricted-egress-v1 \
      --label topomare.egress-class=recovery \
      --opt com.docker.network.bridge.name="$bridge" \
      --opt com.docker.network.bridge.enable_ip_masquerade=true \
      --opt com.docker.network.bridge.enable_icc=false \
      --opt com.docker.network.bridge.host_binding_ipv4=127.0.0.1 \
      "$network" >/dev/null
  fi
  validate_network
}

install_boot_boundary() {
  local source_path source_sha installed_sha staging
  source_path=$(readlink -e -- "$0")
  [[ -f $source_path && ! -L $source_path ]] || die 'recovery-egress source is not a regular file'
  source_sha=$(sha256sum -- "$source_path" | awk '{print $1}')
  if [[ $source_path != "$installed_path" ]]; then
    install -o 0 -g 0 -m 0555 -- "$source_path" "$installed_path"
  fi
  installed_sha=$(sha256sum -- "$installed_path" | awk '{print $1}')
  [[ $installed_sha == "$source_sha" ]] || die 'installed recovery-egress guard differs from source'
  install -d -o 0 -g 0 -m 0755 -- "$unit_dropin_directory"
  staging=$(mktemp "$unit_dropin_directory/.20-recovery-egress.XXXXXX")
  printf '[Service]\nExecStart=%s --apply\n' "$installed_path" >"$staging"
  chown 0:0 "$staging"
  chmod 0644 "$staging"
  mv -f -- "$staging" "$unit_dropin"
  "$systemctl" daemon-reload
}

validate_boot_boundary() {
  "$systemctl" is-enabled --quiet "$firewall_unit" ||
    die 'Rockingest egress firewall service is not enabled'
  "$systemctl" is-active --quiet "$firewall_unit" ||
    die 'Rockingest egress firewall service is not active'
  [[ -f $installed_path && ! -L $installed_path \
     && $(stat -c %u:%g:%a -- "$installed_path") == 0:0:555 \
     && $(sha256sum -- "$installed_path" | awk '{print $1}') == \
        $(sha256sum -- "$(readlink -e -- "$0")" | awk '{print $1}') ]] ||
    die 'installed recovery-egress guard differs from the reviewed source'
  [[ -f $unit_dropin && ! -L $unit_dropin \
     && $(stat -c %u:%g:%a -- "$unit_dropin") == 0:0:644 \
     && $(<"$unit_dropin") == $'[Service]\nExecStart=/usr/local/libexec/topomare-rockingest-recovery-egress --apply' ]] ||
    die 'recovery-egress boot drop-in is absent or drifted'
  local docker_requires docker_after
  docker_requires=$("$systemctl" show --property Requires --value docker.service)
  docker_after=$("$systemctl" show --property After --value docker.service)
  [[ " $docker_requires " == *" $firewall_unit "* \
     && " $docker_after " == *" $firewall_unit "* ]] ||
    die 'Docker does not require the Rockingest egress guard'
}

prepare() {
  require_root
  install_boot_boundary
  # The existing firewall service is a hard Docker dependency. Restarting it
  # would intentionally restart the whole container runtime, so apply this
  # additive table directly now; the ordered unit drop-in handles future boots.
  # Install the drop policy before creating its bridge so first provisioning
  # never exposes an unrestricted interface, even briefly.
  apply_firewall
  ensure_network
  validate_boot_boundary
  validate_firewall
  validate_network
  printf 'Rockingest recovery egress is pinned to %s:%s.\n' "$target" "$target_port"
}

validate() {
  require_root
  validate_boot_boundary
  validate_firewall
  validate_network
  printf 'Rockingest recovery egress is pinned to %s:%s.\n' "$target" "$target_port"
}

case "$mode" in
  --apply)
    [[ $# == 1 ]] || die 'usage: --apply'
    apply_firewall
    ;;
  --prepare)
    [[ $# == 1 ]] || die 'usage: --prepare'
    prepare
    ;;
  --check)
    [[ $# == 1 ]] || die 'usage: --check'
    validate
    ;;
  --render)
    [[ $# == 1 ]] || die 'usage: --render'
    render_policy
    ;;
  *) die 'usage: provision-recovery-egress.sh --apply|--prepare|--check|--render' ;;
esac

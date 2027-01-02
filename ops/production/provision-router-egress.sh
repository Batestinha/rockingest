#!/usr/bin/env bash
# Restricted egress for the private RockSuite AI router (services/ai-router).
#
# The router signs in to provider subscriptions and calls them. It must not sit
# on the Codex subscription network: that boundary belongs to the Codex workers
# and reaches OpenAI sign-in only, so a Claude sign-in can never exchange its
# code there. This network allows HTTPS to the OpenAI subscription hosts, to
# Anthropic and to the API endpoints of the router's built-in providers, and
# nothing else.
#
# The table is applied by rocksuite-ai.service before the router starts. It is
# not part of the firewall unit that Docker requires, so a DNS failure here
# keeps the router down and leaves Docker and every other service alone.
#
# The firewall allows addresses, and provider names move between addresses.
# Each start therefore also writes a Compose file that pins every allowed name
# to the addresses just allowed, so the router never resolves a name to an
# address its firewall drops. A restart of the unit refreshes both.
set -Eeuo pipefail
umask 077

readonly mode=${1:-}
readonly docker=/usr/bin/docker
readonly nft=/usr/sbin/nft
readonly jq=/usr/bin/jq
readonly systemctl=/usr/bin/systemctl
readonly network=topomare-rocksuite-ai-egress-v1
readonly bridge=rocksuite-ai0
readonly subnet=10.252.1.160/28
readonly gateway=10.252.1.161
readonly firewall_family=inet
readonly firewall_table=topomare_rocksuite_ai_egress
readonly runtime_receipt=/run/topomare-rocksuite-ai-egress-firewall.sha256
readonly installed_path=/usr/local/libexec/topomare-rocksuite-ai-egress
readonly router_unit=rocksuite-ai.service
readonly router_container=rocksuite-ai-ai-router-1
readonly pins_file=/run/topomare-rocksuite-ai-egress.compose.yaml
readonly -a openai_hosts=(auth.openai.com chatgpt.com)
readonly -a anthropic_hosts=(platform.claude.com api.anthropic.com)
# Anthropic's published inbound ranges. A DNS answer that moves inside them
# keeps working without a restart.
readonly -a anthropic_ranges=(160.79.104.0/23 153.61.224.0/22)
# The API endpoint of every built-in provider: each endpoint host in
# packages/core/src/providerRegistry.json, and OpenRouter. api.anthropic.com is
# in the Anthropic list. A test keeps this list equal to the registry. An
# endpoint added in targets.json needs its host added here first.
readonly -a api_hosts=(
  api.openai.com generativelanguage.googleapis.com api.x.ai api.deepseek.com
  dashscope-intl.aliyuncs.com api.mistral.ai api.meta.ai api.moonshot.ai
  api.cohere.com api.z.ai api.minimax.io openrouter.ai
)
# Docker cannot change a network label, so the label names the class and
# --hosts prints the names.
readonly hosts_label=ai-provider-endpoints

openai_ipv4_elements=
anthropic_ipv4_elements=
api_ipv4_elements=
pin_entries=

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

require_root() {
  [[ $EUID == 0 ]] || die 'router-egress administration requires root'
}

resolve_public_ipv4() {
  local hostname=$1 address first second third fourth
  local -a addresses=()
  mapfile -t addresses < <(
    getent ahostsv4 "$hostname" |
      awk '$2 == "STREAM" { print $1 }' |
      sort -Vu
  )
  [[ ${#addresses[@]} -ge 1 && ${#addresses[@]} -le 16 ]] ||
    die "$hostname has no bounded public IPv4 answer set"
  for address in "${addresses[@]}"; do
    IFS=. read -r first second third fourth <<<"$address"
    [[ $first =~ ^[0-9]+$ && $second =~ ^[0-9]+$ && $third =~ ^[0-9]+$ && $fourth =~ ^[0-9]+$ \
       && $first -le 255 && $second -le 255 && $third -le 255 && $fourth -le 255 \
       && $first -ne 0 && $first -ne 10 && $first -ne 127 && $first -lt 224 \
       && ! ( $first -eq 100 && $second -ge 64 && $second -le 127 ) \
       && ! ( $first -eq 169 && $second -eq 254 ) \
       && ! ( $first -eq 172 && $second -ge 16 && $second -le 31 ) \
       && ! ( $first -eq 192 && $second -eq 168 ) \
       && ! ( $first -eq 198 && ( $second -eq 18 || $second -eq 19 ) ) ]] ||
      die "$hostname resolved outside the public IPv4 boundary"
  done
  printf '%s\n' "${addresses[@]}"
}

in_anthropic_range() {
  local first second third fourth
  IFS=. read -r first second third fourth <<<"$1"
  [[ ( $first -eq 160 && $second -eq 79 && $third -ge 104 && $third -le 105 ) \
     || ( $first -eq 153 && $second -eq 61 && $third -ge 224 && $third -le 227 ) ]]
}

load_dns_sets() {
  local hostname output address
  local -a openai=() anthropic=("${anthropic_ranges[@]}") api=() pins=()
  for hostname in "${openai_hosts[@]}"; do
    output=$(resolve_public_ipv4 "$hostname") || return
    while IFS= read -r address; do
      openai+=("$address")
      pins+=("$hostname:$address")
    done <<<"$output"
  done
  for hostname in "${anthropic_hosts[@]}"; do
    output=$(resolve_public_ipv4 "$hostname") || return
    while IFS= read -r address; do
      # An interval set rejects an element that a range already contains.
      in_anthropic_range "$address" || anthropic+=("$address")
    done <<<"$output"
  done
  for hostname in "${api_hosts[@]}"; do
    # One provider's DNS must not keep the router down. A name without a usable
    # answer stays blocked until the next start.
    if ! output=$(resolve_public_ipv4 "$hostname" 2>/dev/null); then
      printf 'warning: %s has no usable public IPv4 answer and stays blocked until the next start\n' "$hostname" >&2
      continue
    fi
    while IFS= read -r address; do
      api+=("$address")
      pins+=("$hostname:$address")
    done <<<"$output"
  done
  openai_ipv4_elements=$(printf '%s\n' "${openai[@]}" | sort -Vu | paste -sd, -)
  anthropic_ipv4_elements=$(printf '%s\n' "${anthropic[@]}" | sort -Vu | paste -sd, -)
  api_ipv4_elements=$(printf '%s\n' "${api[@]}" | sort -Vu | paste -sd, -)
  # Anthropic names are not pinned: their published ranges are allowed whole.
  pin_entries=$(printf '%s\n' "${pins[@]}")
  [[ -n $openai_ipv4_elements && -n $anthropic_ipv4_elements ]] ||
    die 'router-egress DNS sets are incomplete'
}

render_pins() {
  [[ -n $pin_entries ]] || load_dns_sets
  local entry
  printf '%s\n' \
    '# Written by topomare-rocksuite-ai-egress --apply on every start. Do not edit.' \
    '# The router resolves these names to exactly the addresses its firewall allows.' \
    'services:' '  ai-router:' '    extra_hosts:'
  while IFS= read -r entry; do
    printf '      - "%s"\n' "$entry"
  done <<<"$pin_entries"
}

render_policy() {
  [[ -n $openai_ipv4_elements && -n $anthropic_ipv4_elements ]] || load_dns_sets
  local api_elements=
  # nft rejects an empty element list.
  [[ -z $api_ipv4_elements ]] || api_elements="elements = { ${api_ipv4_elements} }"
  cat <<EOF
add table ${firewall_family} ${firewall_table}
delete table ${firewall_family} ${firewall_table}

table ${firewall_family} ${firewall_table} {
  set openai_subscription_ipv4 {
    type ipv4_addr
    elements = { ${openai_ipv4_elements} }
  }

  set anthropic_ipv4 {
    type ipv4_addr
    flags interval
    elements = { ${anthropic_ipv4_elements} }
  }

  set provider_api_ipv4 {
    type ipv4_addr
    ${api_elements}
  }

  chain constrain_forward {
    type filter hook forward priority -5; policy accept;
    iifname "${bridge}" ip saddr ${subnet} ip daddr @openai_subscription_ipv4 tcp dport 443 ct state new,established counter accept
    iifname "${bridge}" ip saddr ${subnet} ip daddr @anthropic_ipv4 tcp dport 443 ct state new,established counter accept
    iifname "${bridge}" ip saddr ${subnet} ip daddr @provider_api_ipv4 tcp dport 443 ct state new,established counter accept
    iifname "${bridge}" counter drop
  }

  chain deny_host_input {
    type filter hook input priority -5; policy accept;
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
  local digest pins_digest staging
  digest=$(canonical_firewall_hash)
  pins_digest=$(sha256sum -- "$pins_file" | awk '{print $1}')
  staging=$(mktemp /run/topomare-rocksuite-ai-egress-firewall.XXXXXX)
  printf '%s\n%s\n' "$digest" "$pins_digest" >"$staging"
  chown 0:0 "$staging"
  chmod 0600 "$staging"
  mv -f -- "$staging" "$runtime_receipt"
}

apply_firewall() {
  require_root
  local policy pins status=0
  load_dns_sets
  policy=$(mktemp /run/topomare-rocksuite-ai-egress.XXXXXX.nft)
  pins=$(mktemp /run/topomare-rocksuite-ai-egress.XXXXXX.yaml)
  render_policy >"$policy" || status=$?
  render_pins >"$pins" || status=$?
  if [[ $status == 0 ]]; then "$nft" --check --file "$policy" || status=$?; fi
  if [[ $status == 0 ]]; then "$nft" --file "$policy" || status=$?; fi
  if [[ $status == 0 ]]; then
    chown 0:0 "$pins" && chmod 0600 "$pins" && mv -f -- "$pins" "$pins_file" || status=$?
  fi
  rm -f -- "$policy" "$pins"
  [[ $status == 0 ]] || return "$status"
  write_runtime_receipt
}

validate_firewall() {
  require_root
  [[ -f $runtime_receipt && ! -L $runtime_receipt \
     && $(stat -c %u:%g:%a -- "$runtime_receipt") == 0:0:600 ]] ||
    die 'router-egress runtime receipt is missing or unsafe'
  local expected expected_pins actual
  { IFS= read -r expected && IFS= read -r expected_pins; } <"$runtime_receipt" ||
    die 'router-egress runtime receipt is incomplete: restart the router unit'
  actual=$(canonical_firewall_hash)
  [[ $expected =~ ^[a-f0-9]{64}$ && $actual == "$expected" ]] ||
    die 'live router-egress firewall differs from the applied policy'
  [[ -f $pins_file && ! -L $pins_file \
     && $(stat -c %u:%g:%a -- "$pins_file") == 0:0:600 \
     && $(sha256sum -- "$pins_file" | awk '{print $1}') == "$expected_pins" ]] ||
    die 'the router address pins differ from the applied policy'
}

validate_network() {
  "$docker" network inspect "$network" | "$jq" -e \
    --arg name "$network" --arg subnet "$subnet" --arg gateway "$gateway" \
    --arg bridge "$bridge" --arg hosts "$hosts_label" '
      length == 1 and .[0].Name == $name and .[0].Driver == "bridge"
      and .[0].Scope == "local" and .[0].Internal == false
      and .[0].EnableIPv6 == false and .[0].Attachable == false
      and .[0].Ingress == false
      and .[0].Labels == {
        "topomare.allowed-tls-hosts": $hosts,
        "topomare.default-action": "deny",
        "topomare.egress-class": "ai-router",
        "topomare.network-policy": "restricted-egress-v1",
        "topomare.owner": "rockingest",
        "topomare.telemetry": "deny",
        "topomare.updates": "deny"
      }
      and .[0].Options == {
        "com.docker.network.bridge.enable_icc": "false",
        "com.docker.network.bridge.enable_ip_masquerade": "true",
        "com.docker.network.bridge.host_binding_ipv4": "127.0.0.1",
        "com.docker.network.bridge.name": $bridge
      }
      and .[0].IPAM.Driver == "default" and .[0].IPAM.Options == {}
      and (.[0].IPAM.Config | map(if .IPRange == "" then del(.IPRange) else . end)) == [{"Subnet": $subnet, "Gateway": $gateway}]
    ' >/dev/null || die 'router-egress Docker network drifted'
  [[ -d /sys/class/net/$bridge ]] || die 'router-egress bridge is absent'
}

ensure_network() {
  if ! "$docker" network inspect "$network" >/dev/null 2>&1; then
    "$docker" network create \
      --driver bridge \
      --subnet "$subnet" \
      --gateway "$gateway" \
      --label topomare.owner=rockingest \
      --label topomare.network-policy=restricted-egress-v1 \
      --label topomare.egress-class=ai-router \
      --label "topomare.allowed-tls-hosts=$hosts_label" \
      --label topomare.default-action=deny \
      --label topomare.telemetry=deny \
      --label topomare.updates=deny \
      --opt com.docker.network.bridge.name="$bridge" \
      --opt com.docker.network.bridge.enable_ip_masquerade=true \
      --opt com.docker.network.bridge.enable_icc=false \
      --opt com.docker.network.bridge.host_binding_ipv4=127.0.0.1 \
      "$network" >/dev/null
  fi
  validate_network
}

install_guard() {
  local source_path
  source_path=$(readlink -e -- "$0")
  [[ -f $source_path && ! -L $source_path ]] || die 'router-egress source is not a regular file'
  if [[ $source_path != "$installed_path" ]]; then
    install -o 0 -g 0 -m 0555 -- "$source_path" "$installed_path"
  fi
  [[ $(sha256sum -- "$installed_path" | awk '{print $1}') == \
     $(sha256sum -- "$source_path" | awk '{print $1}') ]] ||
    die 'installed router-egress guard differs from source'
}

validate_attachment() {
  # Compose keeps an existing container when only the external network name
  # changes. A router left on another network is then restricted by that
  # network's rules and not by this guard.
  local attached
  attached=$("$docker" inspect --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}' "$router_container" 2>/dev/null) || return 0
  [[ $attached == "$network " ]] ||
    die "the router container is attached to '${attached% }': stop the unit, remove that container and start the unit"
  # Applying the guard again while the router runs can allow other addresses
  # than the ones the running container pins.
  local pinned expected
  pinned=$("$docker" inspect --format '{{range .HostConfig.ExtraHosts}}{{println .}}{{end}}' "$router_container" |
    tr '=' ':' | sed '/^$/d' | sort)
  expected=$(sed -n 's/^      - "\(.*\)"$/\1/p' "$pins_file" | sort)
  [[ -n $expected && $pinned == "$expected" ]] ||
    die 'the router container pins other addresses than its firewall allows: restart the router unit'
}

validate_start_boundary() {
  [[ -f $installed_path && ! -L $installed_path \
     && $(stat -c %u:%g:%a -- "$installed_path") == 0:0:555 \
     && $(sha256sum -- "$installed_path" | awk '{print $1}') == \
        $(sha256sum -- "$(readlink -e -- "$0")" | awk '{print $1}') ]] ||
    die 'installed router-egress guard differs from the reviewed source'
  # Without this the bridge would be unrestricted after a reboot.
  [[ $("$systemctl" show --property ExecStartPre --value "$router_unit") == *"path=$installed_path ; argv[]=$installed_path --apply "* ]] ||
    die 'the router unit does not apply its egress guard before starting'
  [[ $("$systemctl" show --property ExecStart --value "$router_unit") == *" -f $pins_file "* ]] ||
    die 'the router unit does not load the address pins'
}

print_hosts() {
  printf '%s\n' "${openai_hosts[@]}" "${anthropic_hosts[@]}" "${api_hosts[@]}"
}

summary() {
  printf 'RockSuite AI router egress is limited to the %s provider hosts that --hosts lists.\n' \
    "$(print_hosts | wc -l)"
}

prepare() {
  require_root
  install_guard
  # Install the drop policy before creating its bridge so first provisioning
  # never exposes an unrestricted interface, even briefly.
  apply_firewall
  ensure_network
  validate_firewall
  validate_network
  summary
}

validate() {
  require_root
  validate_start_boundary
  validate_firewall
  validate_network
  validate_attachment
  summary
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
  --review-dns)
    [[ $# == 1 ]] || die 'usage: --review-dns'
    load_dns_sets
    printf 'RockSuite AI router egress DNS sets are public and bounded.\n'
    ;;
  --render)
    [[ $# == 1 ]] || die 'usage: --render'
    load_dns_sets
    render_policy
    ;;
  --render-pins)
    [[ $# == 1 ]] || die 'usage: --render-pins'
    load_dns_sets
    render_pins
    ;;
  --hosts)
    [[ $# == 1 ]] || die 'usage: --hosts'
    print_hosts
    ;;
  *) die 'usage: provision-router-egress.sh --apply|--prepare|--check|--review-dns|--render|--render-pins|--hosts' ;;
esac

#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $(id -u) == 0 && $# == 0 ]] || exit 77
exec 9>/run/topomare/heavy-work.lock
flock --nonblock --conflict-exit-code 75 9
installed=/usr/local/libexec/topomare-rockingest-release
network=topomare-rockingest-automation-egress-v1
receipt=/srv/topomare-data/release-authority/artifacts/github-egress-retirement.json
if docker network inspect "$network" >/dev/null 2>&1; then
  current=$(docker network inspect "$network")
  jq -e 'length == 1 and .[0].Name == "topomare-rockingest-automation-egress-v1"
    and .[0].Driver == "bridge" and .[0].Labels["topomare.owner"] == "rockingest"
    and .[0].Labels["topomare.network-policy"] == "restricted-egress-v1"
    and .[0].Labels["topomare.egress-class"] == "automation"
    and .[0].Options["com.docker.network.bridge.name"] == "rockingest-aut0"
    and (.[0].IPAM.Config | map(if .IPRange == "" then del(.IPRange) else . end))
      == [{Subnet:"10.252.1.144/28",Gateway:"10.252.1.145"}]' <<<"$current" >/dev/null
  hosts=$(jq -er '.[0].Labels["topomare.allowed-tls-hosts"]' <<<"$current")
  if [[ $hosts != auth.openai.com,chatgpt.com ]]; then
    [[ $hosts == api.github.com,auth.openai.com,chatgpt.com,github.com ]] || exit 65
    jq -e '.[0].Containers == {}' <<<"$current" >/dev/null || {
      printf 'automation network is busy; defer GitHub retirement\n' >&2; exit 75;
    }
    # Install the stricter packet policy before recreating the empty network.
    install -o 0 -g 0 -m 0555 "$installed/ops/production/restricted-egress-firewall" \
      /usr/local/libexec/topomare-rockingest-restricted-egress
    /usr/local/libexec/topomare-rockingest-restricted-egress apply
    docker network rm "$network" >/dev/null
  fi
fi
install -o 0 -g 0 -m 0555 "$installed/ops/production/restricted-egress-firewall" \
  /usr/local/libexec/topomare-rockingest-restricted-egress
/usr/local/libexec/topomare-rockingest-restricted-egress prepare
/usr/local/libexec/topomare-rockingest-restricted-egress validate
for unit in topomare-rockingest-deploy-ssh.service topomare-rockingest-deploy-tunnel.service; do
  if [[ $(systemctl show --value --property LoadState "$unit") != not-found ]]; then
    systemctl disable --now "$unit"
  fi
done
jq -n --arg when "$(date -u +%FT%TZ)" \
  --arg policy "$(sha256sum /usr/local/libexec/topomare-rockingest-restricted-egress | cut -d' ' -f1)" \
  '{schemaVersion:"rockingest.github-egress-retirement.v1",completedAt:$when,policySha256:$policy,
    automationAllowedTlsHosts:["auth.openai.com","chatgpt.com"],githubDeliveryEnabled:false}' > "$receipt.pending"
mv "$receipt.pending" "$receipt"
printf 'GitHub automation egress and delivery are retired\n'

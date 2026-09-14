#!/usr/bin/env bash
# Same explicitly installed operator authority as the coordinated release verifier.
local_release_trust_path() {
  [[ $1 == /etc/topomare/trust/local-release.allowed-signers \
     || $1 == /etc/topomare/trust/host-local-release.allowed-signers ]]
}
verify_local_release_blob() {
  local blob=$1 signature=$2 profile=/etc/topomare/host-profile.json
  local principal namespace trust expected mode local_input blob_sha signature_sha
  [[ $(id -u) == 0 && -f $profile && ! -L $profile ]] || return 77
  [[ $(stat -c '%u:%g:%h' -- "$profile") == 0:0:1 ]] || return 77
  mode=$(stat -c %a -- "$profile"); (( (8#$mode & 8#022) == 0 )) || return 77
  principal=$(jq -er '.security.localReleaseSigner.principal' "$profile") || return 65
  namespace=$(jq -er '.security.localReleaseSigner.namespace' "$profile") || return 65
  trust=$(jq -er '.security.localReleaseSigner.allowedSignersFile' "$profile") || return 65
  expected=$(jq -er '.security.localReleaseSigner.allowedSignersSha256' "$profile") || return 65
  [[ $principal =~ ^[a-z0-9][a-z0-9._-]{2,79}$ && $namespace == topomare-local-release-v1 \
     && $expected =~ ^[a-f0-9]{64}$ ]] && local_release_trust_path "$trust" || return 65
  for local_input in "$trust" "$blob" "$signature"; do
    [[ -f $local_input && ! -L $local_input && $(realpath -e -- "$local_input") == "$local_input" \
       && $(stat -c '%u:%g:%h' -- "$local_input") == 0:0:1 ]] || return 77
    mode=$(stat -c %a -- "$local_input"); (( (8#$mode & 8#022) == 0 )) || return 77
  done
  [[ $(stat -c %s -- "$trust") -gt 0 && $(stat -c %s -- "$trust") -le 16384 \
     && $(stat -c %s -- "$signature") -gt 0 && $(stat -c %s -- "$signature") -le 16384 ]] || return 65
  [[ $(sha256sum -- "$trust" | awk '{print $1}') == "$expected" ]] || return 65
  blob_sha=$(sha256sum -- "$blob" | awk '{print $1}')
  signature_sha=$(sha256sum -- "$signature" | awk '{print $1}')
  /usr/bin/ssh-keygen -Y verify -f "$trust" -I "$principal" -n "$namespace" -s "$signature" <"$blob" || return 65
  [[ $(sha256sum -- "$trust" | awk '{print $1}') == "$expected" \
     && $(sha256sum -- "$blob" | awk '{print $1}') == "$blob_sha" \
     && $(sha256sum -- "$signature" | awk '{print $1}') == "$signature_sha" ]] || return 65
}

# Only after the caller verifies BOTH existing local bundle/inventory signatures.
# No GitHub runner/certificate identity is invented for this locally built API.
verify_local_image_receipt() {
  local receipt=$1 inventory=$2 role=$3 expected_principal=$4
  /usr/bin/node /usr/local/libexec/topomare-rockingest-release/scripts/validate-local-release.mjs \
    "$inventory" "$receipt" "$role" "$expected_principal"
}

verify_local_api_image_receipt() {
  local receipt=$1 inventory=$2 role=$3 expected_principal=$4
  [[ $role == api ]] || return 65
  jq -e --arg role "$role" --arg principal "$expected_principal" --slurpfile inventory "$inventory" '
    .schemaVersion == "rockingest.local-api-probe-image.v1"
    and (keys == (["schemaVersion","verifiedAt","source","role","immutableReference","digest","imageId",
      "baseReference","baseImageId","probeSha256","buildReceiptSha256","signerPrincipal"] | sort))
    and .role == $role and .source == $inventory[0].source
    and .signerPrincipal == $principal
    and .immutableReference == ($inventory[0].artifacts[] | select(.role == $role) | .reference)
    and .digest == ($inventory[0].artifacts[] | select(.role == $role) | .digest)
    and (.digest | test("^sha256:[a-f0-9]{64}$"))
    and .immutableReference == ("ghcr.io/batestinha/rockingest-api@" + .digest)
    and (.baseReference | test("^ghcr.io/batestinha/rockingest-api@sha256:[a-f0-9]{64}$"))
    and (.imageId | test("^sha256:[a-f0-9]{64}$")) and (.baseImageId | test("^sha256:[a-f0-9]{64}$"))
    and (.probeSha256 | test("^[a-f0-9]{64}$")) and (.buildReceiptSha256 | test("^[a-f0-9]{64}$"))
  ' "$receipt" >/dev/null
}

verify_local_browser_image_receipt() {
  local receipt=$1 inventory=$2 role=$3 expected_principal=$4
  [[ $role == api || $role == web || $role == gateway ]] || return 65
  jq -e --arg role "$role" --arg principal "$expected_principal" --slurpfile inventory "$inventory" '
    .schemaVersion == "rockingest.local-browser-image.v1"
    and (keys == (["schemaVersion","verifiedAt","source","role","immutableReference","digest","imageId",
      "dockerfile","dockerfileSha256","buildReceiptSha256","signerPrincipal"] | sort))
    and .role == $role and .source == $inventory[0].source
    and .signerPrincipal == $principal
    and (.verifiedAt | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\\.[0-9]{3}Z$"))
    and .immutableReference == ($inventory[0].artifacts[] | select(.role == $role) | .reference)
    and .digest == ($inventory[0].artifacts[] | select(.role == $role) | .digest)
    and (.digest | test("^sha256:[a-f0-9]{64}$"))
    and .immutableReference == ("ghcr.io/batestinha/rockingest-" + $role + "@" + .digest)
    and (.imageId | test("^sha256:[a-f0-9]{64}$"))
    and .dockerfile == (if $role == "gateway" then "ops/images/Dockerfile.gateway" else "apps/" + $role + "/Dockerfile" end)
    and (.dockerfileSha256 | test("^[a-f0-9]{64}$"))
    and (.buildReceiptSha256 | test("^[a-f0-9]{64}$"))
  ' "$receipt" >/dev/null
}

#!/bin/bash -p
set -Eeuo pipefail
umask 077

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
export DOCKER_HOST=unix:///run/topomare/recovery-docker.sock
unset BASH_ENV CDPATH ENV GLOBIGNORE

readonly identity=topomare-recovery-executor
readonly identity_uid=62013
readonly identity_gid=62013
readonly repository_identity=topomare-recovery
readonly repository_identity_uid=62007
readonly repository_identity_gid=62007
readonly installed_provisioner=/usr/local/libexec/topomare-rockingest-provision-recovery-executor
readonly installed_outer=/usr/local/libexec/topomare-rockingest-recovery-executor-ssh
readonly installed_image_importer=/usr/local/libexec/topomare-rockingest-local-recovery-image
readonly installed_launcher=/usr/local/libexec/topomare-rockingest-recovery-executor-launcher
readonly config_root=/etc/topomare/recovery-node
readonly client_public_key=$config_root/rockingest-executor-client.pub
readonly host_private_key=$config_root/rockingest-executor-host-ed25519
readonly host_public_key=$host_private_key.pub
readonly authorized_keys=/etc/topomare/recovery-executor-local/authorized-keys
readonly known_hosts=$config_root/rockingest-executor-known-hosts
readonly sshd_config=$config_root/rockingest-executor-sshd_config
readonly firewall_config=$config_root/rockingest-executor-firewall.nft
readonly tmpfiles_config=/etc/tmpfiles.d/topomare-rockingest-recovery-executor.conf
readonly firewall_unit=topomare-rockingest-recovery-executor-firewall.service
readonly ssh_unit=topomare-rockingest-recovery-executor-ssh.service
readonly firewall_unit_sha256=99b87efb82416d1be97747a495552560eb795590b676fdb0d5f329cbddba4be9
readonly ssh_unit_sha256=6a7806ab22ba8ab3959a22433fb26128fe2dbc245c397a60f1e87e56a6131e75
readonly recovery_manager=/usr/local/libexec/topomare-recovery-node
readonly cosign=/usr/local/bin/cosign
readonly docker=/usr/bin/docker
readonly docker_socket=/run/topomare/recovery-docker.sock
readonly script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

die() {
  printf 'Rockingest recovery-executor provisioning: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'usage: %s apply|check --recovery-profile FILE --executor-contract FILE\n' "$0" >&2
  exit 64
}

[[ $# == 5 ]] || usage
mode=$1
shift
recovery_profile=
executor_contract=
while (( $# > 0 )); do
  case "$1" in
    --recovery-profile)
      [[ $# -ge 2 && -z $recovery_profile ]] || usage
      recovery_profile=$2
      shift 2
      ;;
    --executor-contract)
      [[ $# -ge 2 && -z $executor_contract ]] || usage
      executor_contract=$2
      shift 2
      ;;
    *)
      usage
      ;;
  esac
done
[[ $mode == apply || $mode == check ]] || usage
[[ $(id -u) == 0 ]] || die "$mode requires root"

require_root_input() {
  local path=$1 label=$2 metadata file_mode
  [[ -f $path && ! -L $path ]] || die "$label must be a direct regular file"
  metadata=$(stat -c '%u:%g:%h' -- "$path")
  file_mode=$(stat -c %a -- "$path")
  [[ $metadata == 0:0:1 && $file_mode =~ ^[0-7]{3,4}$ \
     && $(( 8#$file_mode & 8#022 )) == 0 ]] \
    || die "$label must be root-owned, singly linked, and not group/other writable"
}

safe_managed_target() {
  local path=$1
  if [[ -e $path || -L $path ]]; then
    [[ -f $path && ! -L $path \
       && $(stat -c '%u:%g:%h' -- "$path") == 0:0:1 ]] \
      || die "managed target is indirect, foreign, or multiply linked: $path"
  fi
}

require_root_input "$recovery_profile" 'recovery-node profile'
require_root_input "$executor_contract" 'recovery-executor contract'
[[ -x $recovery_manager && -f $recovery_manager && ! -L $recovery_manager ]] \
  || die 'the validated recovery-node manager is unavailable'
profile_receipt=$("$recovery_manager" validate --profile "$recovery_profile") \
  || die 'the recovery-node profile failed validation'
profile_sha=$(jq -er '.sha256' <<<"$profile_receipt")

jq -e '
  keys == ["endpoint", "forcedCommand", "hostKeyFile", "mode", "port", "schemaVersion", "user"]
  and .schemaVersion == "topomare.recovery-executor.v1"
  and .mode == "pinned-ssh"
  and (.endpoint | type == "string" and test("^[0-9]{1,3}(\\.[0-9]{1,3}){3}$"))
  and (.port | type == "number" and floor == . and . >= 1024 and . <= 65535)
  and .user == "topomare-recovery-executor"
  and .hostKeyFile == "/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-known-hosts"
  and .forcedCommand == "topomare-rockingest-recovery-executor-ssh"
' "$executor_contract" >/dev/null \
  || die 'executor contract is not the pinned-SSH topomare.recovery-executor.v1 interface'

endpoint=$(jq -er .endpoint "$executor_contract")
port=$(jq -er .port "$executor_contract")
allowed_client=$(jq -er .network.allowedClientIpv4 "$recovery_profile")
[[ $endpoint == "$(jq -er .network.listenAddress "$recovery_profile")" ]] \
  || die 'executor endpoint differs from the recovery-node listen address'

check_selinux_port() {
  if command -v selinuxenabled >/dev/null && selinuxenabled; then
    command -v semanage >/dev/null || die 'SELinux port management is unavailable'
    # Read policy without semanage's writable database lock: service preflight
    # runs with ProtectSystem=strict.
    python3 -c 'import sepolicy, sys; port=int(sys.argv[1]); sys.exit(not any(
      p["type"] == "ssh_port_t" and p["protocol"] == "tcp" and p["low"] <= port <= p["high"]
      for p in sepolicy.info(sepolicy.PORT)))' "$port"
  fi
}

working_parent=/run
if [[ $mode == check ]]; then
  working_parent=/run/topomare/recovery-executor
  [[ -d $working_parent && ! -L $working_parent ]] \
    || die 'executor runtime directory is unavailable'
fi
working=$(mktemp -d "$working_parent/.rockingest-executor-provision.XXXXXXXX")
cleanup() {
  local status=$?
  case "${working:-}" in
    /run/.rockingest-executor-provision.*|/run/topomare/recovery-executor/.rockingest-executor-provision.*)
      rm -rf -- "$working"
      ;;
    *)
      printf 'refused unsafe recovery-executor provisioning cleanup\n' >&2
      status=70
      ;;
  esac
  exit "$status"
}
trap cleanup EXIT

render_sshd_config() {
  cat <<EOF
Port $port
AddressFamily inet
ListenAddress $endpoint
PidFile /run/topomare-rockingest-recovery-executor-sshd/sshd.pid

HostKey $host_private_key
HostKeyAlgorithms ssh-ed25519
AuthorizedKeysFile $authorized_keys
AuthenticationMethods publickey
PubkeyAuthentication yes
PubkeyAcceptedAlgorithms ssh-ed25519
PasswordAuthentication no
KbdInteractiveAuthentication no
ChallengeResponseAuthentication no
UsePAM no
PermitRootLogin no
AllowUsers $identity
PermitEmptyPasswords no
StrictModes yes
IgnoreRhosts yes
HostbasedAuthentication no

PermitUserEnvironment no
PermitUserRC no
AllowAgentForwarding no
AllowTcpForwarding no
AllowStreamLocalForwarding no
GatewayPorts no
PermitTunnel no
X11Forwarding no
PermitTTY no
DisableForwarding yes

MaxAuthTries 2
MaxSessions 1
LoginGraceTime 20
ClientAliveInterval 30
ClientAliveCountMax 1
TCPKeepAlive no
PrintMotd no
PrintLastLog no
UseDNS no
LogLevel VERBOSE

ForceCommand $installed_outer
EOF
}

render_firewall() {
  cat <<EOF
# Generated from topomare.recovery-executor.v1; do not edit on a host.
add table inet topomare_rockingest_recovery_executor
delete table inet topomare_rockingest_recovery_executor
table inet topomare_rockingest_recovery_executor {
  chain input {
    type filter hook input priority -4; policy accept;
    ip saddr $allowed_client tcp dport $port accept
    tcp dport $port drop
  }
}
EOF
}

render_tmpfiles() {
  printf 'd /run/topomare/recovery-executor 0700 %s %s -\n' "$identity" "$identity"
  printf 'd /run/sshd 0755 root root -\n'
}

direct_file() {
  local path=$1 mode_value=$2
  [[ -f $path && ! -L $path \
     && $(stat -c '%u:%g:%a:%h' -- "$path") == "0:0:$mode_value:1" ]] \
    || die "installed file ownership or mode drifted: $path"
}

identity_in_group() {
  local account=$1 group_id=$2
  id -G "$account" | tr ' ' '\n' | grep -Fx -- "$group_id" >/dev/null
}

has_exact_groups() {
  local account=$1 primary_gid=$2 supplementary_gid=${3:-}
  local -a group_ids
  mapfile -t group_ids < <(id -G "$account" | tr ' ' '\n')
  if [[ -n $supplementary_gid ]]; then
    [[ ${#group_ids[@]} == 2 ]] \
      && identity_in_group "$account" "$primary_gid" \
      && identity_in_group "$account" "$supplementary_gid"
  else
    [[ ${#group_ids[@]} == 1 && ${group_ids[0]} == "$primary_gid" ]]
  fi
}

read_client_key() {
  local -a lines
  mapfile -t lines <"$client_public_key"
  [[ ${#lines[@]} == 1 ]] || die 'executor client public key must contain one line'
  IFS=' ' read -r client_key_type client_key_blob client_key_comment client_key_extra \
    <<<"${lines[0]}"
  [[ $client_key_type == ssh-ed25519 \
     && $client_key_blob =~ ^[A-Za-z0-9+/]+={0,2}$ \
     && -z ${client_key_extra:-} ]] \
    || die 'executor client public key must be one Ed25519 key'
  ssh-keygen -l -E sha256 -f "$client_public_key" | grep -F '(ED25519)' >/dev/null \
    || die 'executor client public key failed Ed25519 validation'
}

render_expected_files() {
  host_public=$(
    ssh-keygen -y -f "$host_private_key" | awk '{print $1 " " $2}'
  )
  [[ $host_public =~ ^ssh-ed25519[[:space:]][A-Za-z0-9+/]+={0,2}$ ]] \
    || die 'executor host private key is not Ed25519'
  printf '%s topomare-rockingest-recovery-executor-host\n' "$host_public" \
    >"$working/host-public"
  printf 'restrict,from="%s",command="%s" %s %s topomare-rockingest-recovery-executor\n' \
    "$allowed_client" "$installed_outer" "$client_key_type" "$client_key_blob" \
    >"$working/authorized-keys"
  printf '[%s]:%s %s\n' "$endpoint" "$port" "$host_public" >"$working/known-hosts"
  render_sshd_config >"$working/sshd-config"
  render_firewall >"$working/firewall"
  render_tmpfiles >"$working/tmpfiles"
}

check_state() {
  local passwd_record repository_passwd_record shadow_record docker_gid cosign_sha
  local expected_cosign_sha shadow_hash shadow_last_change shadow_minimum shadow_maximum
  local shadow_warning shadow_inactive shadow_expiry
  for path_mode in \
    "$installed_provisioner:555" \
    "$installed_outer:555" \
    "$installed_launcher:555" \
    "$installed_image_importer:555" \
    "/etc/systemd/system/$firewall_unit:644" \
    "/etc/systemd/system/$ssh_unit:644" \
    "$sshd_config:600" \
    "$firewall_config:600" \
    "$tmpfiles_config:644" \
    "$authorized_keys:444" \
    "$known_hosts:444" \
    "$host_private_key:600" \
    "$host_public_key:644" \
    "$client_public_key:400"; do
    direct_file "${path_mode%:*}" "${path_mode##*:}"
  done
  [[ $(sha256sum "/etc/systemd/system/$firewall_unit" | awk '{print $1}') == \
       "$firewall_unit_sha256" ]] \
    || die 'installed recovery-executor firewall unit drifted from the signed contract'
  [[ $(sha256sum "/etc/systemd/system/$ssh_unit" | awk '{print $1}') == \
       "$ssh_unit_sha256" ]] \
    || die 'installed recovery-executor SSH unit drifted from the signed contract'
  cmp --silent "$working/host-public" "$host_public_key" \
    || die 'executor host public key differs from its private key'
  cmp --silent "$working/authorized-keys" "$authorized_keys" \
    || die 'executor authorized key differs from the selected client key'
  cmp --silent "$working/known-hosts" "$known_hosts" \
    || die 'executor known-hosts export differs from the selected endpoint and host key'
  cmp --silent "$working/sshd-config" "$sshd_config" \
    || die 'executor sshd configuration drifted'
  cmp --silent "$working/firewall" "$firewall_config" \
    || die 'executor firewall configuration drifted'
  cmp --silent "$working/tmpfiles" "$tmpfiles_config" \
    || die 'executor tmpfiles configuration drifted'

  passwd_record=$(getent passwd "$identity")
  [[ $(cut -d: -f3-7 <<<"$passwd_record") == \
     "$identity_uid:$identity_gid::/nonexistent:$installed_outer" ]] \
    || die 'executor account identity, home, or restricted shell drifted'
  shadow_record=$(getent shadow "$identity")
  IFS=: read -r _ shadow_hash shadow_last_change shadow_minimum shadow_maximum \
    shadow_warning shadow_inactive shadow_expiry _ <<<"$shadow_record"
  [[ $shadow_hash == '$6$'* && $shadow_last_change =~ ^[1-9][0-9]*$ \
     && $shadow_minimum == 0 && $shadow_maximum == 99999 && $shadow_warning == 7 \
     && -z $shadow_inactive && -z $shadow_expiry ]] \
    || die 'executor account must be unlocked, unexpired, and use the unretained random SHA-512 password policy'
  docker_gid=$(getent group docker | cut -d: -f3)
  [[ $docker_gid =~ ^[0-9]+$ && $docker_gid != "$identity_gid" ]] \
    || die 'rootful Docker group is unavailable or collides with the executor identity'
  has_exact_groups "$identity" "$identity_gid" "$docker_gid" \
    || die 'executor account must have only its primary and Docker control groups'
  repository_passwd_record=$(getent passwd "$repository_identity")
  [[ $(cut -d: -f3-7 <<<"$repository_passwd_record") == \
     "$repository_identity_uid:$repository_identity_gid::/nonexistent:/usr/sbin/nologin" ]] \
    || die 'append-only repository identity is absent or drifted'
  has_exact_groups "$repository_identity" "$repository_identity_gid" \
    || die 'append-only repository identity must have no supplementary groups'
  [[ -S $docker_socket && ! -L $docker_socket \
     && $(stat -c '%u:%g:%a:%h' -- "$docker_socket") == "0:$docker_gid:660:1" ]] \
    || die 'rootful Docker socket does not have the reviewed root:docker 0660 boundary'
  [[ -d /run/topomare/recovery-executor \
     && ! -L /run/topomare/recovery-executor \
     && $(stat -c '%u:%g:%a' -- /run/topomare/recovery-executor) == \
        "$identity_uid:$identity_gid:700" ]] \
    || die 'executor runtime directory ownership or mode drifted'
  [[ -d /run/sshd && ! -L /run/sshd \
     && $(stat -c '%u:%g:%a' -- /run/sshd) == 0:0:755 ]] \
    || die 'OpenSSH privilege-separation runtime directory is unavailable'

  [[ -x $cosign && -f $cosign && ! -L $cosign ]] \
    || die 'checksum-pinned cosign is unavailable'
  expected_cosign_sha=$(jq -er .versions.cosign.installedSha256 "$recovery_profile")
  cosign_sha=$(sha256sum "$cosign" | awk '{print $1}')
  [[ $cosign_sha == "$expected_cosign_sha" ]] \
    || die 'installed cosign differs from the recovery-node profile'
  "$cosign" version >/dev/null || die 'installed cosign cannot execute'
  [[ -x $docker && -f $docker && ! -L $docker ]] \
    || die 'rootful Docker client is unavailable'
  systemctl is-active --quiet topomare-rockingest-recovery-docker.service \
    || die 'rootful Docker service is not active'
  [[ $("$docker" info --format '{{.DockerRootDir}}') == /run/topomare/recovery-docker
     && $(findmnt -T /run/topomare/recovery-docker -no FSTYPE) == tmpfs ]] \
    || die 'recovery image cache must use its dedicated tmpfs'
  [[ $(stat -f -c '%S %b' /run/topomare/recovery-docker | awk '{printf "%.0f", $1 * $2}') == 2147483648 ]] \
    || die 'recovery image cache must have its fixed 2 GiB capacity'
  [[ $(findmnt -T /run/topomare/recovery-executor -no FSTYPE) == tmpfs ]] \
    || die 'recovery image input must use tmpfs'

  check_selinux_port || die 'SELinux does not permit SSH on the profiled executor port'

  sshd -t -f "$sshd_config"
  nft --check --file "$firewall_config"

  jq -cnS \
    --arg schemaVersion topomare.rockingest.recovery-executor-state.v1 \
    --arg profileSha256 "$profile_sha" \
    --arg contractSha256 "$(sha256sum "$executor_contract" | awk '{print $1}')" \
    --arg endpoint "$endpoint" \
    --argjson port "$port" \
    --arg user "$identity" \
    --arg clientKeyFingerprint "$(ssh-keygen -l -E sha256 -f "$client_public_key" | awk '{print $2}')" \
    --arg hostKeyFingerprint "$(ssh-keygen -l -E sha256 -f "$host_public_key" | awk '{print $2}')" \
    --arg outerSha256 "$(sha256sum "$installed_outer" | awk '{print $1}')" \
    --arg launcherSha256 "$(sha256sum "$installed_launcher" | awk '{print $1}')" \
    --arg firewallUnitSha256 "$firewall_unit_sha256" \
    --arg sshUnitSha256 "$ssh_unit_sha256" \
    --arg cosignSha256 "$cosign_sha" \
    '{schemaVersion:$schemaVersion,profileSha256:$profileSha256,
      contractSha256:$contractSha256,endpoint:$endpoint,port:$port,user:$user,
      clientKeyFingerprint:$clientKeyFingerprint,hostKeyFingerprint:$hostKeyFingerprint,
      outerSha256:$outerSha256,launcherSha256:$launcherSha256,
      firewallUnitSha256:$firewallUnitSha256,sshUnitSha256:$sshUnitSha256,
      cosignSha256:$cosignSha256,
      repositoryIdentityHasDockerControl:false}'
}

if [[ $mode == apply ]]; then
  for command in awk cat findmnt chage chmod chown chpasswd cmp cut date dirname getent grep \
    groupadd id install jq ln mktemp nft openssl readlink rm sha256sum ss ssh-keygen \
    sshd stat sync systemctl systemd-tmpfiles tr unlink useradd usermod; do
    command -v "$command" >/dev/null || die "required command is unavailable: $command"
  done
  for source in \
    "$script_dir/recovery-executor-ssh" \
    "$script_dir/recovery-executor-launcher" \
    "$script_dir/local-recovery-image.py" \
    "$script_dir/systemd/$firewall_unit" \
    "$script_dir/systemd/$ssh_unit"; do
    [[ -f $source && ! -L $source ]] || die "signed provisioning input is unavailable: $source"
  done
  [[ $(sha256sum "$script_dir/systemd/$firewall_unit" | awk '{print $1}') == \
       "$firewall_unit_sha256" ]] \
    || die 'signed recovery-executor firewall unit differs from the provisioner contract'
  [[ $(sha256sum "$script_dir/systemd/$ssh_unit" | awk '{print $1}') == \
       "$ssh_unit_sha256" ]] \
    || die 'signed recovery-executor SSH unit differs from the provisioner contract'
  [[ $(readlink -e -- "$0") != "$installed_provisioner" ]] \
    || die 'apply must run from the signed Rockingest release, not the installed copy'
  if [[ -e $config_root || -L $config_root ]]; then
    [[ -d $config_root && ! -L $config_root \
       && $(stat -c '%u:%g:%a' -- "$config_root") == 0:0:700 ]] \
      || die 'recovery-node configuration root is not the exact root-only directory'
  fi
  require_root_input "$client_public_key" 'executor client public key'
  read_client_key

  for target in \
    "$installed_provisioner" "$installed_outer" "$installed_launcher" "$installed_image_importer" \
    "/etc/systemd/system/$firewall_unit" "/etc/systemd/system/$ssh_unit" \
    "$host_public_key" "$authorized_keys" "$known_hosts" "$sshd_config" \
    "$firewall_config" "$tmpfiles_config"; do
    safe_managed_target "$target"
  done
  install --directory --owner=root --group=root --mode=0700 "$config_root"
  install --directory --owner=root --group=root --mode=0755 /usr/local/libexec
  install --owner=root --group=root --mode=0555 "$0" "$installed_provisioner"
  install --owner=root --group=root --mode=0555 \
    "$script_dir/recovery-executor-ssh" "$installed_outer"
  install --owner=root --group=root --mode=0555 \
    "$script_dir/recovery-executor-launcher" "$installed_launcher"
  install --owner=root --group=root --mode=0555 \
    "$script_dir/local-recovery-image.py" "$installed_image_importer"
  install --owner=root --group=root --mode=0644 \
    "$script_dir/systemd/$firewall_unit" "/etc/systemd/system/$firewall_unit"
  install --owner=root --group=root --mode=0644 \
    "$script_dir/systemd/$ssh_unit" "/etc/systemd/system/$ssh_unit"

  docker_gid=$(getent group docker | cut -d: -f3)
  [[ $docker_gid =~ ^[0-9]+$ ]] || die 'rootful Docker group is unavailable'
  group_by_name=$(getent group "$identity" || true)
  group_by_id=$(getent group "$identity_gid" || true)
  [[ -z $group_by_name || $(cut -d: -f3 <<<"$group_by_name") == "$identity_gid" ]] \
    || die "$identity already has a different GID"
  [[ -z $group_by_id || $(cut -d: -f1 <<<"$group_by_id") == "$identity" ]] \
    || die "GID $identity_gid belongs to another group"
  [[ -n $group_by_name ]] || groupadd --gid "$identity_gid" "$identity"

  user_by_name=$(getent passwd "$identity" || true)
  user_by_id=$(getent passwd "$identity_uid" || true)
  [[ -z $user_by_name || $(cut -d: -f3 <<<"$user_by_name") == "$identity_uid" ]] \
    || die "$identity already has a different UID"
  [[ -z $user_by_id || $(cut -d: -f1 <<<"$user_by_id") == "$identity" ]] \
    || die "UID $identity_uid belongs to another user"
  if [[ -z $user_by_name ]]; then
    useradd --uid "$identity_uid" --gid "$identity_gid" --no-create-home \
      --home-dir /nonexistent --shell "$installed_outer" "$identity"
  else
    [[ $(cut -d: -f4 <<<"$user_by_name") == "$identity_gid" ]] \
      || die "$identity already has a different primary GID"
    usermod --home /nonexistent --shell "$installed_outer" "$identity"
  fi
  usermod --groups docker "$identity"
  shadow_hash=$(getent shadow "$identity" | cut -d: -f2)
  if [[ $shadow_hash != '$6$'* ]]; then
    password_seed=$(openssl rand -hex 48)
    password_hash=$(printf '%s' "$password_seed" | openssl passwd -6 -stdin)
    unset password_seed
    printf '%s:%s\n' "$identity" "$password_hash" | chpasswd --encrypted
    unset password_hash
  fi
  chage --lastday "$(date -u +%Y-%m-%d)" --mindays 0 --maxdays 99999 \
    --warndays 7 --inactive -1 --expiredate -1 "$identity"
  getent passwd "$repository_identity" >/dev/null \
    || die 'recovery-node bootstrap identity is unavailable'
  ! identity_in_group "$repository_identity" "$docker_gid" \
    || die 'append-only repository identity already has forbidden Docker control'

  if [[ ! -e $host_private_key && ! -L $host_private_key ]]; then
    ssh-keygen -q -t ed25519 -N '' \
      -C topomare-rockingest-recovery-executor-host -f "$host_private_key"
  fi
  direct_file "$host_private_key" 600
  chown 0:0 -- "$client_public_key"
  chmod 0400 -- "$client_public_key"
  read_client_key
  render_expected_files
  install --owner=root --group=root --mode=0644 "$working/host-public" "$host_public_key"
  install --owner=root --group=root --mode=0444 "$working/authorized-keys" "$authorized_keys"
  install --owner=root --group=root --mode=0444 "$working/known-hosts" "$known_hosts"
  install --owner=root --group=root --mode=0600 "$working/sshd-config" "$sshd_config"
  install --owner=root --group=root --mode=0600 "$working/firewall" "$firewall_config"
  install --owner=root --group=root --mode=0644 "$working/tmpfiles" "$tmpfiles_config"
  systemd-tmpfiles --create "$tmpfiles_config"

  if ! check_selinux_port; then
    # Add only an unassigned port. Never replace another service's port label.
    semanage port -a -t ssh_port_t -p tcp "$port" \
      || die 'could not assign the dedicated SSH port in SELinux policy'
  fi

  state_json=$(check_state)
  systemctl daemon-reload
  systemctl enable "$firewall_unit" "$ssh_unit"
  systemctl reload-or-restart "$firewall_unit"
  systemctl restart "$ssh_unit"
  systemctl is-active --quiet "$firewall_unit" \
    || die 'executor firewall did not become active'
  systemctl is-active --quiet "$ssh_unit" \
    || die 'executor SSH transport did not become active'
  for attempt in {1..20}; do
    mapfile -t listener_lines < <(ss -H -ltn "sport = :$port")
    [[ ${#listener_lines[@]} == 1 && ${listener_lines[0]} == *"$endpoint:$port"* ]] && break
    sleep 0.25
  done
  [[ ${#listener_lines[@]} == 1 && ${listener_lines[0]} == *"$endpoint:$port"* ]] \
    || die 'executor SSH transport is not bound to its sole profiled listener'

  receipt_root=/var/lib/topomare-recovery/receipts
  [[ -d $receipt_root && ! -L $receipt_root \
     && $(stat -c '%u:%g:%a' -- "$receipt_root") == 0:0:700 ]] \
    || die 'recovery-node receipt root is unavailable'
  receipt_time=$(date -u +%Y%m%dT%H%M%S.%NZ)
  receipt_id=$(cat /proc/sys/kernel/random/uuid)
  receipt_path=$receipt_root/$receipt_time-$receipt_id-rockingest-executor.json
  receipt_staging=$(mktemp "$receipt_root/.rockingest-executor-receipt.XXXXXXXX")
  jq -cS --arg appliedAt "$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)" \
    --arg runId "$receipt_id" \
    '. + {schemaVersion:"topomare.rockingest.recovery-executor-receipt.v1",
      appliedAt:$appliedAt,runId:$runId,
      units:{firewallActive:true,sshActive:true},listenerVerified:true}' \
    <<<"$state_json" >"$receipt_staging"
  chmod 0600 "$receipt_staging"
  ln -- "$receipt_staging" "$receipt_path" \
    || die 'immutable executor receipt path already exists'
  unlink -- "$receipt_staging"
  sync -f "$receipt_path"
  jq -cnS --arg receipt "$receipt_path" --arg knownHosts "$known_hosts" \
    '{ok:true,receipt:$receipt,knownHostsExport:$knownHosts}'
else
  for command in awk cat cmp cut getent grep id jq nft rm sha256sum ssh-keygen sshd \
    stat systemctl tr; do
    command -v "$command" >/dev/null || die "required command is unavailable: $command"
  done
  require_root_input "$client_public_key" 'executor client public key'
  read_client_key
  render_expected_files
  check_state
fi

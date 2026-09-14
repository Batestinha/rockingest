#!/usr/bin/env bash
# The recovery Docker engine is dedicated to fixed, signed database rehearsals.
set -euo pipefail
umask 077
[[ $(id -u) == 0 && $# == 1 && ( $1 == apply || $1 == check ) ]] || exit 64
mode=$1
docker_root=/run/topomare/recovery-docker
input_root=/run/topomare/recovery-executor
docker_mount=$(systemd-escape -p --suffix=mount "$docker_root")
input_mount=$(systemd-escape -p --suffix=mount "$input_root")
configuration=/etc/topomare/recovery-executor-local/docker.json
service=topomare-rockingest-recovery-docker.service
export DOCKER_HOST=unix:///run/topomare/recovery-docker.sock
expected=$(cat <<'JSON'
{"data-root":"/run/topomare/recovery-docker","storage-driver":"overlay2","features":{"containerd-snapshotter":false},"containerd-namespace":"topomare-recovery","containerd-plugins-namespace":"topomare-recovery-plugins","bridge":"none","iptables":false,"ip6tables":false,"log-driver":"none"}
JSON
)
/usr/local/libexec/topomare-recovery-node validate --profile /etc/topomare/recovery-node/profile.json >/dev/null
if [[ -e $configuration || -L $configuration ]]; then
  [[ -f $configuration && ! -L $configuration && $(stat -c '%u:%g:%h:%a' "$configuration") == 0:0:1:600 ]] || exit 65
  [[ $(jq -cS . "$configuration") == "$(jq -cS . <<<"$expected")" ]] || {
    printf 'Docker is configured for another purpose; refusing to replace its configuration\n' >&2; exit 65;
  }
elif [[ $mode == apply ]]; then
  install -d -m 0755 /etc/topomare/recovery-executor-local
  printf '%s\n' "$expected" > "$configuration"
else
  exit 69
fi
dockerd --validate --config-file "$configuration" >/dev/null
if [[ $mode == apply ]]; then
  for target in "$docker_root" "$input_root"; do
    [[ ! -L $target ]] || exit 65
    install -d -m 0700 "$target"
    unit=$(systemd-escape -p --suffix=mount "$target")
    identity_options=
    [[ $target != "$input_root" ]] || identity_options=',noexec,uid=62013,gid=62013'
    cat > "/etc/systemd/system/$unit" <<EOF
[Unit]
Description=Bounded volatile Rockingest recovery storage
Before=$service topomare-rockingest-recovery-executor-ssh.service

[Mount]
What=tmpfs
Where=$target
Type=tmpfs
Options=rw,nosuid,nodev,size=2147483648,mode=0700$identity_options

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "/etc/systemd/system/$unit"
  done
  cat > "/etc/systemd/system/$service" <<EOF
[Unit]
Description=Rockingest volatile recovery Docker engine
Requires=$docker_mount $input_mount containerd.service
After=$docker_mount $input_mount containerd.service

[Service]
Type=notify
ExecStart=/usr/bin/dockerd --config-file $configuration --host unix:///run/topomare/recovery-docker.sock --pidfile /run/topomare/recovery-docker.pid --exec-root /run/topomare/recovery-docker-exec --containerd=/run/containerd/containerd.sock
Restart=on-failure
RestartSec=5s
TimeoutStartSec=120
MemoryMax=1024M
CPUQuota=100%
Delegate=yes
TasksMax=infinity
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 "/etc/systemd/system/$service"
  systemctl daemon-reload
  systemctl enable --now "$docker_mount" "$input_mount" "$service"

fi
[[ $(docker info --format '{{.DockerRootDir}} {{.Driver}}') == "$docker_root overlay2" ]] || exit 65
for target in "$docker_root" "$input_root"; do
  [[ $(findmnt -T "$target" -no FSTYPE) == tmpfs && $(readlink -e "$target") == "$target" ]] || exit 65
  [[ $(stat -f -c '%S %b' "$target" | awk '{printf "%.0f", $1 * $2}') == 2147483648 ]] || exit 65
done
printf 'Recovery uses bounded tmpfs for images and input; no image cache persists on disk.\n'

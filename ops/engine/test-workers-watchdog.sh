#!/bin/sh
# Stubbed checks for rockingest-workers-watchdog.sh: no Docker, systemd or host state is touched.
set -eu
here=$(cd "$(dirname "$0")" && pwd); work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"; fail=0
stub() { printf '#!/bin/sh\n%s\n' "$2" > "$work/bin/$1"; chmod +x "$work/bin/$1"; }
run() { # name inspect-a inspect-b [deploy] [calls] [inspect-engine]
  rm -rf "$work/state"; mkdir -p "$work/state"; : > "$work/reloads"
  stub docker "[ \"\$1\" = exec ] && { echo '${5:-flowing}'; exit 0; }; case \"\$4\" in *inference-a*) echo '$2';; *engine*) echo '${6:-running false 0 $old}';; *) echo '$3';; esac"
  stub systemctl "case \"\$1\" in is-active) exit 0;; reload) echo reload >> '$work/reloads';; esac"
  stub ps "[ '${4:-}' = deploy ] && echo 'python3 ops/direct-release/deploy.py deploy' || echo 'sh'"
  echo '{"emergencyMode":false}' > "$work/pressure"; printf '#!/bin/sh\nexit 0\n' > "$work/guard"; chmod +x "$work/guard"
  PATH="$work/bin:$PATH" WATCHDOG_STATE="$work/state" WATCHDOG_STATUS="$work/status.json" \
    WATCHDOG_PRESSURE="$work/pressure" WATCHDOG_GUARD="$work/guard" sh "$here/rockingest-workers-watchdog.sh" > "$work/out" 2>&1 || true
}
expect() { # description reloads-expected pattern
  n=$(wc -l < "$work/reloads")
  if [ "$n" != "$2" ] || ! grep -q "$3" "$work/out" "$work/status.json" 2>/dev/null; then
    echo "FAIL: $1 (reloads=$n)"; cat "$work/out"; fail=1; else echo "ok: $1"; fi
}
old=2026-11-18T18:43:44Z
run healthy "running false 0 $old" "running false 0 $old"; expect "healthy workers are left alone" 0 '"state":"running"'
run stalled "running false 0 $old" "running false 0 $old" "" stalled; expect "running workers without calls raise one alert" 0 'ALERT no model call started'
run idle "running false 0 $old" "running false 0 $old" "" idle; expect "no queued work is not a stall" 0 'calls idle'
run oom "exited true 137 $old" "running false 0 $old"; expect "an OOM-killed worker is restarted" 1 'restarting crashed'
run drained "exited false 143 $old" "running false 0 $old"; expect "a worker stopped on purpose is left alone" 0 '"state":"stopped"'
run engine "running false 0 $old" "running false 0 $old" "" flowing "exited true 137 $old"; expect "an OOM-killed engine is restarted" 1 'rockingest-engine-1=exited/oom:true'
run deploy "exited true 137 $old" "running false 0 $old" deploy; expect "nothing happens while a release runs" 0 'a release is running'
run fresh "exited true 137 $(date -u +%Y-%m-%dT%H:%M:%SZ)" "running false 0 $old"; expect "a just-finished exit settles first" 0 '"state":"running"'
# Three restarts in the last hour stop the loop and raise one alert.
stub docker "[ \"\$1\" = exec ] && { echo flowing; exit 0; }; case \"\$4\" in *inference-a*) echo 'exited true 137 $old';; *) echo 'running false 0 $old';; esac"
rm -rf "$work/state"; mkdir -p "$work/state"; now=$(date +%s); for i in 1 2 3; do echo "$now x" >> "$work/state/restarts"; done
: > "$work/reloads"; PATH="$work/bin:$PATH" WATCHDOG_STATE="$work/state" WATCHDOG_STATUS="$work/status.json" \
  WATCHDOG_PRESSURE="$work/pressure" WATCHDOG_GUARD="$work/guard" sh "$here/rockingest-workers-watchdog.sh" > "$work/out" 2>&1 || true
expect "a fourth crash within the hour is reported, not restarted" 0 'ALERT Rockingest workers keep crashing'
exit $fail

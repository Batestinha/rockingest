#!/bin/sh
# Started by topomare-rockingest-workers.timer. Installed as /opt/topomare/rockingest/workers-watchdog.sh.
#
# The resident engine and the inference workers run with `restart: "no"`: host policy lets only systemd start
# Rockingest, after the storage guard, never Docker on its own. Without this watchdog an OOM-killed worker stayed
# down until someone noticed (2026-11-18: both inference workers down from 17:48/18:43, no model call for three
# hours; 2026-11-19: the engine OOM-killed at 00:29 and down for 75 minutes, nothing scheduled or delivered).
#
# It restarts a worker that crashed (OOM-killed, or a non-zero exit other than a stop signal) through the same
# sanctioned `systemctl reload` the releases use. That starts only missing or stopped services; running ones keep
# their state. A worker stopped on purpose (release drain, operator stop: exit 0, 143 or a timed-out 137) is left
# alone, and nothing happens while a release runs. At most three restarts an hour: a worker that keeps dying (a
# poison item, a memory limit that is too small) is reported, not restarted in a loop.
#   --check   report what would happen; change nothing.
set -eu
# Paths are overridable only so the stubbed test can run it; production uses the defaults.
STATE=${WATCHDOG_STATE:-/var/lib/topomare/rockingest-workers}
STATUS=${WATCHDOG_STATUS:-/run/topomare/workload-summary/rockingest-workers.json}
PRESSURE=${WATCHDOG_PRESSURE:-/run/topomare/pressure-state.json}
GUARD=${WATCHDOG_GUARD:-/usr/local/libexec/topomare-storage-guard}
WORKERS="rockingest-engine-1 rockingest-inference-a-1 rockingest-inference-b-1"
MAX_PER_HOUR=3
SETTLE_SECONDS=60
check=false; [ "${1:-}" = "--check" ] && check=true
now=$(date +%s)

crashed=""; stopped=""
for name in $WORKERS; do
  info=$(docker inspect -f '{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}} {{.State.FinishedAt}}' "$name" 2>/dev/null) || {
    stopped="$stopped $name=missing"; continue; }
  set -- $info
  [ "$1" = running ] && continue
  finished=$(date -d "$4" +%s 2>/dev/null || echo "$now")
  # Give a stop in progress, or Docker's own bookkeeping, a moment to settle.
  [ $((now - finished)) -lt "$SETTLE_SECONDS" ] && continue
  if [ "$2" = true ] || { [ "$3" != 0 ] && [ "$3" != 143 ] && [ "$3" != 137 ]; }; then
    crashed="$crashed $name=$1/oom:$2/exit:$3"
  else
    stopped="$stopped $name=$1/exit:$3"
  fi
done

report() { # state reason
  $check && { echo "check: $1 ($2)"; return 0; }
  mkdir -p "$(dirname "$STATUS")"
  printf '{"schemaVersion":"rockingest.workers-watchdog.v1","observedAt":"%s","state":"%s","reason":"%s","crashed":"%s","stopped":"%s"}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "$(echo $crashed)" "$(echo $stopped)" > "$STATUS.tmp" && mv "$STATUS.tmp" "$STATUS"
}
# Running workers can still make no calls (2026-11-16: a dispatcher query timed out for 4.5 h with every worker
# up). Calls are "stalled" when none started in 20 minutes while inference work is queued and nothing is paused.
calls() {
  docker exec rockingest-database-1 sh -c 'psql -XAtq -U "$POSTGRES_USER" -d rockingest_engine_v1 -c "SET statement_timeout=5000" -c "
    SELECT CASE WHEN (SELECT paused FROM settings WHERE id=1) THEN '"'"'paused'"'"'
      WHEN NOT EXISTS(SELECT 1 FROM dbos.workflow_status WHERE queue_name='"'"'inference'"'"' AND status IN ('"'"'ENQUEUED'"'"','"'"'PENDING'"'"')) THEN '"'"'idle'"'"'
      WHEN (SELECT coalesce(max(created_at),'"'"'epoch'"'"') FROM agent_attempts) < now()-interval '"'"'20 minutes'"'"' THEN '"'"'stalled'"'"'
      ELSE '"'"'flowing'"'"' END"' 2>/dev/null || echo unknown
}
if [ -z "$crashed" ]; then
  # Log once when the workers come back, not on every healthy pass.
  [ -e "$STATE/down" ] && ! $check && { rm -f "$STATE/down"; echo "Rockingest workers running again"; }
  if [ -n "$stopped" ]; then report stopped "stopped on purpose:$stopped"; exit 0; fi
  flow=$(calls | tail -1)
  if [ "$flow" = stalled ]; then
    report stalled "workers running, but no model call started in 20 minutes while inference work is queued"
    last=$(stat -c %Y "$STATE/stall-alerted" 2>/dev/null || echo 0)
    if [ $((now - last)) -ge 3600 ] && ! $check; then
      mkdir -p "$STATE"; touch "$STATE/stall-alerted"
      echo "ALERT no model call started in 20 minutes while inference work is queued"
    fi
  else
    [ -e "$STATE/stall-alerted" ] && ! $check && { rm -f "$STATE/stall-alerted"; echo "model calls flowing again"; }
    report running "engine and inference workers running; calls $flow"
  fi
  exit 0
fi
# The stack is meant to be down (stopped deliberately, emergency mode stopped the apps): leave it alone.
if ! systemctl is-active --quiet topomare-rockingest.service; then report held "topomare-rockingest.service is not active"; exit 0; fi
if grep -q '"emergencyMode": *true' "$PRESSURE" 2>/dev/null; then report held "host emergency mode"; exit 0; fi
# A release drains and restarts the workers itself.
if ps -eo args= | grep -F 'ops/direct-release/deploy.py' | grep -v -F grep >/dev/null; then report held "a release is running"; exit 0; fi
if ! "$GUARD" --profile /etc/topomare/host-profile.json >/dev/null 2>&1; then
  report held "storage guard refused"; echo "Rockingest workers crashed:$crashed; storage guard refused, not restarting"; exit 0
fi
$check || { mkdir -p "$STATE"; touch "$STATE/restarts" "$STATE/down"; }
recent=$(awk -v t=$((now - 3600)) '$1 > t' "$STATE/restarts" 2>/dev/null | wc -l)
if [ "$recent" -ge "$MAX_PER_HOUR" ]; then
  report stopped "restarted $recent times in the last hour; a person must look"
  # One line per hour at most, so the journal stays quiet while it waits.
  last=$(stat -c %Y "$STATE/alerted" 2>/dev/null || echo 0)
  if [ $((now - last)) -ge 3600 ] && ! $check; then
    touch "$STATE/alerted"
    echo "ALERT Rockingest workers keep crashing:$crashed ($recent restarts in the last hour); not restarting again"
  fi
  exit 0
fi
if $check; then echo "check: would restart:$crashed ($recent restarts in the last hour)"; exit 0; fi
echo "$now$crashed" >> "$STATE/restarts"
echo "restarting crashed Rockingest workers:$crashed"
report restarting "worker crashed:$crashed"
exec systemctl reload topomare-rockingest.service

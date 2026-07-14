#!/bin/sh
set -eu

SOCKET="${TAILSCALE_SOCKET:-/tmp/tailscaled.sock}"
STATE_DIR="${TS_STATE_DIR:-/var/lib/tailscale}"
STATUS_DIR="${TAILSCALE_STATUS_DIR:-/var/run/app-tailscale}"
HOSTNAME="${TAILSCALE_HOSTNAME:-climbing-guide-ingest}"
SERVE_TARGET="${TAILSCALE_SERVE_TARGET:-http://console:8080}"
STATUS_FILE="$STATUS_DIR/status.json"
RAW_STATUS_FILE="$STATUS_DIR/tailscale-status.json"
UP_LOG="$STATUS_DIR/up.log"
SERVE_LOG="$STATUS_DIR/serve.log"

json_escape() {
  printf '%s' "$1" | tr '\n' ' ' | sed 's/\\/\\\\/g; s/"/\\"/g'
}

now_utc() {
  date -u +"%Y-%m-%dT%H:%M:%SZ"
}

write_status() {
  state="$1"
  login_url="$2"
  error_message="$3"
  cat > "$STATUS_FILE" <<EOF
{
  "state": "$(json_escape "$state")",
  "loginUrl": "$(json_escape "$login_url")",
  "hostname": "$(json_escape "$HOSTNAME")",
  "serveTarget": "$(json_escape "$SERVE_TARGET")",
  "errorMessage": "$(json_escape "$error_message")",
  "lastUpdatedAt": "$(now_utc)"
}
EOF
}

extract_login_url() {
  if [ ! -f "$UP_LOG" ]; then
    return 0
  fi
  grep -Eo 'https://login\.tailscale\.com/[A-Za-z0-9_/?=.&:-]+' "$UP_LOG" | tail -n 1 || true
}

mkdir -p "$STATE_DIR" "$STATUS_DIR"
: > "$UP_LOG"
: > "$SERVE_LOG"
write_status "starting" "" ""

tailscaled --socket="$SOCKET" --statedir="$STATE_DIR" --tun=userspace-networking &
TAILSCALED_PID="$!"
UP_PID=""
SERVE_STARTED="false"

cleanup() {
  if [ -n "$UP_PID" ]; then
    kill "$UP_PID" 2>/dev/null || true
  fi
  kill "$TAILSCALED_PID" 2>/dev/null || true
  wait "$TAILSCALED_PID" 2>/dev/null || true
}
trap cleanup INT TERM

sleep 2

if [ -n "${TAILSCALE_AUTHKEY:-}" ]; then
  tailscale --socket="$SOCKET" up \
    --authkey="$TAILSCALE_AUTHKEY" \
    --hostname="$HOSTNAME" \
    --accept-dns=false > "$UP_LOG" 2>&1 &
else
  tailscale --socket="$SOCKET" up \
    --hostname="$HOSTNAME" \
    --accept-dns=false > "$UP_LOG" 2>&1 &
fi
UP_PID="$!"

while kill -0 "$TAILSCALED_PID" 2>/dev/null; do
  if tailscale --socket="$SOCKET" status --json > "$RAW_STATUS_FILE.tmp" 2>"$STATUS_DIR/status.err"; then
    mv "$RAW_STATUS_FILE.tmp" "$RAW_STATUS_FILE"
  else
    rm -f "$RAW_STATUS_FILE.tmp"
  fi

  if [ -f "$RAW_STATUS_FILE" ] && grep -q '"BackendState"[[:space:]]*:[[:space:]]*"Running"' "$RAW_STATUS_FILE"; then
    if [ "$SERVE_STARTED" = "false" ]; then
      if tailscale --socket="$SOCKET" serve --bg "$SERVE_TARGET" > "$SERVE_LOG" 2>&1; then
        SERVE_STARTED="true"
      else
        write_status "error" "" "$(tail -n 20 "$SERVE_LOG")"
        sleep 5
        continue
      fi
    fi
    write_status "connected" "" ""
  else
    LOGIN_URL="$(extract_login_url)"
    if [ -n "$LOGIN_URL" ]; then
      write_status "needs_login" "$LOGIN_URL" ""
    else
      write_status "starting" "" ""
    fi
  fi

  sleep 5
done

write_status "error" "" "tailscaled exited"
wait "$TAILSCALED_PID"

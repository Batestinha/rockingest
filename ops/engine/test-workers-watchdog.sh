#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if sh "$here/rockingest-workers-watchdog.sh"; then
    echo 'retired worker watchdog returned success' >&2
    exit 1
fi

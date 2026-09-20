#!/usr/bin/env bash
# Runs inside the candidate automation image in a disposable source workspace.
set -euo pipefail
umask 077
# Candidate code must never write host Git metadata: a modified fsmonitor hook
# or Git configuration could otherwise execute during later host verification.
cp -a /source/. /workspace/
cd /workspace
[[ $# == 1 ]] || exit 64
export PYTHONPATH=/workspace/workers/ingestion/src
export PYTHONDONTWRITEBYTECODE=1
export TOPOMARE_PLATFORM_ROOT=/providers/platform
export ROCKDB_ROOT=/providers/rockdb
if [[ $1 == worker-tests || $1 == protected-tests ]]; then export ROCKINGEST_NATIVE_TESTS=1; fi
if [[ -d /component-evidence ]]; then
  [[ ! -e source-evidence && ! -L source-evidence ]] || { echo "candidate contains controller evidence path" >&2; exit 1; }
  ln -s /component-evidence source-evidence
fi
if [[ ! -L node_modules && ! -e node_modules ]]; then ln -s /app/node_modules node_modules; fi
for workspace in packages/core apps/api apps/web apps/development-mobile; do
  if [[ -d /app/$workspace/node_modules && ! -e $workspace/node_modules && ! -L $workspace/node_modules ]]; then
    ln -s "/app/$workspace/node_modules" "$workspace/node_modules"
  fi
done
case $1 in
  typecheck) npm run typecheck ;;
  lint) npm run lint ;;
  build) npm run build ;;
  js-tests) npm test ;;
  worker-tests)
    export ROCKINGEST_TEST_PRIVATE_ROOT=/opt/rockingest-tests
    /app/.venv/bin/python -m unittest discover -s workers/ingestion/tests
    ;;
  capture-tests) PYTHONPATH=/workspace/workers/web_capture/src:$PYTHONPATH python -m unittest discover -s workers/web_capture/tests ;;
  provider-contracts)
    # Provider checkouts remain read-only on the host. Copy their contract
    # packages into this container's workspace and resolve the retained Zod
    # dependency there; ESM does not use NODE_PATH for external source trees.
    for provider in platform rockdb; do
      mkdir -p "/workspace/.providers/$provider/packages/contracts"
      cp -a "/providers/$provider/packages/contracts/." "/workspace/.providers/$provider/packages/contracts/"
      mkdir -p "/workspace/.providers/$provider/services/api/src"
      cp "/providers/$provider/services/api/src/server.ts" "/workspace/.providers/$provider/services/api/src/server.ts"
      ln -s /app/node_modules "/workspace/.providers/$provider/node_modules"
    done
    mkdir -p /workspace/.providers/rockdb/packages/pixel-decoder/src
    cp /providers/rockdb/packages/pixel-decoder/src/index.ts /workspace/.providers/rockdb/packages/pixel-decoder/src/index.ts
    TOPOMARE_PLATFORM_ROOT=/workspace/.providers/platform ROCKDB_ROOT=/workspace/.providers/rockdb npm run test:provider-contracts
    ;;
  protected-tests)
    /app/.venv/bin/python -m unittest discover -s /protected/tests
    /app/.venv/bin/python -m climbing_ingest_worker.eval_parser --fixtures /protected/fixtures /protected/generated
    ;;
  trigger-eval)
    /app/.venv/bin/python -m climbing_ingest_worker.eval_parser --require-component-work-context --fixtures /triggers --output /results/trigger-report.json
    ;;
  *) exit 64 ;;
esac

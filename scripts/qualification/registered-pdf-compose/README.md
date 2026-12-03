# Unattended registered PDF qualification

This opt-in Compose file runs next to an existing isolated qualification stack. It uses a unique project, an externally prepared qualification network, and an already built qualification engine image. The worker runs the ordinary engine main and its intake, reader, delivery and publication jobs. Both commands enter the existing `foreground` database guard. Only the verifier has access to the independent reference.

Put the Compose substitutions in a private environment file, for example `/qualification/pdf-trial.compose.env`. Set `QUALIFICATION_PROJECT`, `QUALIFICATION_NETWORK`, `QUALIFICATION_ENGINE_IMAGE`, `QUALIFICATION_WORKER_PORT`, and the required directories and environment-file paths referenced in [compose.yaml](compose.yaml). Use absolute paths on the container host. The state directory must be private and writable by the qualification image's service user.

Set `ENGINE_DATABASE_URL_FILE` and qualification `PGOPTIONS` in both runtime environment files. Point at the same isolated database using a credential file in each service's settings mount. Supply the ordinary engine's remaining settings in the worker environment. Mount the candidate's `scripts/qualification` directory as `QUALIFICATION_READER_DIR`.

The verifier reads `config.json` in its settings directory. The configuration has this structure, with paths as seen inside the container. Credential files contain the existing interservice credentials for the indicated endpoint.

```json
{
  "stateDirectory": "/qualification/state",
  "gold": "/qualification/verifier/reference/photo-reference.json",
  "goldSha256": "<SHA-256 of photo-reference.json>",
  "mapControls": "/qualification/verifier/reference/map-controls.json",
  "mapControlsSha256": "<SHA-256 of map-controls.json>",
  "baseline": "empty",
  "timeoutSeconds": 7200,
  "pollSeconds": 20,
  "peers": {
    "archive": {"origin": "https://archive.example", "tokenFile": "/qualification/verifier/archive.token", "caFile": "/qualification/verifier/ca.pem"},
    "owner": {"origin": "https://owner.example", "tokenFile": "/qualification/verifier/owner.token", "caFile": "/qualification/verifier/ca.pem"},
    "catalog": {"origin": "https://catalog.example", "tokenFile": "/qualification/verifier/catalog.token", "caFile": "/qualification/verifier/ca.pem"},
    "rockdev": {"origin": "https://rockdev.example", "tokenFile": "/qualification/verifier/rockdev.token", "caFile": "/qualification/verifier/ca.pem"}
  }
}
```

The reference addresses the expected PDF by original SHA-256. Keep its parent reference and field reference files adjacent as required by the existing scorer. The archive credential must allow the source-copy receipt GET. The RockDev credential must allow the scoped native-evidence query and media readback. The optional `interrupted-empty` baseline needs `faultMarker` and `interruptedEvidence` paths for the existing independent fault observations.

```sh
docker compose --env-file /qualification/pdf-trial.compose.env \
  -f scripts/qualification/registered-pdf-compose/compose.yaml --profile registered-pdf up -d
```

Wait for `state.json` in the private verifier state directory to say `waiting_for_intake` before using ordinary upload on the bound loopback port. A previously registered identical PDF requires a fresh qualification database and state directory. Unrelated registrations are ignored. The standalone command in the same qualification container environment is `python -B unattended_registered_pdf.py --config /absolute/config.json`.

The state file names the immutable registration and the ordinary job IDs. Each `audit-NN` directory contains the standard archive, reader, owner, photo, native and full comparison artifacts. The verifier validates the full comparison before writing one transaction of source-appearance proofs. `waiting_for_settlement` means that transaction returned and the ordinary publication job still needs to confirm it. A pass requires the job's completed counts and fresh current cuts. A repeated successful invocation checks the retained comparison and current cuts without reattaching proof.

Both containers use a supervisor init process and Docker's bounded `on-failure:5` policy. To exercise process replacement in this private stack, kill the Python child of the init process. An explicit Compose stop stops the service. After a verifier crash, the same state directory carries the original deadline, bound source and completed evidence. An interrupted proof attachment replays the same immutable proof IDs. A replaced cut requires a fresh bounded audit. Verifier exit 2 records a refusal or exhausted deadline, with a bounded number of subsequent starts under this Docker policy. Exit 75 means the state directory is already locked by another verifier. Exit 0 means current publication was checked. Read `state.json` for the terminal verdict.

```sh
docker compose --env-file /qualification/pdf-trial.compose.env \
  -f scripts/qualification/registered-pdf-compose/compose.yaml --profile registered-pdf \
  exec -T worker sh -eu -c 'set -- $(cat /proc/1/task/1/children); test "$#" -eq 1; kill -KILL "$1"'
```

Use the `verifier` service name with the same command to interrupt the verifier while it is active.

## Service-managed lost acknowledgement

Add [compose.lost-ack.yaml](compose.lost-ack.yaml) for a fresh interrupted-empty trial. Set `QUALIFICATION_FAULT_ATTEMPT_ID` to a new UUID, `QUALIFICATION_FAULT_SOURCE_SHA256` to the exact original PDF digest, and `QUALIFICATION_FAULT_STATE` to a new empty durable directory owned by the qualification service user. The default `QUALIFICATION_FAULT_AFTER_ACKNOWLEDGEMENTS=70` selects owner acceptance of climb 71, before its producer acknowledgement. The default `QUALIFICATION_FAULT_TIMEOUT_SECONDS=2400` bounds observation of that contribution.

```sh
docker compose --env-file /qualification/pdf-trial.compose.env \
  -f scripts/qualification/registered-pdf-compose/compose.yaml \
  -f scripts/qualification/registered-pdf-compose/compose.lost-ack.yaml \
  --profile registered-pdf up -d
```

In the verifier config use `"baseline": "interrupted-empty"`, `"faultMarker": "/qualification/fault/fault.jsonl"` and an `interruptedEvidence` path in the verifier settings mount. Start independent Docker observation before upload. Wait for the worker's `armed` marker row and the verifier's `waiting_for_intake` state, then use ordinary upload.

The worker persists the exact successful owner receipt and pending producer proof, sends SIGKILL to the parked worker, confirms status `-9` and fsyncs `worker_killed` before exiting 137. Docker's existing `on-failure:5` policy starts the same container again. That invocation checks the same attempt, source, delivery and still-pending prefix, then records `worker_restarted` and execs the ordinary engine. An incomplete marker or a refusal exits 2 and remains available for diagnosis. Later service incarnations append to `fault.jsonl.incarnations.jsonl` and enter the ordinary engine without rearming. Preserve that file alongside the marker if present. A reader run started during a later incarnation cannot qualify as recovery by the first replacement.

Keep the independent pre-intake, upload and final producer/owner observations required by `interrupted-empty`. Include a `supervisor` object in `interruptedEvidence` for this overlay.

```json
{
  "contract": "rockingest.docker-lost-ack-observation.v1",
  "attemptId": "<armed.attemptId>",
  "containerId": "<full Docker worker container ID>",
  "killedEventSha256": "<worker_killed.eventSha256>",
  "exitCode": 137,
  "exitedAt": "<Docker die event timeNano, converted exactly to RFC3339 UTC>",
  "before": {"hostPid": 1234, "restartCount": 0, "startedAt": "<Docker inspect State.StartedAt>"},
  "after": {"hostPid": 5678, "restartCount": 1, "startedAt": "<Docker inspect State.StartedAt>"}
}
```

Read `attemptId` and `killedEventSha256` from the resources in the mounted `fault.jsonl` named above. Capture both `docker inspect` states externally using `.State.Pid`, `.RestartCount`, and `.State.StartedAt` on the same container. Use the actual `die` event from `docker events --filter type=container --filter event=die --filter container=<full-id>`, retaining its exit code and nanosecond timestamp. Preserve the first replacement state if later restarts occur.

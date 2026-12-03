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

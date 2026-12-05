#!/bin/bash
set -euo pipefail
umask 077

# The container's Docker-assigned hostname changes on every scheduled run.
# The exact workflow tag + source paths select the family, including snapshots
# made before we introduced a stable hostname. Never force a rescan or exclude
# any input to obtain a small incremental backup.
backup_engine_snapshot() {
    local work=$1
    shift
    # Restic's --tag filter matches supersets (a snapshot with an additional
    # tag may otherwise become the parent). Enumerate only the latest per
    # candidate group and select the one exact tag AND exact path group.
    local family=rockingest-engine-v1 paths_json parent path
    local -a path_filters=() parent_args
    paths_json=$(jq -cn --args '$ARGS.positional|sort' "$@")
    for path in "$@"; do path_filters+=(--path "$path"); done
    restic --no-cache snapshots --json --tag "$family" --group-by paths,tags \
        --latest 1 "${path_filters[@]}" > "$work/parent-candidates.json"
    parent=$(jq -er --arg family "$family" --argjson paths "$paths_json" '
      [ .[] | select(.group_key.tags == [$family] and (.group_key.paths|sort) == $paths)
         | .snapshots[] | select(.tags == [$family] and (.paths|sort) == $paths) | .id ]
      | if length==0 then "" elif length==1 then .[0] else error("ambiguous exact backup family") end
    ' "$work/parent-candidates.json")
    if [[ -n $parent ]]; then
        [[ $parent =~ ^[a-f0-9]{64}$ ]]
        parent_args=(--parent "$parent")
        jq -n --arg id "$parent" '{parentSnapshotId:$id}' > "$work/parent-selection.json"
    else
        # An entirely new family has no safe incremental baseline. Prevent
        # Restic from implicitly choosing an unrelated tagged snapshot.
        parent_args=(--force)
        printf '{"parentSnapshotId":null}\n' > "$work/parent-selection.json"
    fi
    restic --no-cache backup --json --host "$family" --group-by paths,tags \
        --tag "$family" "${parent_args[@]}" "$@" > "$work/backup.jsonl"

    # Restic 0.19.1's backup summary contains the actual full snapshot ID but
    # not its parent. Read that exact saved snapshot, never a potentially
    # unrelated "latest" snapshot. Scratch stays private to this run.
    local snapshot
    snapshot=$(jq -er 'select(.message_type == "summary") | .snapshot_id | select(type == "string" and test("^[a-f0-9]{64}$"))' "$work/backup.jsonl")
    [[ $snapshot =~ ^[a-f0-9]{64}$ ]]
    restic --no-cache cat snapshot "$snapshot" > "$work/snapshot.json"
}

main() {
    local url
    url=$(cat /run/secrets/engine-database-url)
    pg_dump "$url" --format=custom --no-owner --file=/work/engine.dump
    psql "$url" -XAt -v ON_ERROR_STOP=1 -c "SELECT json_build_object('sources',(SELECT count(*) FROM sources),'pages',(SELECT count(*) FROM pages),'decisions',(SELECT count(*) FROM decisions),'deliveries',(SELECT count(*) FROM deliveries))" > /work/counts.json
    sha256sum /work/engine.dump > /work/database.sha256
    # Restic may stage several encrypted packs concurrently. Keep them in this
    # run's guarded, owned scratch directory rather than the container's 64 MiB
    # general-purpose tmpfs. backup-host removes the exact directory on every exit.
    mkdir -m 700 /work/restic-tmp
    export TMPDIR=/work/restic-tmp
    backup_engine_snapshot /work /work/engine.dump /work/counts.json /work/database.sha256 \
        /evidence/sha256 /secrets/engine-database-url /secrets/engine-token \
        /secrets/agent-connections /secrets/codex-subscription
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi

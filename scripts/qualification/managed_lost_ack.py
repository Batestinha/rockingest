"""Durable, qualification-only evidence for a service-managed lost acknowledgement."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
from uuid import UUID


MARKER_CONTRACT = "rockingest.managed-lost-ack.v1"
DOCKER_CONTRACT = "rockingest.docker-lost-ack-observation.v1"
PHASES = ("armed", "owner_accepted_before_producer_ack", "worker_killed", "worker_restarted")
EXIT_AFTER_KILL = 137
MAX_MARKER_BYTES = 512 * 1024
MAX_REENTRIES = 64


def canonical(event):
    return json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def chained(event, previous):
    row = {**event, "previousSha256": previous}
    return {**row, "eventSha256": sha256(canonical(row)).hexdigest()}


def unique_members(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("lost-ack evidence contains duplicate JSON members")
    return values


def parse_marker(raw, max_rows):
    if len(raw) > MAX_MARKER_BYTES or not raw.endswith(b"\n"):
        raise ValueError("the lost-ack JSONL marker is incomplete or exceeds its bound")
    events = [json.loads(line, object_pairs_hook=unique_members) for line in raw.splitlines()]
    if len(events) > max_rows or any(not isinstance(event, dict) for event in events):
        raise ValueError("lost-ack evidence has an invalid number or shape of events")
    return events


def read_marker(path, max_rows):
    with path.open("rb") as stream:
        raw = stream.read(MAX_MARKER_BYTES + 1)
    return raw, parse_marker(raw, max_rows)


def sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class EventWriter:
    def __init__(self, path, attempt, now, previous=None):
        self.path = path
        self.previous = previous
        self.attempt = attempt
        self.now = now

    def __call__(self, name, **details):
        row = chained({"event": name, "at": self.now(), **details,
                       "contract": MARKER_CONTRACT, "attemptId": self.attempt}, self.previous)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(row) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        sync_parent(self.path)
        self.previous = row["eventSha256"]


def validate_chain(events, attempt, previous=None):
    if str(UUID(attempt)) != attempt:
        raise ValueError("invalid managed lost-ack attempt ID")
    for row in events:
        data = {key: value for key, value in row.items() if key != "eventSha256"}
        if (row.get("contract") != MARKER_CONTRACT or row.get("attemptId") != attempt
                or row != chained(data, previous)):
            raise ValueError("the managed lost-ack marker chain or attempt ID differs")
        previous = row["eventSha256"]


def instant_ns(value):
    """Compare Docker RFC3339 timestamps at full nanosecond precision."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", value)
    if match is None:
        raise ValueError("managed lost-ack evidence requires an RFC3339 timestamp")
    whole, fraction, zone = match.groups()
    delta = datetime.fromisoformat(whole + zone) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 10**9 + int((fraction or "").ljust(9, "0"))


def process_incarnation():
    return {
        "hostname": socket.gethostname(),
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "pidNamespace": os.readlink("/proc/self/ns/pid"),
        "processStartTicks": int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]),
        "processPid": os.getpid(),
    }


def valid_incarnation(record):
    return (isinstance(record, dict)
            and record.keys() == {"hostname", "bootId", "pidNamespace", "processStartTicks", "processPid"}
            and isinstance(record["hostname"], str) and bool(record["hostname"])
            and str(UUID(record["bootId"])) == record["bootId"]
            and bool(re.fullmatch(r"pid:\[\d+\]", record["pidNamespace"]))
            and all(type(record[key]) is int and record[key] > 0 for key in ("processPid", "processStartTicks")))


def validate_managed_phases(events, attempt, complete=False):
    if tuple(event["event"] for event in events) not in ((PHASES,) if complete else (PHASES[:3], PHASES)):
        raise ValueError("managed lost-ack attempt has no complete confirmed kill or has unexpected phases")
    validate_chain(events, attempt)
    armed, witness, killed = events[:3]
    original = armed["incarnation"]
    if (not valid_incarnation(original) or not valid_incarnation(killed["incarnation"])
            or original != killed["incarnation"] or killed["returnCode"] != -9
            or killed["plannedExitCode"] != EXIT_AFTER_KILL
            or any(type(event["workerPid"]) is not int or event["workerPid"] <= 0 for event in events)
            or not armed["workerPid"] == witness["workerPid"] == killed["workerPid"]
            or original["processPid"] == armed["workerPid"]
            or not instant_ns(armed["at"]) <= instant_ns(witness["at"]) <= instant_ns(killed["faultAt"])
            <= instant_ns(killed["at"])):
        raise ValueError("managed lost-ack marker does not bind a confirmed SIGKILL to its first service incarnation")
    if len(events) == 4:
        restarted = events[3]
        replacement = restarted["incarnation"]
        if (not valid_incarnation(replacement) or original == replacement
                or original["hostname"] != replacement["hostname"]
                or restarted["workerPid"] != replacement["processPid"]
                or instant_ns(killed["at"]) > instant_ns(restarted["at"])):
            raise ValueError("managed lost-ack marker has no distinct replacement service incarnation")


def journal_path(marker):
    return marker.with_name(marker.name + ".incarnations.jsonl")


def validate_reentries(events, reentries):
    restarted = events[3]
    validate_chain(reentries, restarted["attemptId"], restarted["eventSha256"])
    seen = [events[0]["incarnation"], restarted["incarnation"]]
    last = instant_ns(restarted["at"])
    for ordinal, event in enumerate(reentries, 2):
        incarnation = event["incarnation"]
        at = instant_ns(event["at"])
        if (event["event"] != "ordinary_reentry" or event["ordinal"] != ordinal or at < last
                or not valid_incarnation(incarnation) or incarnation in seen
                or incarnation["hostname"] != seen[0]["hostname"]):
            raise ValueError("invalid later ordinary service incarnation")
        seen.append(incarnation)
        last = at
    return seen


def verify_docker(events, external, run_started):
    armed, _, killed, restarted = events
    if not isinstance(external, dict) or external.get("contract") != DOCKER_CONTRACT:
        raise ValueError("managed lost-ack evidence requires independent Docker supervision")
    container_id = external["containerId"]
    before, after = external["before"], external["after"]
    if (external["attemptId"] != armed["attemptId"] or external["killedEventSha256"] != killed["eventSha256"]
            or type(external["exitCode"]) is not int or external["exitCode"] != EXIT_AFTER_KILL
            or not re.fullmatch(r"[a-f0-9]{64}", container_id)
            or armed["incarnation"]["hostname"] not in (container_id[:12], container_id)
            or any(type(row["hostPid"]) is not int or row["hostPid"] <= 0
                   or type(row["restartCount"]) is not int or row["restartCount"] < 0 for row in (before, after))
            or before["hostPid"] == after["hostPid"] or after["restartCount"] != before["restartCount"] + 1):
        raise ValueError("independent Docker evidence does not bind the exact kill and first service replacement")
    if not (instant_ns(before["startedAt"]) <= instant_ns(armed["at"]) <= instant_ns(killed["at"])
            <= instant_ns(external["exitedAt"]) < instant_ns(after["startedAt"])
            <= instant_ns(restarted["at"]) <= instant_ns(run_started)):
        raise ValueError("independent Docker timestamps do not order the killed container and first replacement")

from copy import deepcopy
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

import managed_lost_ack as managed
import run_engine_lost_ack as fault
from interrupted_foreground import verify_interrupted_empty
from test_interrupted_foreground import SOURCE_SHA, at, interrupted_halfway
from test_run_engine_lost_ack import selection


ATTEMPT = str(UUID(int=139))
CONTAINER = "e" * 64


def incarnation(pid, ticks):
    return {"hostname": CONTAINER[:12], "bootId": str(UUID(int=7)), "pidNamespace": "pid:[22]",
            "processPid": pid, "processStartTicks": ticks}


def trial():
    data = interrupted_halfway()
    events = data["events"]
    events[0]["timeoutSeconds"] = 2400
    events[0]["incarnation"] = incarnation(7, 100)
    events[2].update(incarnation=events[0]["incarnation"], plannedExitCode=137)
    # Match the lost-ack child's numeric PID in a distinct service incarnation.
    events[3].update(workerPid=41, incarnation=incarnation(41, 150))
    previous = None
    for index, event in enumerate(events):
        events[index] = managed.chained({**event, "attemptId": ATTEMPT, "contract": managed.MARKER_CONTRACT}, previous)
        previous = events[index]["eventSha256"]
    data["evidence"]["supervisor"] = {
        "contract": managed.DOCKER_CONTRACT, "attemptId": ATTEMPT, "containerId": CONTAINER,
        "killedEventSha256": events[2]["eventSha256"], "exitCode": 137,
        "exitedAt": "2026-12-03T14:09:10.000000008Z",
        "before": {"hostPid": 234, "restartCount": 0, "startedAt": "2026-12-03T14:00:00.415213118Z"},
        "after": {"hostPid": 999, "restartCount": 1, "startedAt": "2026-12-03T14:09:10.000000009Z"},
    }
    return data


class ManagedScoringTest(unittest.TestCase):
    def test_equal_inner_pid_requires_independent_first_docker_restart_and_exact_halfway_prefix(self):
        data = trial()
        result = verify_interrupted_empty(**data)
        self.assertEqual(result["importsAtReaderRestart"], 71)
        self.assertEqual(result["acknowledgedBeforeFault"]["count"], 70)
        for key, value in (("attemptId", str(UUID(int=1))), ("exitCode", 2),
                           ("killedEventSha256", "9" * 64), ("containerId", "a" * 64)):
            wrong = deepcopy(data)
            wrong["evidence"]["supervisor"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "exact kill"):
                verify_interrupted_empty(**wrong)
        del data["evidence"]["supervisor"]
        with self.assertRaisesRegex(ValueError, "requires independent Docker"):
            verify_interrupted_empty(**data)

    def test_rejects_reversed_sub_microsecond_order_and_later_manager_restart(self):
        data = trial()
        external = data["evidence"]["supervisor"]
        external["after"]["startedAt"] = "2026-12-03T14:09:10.000000007Z"
        with self.assertRaisesRegex(ValueError, "Docker timestamps"):
            verify_interrupted_empty(**data)
        external["after"].update(startedAt="2026-12-03T15:09:10.000000009+01:00", restartCount=2)
        with self.assertRaisesRegex(ValueError, "first service replacement"):
            verify_interrupted_empty(**data)
        external["after"]["restartCount"] = 1
        self.assertEqual(verify_interrupted_empty(**data)["ownerCommits"], 73)

    def test_rejects_tampered_marker_and_reader_started_in_later_incarnation(self):
        data = trial()
        events = data["events"]
        changed = deepcopy(data)
        changed["events"][1]["producer"]["acknowledgedPrefix"]["sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "marker chain"):
            verify_interrupted_empty(**changed)
        event = {"event": "ordinary_reentry", "at": at(11, 1), "ordinal": 2, "incarnation": incarnation(41, 200),
                 "attemptId": ATTEMPT, "contract": managed.MARKER_CONTRACT}
        data["reentries"] = [managed.chained(event, events[-1]["eventSha256"])]
        self.assertEqual(verify_interrupted_empty(**data)["ownerCommits"], 73)
        data["reentries"] = [managed.chained({**event, "at": at(10, 59)}, events[-1]["eventSha256"])]
        with self.assertRaisesRegex(ValueError, "began in a later service replacement"):
            verify_interrupted_empty(**data)


class ManagedReplayTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.marker = Path(scratch.name) / "fault.jsonl"
        self.args = selection(marker=self.marker, supervised_attempt=ATTEMPT, source_sha256=SOURCE_SHA,
                              after_acknowledgements=70, fault_timeout_seconds=2400)
        self.events = trial()["events"]
        self.replacement = self.events[3]["incarnation"]

    def write(self, events):
        self.marker.write_bytes(b"".join(managed.canonical(row) + b"\n" for row in events))

    def test_partial_or_wrong_marker_never_rearms_or_enters_engine(self):
        for events, message in (
                ([], "incomplete"),
                (self.events[:1], "complete confirmed kill"),
                (self.events[:2], "complete confirmed kill"),
                ([*self.events[:2], {**self.events[2], "returnCode": 0}], "marker chain")):
            with self.subTest(events=len(events)), patch.object(fault, "interrupt_once") as interrupt:
                self.write(events)
                previous = self.marker.read_bytes()
                with patch.object(fault.os, "execv") as execute, self.assertRaisesRegex(ValueError, message):
                    fault.run_managed(self.args)
                self.assertEqual(self.marker.read_bytes(), previous)
                interrupt.assert_not_called()
                execute.assert_not_called()
        self.marker.unlink()
        with patch.object(fault, "interrupt_once") as interrupt:
            with self.assertRaisesRegex(ValueError, "reserved .* missing its marker"):
                fault.run_managed(self.args)
            interrupt.assert_not_called()

    def test_changed_selection_and_pending_prefix_are_refused(self):
        self.write(self.events[:3])
        journal = managed.journal_path(self.marker)
        with patch.object(fault, "verify_boundary") as probe, patch.object(fault, "verify_reentry_source") as check:
            self.args.source_sha256 = "b" * 64
            with self.assertRaisesRegex(ValueError, "armed source selection"):
                fault.managed_reentry(self.args, self.replacement, self.marker, journal)
            check.assert_not_called()
            probe.assert_not_called()
            self.args.source_sha256 = SOURCE_SHA
            probe.return_value = {"acknowledgedPrefix": {"count": 70, "sha256": "a" * 64}}
            with self.assertRaisesRegex(ValueError, "exact acknowledged prefix"):
                fault.managed_reentry(self.args, self.replacement, self.marker, journal)
        self.assertEqual(managed.read_marker(self.marker, 4)[1], self.events[:3])
        self.assertFalse(journal.exists())

    def test_replay_is_idempotent_and_later_restarts_do_not_change_first_marker(self):
        self.write(self.events)
        journal = managed.journal_path(self.marker)
        later = incarnation(41, 300)
        previous = self.marker.read_bytes()
        with patch.object(fault, "verify_reentry_source"), patch.object(fault, "verify_boundary") as probe:
            fault.managed_reentry(self.args, self.replacement, self.marker, journal)
            self.assertFalse(journal.exists())
            fault.managed_reentry(self.args, later, self.marker, journal)
            fault.managed_reentry(self.args, later, self.marker, journal)
            probe.assert_not_called()
            with self.assertRaisesRegex(ValueError, "incarnation is repeated"):
                fault.managed_reentry(self.args, self.replacement, self.marker, journal)
        self.assertEqual(self.marker.read_bytes(), previous)
        reentries = managed.read_marker(journal, managed.MAX_REENTRIES)[1]
        self.assertEqual([row["ordinal"] for row in reentries], [2])
        self.assertEqual(managed.validate_reentries(self.events, reentries)[-1], later)

    def test_real_process_kill_service_exit_then_distinct_invocation_executes_ordinary_main(self):
        root = self.marker.parent
        witness = self.events[1]
        (root / "witness.json").write_text(json.dumps({key: witness[key] for key in
                                                      ("receipt", "delivery", "responseAt", "responseStatus", "responsePath")}))
        (root / "producer.json").write_text(json.dumps(witness["producer"]))
        package = root / "rockingest_engine"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "main.py").write_text(
            "import json, os, sys\nopen('ordinary.json','w').write(json.dumps([os.getpid(),sys.argv[1:]]))\n")
        launcher = root / "launcher.py"
        launcher.write_text("""
import json, os, subprocess, sys
from pathlib import Path
import run_engine_lost_ack as fault

fault.guarded_database = lambda: None
fault.verify_reentry_source = lambda witness: None
def probe(event, count):
    if os.environ.get("TEST_BOUNDARY_REFUSAL") == "1":
        raise RuntimeError("owner receipt differs")
    return json.loads(Path("producer.json").read_text())
fault.verify_boundary = probe
actual_popen = subprocess.Popen
def spawn(command, **kwargs):
    child = (
        "import json, os, signal, sys; "
        "w = json.load(open('witness.json')); w['workerPid'] = os.getpid(); "
        "p = os.fdopen(int(sys.argv[1]), 'w'); p.write(json.dumps(w) + chr(10)); p.close(); "
        "signal.alarm(6); signal.pause()"
    )
    return actual_popen([sys.executable, "-B", "-c", child, command[-1]], **kwargs)
fault.subprocess.Popen = spawn
fault.main()
""")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(fault.__file__).resolve().parent)
        args = [sys.executable, "-B", str(launcher), "--source-sha256", SOURCE_SHA,
                "--after-acknowledgements", "70", "--fault-timeout-seconds", "3",
                "--marker", str(self.marker), "--supervised-attempt", ATTEMPT]
        killed = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=8, check=False)
        self.assertEqual(killed.returncode, 137, killed.stderr.decode())
        phases = managed.read_marker(self.marker, 4)[1]
        self.assertEqual([row["event"] for row in phases], list(managed.PHASES[:3]))
        self.assertEqual(phases[2]["returnCode"], -9)
        self.assertFalse(Path(root / "ordinary.json").exists())
        restarted = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=8, check=False)
        self.assertEqual(restarted.returncode, 0, restarted.stderr.decode())
        final = managed.read_marker(self.marker, 4)[1]
        managed.validate_managed_phases(final, ATTEMPT, complete=True)
        self.assertEqual(final[:3], phases)
        self.assertEqual(json.loads((root / "ordinary.json").read_text()), [final[3]["workerPid"], []])
        (root / "ordinary.json").unlink()
        another_marker = root / "before-kill.jsonl"
        args[args.index("--marker") + 1] = str(another_marker)
        refused = subprocess.run(args, cwd=root, env={**env, "TEST_BOUNDARY_REFUSAL": "1"},
                                 capture_output=True, timeout=8, check=False)
        self.assertEqual(refused.returncode, 2, refused.stderr.decode())
        self.assertIn(b"owner receipt differs", refused.stderr)
        reserved = another_marker.read_bytes()
        self.assertEqual([row["event"] for row in managed.read_marker(another_marker, 4)[1]], ["armed"])
        early = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=8, check=False)
        self.assertEqual(early.returncode, 2, early.stderr.decode())
        self.assertEqual(another_marker.read_bytes(), reserved)
        self.assertFalse((root / "ordinary.json").exists())


if __name__ == "__main__":
    unittest.main()

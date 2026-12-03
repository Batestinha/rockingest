from contextlib import redirect_stderr
from datetime import datetime
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import run_engine_lost_ack as qualification


SOURCE_SHA = "1" * 64
PAYLOAD_SHA = "2" * 64
SOURCE_ID = "088ea634-a043-453a-8d66-a5301032690d"
EDITION_ID = "017a51da-1f30-4e16-9486-7ccdf3463c0e"
IDENTITY = {
    "idempotencyKey": "5963dfb2-ef1f-4379-8c14-93e6aefb1426",
    "climbId": "climb-a",
    "revisionId": "2e0d3156-fc44-4f34-9296-c7d2366a1695",
    "revision": 3,
    "operation": "UPSERT",
}
PAYLOAD = {**IDENTITY, "sourceId": SOURCE_ID, "sourceDocumentId": EDITION_ID, "sourceSha256": SOURCE_SHA}
RECEIPT = {**IDENTITY, "payloadSha256": PAYLOAD_SHA, "complete": True}
DELIVERY = {**IDENTITY, "sourceId": SOURCE_ID, "sourceVersionId": EDITION_ID, "sourceSha256": SOURCE_SHA,
            "payloadSha256": PAYLOAD_SHA}
OUTBOX = {
    "id": IDENTITY["idempotencyKey"], "climb_id": IDENTITY["climbId"], "revision_id": IDENTITY["revisionId"],
    "revision": 3, "operation": "UPSERT", "payload_sha256": PAYLOAD_SHA, "source_id": SOURCE_ID,
    "version_id": EDITION_ID, "sha256": SOURCE_SHA, "state": "pending", "receipt": None, "delivered_at": None,
}


def selection(**overrides):
    return SimpleNamespace(**({
        "source_sha256": SOURCE_SHA, "source_version_id": None, "climb_id": None, "fault_timeout_seconds": 2,
        "after_acknowledgements": 0,
    } | overrides))


def response(status=201, path="/v1/climbing/climb-deliveries"):
    return SimpleNamespace(status_code=status, is_success=200 <= status < 300,
                           request=SimpleNamespace(url=SimpleNamespace(path=path)))


class ObservationStarted(BaseException):
    pass


class BoundaryTest(unittest.TestCase):
    def test_normal_post_and_paged_commit_use_the_real_send_result_before_return(self):
        for endpoint in ("/v1/climbing/climb-deliveries", "/v1/climbing/climb-delivery-commit"):
            with self.subTest(path=endpoint):
                reply = response(path=endpoint)
                send = Mock(return_value=reply)
                checked_json = Mock(return_value=RECEIPT)
                report = Mock(side_effect=ObservationStarted)
                wrapped = qualification.intercept(send, checked_json, selection(), report)

                with self.assertRaises(ObservationStarted):
                    wrapped("client", "origin", {}, PAYLOAD, PAYLOAD_SHA)

                send.assert_called_once_with("client", "origin", {}, PAYLOAD, PAYLOAD_SHA)
                checked_json.assert_called_once_with(reply)
                event, = report.call_args.args
                self.assertEqual(event["responsePath"], endpoint)
                self.assertEqual(event["workerPid"], os.getpid())
                self.assertEqual(event["delivery"], DELIVERY)
                self.assertEqual(event["receipt"], RECEIPT)

    def test_refusals_and_other_guides_or_operations_pass_through(self):
        for args, payload, status in (
                (selection(), PAYLOAD, 409),
                (selection(), PAYLOAD, 503),
                (selection(), {**PAYLOAD, "sourceSha256": "f" * 64}, 201),
                (selection(), {**PAYLOAD, "operation": "WITHDRAW"}, 201),
                (selection(climb_id="climb-b"), PAYLOAD, 201),
                (selection(source_version_id="elsewhere"), PAYLOAD, 201)):
            with self.subTest(args=args, status=status):
                reply = response(status)
                checked_json = Mock()
                report = Mock()
                send = qualification.intercept(Mock(return_value=reply), checked_json, args, report)
                self.assertIs(send(None, None, None, payload, PAYLOAD_SHA), reply)
                checked_json.assert_not_called()
                report.assert_not_called()

    def test_waits_until_70_durable_acknowledgements_to_report_a_success(self):
        reply = response()
        count = Mock(side_effect=(69, 70))
        report = Mock(side_effect=ObservationStarted)
        wrapped = qualification.intercept(Mock(return_value=reply), Mock(return_value=RECEIPT),
                                          selection(after_acknowledgements=70), report, count)
        self.assertIs(wrapped(None, None, None, PAYLOAD, PAYLOAD_SHA), reply)
        report.assert_not_called()
        with self.assertRaises(ObservationStarted):
            wrapped(None, None, None, PAYLOAD, PAYLOAD_SHA)
        self.assertEqual(count.call_count, 2)
        count.assert_called_with(DELIVERY, 71)
        report.assert_called_once()

    def test_verified_prefix_requires_distinct_matching_receipts_before_the_boundary(self):
        owner_key = "4539c053-c57b-46c7-b026-76277e80b0f2"
        receipt = {**RECEIPT, "climbId": "earlier", "idempotencyKey": owner_key}
        delivered = datetime.fromisoformat("2026-12-03T17:20:10Z")
        interrupted = datetime.fromisoformat("2026-12-03T17:20:20Z")
        row = {**receipt, "receipt": receipt, "deliveredAt": delivered}
        prefix = qualification.verify_prefix([row], 1, DELIVERY, interrupted)
        self.assertEqual(prefix["count"], 1)
        self.assertEqual(prefix, qualification.acknowledgement_prefix([
            {**row, "deliveredAt": "2026-12-03T18:20:10+01:00"},
        ]))
        for rows, size in (([row], 0), ([row, row], 2), ([], 1)):
            with self.subTest(rows=len(rows), size=size), self.assertRaisesRegex(RuntimeError, "distinct producer"):
                qualification.verify_prefix(rows, size, DELIVERY, interrupted)
        for invalid in ({**row, "climbId": DELIVERY["climbId"]}, {**row, "deliveredAt": None}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "does not follow"):
                qualification.verify_prefix([invalid], 1, DELIVERY, interrupted)
        with self.assertRaisesRegex(ValueError, "invalid acknowledged prefix receipt"):
            qualification.verify_prefix([{**row, "payloadSha256": "a" * 64}], 1, DELIVERY, interrupted)

    def test_send_errors_and_malformed_success_never_report_a_fault(self):
        report = Mock()
        wrapped = qualification.intercept(Mock(side_effect=TimeoutError), Mock(), selection(), report)
        with self.assertRaises(TimeoutError):
            wrapped(None, None, None, PAYLOAD, PAYLOAD_SHA)
        reply = response()
        for checked in (Mock(side_effect=ValueError), Mock(return_value={"error": "refused"}),
                        Mock(return_value={**RECEIPT, "revision": 4})):
            wrapped = qualification.intercept(Mock(return_value=reply), checked, selection(), report)
            self.assertIs(wrapped(None, None, None, PAYLOAD, PAYLOAD_SHA), reply)
        report.assert_not_called()

    def test_requires_exact_saved_receipt_and_pending_outbox_identity(self):
        event = {"receipt": RECEIPT, "delivery": DELIVERY}
        qualification.validate_identity(event, RECEIPT, OUTBOX)
        qualification.validate_identity(event, RECEIPT, {**OUTBOX, "state": "waiting"})
        for key in (*IDENTITY, "payloadSha256"):
            with self.subTest(receipt_key=key):
                wrong = {**RECEIPT, key: "wrong"}
                with self.assertRaisesRegex(RuntimeError, "saved owner receipt"):
                    qualification.validate_identity(event, wrong, OUTBOX)
                with self.assertRaisesRegex(RuntimeError, "saved owner receipt"):
                    qualification.validate_identity({**event, "receipt": wrong}, wrong, OUTBOX)
        for row in (None, {**OUTBOX, "receipt": RECEIPT}, {**OUTBOX, "delivered_at": "yesterday"},
                    {**OUTBOX, "state": "delivered"}, {**OUTBOX, "version_id": "wrong"}):
            with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, "outbox row"):
                qualification.validate_identity(event, RECEIPT, row)


class SupervisorTest(unittest.TestCase):
    worker_script = r"""
import json, os, signal, sys
with os.fdopen(int(sys.argv[1]), "w") as pipe:
    pipe.write(json.dumps({"workerPid": os.getpid()}) + "\n")
signal.pause()
"""

    def test_verified_fault_kills_worker_once_and_restarts_plain_engine(self):
        real_popen = subprocess.Popen
        workers = []

        def launch(command, **kwargs):
            child = [sys.executable, "-c", self.worker_script, command[-1]] if not workers else [
                sys.executable, "-c", "import time; time.sleep(0.9); raise SystemExit(23)"]
            worker = real_popen(child, **kwargs)
            workers.append(worker)
            self.addCleanup(qualification.stop_worker, worker)
            return worker

        def verify(event, target):
            self.assertEqual(event["workerPid"], workers[0].pid)
            self.assertIsNone(workers[0].poll())
            self.assertEqual([row["event"] for row in read_events()], ["armed"])
            self.assertEqual(target, 70)
            return {"state": "pending", "receipt": None}

        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as marker:
            def read_events():
                position = marker.tell()
                marker.seek(0)
                result = [json.loads(line) for line in marker]
                marker.seek(position)
                return result

            with (patch.object(qualification.subprocess, "Popen", side_effect=launch) as popen,
                  patch.object(qualification, "verify_boundary", side_effect=verify)):
                with self.assertRaisesRegex(RuntimeError, r"restarted engine .* exited \(status 23\)"):
                    qualification.supervise(selection(fault_timeout_seconds=0.8, after_acknowledgements=70), marker)
                self.assertEqual(popen.call_count, 2)
                first, second = popen.call_args_list
                self.assertEqual(first.kwargs["env"], second.kwargs["env"])
                self.assertEqual(second.args[0], [sys.executable, "-B", "-m", "rockingest_engine.main"])
                self.assertNotIn("pass_fds", second.kwargs)

            armed, witness, killed, restarted = read_events()
            self.assertEqual(armed["workerPid"], workers[0].pid)
            self.assertEqual(armed["afterAcknowledgements"], 70)
            self.assertEqual(witness["producer"], {"state": "pending", "receipt": None})
            self.assertEqual(killed["returnCode"], -signal.SIGKILL)
            self.assertEqual(restarted["workerPid"], workers[1].pid)

    def test_failed_boundary_proof_does_not_count_as_the_fault_or_restart(self):
        real_popen = subprocess.Popen

        def launch(command, **kwargs):
            worker = real_popen([sys.executable, "-c", self.worker_script, command[-1]], **kwargs)
            self.addCleanup(qualification.stop_worker, worker)
            return worker

        with (tempfile.TemporaryFile(mode="w+", encoding="utf-8") as marker,
              patch.object(qualification.subprocess, "Popen", side_effect=launch) as popen,
              patch.object(qualification, "verify_boundary", side_effect=RuntimeError("receipt mismatch"))):
            with self.assertRaisesRegex(RuntimeError, "receipt mismatch"):
                qualification.supervise(selection(), marker)
            popen.assert_called_once()
            marker.seek(0)
            self.assertEqual([json.loads(line)["event"] for line in marker], ["armed"])

    def observe_failure(self, bootstrap, timeout, message):
        real_popen = subprocess.Popen
        workers = []

        def launch(command, **kwargs):
            worker = real_popen([sys.executable, "-c", bootstrap, command[-1]], **kwargs)
            self.addCleanup(qualification.stop_worker, worker)
            workers.append(worker)
            return worker

        with (tempfile.TemporaryFile(mode="w+", encoding="utf-8") as marker,
              patch.object(qualification.subprocess, "Popen", side_effect=launch) as popen,
              patch.object(qualification, "verify_boundary") as verify):
            started = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, message):
                qualification.supervise(selection(fault_timeout_seconds=timeout), marker)
            elapsed = time.monotonic() - started
            popen.assert_called_once()
            verify.assert_not_called()
            self.assertIsNotNone(workers[0].poll())
            marker.seek(0)
            armed, failure = (json.loads(line) for line in marker)
            self.assertEqual(armed["event"], "armed")
            self.assertEqual(armed["workerPid"], workers[0].pid)
            self.assertEqual(failure["workerPid"], workers[0].pid)
            return elapsed, failure

    def test_silent_live_worker_times_out_without_restart(self):
        elapsed, failure = self.observe_failure(
            "import signal; signal.pause()", 0.3, "no fault witness before the observation deadline"
        )
        self.assertLess(elapsed, 2)
        self.assertEqual(failure["event"], "fault_timeout")
        self.assertEqual(failure["timeoutSeconds"], 0.3)
        self.assertIn("no fault witness", failure["reason"])

    def test_unterminated_event_times_out_even_with_more_bytes_arriving(self):
        elapsed, failure = self.observe_failure(
            """
import os, sys, time
fd = int(sys.argv[1])
while True:
    os.write(fd, b"{")
    time.sleep(0.02)
""",
            0.3,
            "incomplete fault witness before the observation deadline",
        )
        self.assertLess(elapsed, 2)
        self.assertEqual(failure["event"], "fault_timeout")
        self.assertEqual(failure["timeoutSeconds"], 0.3)
        self.assertIn("incomplete fault witness", failure["reason"])

    def test_worker_closing_pipe_while_alive_fails_before_deadline(self):
        elapsed, failure = self.observe_failure(
            "import os, signal, sys; os.close(int(sys.argv[1])); signal.pause()",
            5,
            "closed the fault witness pipe while still running",
        )
        self.assertLess(elapsed, 2)
        self.assertEqual(failure["event"], "fault_observation_failed")
        self.assertIn("while still running", failure["reason"])

    def test_invalid_fault_timeouts_are_rejected_before_startup(self):
        for value in ("0", "-1", "inf", "nan"):
            argv = ["agent", "--source-sha256", SOURCE_SHA, "--marker", "unused.jsonl", "--fault-timeout-seconds", value]
            with (self.subTest(value=value), patch.object(sys, "argv", argv),
                  patch.object(qualification, "guarded_database") as guard, redirect_stderr(io.StringIO()) as stderr):
                with self.assertRaises(SystemExit) as failure:
                    qualification.main()
                self.assertEqual(failure.exception.code, 2)
                self.assertIn("requires a finite positive number", stderr.getvalue())
                guard.assert_not_called()

    def test_acknowledgement_count_is_bounded_before_startup(self):
        for value in ("-1", str(qualification.MAX_ACKNOWLEDGEMENTS + 1)):
            argv = ["agent", "--source-sha256", SOURCE_SHA, "--marker", "unused.jsonl", "--after-acknowledgements", value]
            with (self.subTest(value=value), patch.object(sys, "argv", argv),
                  patch.object(qualification, "guarded_database") as guard, redirect_stderr(io.StringIO()) as stderr):
                with self.assertRaises(SystemExit) as failure:
                    qualification.main()
                self.assertEqual(failure.exception.code, 2)
                self.assertIn("--after-acknowledgements requires an integer from 0 to", stderr.getvalue())
                guard.assert_not_called()

    def test_unexpected_first_exit_does_not_restart(self):
        real_popen = subprocess.Popen

        def launch(_command, **kwargs):
            return real_popen([sys.executable, "-c", "raise SystemExit(17)"], **kwargs)

        with (tempfile.TemporaryFile(mode="w+", encoding="utf-8") as marker,
              patch.object(qualification.subprocess, "Popen", side_effect=launch) as popen):
            with self.assertRaisesRegex(RuntimeError, "exited before the fault .*status 17"):
                qualification.supervise(selection(), marker)
            popen.assert_called_once()
            marker.seek(0)
            armed, failed = (json.loads(line) for line in marker)
            self.assertEqual(armed["event"], "armed")
            self.assertEqual(failed["event"], "fault_observation_failed")
            self.assertIn("status 17", failed["reason"])

    def test_main_preserves_existing_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "lost-ack.jsonl"
            marker.write_text("prior evidence\n")
            with (patch.object(sys, "argv", ["agent", "--source-sha256", SOURCE_SHA, "--marker", str(marker)]),
                  patch.object(qualification, "guarded_database") as guard,
                  patch.object(qualification.signal, "signal"),
                  patch.object(qualification, "supervise") as supervise):
                with self.assertRaises(FileExistsError):
                    qualification.main()
                guard.assert_called_once()
                supervise.assert_not_called()
            self.assertEqual(marker.read_text(), "prior evidence\n")


if __name__ == "__main__":
    unittest.main()

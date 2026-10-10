from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from climbing_ingest_worker.agent_runtime import AgentError, bounded_communicate
from climbing_ingest_worker import codex_review as review
from climbing_ingest_worker.codex_review import auto_review_once
from test_review_response import response


class ReviewDeadlineTests(unittest.TestCase):
    def controller(self, *, retry=0, prepare_seconds=0, first_seconds=0, malformed=False,
                   candidate_count=1, unit_store=None, unit_load_error=None):
        """Exercise the controller's two-call path with a deterministic slow provider."""
        clock = [100.0]
        calls = []
        page = {"ingestionRunId": "run", "sourceDocumentId": "document", "sourcePageId": "page",
            "pageNumber": 1, "deterministicCandidateCount": candidate_count,
            "deterministicCandidates": [{"id": "candidate"+str(i)} for i in range(candidate_count)], "text": "1 ? 6a"}
        queue_job = SimpleNamespace(id="job", resource_id="page",
            input_payload={"automaticTimeoutRetry": retry},workflow_claim=MagicMock(),workflow_binding=None,workflow_context=None)
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.write_bytes(b"Protocol deadline fixture; no production source")

            @contextmanager
            def workspace(**_):
                yield root

            def export(*_, **__):
                clock[0] += prepare_seconds
                return {"contexts": [dict(page)]}

            def provider(prompt, *_, timeout_seconds, **__):
                calls.append(timeout_seconds)
                if len(calls) == 1:
                    clock[0] += first_seconds
                    if malformed:
                        return "invalid json"
                selected, _ = json.JSONDecoder().raw_decode(prompt.split('\nContext JSON:\n', 1)[1])
                count = selected['contexts'][0]['deterministicCandidateCount']
                result = response()
                result['candidateAudit'].update(reviewedCandidateCount=count,acceptedCandidateCount=count)
                return json.dumps(result)

            namespace = "climbing_ingest_worker.codex_review."
            values = {
                "next_job_id": MagicMock(return_value="job"),
                "heavy_job_lease": MagicMock(return_value=nullcontext(True)),
                "claim_job": MagicMock(return_value=queue_job),
                "_runtime_review_document_for_job": MagicMock(return_value={"ingestion_run_id": "run"}),
                "_runtime_review_document_job": MagicMock(),
                "review_input_sha256": MagicMock(return_value="a" * 64),
                "export_review_contexts": export,
                "Database": MagicMock(),
                "_write_runtime_review_campaign_event": MagicMock(),
                "disposable_codex_directory": workspace,
                "_stage_runtime_review_images": lambda value, _: {**value, "contexts": [
                    {**item, "codexImagePath": str(evidence), "imageReadableByCodex": True} for item in value['contexts']]},
                "prepare_codex_workspace": MagicMock(),
                "codex_child_process_config": MagicMock(),
                "_run_codex_exec_locked": provider,
                "start_review_model_call": MagicMock(),
                "finish_review_model_call": MagicMock(),
                "import_reviews": MagicMock(return_value=["review"]),
                "succeed_job": MagicMock(),
                "fail_job": MagicMock(),
                "enqueue_post_adjudication_review": MagicMock(),
            }
            for name, value in values.items():
                stack.enter_context(patch(namespace + name, value))
            # These are provider deadline tests. The native output transaction
            # and its process-loss cases run in test_review_workflow_postgres.
            stack.enter_context(patch(namespace+'workflow.output_transaction',return_value=nullcontext()))
            if unit_store is not None:
                unit_namespace = 'climbing_ingest_worker.review_units.'
                def save(*_, unit_id, record, context_sha256, **__):
                    unit_store[unit_id] = {'result_json':record, 'context_sha256':context_sha256}
                for name, value in {'select_unit':MagicMock(), 'yield_job':MagicMock(),
                    'save_receipt':save, 'load_receipts':MagicMock(side_effect=unit_load_error) if unit_load_error
                    else lambda *_: dict(unit_store)}.items():
                    stack.enter_context(patch(unit_namespace+name, value))
            stack.enter_context(patch(namespace + "time.monotonic", side_effect=lambda: clock[0]))
            stack.enter_context(patch.dict(os.environ, {"TOPOMARE_WORK_QUANTUM_SECONDS": "780"}))
            result = auto_review_once("postgres://isolated", timeout_seconds=900)
        return result, calls, values

    def test_native_retries_never_grow_past_the_remaining_host_quantum(self):
        for retry in range(4):
            with self.subTest(retry=retry):
                result, calls, mocks = self.controller(retry=retry, prepare_seconds=40)
                self.assertEqual(calls, [650])
                self.assertEqual(result["action"], "reviewed_pages")
                mocks["succeed_job"].assert_called_once()

    def test_units_resume_after_process_loss_and_cannot_finish_a_partial_page(self):
        saved = {}
        first, calls, mocks = self.controller(candidate_count=40, unit_store=saved)
        self.assertEqual(first['action'], 'review_unit_completed')
        self.assertEqual((first['completedUnits'],first['totalUnits']), (1,2))
        mocks['import_reviews'].assert_not_called()
        mocks['succeed_job'].assert_not_called()
        second, calls, mocks = self.controller(candidate_count=40, unit_store=saved)
        self.assertEqual(second['action'], 'reviewed_pages')
        self.assertEqual(len(calls), 1, 'completed unit must not call the provider again')
        payload = mocks['import_reviews'].call_args.args[1]
        self.assertEqual(payload['reviews'][0]['result']['candidateAudit']['reviewedCandidateCount'], 40)
        third, calls, mocks = self.controller(candidate_count=40, unit_store=saved)
        self.assertEqual(third['action'], 'reviewed_pages')
        self.assertEqual(calls, [], 'a lost final import must reuse every completed unit')

    def test_unit_storage_failure_records_a_defect_without_abandoning_the_claim(self):
        result, calls, mocks = self.controller(candidate_count=40,unit_store={},unit_load_error=RuntimeError('storage unavailable'))
        self.assertEqual(result['action'],'failed')
        self.assertEqual(result['diagnostic']['stage'],'select_review_unit')
        self.assertEqual(calls,[])
        mocks['fail_job'].assert_called_once()

    def test_schema_correction_uses_the_remaining_time_not_a_second_full_deadline(self):
        result, calls, mocks = self.controller(prepare_seconds=40, first_seconds=500, malformed=True)
        self.assertEqual(calls, [650, 150])
        self.assertEqual(result["action"], "reviewed_pages")
        self.assertEqual(mocks["start_review_model_call"].call_count, 2)

    def test_expiry_before_correction_records_failure_without_starting_another_call(self):
        result, calls, mocks = self.controller(first_seconds=690, malformed=True)
        self.assertEqual(calls, [690])
        self.assertEqual(result["action"], "failed")
        self.assertEqual(result["errorCode"], "agent_timeout")
        mocks["fail_job"].assert_called_once()
        mocks["succeed_job"].assert_not_called()
        mocks["import_reviews"].assert_not_called()
        mocks["start_review_model_call"].assert_called_once()
        diagnostic = mocks["fail_job"].call_args.kwargs['details']['diagnostic']
        self.assertEqual(diagnostic['stage'], 'codex_exec')
        self.assertEqual(diagnostic['inputSha256'], 'a' * 64)
        self.assertEqual(diagnostic['remainingSeconds'], 0)

    def test_slow_context_preparation_cannot_start_a_provider_after_expiry(self):
        result, calls, mocks = self.controller(prepare_seconds=700)
        self.assertEqual(calls, [])
        self.assertEqual(result["errorCode"], "agent_timeout")
        mocks["fail_job"].assert_called_once()
        mocks["start_review_model_call"].assert_not_called()

    def test_invalid_host_quantum_fails_before_claiming_work(self):
        for value in ("bad", "119", "3601"):
            with self.subTest(value=value), patch.dict(os.environ, {"TOPOMARE_WORK_QUANTUM_SECONDS": value}), \
                    patch("climbing_ingest_worker.codex_review.claim_job") as claim:
                with self.assertRaises(ValueError):
                    auto_review_once("postgres://isolated", timeout_seconds=900)
                claim.assert_not_called()

    def test_an_unscheduled_review_preserves_its_explicit_timeout(self):
        with patch.dict(os.environ, clear=True):
            self.assertIsNone(review._native_review_deadline())
            self.assertEqual(review._remaining_review_timeout(900, None), 900)

    def test_hung_subprocess_returns_control_before_the_outer_worker_deadline(self):
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        started = time.monotonic()
        try:
            with self.assertRaises(AgentError) as caught:
                bounded_communicate(child, "review", review._remaining_review_timeout(900, started + 2.1))
            self.assertEqual(caught.exception.error_code, "agent_timeout")
            self.assertLess(time.monotonic() - started, 5)
        finally:
            child.kill()
            child.wait(timeout=5)
            for stream in (child.stdin, child.stdout, child.stderr):
                stream.close()


if __name__ == "__main__":
    unittest.main()

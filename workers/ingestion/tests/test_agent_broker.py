from __future__ import annotations

import types
import unittest
from unittest.mock import patch

from climbing_ingest_worker import agent_broker
from climbing_ingest_worker.agent_runtime import AgentError


class FakeConnection:
    def __init__(self, *, another_model_ready: bool) -> None:
        self.another_model_ready = another_model_ready
        self.calls: list[tuple[str, list[object]]] = []

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, statement: str, values: list[object]) -> object:
        self.calls.append((statement, values))
        if "SELECT EXISTS" in statement:
            return types.SimpleNamespace(fetchone=lambda: {"ready": self.another_model_ready})
        if "SELECT 1 FROM agent_connection_tests" in statement:
            return types.SimpleNamespace(fetchone=lambda: {"present": 1})
        return types.SimpleNamespace(rowcount=1)


class AgentBrokerConnectionTestPolicy(unittest.TestCase):
    def test_unsupported_model_does_not_degrade_connection_with_another_passed_model(self) -> None:
        connection = FakeConnection(another_model_ready=True)
        with patch.object(agent_broker, "connect", return_value=connection):
            agent_broker._record_connection_test_failure(
                "connection-1", "unsupported-model", "test-1",
                AgentError("agent_model_unavailable", retryable=True),
            )

        connection_update = next(call for call in connection.calls if "UPDATE agent_connections" in call[0])
        test_update = next(call for call in connection.calls if "UPDATE agent_connection_tests" in call[0])
        self.assertEqual(connection_update[1], ["ready", None, "connection-1"])
        self.assertEqual(test_update[1], ["failed", 3600, "agent_model_unavailable", "test-1"])
        self.assertIn("lease_expires_at=NULL", test_update[0])

    def test_unsupported_only_model_fails_closed_and_becomes_non_runnable(self) -> None:
        connection = FakeConnection(another_model_ready=False)
        with patch.object(agent_broker, "connect", return_value=connection):
            agent_broker._record_connection_test_failure(
                "connection-1", "unsupported-model", "test-1",
                AgentError("agent_model_unavailable", retryable=True),
            )

        connection_update = next(call for call in connection.calls if "UPDATE agent_connections" in call[0])
        test_update = next(call for call in connection.calls if "UPDATE agent_connection_tests" in call[0])
        self.assertEqual(connection_update[1], ["waiting", "agent_model_unavailable", "connection-1"])
        self.assertEqual(test_update[1][0], "failed")


if __name__ == "__main__":
    unittest.main()

"""Historical recovery records survived the removal of the dispatcher."""
from importlib.util import find_spec
import unittest
from unittest.mock import Mock

from rockingest_engine import climb_recovery
from rockingest_engine.db import SchedulerRetired


class RetiredRecoveryTests(unittest.TestCase):
    def test_no_intent_dispatcher_is_shipped(self):
        self.assertIsNone(find_spec('rockingest_engine.recovery_intents'))

    def test_recheck_refuses_before_editing_historical_records(self):
        connection = Mock()
        with self.assertRaisesRegex(SchedulerRetired, 'ingestion_scheduler_retired'):
            climb_recovery.recheck(connection, 'root', [], 'retry', 'request')
        self.assertEqual(connection.mock_calls, [])

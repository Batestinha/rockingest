"""Safe transport diagnostics use normal HTTP method/phase only."""
import io
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from urllib.error import URLError
from rockingest_guide_observer import __main__ as observer

class FeedDiagnostics(unittest.TestCase):
    def setUp(self):
        directory=Path(self.enterContext(TemporaryDirectory()))
        self.state=observer.database(directory/'state.sqlite')
        self.addCleanup(self.state.close)
        token=directory/'feed';token.write_text('test-feed-token-with-no-auth-defined-1')
        self.feed=observer.Feed('http://127.0.0.1:4105',token,3)
        self.path='/editions/private-source/private-edition/sections/private-inventory/items'
        self.feed.opener=Mock()

    def test_timeout_and_network_are_distinct_safe_observations(self):
        self.feed.opener.open.side_effect=URLError(TimeoutError('private transport details'))
        with self.assertRaises(observer.FeedError) as caught:
            self.feed.request(self.path,{'offset':20,'limit':10},100,capability='private-evidence-token')
        err=caught.exception
        self.assertEqual(err.reason,'feed_response_deadline')
        self.assertEqual(err.diagnostic['phase'],'headers')
        self.assertEqual(err.diagnostic['operation'],'items')
        self.assertEqual(err.diagnostic['offset'],20)
        observer.record_feed_diagnostic(self.state,self.feed,'items/scope',20,err)
        seen=observer.feed_diagnostics(self.state)
        self.assertEqual(seen[0]['reason'],'feed_response_deadline')
        self.assertNotIn('private-source',str(seen))
        self.assertNotIn('private-evidence-token',str(seen))
        self.feed.opener.open.side_effect=URLError('some irrelevant network trouble with a private name')
        with self.assertRaises(observer.FeedError) as caught:
            self.feed.request(self.path,{'offset':20,'limit':10},100)
        self.assertEqual(caught.exception.reason,'feed_transport_error')
        observer.record_feed_diagnostic(self.state,self.feed,'items/scope',30,caught.exception)
        seen=observer.feed_diagnostics(self.state)
        self.assertEqual(len(seen),1)
        self.assertEqual(seen[0]['observedAt'],30)
        self.assertNotIn('irrelevant network trouble',str(seen))

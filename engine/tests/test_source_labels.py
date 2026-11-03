import unittest
from unittest.mock import patch

from rockingest_engine import source_labels


class SendTests(unittest.TestCase):
    def setUp(self):
        source_labels._sent = None
        self.rows = [{'sourceId': '1', 'title': 'Guide.pdf', 'kind': 'file', 'url': None, 'edition': None, 'guide': None}]

    def run_send(self, sent):
        with patch.object(source_labels, 'connect'), patch.object(source_labels, 'labels', return_value=self.rows):
            return source_labels.send_labels(sent.append)

    def test_sends_once_until_something_changes(self):
        sent = []
        self.assertTrue(self.run_send(sent))
        self.assertFalse(self.run_send(sent))
        self.rows = [{**self.rows[0], 'title': 'Renamed.pdf'}]
        self.assertTrue(self.run_send(sent))
        self.assertEqual([body['sources'][0]['title'] for body in sent], ['Guide.pdf', 'Renamed.pdf'])

    def test_a_failed_send_is_tried_again(self):
        def fail(_body):
            raise RuntimeError('unreachable')
        with patch.object(source_labels, 'connect'), patch.object(source_labels, 'labels', return_value=self.rows):
            with self.assertRaises(RuntimeError):
                source_labels.send_labels(fail)
        self.assertTrue(self.run_send([]))

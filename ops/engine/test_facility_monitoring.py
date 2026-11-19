import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('monitor', Path(__file__).with_name('configure-facility-monitoring.py'))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class MonitoringPolicy(unittest.TestCase):
    def manifest(self):
        return {'schemaVersion': 1, 'intervalMinutes': 10080, 'automaticPublication': False,
                'sources': [{'url': 'https://example.com/gyms', 'name': 'Gyms', 'scope': 'page'}]}

    def test_publication_and_unbounded_crawls_are_rejected(self):
        for key, value in [('automaticPublication', True), ('intervalMinutes', 5)]:
            data = self.manifest(); data[key] = value
            with self.assertRaises(ValueError): monitor.validate(data)
        data = self.manifest(); data['sources'][0]['scope'] = 'website'
        with self.assertRaises(ValueError): monitor.validate(data)

    def test_duplicate_urls_and_embedded_credentials_are_rejected(self):
        data = self.manifest(); data['sources'].append(data['sources'][0])
        with self.assertRaises(ValueError): monitor.validate(data)
        data = self.manifest(); data['sources'][0]['url'] = 'https://user:secret@example.com/'
        with self.assertRaises(ValueError): monitor.validate(data)

    def test_an_unchanged_schedule_does_not_write_and_retirement_is_preserved(self):
        source = {'retired_at': None, 'monitor_minutes': 10080, 'auto_publish': False, 'reading_policy': 'facility-reading-v1'}
        self.assertEqual(monitor.action(source, 10080), 'unchanged')
        self.assertEqual(monitor.action({**source, 'auto_publish': None}, 10080), 'configure')
        # A gym source not yet read for its facilities is configured once more.
        self.assertEqual(monitor.action({**source, 'reading_policy': None}, 10080), 'configure')
        with self.assertRaises(ValueError): monitor.action({**source, 'retired_at': '2026-11-01'}, 10080)

    def test_reviewed_portugal_manifest(self):
        import json
        manifest = json.loads((Path(__file__).resolve().parents[2]/'data/facilities/portugal-monitoring.json').read_text())
        self.assertEqual(len(monitor.validate(manifest)['sources']), 65)


if __name__ == '__main__':
    unittest.main()

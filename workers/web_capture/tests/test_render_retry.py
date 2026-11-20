"""A failed headless render is tried once more; a timeout or a second failure still fails the page."""
import subprocess
import unittest
from unittest.mock import patch

from climbing_web_capture import visual_evidence as visual


class Page:
    def __init__(self, root):
        import hashlib
        html = b'<html><body>Sector</body></html>'
        (root / 'page.html').write_bytes(html)
        self.normalized_storage_path = root / 'page.html'
        self.normalized_sha256 = hashlib.sha256(html).hexdigest()
        self.relevant_assets = []


class OneRetry(unittest.TestCase):
    def render(self, outcomes):
        import tempfile
        from pathlib import Path
        calls = []

        def fake(root):
            calls.append(root)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        with tempfile.TemporaryDirectory() as temporary, patch.object(visual, '_render', side_effect=fake), \
                patch.object(visual.Image, 'open', side_effect=RuntimeError('stop after rendering')):
            try:
                visual.render_bytes(Page(Path(temporary)))
            except RuntimeError as stop:
                return calls, str(stop)
            except ValueError as failure:
                return calls, str(failure)
        return calls, None

    def test_a_hiccup_is_rendered_again(self):
        calls, outcome = self.render([visual.RenderFailed(), b'png'])
        self.assertEqual((len(calls), outcome), (2, 'stop after rendering'), 'the second render is used')

    def test_two_failures_fail_the_page_as_before(self):
        calls, outcome = self.render([visual.RenderFailed(), visual.RenderFailed()])
        self.assertEqual((len(calls), outcome), (2, 'Captured HTML visual rendering failed'))

    def test_a_timeout_is_not_tried_again(self):
        calls, outcome = self.render([ValueError('Captured HTML visual rendering timed out'), b'png'])
        self.assertEqual((len(calls), outcome), (1, 'Captured HTML visual rendering timed out'))


if __name__ == '__main__':
    unittest.main()

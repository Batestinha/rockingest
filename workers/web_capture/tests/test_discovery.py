from __future__ import annotations

import unittest

from climbing_web_capture.discovery import _parse_robots_lines


class RobotsRulePrecedenceTests(unittest.TestCase):
    def test_longer_disallow_overrides_an_earlier_broad_allow(self) -> None:
        parser = _parse_robots_lines(
            "https://guide.example/robots.txt",
            [
                "User-agent: *",
                "Allow: /",
                "Disallow: /private",
            ],
        )

        self.assertTrue(parser.can_fetch("RockingestWebCapture", "https://guide.example/public"))
        self.assertFalse(
            parser.can_fetch("RockingestWebCapture", "https://guide.example/private/operator")
        )

    def test_allow_wins_an_equal_specificity_tie(self) -> None:
        parser = _parse_robots_lines(
            "https://guide.example/robots.txt",
            [
                "User-agent: *",
                "Disallow: /review",
                "Allow: /review",
            ],
        )

        self.assertTrue(parser.can_fetch("RockingestWebCapture", "https://guide.example/review"))


if __name__ == "__main__":
    unittest.main()

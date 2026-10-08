"""Keep the external fixture's structured output inside the native contract."""
import importlib.util
from pathlib import Path
import unittest

from jsonschema import validate
from climbing_ingest_worker.review_response import Action

path = Path(__file__).resolve().parents[2] / 'tests/e2e/services/stack_fixtures.py'
spec = importlib.util.spec_from_file_location('stack_fixtures', path)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class StructuredFixtureTests(unittest.TestCase):
    def test_nullable_references_preserve_source_bounding_boxes(self):
        box = {'x': .07, 'y': .12, 'width': .67, 'height': .035}
        schema = Action.model_json_schema()
        response = fixture.fill({'action': 'ai_transcription',
            'regionId': 'fixture-row', 'cropSha256': 'a' * 64,
            'reason': 'Read the printed row.', 'text': '1  Moonlit Arete  6a',
            'role': 'text', 'boundingBox': box}, schema, schema)
        validate(response, schema)
        Action.model_validate(response)
        self.assertEqual(response['boundingBox'], box)
        self.assertIsNone(response['tableCells'])


if __name__ == '__main__':
    unittest.main()

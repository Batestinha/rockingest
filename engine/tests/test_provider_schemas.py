"""Provider output schemas must pass the official subscription clients' strict mode.

Every OpenAI climb assessment failed as agent_output_schema_invalid (2026-11-14/15):
the strict client rejects uniqueItems and duplicate enum values. Uniqueness stays a
local validation rule.
"""
import unittest

from rockingest_engine import climb_assessment, climb_inventory, climb_preparation, guide_outline


def nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from nodes(child)


class ProviderSchemaTests(unittest.TestCase):
    def assertStrict(self, schema):
        for node in nodes(schema):
            self.assertNotIn('uniqueItems', node)
            if isinstance(node.get('enum'), list):
                self.assertEqual(len(node['enum']), len({repr(v) for v in node['enum']}), node['enum'])

    def test_climb_questions_keep_uniqueness_at_the_local_boundary(self):
        self.assertStrict(climb_assessment.schema(['name', 'name'], ['p1', 'p2', 'p1']))
        local = climb_assessment.schema(['name'], ['p1', 'p2', 'p1'], local=True)
        self.assertTrue(any(n.get('uniqueItems') for n in nodes(local)))
        self.assertEqual(next(n for n in nodes(local) if n.get('type') == 'array' and 'uniqueItems' in n)['items']['enum'], ['p1', 'p2'])

    def test_shared_photo_questions_keep_uniqueness_at_the_local_boundary(self):
        self.assertStrict(climb_assessment.shared_schema(['c1', 'c1', 'c2'], ['photograph', 'line', 'line'], ['p1', 'p1']))
        local = climb_assessment.shared_schema(['c1', 'c2'], ['photograph', 'line'], ['p1'], local=True)
        self.assertTrue(any(n.get('uniqueItems') for n in nodes(local)))
        self.assertEqual(local['properties']['assessments']['minItems'], 4)

    def test_approach_classification_keeps_uniqueness_at_the_local_boundary(self):
        for continuation in (False, True):
            self.assertStrict(climb_preparation.schema(['e1', 'e1', 'e2'], continuation))
            self.assertTrue(any(n.get('uniqueItems') for n in nodes(climb_preparation.schema(['e1'], continuation, local=True))))

    def test_guide_outline_schemas_are_strict(self):
        for schema in (guide_outline.proposal_schema(), guide_outline.patch_schema(), guide_outline.verdict_schema(),
                       climb_inventory.proposal_schema(), climb_inventory.patch_schema(), climb_inventory.verdict_schema()):
            self.assertStrict(schema)

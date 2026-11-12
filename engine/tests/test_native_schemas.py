"""Response schemas the engine hands to native clients must be valid JSON Schema.

Claude Code validates --json-schema strictly before any call and exits 1 with no
output when an enum repeats a value. On 11-11 discipline joined semantics.FIELDS
while knowledge.py still appended it, and every graph and patch request on the
Anthropic subscription failed that way for a day.
"""
import importlib
import json
import pkgutil
import unittest

import rockingest_engine
from rockingest_engine import knowledge


def repeated_enums(value, path='', seen=None):
    seen = set() if seen is None else seen
    if id(value) in seen:
        return []
    seen.add(id(value))
    found = []
    if isinstance(value, dict):
        enum = value.get('enum')
        if isinstance(enum, list):
            values = [json.dumps(item, sort_keys=True) for item in enum]
            repeated = sorted({item for item in values if values.count(item) > 1})
            if repeated:
                found.append((path or '/', repeated))
        for key, item in value.items():
            found += repeated_enums(item, f'{path}/{key}', seen)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found += repeated_enums(item, f'{path}[{index}]', seen)
    return found


class NativeSchemaTest(unittest.TestCase):
    def test_claim_fields_list_each_field_once(self):
        for schema in (knowledge.GRAPH_SCHEMA, knowledge.PATCH_SCHEMA):
            self.assertEqual(repeated_enums(schema), [])
        fields = knowledge.CLAIM['properties']['field']['enum']
        self.assertEqual(fields.count('discipline'), 1)
        self.assertIn('location', fields)
        self.assertIn('climb_reference', fields)

    def test_no_engine_schema_repeats_an_enum_value(self):
        problems = []
        for module in pkgutil.iter_modules(rockingest_engine.__path__):
            loaded = importlib.import_module(f'rockingest_engine.{module.name}')
            for name, value in vars(loaded).items():
                if isinstance(value, dict) and not name.startswith('__'):
                    problems += [(f'{module.name}.{name}{path}', repeated)
                                 for path, repeated in repeated_enums(value)]
        self.assertEqual(problems, [])


if __name__ == '__main__':
    unittest.main()

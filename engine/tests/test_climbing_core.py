import hashlib
import json
import unittest
from pathlib import Path

from rockingest_engine import climbing_core
from rockingest_engine.climbing_core import validate_claim


class ClimbingCoreClaims(unittest.TestCase):
    def test_development_stage_uses_the_owner_registry(self):
        validate_claim('low_cliff', 'development_stage', 'DEVELOPMENT_ADVANCED')
        with self.assertRaises(Exception):
            validate_claim('low_cliff', 'development_stage', 'DEVELOPED')
        for kind in ('boulder', 'cliff', 'problem', 'route', 'sector'):
            validate_claim(kind, 'development_stage', 'DEVELOPMENT_STARTED')
            with self.assertRaises(Exception):
                validate_claim(kind, 'development_stage', 'POTENTIAL_UNVISITED')
            with self.assertRaises(Exception):
                validate_claim(kind, 'development_stage', 'BUSTED')
        validate_claim('search_area', 'development_stage', 'BUSTED')

    def test_generated_owner_files_match_the_pinned_manifest(self):
        root = Path(__file__).parents[1] / 'rockingest_engine' / 'contracts'
        manifest = json.loads((root / 'rockexplorer.manifest.json').read_text())
        self.assertEqual(manifest['owner'], 'Batestinha/rockexplorer')
        for name, digest in manifest['files'].items():
            self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), digest, name)

    def test_access_is_a_sector_claim_with_reusable_parking(self):
        value = {'schemaVersion': 1, 'parking': {'name': 'Lower lot', 'point': [-8, 40], 'where': None}, 'evidence': 'Page 4'}
        validate_claim('sector', 'served_by_parking', value)
        with self.assertRaises(ValueError):
            validate_claim('boulder', 'served_by_parking', value)

    def test_tide_measurements_require_station_and_datum(self):
        value = {'schemaVersion': 1, 'key': 'TIDE_DEPENDENT', 'valueSchemaVersion': 1, 'value': {'maximumUsableHeightMetres': 2}, 'evidence': 'Guide'}
        with self.assertRaises(Exception):
            validate_claim('sector', 'characteristic', value)
        value['value'].update(referenceStation='Test station', datum='CHART_DATUM')
        validate_claim('sector', 'characteristic', value)

    def test_characteristics_apply_to_the_same_subjects_as_the_editor(self):
        value = {'schemaVersion': 1, 'key': 'HIGHBALL', 'valueSchemaVersion': 1, 'value': {'heightMetres': 7}, 'evidence': 'Guide'}
        validate_claim('problem', 'characteristic', value)
        with self.assertRaises(ValueError):
            validate_claim('sector', 'characteristic', value)

    def test_low_cliff_uses_the_canonical_characteristic_registry(self):
        value = {'schemaVersion': 1, 'key': 'TIDE_DEPENDENT', 'valueSchemaVersion': 1, 'value': {}, 'evidence': 'Guide'}
        validate_claim('low_cliff', 'characteristic', value)
        for kind in ('problem', 'boulder', 'area', 'sector', 'crag', 'wall'):
            validate_claim(kind, 'characteristic', value)
        for kind in ('region', 'parking', 'search_area'):
            with self.assertRaises(ValueError):
                validate_claim(kind, 'characteristic', value)

    def test_unlocated_approaches_keep_directions_without_inventing_a_line(self):
        value = {'schemaVersion': 1, 'name': None, 'parking': None, 'directions': 'Follow the stream.',
                 'minutes': 10, 'metres': None, 'steepnessStars': None, 'safetyStars': None, 'line': None, 'lineOrigin': None}
        validate_claim('sector', 'approach_route', value)
        value['lineOrigin'] = 'linked-map'
        with self.assertRaises(Exception):
            validate_claim('sector', 'approach_route', value)


class VendoredCoreSchemas(unittest.TestCase):
    """The claim schemas travel from Rockexplorer as generated files; they must be the owner's current ones."""

    def test_documentary_photo_capability_has_its_own_strict_contract(self):
        from jsonschema import Draft7Validator

        def validator(schema_name):
            path = climbing_core.DIRECTORY / f'rockexplorer.{schema_name}.schema.json'
            return Draft7Validator(json.loads(path.read_text()))

        documentary = validator('rocksuite_climb_documentary_capability_v1')
        legacy = validator('rocksuite_climb_delivery_capabilities_v1')
        name = 'rocksuite.climb-delivery-documentary-capability.v1'
        for enabled in (False, True):
            self.assertTrue(documentary.is_valid({'contract': name, 'documentaryPhotos': enabled}))
        for invalid in ({'contract': name}, {'contract': name, 'documentaryPhotos': 1},
                        {'contract': name, 'documentaryPhotos': True, 'rulesVersion': 9}):
            self.assertFalse(documentary.is_valid(invalid))
        for version in (8, 9):
            old = {'contract': 'rocksuite.climb-delivery-capabilities.v1',
                   'rulesVersion': version, 'pendingSourceLines': False,
                   'markedCliffPlacement': False, 'markedPublicReview': False}
            self.assertTrue(legacy.is_valid(old))
            self.assertFalse(legacy.is_valid({**old, 'documentaryPhotos': True}))

    def test_the_vendored_files_are_the_ones_the_manifest_names(self):
        import hashlib, json
        manifest = json.loads((climbing_core.DIRECTORY / 'rockexplorer.manifest.json').read_text())
        for name, digest in manifest['files'].items():
            self.assertEqual(hashlib.sha256((climbing_core.DIRECTORY / name).read_bytes()).hexdigest(), digest, name)

    def test_schema_14_claims_validate(self):
        parking = {'name': 'P', 'point': [-9.4, 38.7], 'where': None, 'sourceSubjectId': 'subject-1'}
        climbing_core.validate_claim('sector', 'served_by_parking', {'schemaVersion': 1, 'parking': parking, 'evidence': 'printed'})
        climbing_core.validate_claim('problem', 'source_variant_of', {'schemaVersion': 1, 'mainSourceSubjectId': 'm', 'qualifier': 'stand start', 'printed': None})
        registry = climbing_core._characteristics()
        self.assertIn('SIT_START', registry['definitions']); self.assertIn('TRAVERSE', registry['definitions'])

    def test_the_vendored_core_is_at_least_the_owner_that_reads_schema_14(self):
        import json
        vendored = json.loads((climbing_core.DIRECTORY / 'rockexplorer.vendored.json').read_text())
        self.assertGreaterEqual(tuple(int(part) for part in vendored['version'].split('.')), (1, 13, 44))


class RopedClaims(unittest.TestCase):
    def test_routes_and_pitches_keep_distinct_hierarchy_and_characteristics(self):
        self.assertTrue(climbing_core.valid_container_parent('route', 'cliff'))
        self.assertTrue(climbing_core.valid_container_parent('pitch', 'route'))
        # Raw Facts retain a source's incomplete pitch context; the climb
        # delivery separately requires its physical cliff before importing.
        self.assertTrue(climbing_core.valid_container_parent('pitch', 'sector'))
        self.assertTrue(climbing_core.valid_container_parent('pitch', 'cliff'))
        # RockSuite v2: either kind of rock may hold either kind of climb.
        # Problems are checked by the native validator's physical-parent rule.
        self.assertTrue(climbing_core.valid_container_parent('route', 'boulder'))
        self.assertTrue(climbing_core.valid_container_parent('pitch', 'boulder'))
        self.assertFalse(climbing_core.valid_container_parent('cliff', 'boulder'))
        value = {'schemaVersion': 1, 'key': 'HIGHBALL', 'valueSchemaVersion': 1, 'value': {'heightMetres': 9}, 'evidence': 'printed'}
        with self.assertRaises(ValueError):
            validate_claim('route', 'characteristic', value)

    def test_sequence_requires_explicit_unique_pitches(self):
        value = {'schemaVersion': 1, 'pitchSourceSubjectIds': ['a', 'b'], 'sequenceComplete': True, 'statedPitchCount': 2}
        validate_claim('route', 'pitch_sequence', value)
        with self.assertRaises(ValueError):
            validate_claim('pitch', 'pitch_sequence', value)
        with self.assertRaises(ValueError):
            validate_claim('route', 'pitch_sequence', {**value, 'pitchSourceSubjectIds': ['a', 'a']})
        with self.assertRaises(ValueError):
            validate_claim('route', 'pitch_sequence', {**value, 'statedPitchCount': 3})

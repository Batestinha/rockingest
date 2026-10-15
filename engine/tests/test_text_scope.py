import copy
import unittest
from unittest.mock import patch

import jsonschema

from rockingest_engine import blobs, image_scope, recovery, semantics, workflows
from rockingest_engine.db import add_unit, canonical, connect, uid
from test_recovery import constructed_page
import test_engine


class TextScopeTests(unittest.TestCase):
    def unit(self, **extra):
        return {'id': uid(), 'attempt': 0, 'input': {
            'evidenceScope': 'text', 'webEvidence': 'c'*64, **extra}}

    def test_text_extraction_overview_and_amendment_receive_only_original_text(self):
        previous = test_engine.interpretation()
        for extra, response in (({}, previous), ({'overviewPolicy': 'area-overview-v1'}, previous),
                                ({'candidateBlob': 'a'*64, 'repairRound': 1, 'issues': ['Missing history']},
                                 {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': []})):
            with self.subTest(extra=extra):
                unit, page = self.unit(**extra), constructed_page()
                saved = copy.deepcopy((unit, page, semantics.SCHEMA, semantics.OVERVIEW_SCHEMA, recovery.AMENDMENT_SCHEMA))
                with patch('rockingest_engine.blobs.read', return_value=canonical(previous)), patch(
                        'rockingest_engine.blobs.put', return_value='b'*64), patch(
                        'rockingest_engine.provider.invoke', return_value={'output': response}) as invoke:
                    semantics.request(unit, page, {})
                args = invoke.call_args.args
                self.assertIsNone(args[6], 'text extraction must not receive the page image')
                self.assertNotIn('image_region', invoke.call_args.kwargs)
                self.assertIn(semantics.evidence_text(page), args[1])
                self.assertIn('no image is attached', args[1])
                self.assertNotIn('The attached image is ORIGINAL SOURCE EVIDENCE', args[1])
                self.assertIn('region=null', args[1])
                self.assertEqual((unit, page, semantics.SCHEMA, semantics.OVERVIEW_SCHEMA, recovery.AMENDMENT_SCHEMA), saved)
                schema = args[2]
                entities = schema['properties'].get('entities', schema['properties'].get('upsertEntities'))
                properties = entities['items']['properties']
                self.assertEqual(properties['citation']['properties']['region'], {'type': 'null'})
                fact = properties['facts']['items']['properties']
                self.assertEqual(fact['region'], {'type': 'null'})
                self.assertNotIn('visual_description', fact['field']['enum'])
                if 'factEdits' in schema['properties']:
                    added = schema['properties']['factEdits']['items']['properties']['add']['items']['properties']
                    self.assertEqual(added['region'], {'type': 'null'})
                if 'references' in schema['properties']:
                    citation = schema['properties']['references']['items']['properties']['citation']
                    self.assertEqual(citation['properties']['region'], {'type': 'null'})

    def test_text_reviewer_checks_original_text_without_image_instructions(self):
        unit = self.unit(candidateBlob='a'*64)
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value={
                    'output': {'accepted': False, 'issues': ['Missing history']}}) as invoke:
            semantics.review(unit, constructed_page(), {})
        args = invoke.call_args.args
        self.assertEqual(args[0], 'topo_verification')
        self.assertIsNone(args[6])
        self.assertIn('Every citation must quote the supplied original written text', args[1])
        self.assertNotIn('Visually verify EVERY', args[1])
        self.assertIn('omitted access/hazards/history', args[1])

    def test_image_pdf_and_photo_tasks_preserve_their_image_and_schema(self):
        for scope in ({}, {'evidenceScope': 'photo'}, {'evidenceScope': 'image', 'webEvidence': 'c'*64}):
            with self.subTest(scope=scope):
                unit = {'id': uid(), 'attempt': 0, 'input': scope}
                with patch('rockingest_engine.provider.invoke', return_value={'output': {'entities': []}}) as invoke:
                    semantics.request(unit, constructed_page(), {})
                self.assertEqual(invoke.call_args.args[6], 'b'*64)
                self.assertIs(invoke.call_args.args[2], semantics.SCHEMA)
                self.assertIn(semantics.RULES, invoke.call_args.args[1])

    def test_visual_citations_and_fields_cannot_bypass_text_scope(self):
        bounds = dict(x=.1, y=.2, width=.2, height=.1)
        for location in ('entity', 'fact', 'field', 'reference'):
            with self.subTest(location=location):
                raw = test_engine.interpretation()
                if location == 'entity':
                    raw['entities'][0]['citation']['region'] = bounds
                elif location == 'fact':
                    raw['entities'][0]['facts'][0]['region'] = bounds
                elif location == 'field':
                    raw['entities'][0]['facts'][0]['field'] = 'visual_description'
                else:
                    raw['references'] = [{'citation': {'region': bounds}}]
                saved = copy.deepcopy(raw)
                with self.assertRaisesRegex(ValueError, 'extraction_text_scope'):
                    image_scope.validate(raw, self.unit()['input'])
                self.assertEqual(raw, saved, 'reject the draft without rewriting agent evidence')
        image_scope.validate(test_engine.interpretation(), self.unit()['input'])
        image_scope.validate({'entities': []}, self.unit()['input'])

    def test_text_schema_rejects_image_regions_instead_of_silently_coercing_them(self):
        raw = test_engine.interpretation()
        for entity in raw['entities']:
            entity['citation']['region'] = None
            for fact in entity['facts']:
                fact['region'] = None
        schema = image_scope.output_schema(semantics.SCHEMA, self.unit()['input'])
        jsonschema.validate(raw, schema)
        raw['entities'][0]['citation']['region'] = dict(x=.1, y=.2, width=.2, height=.1)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(raw, schema)
        jsonschema.validate(raw, semantics.SCHEMA)


class TextScopePersistenceTests(unittest.TestCase):
    setUpClass = classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    setUp = test_engine.PersistenceTests.setUp
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def test_old_pending_visual_text_draft_requires_agent_repair_before_review(self):
        source, existing = self.ready_fact()
        raw = test_engine.interpretation()
        raw['entities'][0]['citation']['region'] = dict(x=.1, y=.2, width=.2, height=.1)
        candidate = blobs.put(canonical(raw))
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (existing['page_id'],)).fetchone()
            data = {'pageId': str(page['id']), 'webEvidence': page['web_evidence']['manifestSha256'],
                    'evidenceScope': 'text', 'candidateBlob': candidate}
            identifier = add_unit(db, existing['version_id'], 'verify', uid(), data)
        with patch('rockingest_engine.semantics.review', side_effect=AssertionError('structurally invalid text must not reach the reviewer')):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            repair = db.execute('SELECT * FROM units WHERE input_key=%s', ('repair:'+identifier,)).fetchone()
            self.assertEqual(repair['kind'], 'correct')
            self.assertIn('extraction_text_scope', repair['input']['issues'][0])
            self.assertEqual(repair['input']['candidateBlob'], candidate)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM facts WHERE unit_id=%s', (identifier,)).fetchone()['n'], 0)
        self.assertEqual(blobs.read(candidate), canonical(raw))
        with patch('rockingest_engine.semantics.request', return_value={
                'output': test_engine.interpretation(), 'provider': {'fixture': True}}) as corrector:
            workflows.attempt_unit(str(repair['id']), 0)
            corrector.assert_called_once()
        test_engine.finish_review(existing['version_id'])
        with connect() as db:
            check = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (str(repair['id']),)).fetchone()
            self.assertTrue(check['receipt']['assessment']['accepted'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (identifier,)).fetchone()['input'], data)

import copy
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import interpretation_context as context
from rockingest_engine import semantics, workflows
from rockingest_engine.db import add_unit, canonical, connect, uid
from test_recovery import constructed_page
import test_engine


def known(page, kind='area', name='Seaward Coast'):
    return {'key': uid(), 'kind': kind, 'name': name, 'label': '', 'path': [kind+':'+name.lower()],
            'citation': {'pageId': page['id'], 'pageNumber': page['number'], 'sourceText': name}}


class InterpretationContextTests(unittest.TestCase):
    def test_same_guide_section_reuses_table_feedback_across_urls_without_other_areas(self):
        page = {'id': 'target', 'url': 'https://example.org/cliff'}
        data = {'context': [
            {'id': 'same-url', 'url': page['url']},
            {'id': 'table', 'url': 'https://example.org/sport',
             'guidebookSection': {'path': ['Coast', 'Cliff', 'Upper wall']}},
            {'id': 'other-cliff', 'url': 'https://example.org/other',
             'guidebookSection': {'path': ['Coast', 'Other cliff']}},
            {'id': 'unrelated', 'url': 'https://example.org/unrelated'}]}
        self.assertEqual(context.related_pages(page, data, {'path': ['Coast', 'Cliff', 'Lower wall']}),
                         ['target', 'same-url', 'table'])
        self.assertEqual(context.related_pages(page, data, None), ['target', 'same-url'])

    def test_only_source_grounded_containers_are_reused_with_complete_native_paths(self):
        root = {'id': uid(), 'number': 1, 'text': 'Seaward Coast contains North Wall.'}
        page = {'id': uid(), 'number': 2, 'text': 'North Wall has a climb.'}
        area, wall = known(root), known(page, 'sector', 'North Wall')
        wall['path'] = [*area['path'], *wall['path']]
        unsupported = {**known(page), 'name': 'Invented'}
        unseen = known({'id': uid(), 'number': 3})
        climb = known(page, 'route', 'North Wall')
        source = [wall, area, unsupported, unseen, climb]
        saved = copy.deepcopy(source)
        result = context.select(page, {'context': [root]}, source, [])
        self.assertEqual([e['name'] for e in result['identities']], ['Seaward Coast', 'North Wall'])
        self.assertEqual(result['identities'][1]['path'], wall['path'])
        self.assertEqual(result['identities'][0]['citation'], {'pageNumber': 1, 'quote': area['citation']['sourceText']})
        self.assertEqual(source, saved)

    def test_examples_keep_native_wording_and_provenance_without_unbounded_growth(self):
        page = {'id': uid(), 'number': 2, 'text': 'No container.'}
        issue = 'The printed condition is a source attribute, not a protection type.'
        reviews = [{'id': uid(), 'page_number': 3, 'issues': [issue, 'x'*6000]},
                   {'id': uid(), 'page_number': 4, 'issues': [issue, 'Keep the supported parent chain.']}]
        result = context.select(page, {}, [], reviews)
        self.assertEqual(result['reviewFindings'], [
            {'reviewId': reviews[0]['id'], 'pageNumber': 3, 'issues': [issue]},
            {'reviewId': reviews[1]['id'], 'pageNumber': 4, 'issues': ['Keep the supported parent chain.']}])
        large = {'id': uid(), 'number': 1, 'text': 'x'*11000}
        self.assertEqual(context.select(large, {}, [known(large, name='x'*11000)], [])['identities'], [])

    def test_extractors_receive_examples_but_independent_review_does_not(self):
        page = constructed_page()
        earlier = {'recipe': context.RECIPE, 'identities': [], 'reviewFindings': [
            {'reviewId': uid(), 'pageNumber': 9, 'issues': ['Earlier native review example.']}]}
        unit = {'id': uid(), 'attempt': 0, 'input': {'evidenceScope': 'text', 'webEvidence': 'c'*64,
                'candidateBlob': 'a'*64, 'sourceInterpretationContext': earlier}}
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value={'output': {'entities': []}}) as invoke:
            semantics.request(unit, page, {})
        self.assertIn('Earlier native review example.', invoke.call_args.args[1])
        self.assertIn('fallible earlier interpretations', invoke.call_args.args[1])
        self.assertIn('do not copy older climbs', invoke.call_args.args[1])
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value={'output': {'accepted': False, 'issues': ['Missing history']}}) as reviewer:
            semantics.review(unit, page, {})
        self.assertNotIn('Earlier native review example.', reviewer.call_args.args[1])
        self.assertNotIn('EARLIER NATIVE INTERPRETATIONS', reviewer.call_args.args[1])

    def test_image_extractor_gets_native_container_context_with_its_original_image(self):
        page = constructed_page()
        earlier = {'recipe': context.RECIPE, 'identities': [{'name': 'Earlier cited container'}],
                   'reviewFindings': [], 'validationFindings': []}
        unit = {'id': uid(), 'attempt': 0, 'input': {'evidenceScope': 'image', 'webEvidence': 'c'*64,
                'sourceInterpretationContext': earlier}}
        with patch('rockingest_engine.provider.invoke', return_value={'output': {'entities': []}}) as invoke:
            semantics.request(unit, page, {})
        self.assertIn('Earlier cited container', invoke.call_args.args[1])
        self.assertIn('Extract image-supported facts only', invoke.call_args.args[1])
        self.assertEqual(invoke.call_args.args[6], page['image_blob'])
        self.assertIs(invoke.call_args.args[2], semantics.SCHEMA)


class InterpretationContextPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    setUp = test_engine.PersistenceTests.setUp
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def fresh(self, db, existing):
        page = db.execute('SELECT * FROM pages WHERE id=%s', (existing['page_id'],)).fetchone()
        data = {'pageId': str(page['id']), 'evidenceScope': 'text',
                'webEvidence': page['web_evidence']['manifestSha256']}
        ident = add_unit(db, existing['version_id'], 'extract', uid(), data)
        return db.execute('SELECT * FROM units WHERE id=%s', (ident,)).fetchone()

    def native_review(self, db, unit, issue, *, provider=True):
        ident = add_unit(db, unit['version_id'], 'verify', uid(), unit['input'])
        receipt = {'assessment': {'accepted': False, 'issues': [issue]}}
        if provider:
            receipt['provider'] = {'fixture': True}
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(receipt), ident))
        return ident

    def test_snapshot_is_pinned_once_without_mutating_source_input_or_facts(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            review_id = self.native_review(db, unit, 'Use the complete supported parent chain.')
            before = copy.deepcopy(unit)
            first = context.attach(db, unit)
            self.assertEqual(first['input']['sourceInterpretationContext']['reviewFindings'][0]['reviewId'], review_id)
            self.native_review(db, unit, 'A later review must not change a saved attempt.')
            replay = context.attach(db, unit)
            self.assertEqual(replay, first)
            self.assertEqual(context.prompt(replay['input']), context.prompt(first['input']))
            self.assertEqual(unit, before)
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (unit['id'],)).fetchone()['input'], before['input'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM audit WHERE action=%s AND resource_id=%s',
                                       (context.ACTION, unit['id'])).fetchone()['n'], 1)
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s', (existing['id'],)).fetchone(), existing)
            another = context.attach(db, self.fresh(db, existing))
            self.assertIn('A later review must not change a saved attempt.', json.dumps(another['input']['sourceInterpretationContext']))

    def test_empty_context_stays_empty_on_replay_and_started_legacy_jobs_are_unchanged(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            first = context.attach(db, unit)
            self.assertEqual(first['input']['sourceInterpretationContext']['reviewFindings'], [])
            self.native_review(db, unit, 'New findings apply to later jobs.')
            self.assertEqual(context.attach(db, unit), first)
            legacy = self.fresh(db, existing)
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,0,'topo_extraction',%s,'fixture','fixture',1,'{}',%s,'failed')''',
                (uid(), legacy['id'], uid(), 'a'*64))
            self.assertEqual(context.attach(db, legacy), legacy)
            self.assertIsNone(db.execute('SELECT 1 FROM audit WHERE action=%s AND resource_id=%s',
                                        (context.ACTION, legacy['id'])).fetchone())

    def test_unrelated_articles_sources_and_non_native_checks_are_excluded(self):
        _, existing = self.ready_fact()
        _, unrelated = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            self.native_review(db, unit, 'A compiler diagnostic is not a native interpretation.', provider=False)
            other = self.fresh(db, unrelated)
            self.native_review(db, other, 'Another source must not provide source-specific advice.')
            self.assertEqual(context.collect(db, unit)['reviewFindings'], [])
            # Even another article in this version must be in the bound context
            # and have the same URL before its page-specific findings are used.
            db.execute('UPDATE units SET version_id=%s WHERE id=%s', (unit['version_id'], other['id']))
            self.native_review(db, {**other, 'version_id': unit['version_id']}, 'An unbound article is not relevant.')
            self.assertEqual(context.collect(db, unit)['reviewFindings'], [])

    def test_native_draft_evidence_failures_are_distinct_from_review_opinions(self):
        _, existing = self.ready_fact()
        with connect() as db:
            draft = self.fresh(db, existing)
            issue = 'extraction_identity_not_in_quote; entity source spelling differs'
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',
                       (Jsonb({'provider': {'fixture': True}, 'issues': [issue]}), draft['id']))
            first = context.attach(db, self.fresh(db, existing))['input']['sourceInterpretationContext']
            self.assertEqual(first['reviewFindings'], [])
            self.assertEqual(first['validationFindings'][0]['issues'], [issue])
            self.assertEqual(first['validationFindings'][0]['unitId'], str(draft['id']))

    def test_bound_page_from_another_article_is_not_a_relevant_review_example(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            page_id = uid()
            capture = add_unit(db, unit['version_id'], 'document_page', uid(), {})
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256)
                VALUES(%s,%s,%s,99,'https://example.org/other','Other','Other area','a','a')''',
                (page_id, unit['version_id'], capture))
            self.native_review(db, {**unit, 'input': {**unit['input'], 'pageId': page_id}}, 'Another article is out of scope.')
            bounded = {**unit, 'input': {**unit['input'], 'context': [{'id': page_id, 'number': 99, 'text': 'Other area'}]}}
            self.assertEqual(context.collect(db, bounded)['reviewFindings'], [])

    def test_concurrent_attempt_replay_creates_one_context_snapshot(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            self.native_review(db, unit, 'Keep the already supported container hierarchy.')

        def attach(_):
            with connect() as db:
                return context.attach(db, unit)

        with patch('rockingest_engine.interpretation_context.collect', wraps=context.collect) as collect:
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(attach, range(2)))
            collect.assert_called_once()
        self.assertEqual(results[0], results[1])
        self.assertEqual(context.prompt(results[0]['input']), context.prompt(results[1]['input']))
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) AS n FROM audit WHERE action=%s AND resource_id=%s',
                                       (context.ACTION, unit['id'])).fetchone()['n'], 1)

    def test_image_jobs_share_containers_without_text_or_other_image_findings(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            self.native_review(db, unit, 'This written-entry job must remove image-derived claims.')
            data = {**unit['input'], 'evidenceScope': 'image', 'visualBounds': dict(x=0, y=0, width=1, height=1)}
            ident = add_unit(db, unit['version_id'], 'extract', uid(), data)
            image = db.execute('SELECT * FROM units WHERE id=%s', (ident,)).fetchone()
            self.native_review(db, image, 'Another image is missing a marking at specific coordinates.')
            parent = known({'id': existing['page_id'], 'number': 1}, name='Moedinhas')
            with patch('rockingest_engine.workflows.established_text_identities', return_value=[parent]):
                result = context.attach(db, image)['input']['sourceInterpretationContext']
            self.assertEqual(result['identities'][0]['name'], 'Moedinhas')
            self.assertEqual(result['reviewFindings'], [])
            self.assertEqual(result['validationFindings'], [])

    def test_provider_request_survives_snapshot_storage_and_inherited_corrections(self):
        _, existing = self.ready_fact()
        with connect() as db:
            unit = self.fresh(db, existing)
            page = db.execute('SELECT * FROM pages WHERE id=%s', (existing['page_id'],)).fetchone()
            self.native_review(db, unit, 'Retain the supported parent.')
            parent = known(page, name='Moedinhas')
            with patch('rockingest_engine.workflows.established_text_identities', return_value=[parent]):
                first = context.attach(db, unit)
            replay = context.attach(db, unit)
            calls = []
            for request in (first, replay):
                with patch('rockingest_engine.provider.invoke', return_value={'output': {'entities': []}}) as invoke:
                    semantics.request(request, page, {})
                calls.append(invoke.call_args)
            self.assertEqual(calls[0], calls[1], 'Replay must preserve the exact prompt, not only equal JSON values')
            # Existing children already received JSONB ordering on their first
            # call. Preserve that input instead of changing their request hash.
            child_id = add_unit(db, unit['version_id'], 'correct', uid(), first['input'])
            child = db.execute('SELECT * FROM units WHERE id=%s', (child_id,)).fetchone()
            original_prompt = context.prompt(child['input'])
            self.assertEqual(context.prompt(context.attach(db, child)['input']), original_prompt)
            self.assertIn(json.dumps(child['input']['sourceInterpretationContext'], ensure_ascii=False), original_prompt)

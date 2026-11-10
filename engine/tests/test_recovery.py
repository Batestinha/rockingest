import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, provider, recovery, semantics, workflows
from rockingest_engine.db import add_unit, canonical, connect, digest, uid, schedule_next
import test_engine


def constructed_page():
    return {'id': uid(), 'version_id': uid(), 'number': 1, 'sha256': 'a'*64,
            'image_blob': 'b'*64, 'url': 'https://example.org/',
            'text': 'Biscaia\u200b Vale—and beyond.',
            'geometry': {'layers': [{'text': 'Biscaia Vale— and beyond.'}]},
            'web_evidence': {'manifestSha256': 'c'*64}}


class RecoveryTests(unittest.TestCase):
    def test_duplicate_base_references_require_full_native_correction_without_losing_declarations(self):
        previous=test_engine.interpretation()
        repeated=copy.deepcopy(previous['entities'][0])
        repeated['citation']={'pageNumber':2,'quote':'Moedinhas 7A+'}
        repeated['facts']=[]
        previous['entities'].append(repeated)
        saved=copy.deepcopy(previous)
        unit={'id':uid(),'attempt':0,'input':{'candidateBlob':'a'*64,'repairMode':'amend',
              'repairRound':1,'issues':['extraction_duplicate_reference']}}
        with patch('rockingest_engine.blobs.read',return_value=canonical(previous)),patch(
                'rockingest_engine.provider.invoke',return_value={
                    'output':test_engine.interpretation(),'provider':{'fixture':True}}) as invoke:
            result=semantics.request(unit,constructed_page(),{})
        self.assertEqual(invoke.call_args.args[2],semantics.SCHEMA)
        self.assertNotIn('amendmentBlob',result)
        self.assertEqual(previous,saved)
        with self.assertRaisesRegex(ValueError,'duplicate_base_reference'):
            recovery.amend(previous,{'removeEntityRefs':[],'upsertEntities':[],'factEdits':[]})
        self.assertEqual(previous,saved)
        with self.assertRaisesRegex(ValueError,"extraction_duplicate_reference; repeated refs=.*climb"):
            semantics.compile_graph(previous,constructed_page(),uid())

    def test_existing_timeout_children_use_configured_fallback_without_mutating_inputs(self):
        for extra, expected in (({}, 1), ({'modelOffset': 3}, 3),
                                ({'repairRound': 2}, 2),
                                ({'splitReason': 'interpretation_not_verified'}, 0)):
            with self.subTest(extra=extra):
                unit = {'id': uid(), 'attempt': 0, 'input': {'splitReason': 'agent_timeout', **extra}}
                saved = copy.deepcopy(unit)
                with patch('rockingest_engine.provider.invoke', return_value={
                        'output': {'entities': []}, 'provider': {'fixture': True}}) as invoke:
                    semantics.request(unit, constructed_page(), {})
                self.assertEqual(invoke.call_args.kwargs['route_offset'], expected)
                self.assertEqual(unit, saved)

    def test_first_semantic_repair_and_scoped_children_preserve_unchanged_facts(self):
        previous = test_engine.interpretation()
        saved = copy.deepcopy(previous)
        missing = dict(field='description', sourceField='', value='Moedinhas', pageNumber=1,
                       quote='Moedinhas 7A+', region=None, uncertain=False, note='')
        correction = {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': [
            {'ref': 'climb', 'removeIndexes': [], 'add': [missing]}]}
        for round_number in (0, 1):
            with self.subTest(round_number=round_number):
                unit = {'id': uid(), 'attempt': 0, 'input': {'candidateBlob': 'a'*64,
                    'repairMode': 'rewrite', 'repairRound': round_number,
                    'issues': ['Missing the cited description']}}
                with patch('rockingest_engine.blobs.read', return_value=canonical(previous)), patch(
                        'rockingest_engine.blobs.put', return_value='b'*64), patch(
                        'rockingest_engine.provider.invoke', return_value={
                            'output': correction, 'provider': {'fixture': True}}) as invoke:
                    result = semantics.request(unit, constructed_page(), {})
                self.assertEqual(invoke.call_args.args[2], recovery.AMENDMENT_SCHEMA)
                self.assertIn('Missing the cited description', invoke.call_args.args[1])
                self.assertEqual(invoke.call_args.kwargs['route_offset'], 0)
                self.assertEqual(result['output']['entities'][0]['facts'], [*saved['entities'][0]['facts'], missing])
                self.assertEqual(previous, saved)
                self.assertEqual(result['amendmentBlob'], 'b'*64)

    def test_empty_candidate_invalid_amendment_and_deliberate_rewrite_keep_full_output(self):
        for label, changes, empty in (
                ('empty', {}, True),
                ('invalid amendment', {'issues': ['extraction_invalid_amendment_reference']}, False),
                ('later reconsideration', {'repairRound': 4}, False),
                ('overview', {'overviewPolicy': 'area-overview-v1'}, False)):
            with self.subTest(label=label):
                previous = test_engine.interpretation()
                if empty:
                    for entity in previous['entities']:
                        entity['facts'] = []
                unit = {'id': uid(), 'attempt': 0, 'input': {'candidateBlob': 'a'*64,
                    'repairMode': 'rewrite', 'repairRound': 1, 'issues': ['Missing an attribute'], **changes}}
                with patch('rockingest_engine.blobs.read', return_value=canonical(previous)), patch(
                        'rockingest_engine.provider.invoke', return_value={
                            'output': previous, 'provider': {'fixture': True}}) as invoke:
                    result = semantics.request(unit, constructed_page(), {})
                self.assertEqual(invoke.call_args.args[2],
                                 semantics.OVERVIEW_SCHEMA if changes.get('overviewPolicy') else semantics.SCHEMA)
                self.assertEqual(result['output'], previous)
                self.assertNotIn('amendmentBlob', result)

    def test_first_citation_repair_requests_an_amendment_instead_of_rewriting_all_facts(self):
        previous = test_engine.interpretation()
        patch_output = {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': []}
        unit = {'id': uid(), 'attempt': 0, 'input': {'candidateBlob': 'a'*64, 'repairMode': 'rewrite',
            'repairRound': 1, 'issues': ["extraction_quote_not_in_evidence; entity ref='climb'"]}}
        with patch('rockingest_engine.blobs.read', return_value=canonical(previous)), patch(
                'rockingest_engine.blobs.put', return_value='b'*64), patch(
                'rockingest_engine.provider.invoke', return_value={'output': patch_output, 'provider': {'fixture': True}}) as invoke:
            result = semantics.request(unit, constructed_page(), {})
        self.assertEqual(invoke.call_args.args[2], recovery.AMENDMENT_SCHEMA)
        self.assertEqual(result['output'], previous)
        self.assertEqual(result['amendmentBlob'], 'b'*64)
        self.assertFalse(recovery.citation_amendment({'issues': ['extraction_invalid_amendment']}))
        self.assertFalse(recovery.citation_amendment({'issues': ['extraction_quote_not_in_evidence', 'Missing a boulder']}))

    def test_semantic_rejection_does_not_rotate_verification_away_from_its_primary_route(self):
        page = constructed_page()
        unit = {'id': uid(), 'attempt': 0, 'input': {'candidateBlob': 'a'*64, 'repairRound': 9, 'modelOffset': 3}}
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value={'output': {'accepted': False, 'issues': ['Missing history']}}) as invoke:
            semantics.review(unit, page, {})
        self.assertEqual(invoke.call_args.args[0], 'topo_verification')
        self.assertEqual(invoke.call_args.args[4], 0)
        self.assertEqual(invoke.call_args.kwargs.get('route_offset', 0), 0)

    def test_constructed_quotes_use_the_rendered_evidence_and_bind_its_provenance(self):
        page = constructed_page()
        original = copy.deepcopy(page)
        quote = semantics.evidence_text(page)
        citation = semantics.citation(page, quote)
        self.assertEqual(citation['locator']['sourceSha256'], page['sha256'])
        self.assertEqual(citation['locator']['webEvidenceSha256'], 'c'*64)
        self.assertEqual(citation['locator']['evidenceTextSha256'], digest(quote))
        changed = {**page, 'web_evidence': {'manifestSha256': 'd'*64}}
        self.assertNotEqual(citation['evidenceSha256'], semantics.citation(changed, quote)['evidenceSha256'])
        self.assertEqual(page, original)
        with self.assertRaisesRegex(ValueError, 'quote_not_in_evidence'):
            semantics.citation(page, 'Biscaia invented content')
        with self.assertRaisesRegex(ValueError, 'quote_not_in_evidence'):
            semantics.citation({**page, 'web_evidence': None}, quote)

    def test_prompt_and_validation_use_identical_context_and_reject_changed_bindings(self):
        page = constructed_page()
        unit = {'input': {'webEvidence': 'c'*64, 'fullText': semantics.evidence_text(page), 'context': [page]}}
        prompt = semantics.evidence_prompt(unit, page)
        self.assertEqual(prompt.count(semantics.evidence_text(page)), 3)
        self.assertNotIn(page['text'], prompt)
        for key, value in [('fullText', 'injected text'), ('webEvidence', 'd'*64)]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'constructed_evidence_.*changed'):
                semantics.evidence_prompt({'input': {**unit['input'], key: value}}, page)

    def test_source_introduction_remains_cited_and_visible_after_detailed_context(self):
        intro = {'number': 11, 'title': 'welcome', 'text': 'Seaward Coast is the guide area.',
                 'guidebookSection': {'role': 'welcome', 'path': []}}
        neighbour = {'number': 12, 'title': 'North Wall', 'text': 'North Wall stands on Seaward Coast.',
                     'guidebookSection': {'role': 'area', 'path': ['North Wall']}}
        unit = {'input': {'context': [intro, neighbour], 'evidenceScope': 'text'}}
        original = copy.deepcopy(unit)
        prompt = semantics.evidence_prompt(unit, constructed_page())
        for item in (intro, neighbour):
            self.assertEqual(prompt.count(item['text']), 1)
            self.assertIn(f"CONTEXT PAGE {item['number']} ({item['title']})", prompt)
        self.assertGreater(prompt.index(intro['text']), prompt.index(neighbour['text']))
        self.assertGreater(prompt.index(intro['text']), prompt.index('written webpage entries only'))
        self.assertIn('location passages too', prompt)
        self.assertIn('unrelated places', prompt)
        self.assertEqual(unit, original)

    def test_amendment_adds_missing_attribute_without_rewriting_existing_facts(self):
        previous = test_engine.interpretation()
        saved = copy.deepcopy(previous)
        fact = dict(field='source_attribute', sourceField='Bibliography', value='Named reference',
                    pageNumber=1, quote='Bibliography: Named reference', region=None, uncertain=False, note='')
        amendment = {'removeEntityRefs': [], 'upsertEntities': [],
                     'factEdits': [{'ref': 'climb', 'removeIndexes': [], 'add': [fact]}]}
        result = recovery.amend(previous, amendment)
        self.assertEqual(result['entities'][0]['facts'], [*previous['entities'][0]['facts'], fact])
        self.assertEqual(previous, saved)
        amendment['factEdits'][0]['removeIndexes'] = [3]
        with self.assertRaisesRegex(ValueError, 'invalid_amendment_index'):
            recovery.amend(previous, amendment)
        amendment['factEdits'][0].update(ref='invented', removeIndexes=[])
        with self.assertRaisesRegex(ValueError, 'invalid_amendment_reference'):
            recovery.amend(previous, amendment)

    def test_separate_edits_use_original_indexes_and_preserve_all_native_additions(self):
        previous = test_engine.interpretation()
        template = {**previous['entities'][0]['facts'][0], 'region': None}
        original = [{**template, 'value': value} for value in ('old zero', 'old one', 'retained')]
        first, second = ({**template, 'value': value} for value in ('first addition', 'second addition'))
        previous['entities'][0]['facts'] = original
        amendment = {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': [
            {'ref': 'climb', 'removeIndexes': [0], 'add': [first]},
            {'ref': 'climb', 'removeIndexes': [1], 'add': [second]}]}
        saved_previous, saved_amendment = copy.deepcopy(previous), copy.deepcopy(amendment)
        result = recovery.amend(previous, amendment)
        self.assertEqual(result['entities'][0]['facts'], [original[2], first, second])
        self.assertEqual(previous, saved_previous)
        self.assertEqual(amendment, saved_amendment)

    def test_separate_edits_reject_overlapping_removals_and_conflicting_entity_operations(self):
        previous = test_engine.interpretation()
        for entity in previous['entities']:
            entity['citation']['region'] = None
            for fact in entity['facts']:
                fact['region'] = None
        edits = [{'ref': 'climb', 'removeIndexes': [0], 'add': []},
                 {'ref': 'climb', 'removeIndexes': [0], 'add': []}]
        with self.assertRaisesRegex(ValueError, 'invalid_amendment_index'):
            recovery.amend(previous, {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': edits})
        for removed, replaced, fact_edits in (
                (['climb'], [], edits[:1]),
                ([], previous['entities'], edits[:1]),
                (['climb', 'climb'], [], []),
                ([], previous['entities'] * 2, []),
                (['climb'], previous['entities'], [])):
            with self.subTest(removed=removed, replaced=bool(replaced), edited=bool(fact_edits)):
                with self.assertRaisesRegex(ValueError, 'invalid_amendment_reference'):
                    recovery.amend(previous, {'removeEntityRefs': removed, 'upsertEntities': replaced,
                                              'factEdits': fact_edits})

    def test_text_subdivision_preserves_every_character_and_context(self):
        full = 'Heading\n' + 'History and hazards belong to this area.\n'*90
        data = {'text': full[100:2500], 'offset': 100, 'fullText': full, 'context': [{'number': 2}],
                'candidateBlob': 'a'*64, 'repairRound': 3, 'issues': ['Missing history']}
        children = recovery.text_children(data, full)
        self.assertEqual(len(children), 2)
        self.assertEqual(''.join(c['text'] for c in children), data['text'])
        self.assertEqual(children[0]['textScope']['start'], 100)
        self.assertEqual(children[0]['textScope']['end'], children[1]['textScope']['start'])
        self.assertEqual(children[1]['textScope']['end'], 2500)
        for child in children:
            self.assertEqual(child['fullText'], full)
            self.assertEqual(child['context'], data['context'])
            self.assertNotIn('candidateBlob', child)
            self.assertEqual(child['modelOffset'], 2)
        self.assertEqual(recovery.text_children({**data, 'targetIds': [uid()]}, full), [])
        self.assertEqual(recovery.text_children({**data, 'offset': 999}, full), [])
        self.assertEqual(recovery.text_children({**data, 'textDepth': 8}, full), [])


class RecoveryPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def replace_page_text(self, db, page_id, text):
        # The fixture's accepted interpretation cites 'Moedinhas 7A+' on this page. Text
        # without that quote is a state production never reaches (transcription precedes
        # interpretation), and left committed it makes every later repair_visual_identities
        # in the shared database fail with extraction_quote_not_in_evidence. Only for tests
        # that accept no facts from the replacement text: put the evidence back afterwards.
        previous = db.execute('SELECT text,web_evidence FROM pages WHERE id=%s', (page_id,)).fetchone()
        db.execute('UPDATE pages SET text=%s,web_evidence=NULL WHERE id=%s', (text, page_id))
        def restore():
            with connect() as restoring:
                restoring.execute('UPDATE pages SET text=%s,web_evidence=%s WHERE id=%s', (
                    previous['text'], None if previous['web_evidence'] is None else Jsonb(previous['web_evidence']), page_id))
        self.addCleanup(restore)

    def test_scoping_retains_semantic_correction_even_after_a_citation_error_clears(self):
        from rockingest_engine.review_feedback import obligations
        for citation_only in (False, True):
            with self.subTest(citation_only=citation_only):
                source, fact = self.ready_fact()
                raw = test_engine.interpretation()
                first = raw['entities'][0]
                first['facts'] = [dict(field='topo_line',sourceField='',value='1',pageNumber=1,
                    quote='1',region=dict(x=.1,y=.1,width=.1,height=.1),uncertain=False,note='')]
                other = copy.deepcopy(first)
                other.update(ref='sibling',name='Other route',citation={'pageNumber':1,'quote':'Unsupported sibling quote'})
                other['facts'][0].update(value='2',quote='2',region=dict(x=.7,y=.1,width=.1,height=.1))
                raw['entities'].append(other)
                candidate = blobs.put(canonical(raw))
                findings = obligations(['The illustrated grade is missing.'])
                issues = ['extraction_quote_not_in_evidence; entity ref=sibling'] if citation_only else [findings[0]['issue']]
                with connect() as db:
                    identifier = add_unit(db,fact['version_id'],'correct',uid(),{
                        'pageId':str(fact['page_id']),'candidateBlob':candidate,
                        'visualBounds':dict(x=0,y=0,width=.5,height=1),
                        'issues':issues,'reviewObligations':findings})
                def correct_scoped(unit,*_):
                    self.assertEqual(unit['input']['reviewObligations'],findings)
                    scoped = json.loads(blobs.read(unit['input']['candidateBlob']))
                    self.assertEqual([e['ref'] for e in scoped['entities']],['climb'])
                    scoped['entities'][0]['facts'].append(dict(field='grade',sourceField='',value='7A+',
                        pageNumber=1,quote='7A+',region=dict(x=.2,y=.2,width=.1,height=.1),
                        uncertain=False,note='Illustrated section.'))
                    return {'output':scoped,'provider':{'fixture':True}}
                with patch('rockingest_engine.semantics.request',side_effect=correct_scoped) as corrector:
                    workflows.attempt_unit(identifier,0)
                corrector.assert_called_once()
                with connect() as db:
                    saved = db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    receipt = saved['receipt']
                    self.assertEqual(saved['input']['candidateBlob'],candidate)
                    self.assertEqual(json.loads(blobs.read(candidate)),raw)
                    self.assertEqual(receipt['scopeFilteredFacts'],1)
                    self.assertEqual(len(json.loads(blobs.read(receipt['scopedInputBlob']))['entities'][0]['facts']),1)
                    self.assertEqual(len(json.loads(blobs.read(receipt['candidateBlob']))['entities'][0]['facts']),2)
                    verification = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s",(identifier,)).fetchone()
                    self.assertEqual(verification['input']['reviewObligations'],findings)
                    self.assertIsNone(verification['receipt'])
                    self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s',(identifier,)).fetchone())

    def test_sibling_quote_failure_does_not_block_scoped_candidate_or_bypass_review(self):
        source, fact = self.ready_fact()
        raw = test_engine.interpretation()
        first = raw['entities'][0]
        first['facts'] = [dict(field='topo_line', sourceField='', value='1', pageNumber=1,
            quote='1', region=dict(x=.1,y=.1,width=.1,height=.1), uncertain=False, note='')]
        other = copy.deepcopy(first)
        other.update(ref='outside', name='Other route', citation={'pageNumber':1,'quote':'Unsupported sibling quote'})
        other['facts'][0].update(value='2',quote='2',region=dict(x=.7,y=.1,width=.1,height=.1))
        raw['entities'].append(other)
        candidate = blobs.put(canonical(raw))
        with connect() as db:
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {
                'pageId':str(fact['page_id']), 'candidateBlob':candidate,
                'visualBounds':dict(x=0,y=0,width=.5,height=1),
                'issues':['extraction_quote_not_in_evidence; entity ref=outside']})
        with patch('rockingest_engine.semantics.request', side_effect=AssertionError('Sibling-owned failure should be scoped first')):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (identifier,)).fetchone()['receipt']
            self.assertEqual(receipt['scopeFilteredFacts'], 1)
            scoped = json.loads(blobs.read(receipt['candidateBlob']))
            self.assertEqual([e['ref'] for e in scoped['entities']], ['climb'])
            self.assertEqual(json.loads(blobs.read(candidate)), raw)
            verification = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (identifier,)).fetchone()
            self.assertIsNotNone(verification)
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (identifier,)).fetchone())
        with patch('rockingest_engine.semantics.review', return_value={'output': {
                'accepted':False,'issues':['A marking in this tile remains missing']},'provider':{'fixture':True}}):
            workflows.attempt_unit(str(verification['id']),0)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (verification['id'],)).fetchone())
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])

    def test_recovery_and_fresh_work_both_get_bounded_turns(self):
        source, fact = self.ready_fact()
        with connect() as db:
            data = {'pageId': str(fact['page_id'])}
            fresh = add_unit(db, fact['version_id'], 'extract', uid(), data)
            repeated = add_unit(db, fact['version_id'], 'correct', uid(), {**data, 'repairRound': 6})
            scoped = add_unit(db, fact['version_id'], 'extract', uid(), {**data, 'textScope': {'start': 0, 'end': 10}})
            adopted = add_unit(db, fact['version_id'], 'correct', 'recovery:'+uid(), {**data, 'repairRound': 9})
            for expected in (adopted, repeated, fresh, scoped):
                schedule_next(db, fact['version_id'])
                active = db.execute('SELECT id FROM units WHERE version_id=%s AND receipt IS NULL AND workflow_id IS NOT NULL', (fact['version_id'],)).fetchall()
                self.assertEqual([str(row['id']) for row in active], [expected])
                db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (expected,))

    def test_withheld_fact_repairs_precede_ordinary_recovery_without_starving_fresh_pages(self):
        source,fact=self.ready_fact()
        with connect() as db:
            version=fact['version_id'];data={'pageId':str(fact['page_id'])}
            ordinary=add_unit(db,version,'correct',uid(),data)
            empty=add_unit(db,version,'correct',uid(),{**data,'targetIds':[]})
            fresh=[add_unit(db,version,'extract',uid(),data) for _ in range(2)]
            held=[add_unit(db,version,'correct',uid(),{**data,'targetIds':[uid()]}) for _ in range(3)]
            verify=add_unit(db,version,'verify',uid(),data)
            for expected in (verify,held[0],held[1],fresh[0],held[2],ordinary,fresh[1],empty):
                schedule_next(db,version)
                rows=db.execute('SELECT id FROM units WHERE version_id=%s AND receipt IS NULL AND workflow_id IS NOT NULL',(version,)).fetchall()
                self.assertEqual([str(row['id']) for row in rows],[expected])
                db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s",(expected,))

    def test_new_subdivisions_cannot_reset_fairness_and_starve_fresh_pages(self):
        source, fact = self.ready_fact()
        version = fact['version_id']
        recovery_data = {'pageId': str(fact['page_id']), 'repairRound': 0,
                         'visualDepth': 4, 'splitReason': 'interpretation_not_verified'}
        with connect() as db:
            fresh = [add_unit(db, version, 'extract', uid(), {'pageId': uid()}) for _ in range(2)]
            for _ in range(3):
                add_unit(db, version, 'correct', uid(), recovery_data)
        dispatched = []
        for _ in range(6):
            # Reconnect between turns: arbitration must survive worker restarts.
            with connect() as db:
                schedule_next(db, version)
                rows = db.execute('''SELECT id,kind FROM units WHERE version_id=%s
                    AND receipt IS NULL AND workflow_id IS NOT NULL''', (version,)).fetchall()
                self.assertEqual(len(rows), 1)
                row = rows[0]
                dispatched.append(str(row['id']))
                db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (row['id'],))
                if row['kind'] == 'correct':
                    # A continually growing tree of fresh round-zero repairs
                    # reproduces the live dense-topo starvation condition.
                    add_unit(db, version, 'correct', uid(), recovery_data)
                self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (version,)).fetchone()['complete_at'])
        self.assertEqual([dispatched[2], dispatched[5]], fresh)
        self.assertTrue(all(dispatched[i] not in fresh for i in (0, 1, 3, 4)))

    def test_fresh_turn_preserves_verification_and_written_evidence_dependencies(self):
        source, fact = self.ready_fact()
        version = fact['version_id']
        data = {'pageId': str(fact['page_id'])}
        with connect() as db:
            for _ in range(2):
                prior = add_unit(db, version, 'correct', uid(), {**data, 'repairRound': 0})
                db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (prior,))
            repair = add_unit(db, version, 'correct', uid(), {**data, 'repairRound': 8,'targetIds':[str(fact['id'])]})
            image = add_unit(db, version, 'extract', uid(), {**data, 'evidenceScope': 'image', 'webEvidence': {}})
            written = add_unit(db, version, 'extract', uid(), {**data, 'evidenceScope': 'text'})
            verification = add_unit(db, version, 'verify', uid(), data)
            for expected in (verification, written, repair, image):
                schedule_next(db, version)
                rows = db.execute('''SELECT id FROM units WHERE version_id=%s
                    AND receipt IS NULL AND workflow_id IS NOT NULL''', (version,)).fetchall()
                self.assertEqual([str(row['id']) for row in rows], [expected])
                # Calling arbitration again cannot claim a second queue slot.
                schedule_next(db, version)
                self.assertEqual(db.execute('''SELECT count(*) n FROM units WHERE version_id=%s
                    AND receipt IS NULL AND workflow_id IS NOT NULL''', (version,)).fetchone()['n'], 1)
                db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (expected,))

    def test_quote_recovery_avoids_another_model_rewrite_but_still_requires_review(self):
        source, fact = self.ready_fact()
        with connect() as db:
            candidate = blobs.put(canonical(test_engine.interpretation()))
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {
                'pageId': str(fact['page_id']), 'candidateBlob': candidate,
                'issues': ['extraction_quote_not_in_evidence; entity ref=climb']})
        with patch('rockingest_engine.semantics.request', side_effect=AssertionError('unnecessary AI rewrite')):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            self.assertTrue(db.execute('SELECT receipt FROM units WHERE id=%s', (identifier,)).fetchone()['receipt']['evidenceRevalidated'])
            verification = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (identifier,)).fetchone()
            self.assertIsNotNone(verification)
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (identifier,)).fetchone())
        with patch('rockingest_engine.semantics.review', return_value={
                'output': {'accepted': False, 'issues': ['Missing access context']}, 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(verification['id']), 0)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (verification['id'],)).fetchone())
            self.assertIsNotNone(db.execute("SELECT id FROM units WHERE input_key=%s", ('repair:'+str(verification['id']),)).fetchone())

    def test_existing_delayed_work_is_adopted_once_and_original_is_not_marked_accepted(self):
        source, fact = self.ready_fact()
        with connect() as db:
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {
                'pageId': str(fact['page_id']), 'candidateBlob': blobs.put(canonical(test_engine.interpretation())),
                'repairRound': 6, 'issues': ['extraction_quote_not_in_evidence; entity ref=climb']})
            db.execute("UPDATE units SET error_code='interpretation_not_verified',retry_at=now()+interval '1 hour' WHERE id=%s", (identifier,))
            workflows.recover_interpretations(db)
            workflows.recover_interpretations(db)
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (identifier,)).fetchone()['receipt']
            self.assertNotIn('assessment', receipt)
            children = db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[])', (receipt['childUnits'],)).fetchall()
            self.assertEqual(len(children), 1)
            self.assertIsNone(children[0]['receipt'])
            self.assertIsNone(children[0]['retry_at'])
            self.assertEqual(children[0]['input']['repairRound'], 6)
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])

    def test_repeated_rejection_and_timeout_create_durable_text_children_without_facts(self):
        source, fact = self.ready_fact()
        text = 'History: Early climbers approached by the old path.\n'*50
        with connect() as db:
            page_id = fact['page_id']
            self.replace_page_text(db, page_id, text)
            data = {'pageId': str(page_id), 'text': text, 'offset': 0, 'repairRound': 2,
                    'candidateBlob': blobs.put(canonical(test_engine.interpretation()))}
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), data)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            receipt = workflows.schedule_repair(db, unit, data, ['Missing history'])
            self.assertTrue(receipt['splitTextEvidence'])
            self.assertEqual(len(receipt['childUnits']), 2)
            children = db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) ORDER BY ordinal', (receipt['childUnits'],)).fetchall()
            self.assertEqual(''.join(c['input']['text'] for c in children), text)
            self.assertTrue(all(c['receipt'] is None for c in children))
            timeout_id = add_unit(db, fact['version_id'], 'extract', uid(), {'pageId': str(page_id), 'text': text})
        error = RuntimeError('agent_timeout')
        with patch('rockingest_engine.workflows.perform', side_effect=error):
            result = workflows.attempt_unit(timeout_id, 0)
        self.assertTrue(result['subdivided'])
        with connect() as db:
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (timeout_id,)).fetchone()['receipt']
            self.assertTrue(receipt['splitTextEvidence'])
            self.assertEqual(receipt['reason'], 'agent_timeout')
            children = db.execute('SELECT input FROM units WHERE id=ANY(%s::uuid[])',
                                  (receipt['childUnits'],)).fetchall()
            self.assertTrue(all(c['input']['modelOffset'] == 1 for c in children))
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (timeout_id,)).fetchone())

    def test_subdivision_retains_the_failed_attempt_and_semantic_routing_position(self):
        for visual in (False, True):
            with self.subTest(visual=visual):
                _, fact = self.ready_fact()
                text = 'Source history and access information.\n'*60
                data = {'pageId': str(fact['page_id']), 'text': text,
                        'modelOffset': 2, 'repairRound': 2}
                if visual:
                    data['visualBounds'] = dict(x=0, y=0, width=1, height=1)
                with connect() as db:
                    self.replace_page_text(db, fact['page_id'], text)
                    identifier = add_unit(db, fact['version_id'], 'extract', uid(), data)
                    db.execute('UPDATE units SET attempt=1 WHERE id=%s', (identifier,))
                with patch('rockingest_engine.workflows.perform', side_effect=RuntimeError('agent_timeout')):
                    self.assertTrue(workflows.attempt_unit(identifier, 1)['subdivided'])
                with connect() as db:
                    original = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
                    children = db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[])',
                                          (original['receipt']['childUnits'],)).fetchall()
                    self.assertEqual(original['input'], data)
                    self.assertEqual(original['attempt'], 1)
                    for child in children:
                        self.assertEqual(child['attempt'], 0)
                        self.assertEqual(child['input']['repairRound'], 0)
                        self.assertEqual(child['input']['modelOffset'], 5)
                        self.assertIsNone(child['receipt'])
                    self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (identifier,)).fetchone())

    def test_semantic_attempt_selects_configured_fallback_without_changing_execution_attempt(self):
        source, fact = self.ready_fact()
        with connect() as db:
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {'pageId': str(fact['page_id'])})
        connection = {'id': uid(), 'provider': 'openai', 'access_type': 'api', 'enabled': True,
                      'credential_file': '/nonexistent-test-credential'}
        choices = [{'provider': 'openai', 'accessType': 'api', 'model': name} for name in ('primary-fixture', 'fallback-fixture')]
        settings = {'revision': 1, 'configuration': {'connections': [connection], 'routing': {
            'tasks': {'fact_correction': {'primary': choices[0], 'fallbacks': [choices[1]]}}}}}
        test_engine.save_settings(self, settings)
        with patch('rockingest_engine.provider.native_api', return_value=('{}', {})) as invoke:
            response = provider.invoke('fact_correction', 'fixture', {}, identifier, 0, settings, route_offset=1)
        self.assertEqual(invoke.call_args.args[1], 'fallback-fixture')
        self.assertEqual(response['provider']['model'], 'fallback-fixture')
        with connect() as db:
            attempt = db.execute('SELECT attempt,state FROM agent_attempts WHERE unit_id=%s', (identifier,)).fetchone()
            self.assertEqual(attempt, {'attempt': 0, 'state': 'succeeded'})

    def test_recorded_provider_failure_replays_into_recovery_without_repeating_the_call(self):
        for visual in (False, True):
            with self.subTest(visual=visual):
                _, fact = self.ready_fact()
                data = {'pageId':str(fact['page_id'])}
                if visual:data['visualBounds']=dict(x=0,y=0,width=1,height=1)
                with connect() as db:
                    identifier=add_unit(db,fact['version_id'],'extract',uid(),data)
                connection={'id':uid(),'provider':'openai','access_type':'api','enabled':True,
                            'credential_file':'/nonexistent-test-credential'}
                choices=[{'provider':'openai','accessType':'api','model':name}
                         for name in ('primary-fixture','fallback-fixture')]
                settings={'revision':1,'configuration':{'connections':[connection],'routing':{
                    'tasks':{'topo_extraction':{'primary':choices[0],'fallbacks':[choices[1]]}}}}}
                test_engine.save_settings(self, settings)
                failure=RuntimeError('fixture timeout');failure.error_code='agent_timeout'
                # Fault boundary: provider failure is durable, unit recovery is not.
                with patch('rockingest_engine.provider.native_api',side_effect=failure) as native:
                    with self.assertRaisesRegex(RuntimeError,'fixture timeout'):
                        provider.invoke('topo_extraction','fixture',{},identifier,0,settings)
                native.assert_called_once()
                with connect() as db:
                    original=db.execute('SELECT * FROM agent_attempts WHERE unit_id=%s',(identifier,)).fetchone()
                    if not visual:
                        db.execute("INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+interval '180 seconds','fixture')",
                                   ('provider:'+connection['id'],))
                def replay(*_):
                    return provider.invoke('topo_extraction','fixture',{},identifier,0,settings)
                with patch('rockingest_engine.provider.native_api',side_effect=AssertionError('failed call replayed')) as native, patch(
                        'rockingest_engine.workflows.perform',side_effect=replay):
                    result=workflows.attempt_unit(identifier,0)
                native.assert_not_called()
                with connect() as db:
                    self.assertEqual(db.execute('SELECT * FROM agent_attempts WHERE unit_id=%s',(identifier,)).fetchone(),original)
                    unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                    self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s',(identifier,)).fetchone())
                    if visual:
                        self.assertTrue(result['subdivided'])
                        self.assertEqual(unit['receipt']['reason'],'agent_timeout')
                        self.assertEqual(len(unit['receipt']['childUnits']),2)
                    else:
                        self.assertEqual(result['waiting'],'agent_timeout')
                        self.assertGreater(result['retryAfter'],160)
                        self.assertEqual(unit['attempt'],1)
                        self.assertIsNotNone(unit['retry_at'])
                if not visual:
                    with connect() as db:
                        db.execute('DELETE FROM cooldowns WHERE key=%s',('provider:'+connection['id'],))
                    with patch('rockingest_engine.provider.native_api',return_value=('{}',{})) as native:
                        provider.invoke('topo_extraction','fixture',{},identifier,1,settings)
                    self.assertEqual(native.call_args.args[1],'fallback-fixture')
                    with connect() as db:
                        self.assertEqual(db.execute('SELECT * FROM agent_attempts WHERE unit_id=%s AND attempt=0',(identifier,)).fetchone(),original)
                        self.assertEqual(db.execute('SELECT state FROM agent_attempts WHERE unit_id=%s AND attempt=1',(identifier,)).fetchone()['state'],'succeeded')
                else:
                    with connect() as db:
                        child = db.execute('SELECT * FROM units WHERE id=%s',
                                           (unit['receipt']['childUnits'][0],)).fetchone()
                    with patch('rockingest_engine.provider.native_api', return_value=('{}', {})) as native:
                        provider.invoke('topo_extraction', 'child fixture', {}, str(child['id']), 0, settings,
                                        route_offset=recovery.route_offset(child['input']))
                    self.assertEqual(native.call_args.args[1], 'fallback-fixture')
                    with connect() as db:
                        self.assertEqual(db.execute('SELECT * FROM agent_attempts WHERE unit_id=%s', (identifier,)).fetchone(), original)
                        attempt = db.execute('SELECT attempt,model,state FROM agent_attempts WHERE unit_id=%s', (child['id'],)).fetchone()
                        self.assertEqual(attempt, {'attempt': 0, 'model': 'fallback-fixture', 'state': 'succeeded'})

    def test_partial_amendments_survive_rejection_without_publishing_incomplete_work(self):
        source, fact = self.ready_fact()
        raw = test_engine.interpretation()
        missing = dict(field='description', sourceField='', value='Sit start.', pageNumber=1,
                       quote='Sit start.', region=None, uncertain=False, note='')
        access = {**missing, 'field': 'access', 'value': 'Access by foot.', 'quote': 'Access by foot.'}
        amendment = {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': [
            {'ref': 'climb', 'removeIndexes': [], 'add': [missing]}]}
        original_blob = blobs.put(canonical(raw))
        with connect() as db:
            db.execute('UPDATE pages SET text=%s,web_evidence=NULL WHERE id=%s',
                       ('Moedinhas 7A+. Sit start. Access by foot.', fact['page_id']))
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {
                'pageId': str(fact['page_id']), 'candidateBlob': original_blob,
                'repairRound': 1, 'repairMode': 'rewrite',
                'issues': ['Missing the cited description', 'Missing access']})
        with patch('rockingest_engine.provider.invoke', return_value={'output': amendment, 'provider': {'fixture': True}}) as invoke:
            workflows.attempt_unit(identifier, 0)
        self.assertEqual(invoke.call_args.kwargs['route_offset'], 0)
        self.assertEqual(invoke.call_args.args[2], recovery.AMENDMENT_SCHEMA)
        with connect() as db:
            verification = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (identifier,)).fetchone()
            self.assertIsNotNone(verification)
            candidate = json.loads(blobs.read(verification['input']['candidateBlob']))
            self.assertEqual(candidate['entities'][0]['facts'], [*raw['entities'][0]['facts'], missing])
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (identifier,)).fetchone())
        with patch('rockingest_engine.semantics.review', return_value={
                'output': {'accepted': False, 'issues': ['Missing access']}, 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(verification['id']), 0)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (verification['id'],)).fetchone())
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])
            correction = db.execute('SELECT * FROM units WHERE input_key=%s',
                                    ('repair:'+str(verification['id']),)).fetchone()
            self.assertEqual(correction['input']['candidateBlob'], verification['input']['candidateBlob'])
            self.assertEqual([item['issue'] for item in correction['input']['reviewObligations']], ['Missing access'])
        amendment['factEdits'][0]['add'] = [access]
        with patch('rockingest_engine.provider.invoke', return_value={'output': amendment, 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(correction['id']), 0)
        with connect() as db:
            final_check = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (str(correction['id']),)).fetchone()
            final_candidate = json.loads(blobs.read(final_check['input']['candidateBlob']))
            self.assertEqual(final_candidate['entities'][0]['facts'], [*raw['entities'][0]['facts'], missing, access])
            self.assertEqual(json.loads(blobs.read(original_blob)), raw)
            self.assertEqual(json.loads(blobs.read(verification['input']['candidateBlob'])), candidate)
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (correction['id'],)).fetchone())
        finding = final_check['input']['reviewObligations'][0]
        with patch('rockingest_engine.semantics.review', return_value={
                'output': {'accepted': True, 'issues': [], 'reviewedIssues': [
                    {'id': finding['id'], 'status': 'resolved', 'reason': 'Both cited attributes are present.'}]},
                'provider': {'fixture': True}}):
            workflows.attempt_unit(str(final_check['id']), 0)
        with connect() as db:
            fields = db.execute("SELECT field FROM facts WHERE unit_id=%s AND ready AND field IN ('description','access') ORDER BY field",
                                (final_check['id'],)).fetchall()
            self.assertEqual([item['field'] for item in fields], ['access', 'description'])

    def test_separate_subject_edits_still_require_independent_review(self):
        _, fact = self.ready_fact()
        raw = test_engine.interpretation()
        description = dict(field='description', sourceField='', value='Sit start.', pageNumber=1,
                           quote='Sit start.', region=None, uncertain=False, note='')
        access = {**description, 'field': 'access', 'value': 'Access by foot.', 'quote': 'Access by foot.'}
        amendment = {'removeEntityRefs': [], 'upsertEntities': [], 'factEdits': [
            {'ref': 'climb', 'removeIndexes': [], 'add': [description]},
            {'ref': 'climb', 'removeIndexes': [], 'add': [access]}]}
        original_blob = blobs.put(canonical(raw))
        with connect() as db:
            db.execute('UPDATE pages SET text=%s,web_evidence=NULL WHERE id=%s',
                       ('Moedinhas 7A+. Sit start. Access by foot. Hazard: falling rocks.', fact['page_id']))
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), {
                'pageId': str(fact['page_id']), 'candidateBlob': original_blob, 'repairRound': 1,
                'issues': ['Missing description, access and hazard']})
        with patch('rockingest_engine.provider.invoke', return_value={'output': amendment, 'provider': {'fixture': True}}):
            workflows.attempt_unit(identifier, 0)
        with connect() as db:
            review = db.execute("SELECT * FROM units WHERE kind='verify' AND input_key=%s", (identifier,)).fetchone()
            candidate = json.loads(blobs.read(review['input']['candidateBlob']))
            self.assertEqual(candidate['entities'][0]['facts'], [*raw['entities'][0]['facts'], description, access])
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (identifier,)).fetchone())
        with patch('rockingest_engine.semantics.review', return_value={
                'output': {'accepted': False, 'issues': ['Missing falling-rock hazard']}, 'provider': {'fixture': True}}):
            workflows.attempt_unit(str(review['id']), 0)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (review['id'],)).fetchone())
            correction = db.execute('SELECT input FROM units WHERE input_key=%s', ('repair:'+str(review['id']),)).fetchone()
            self.assertEqual(correction['input']['candidateBlob'], review['input']['candidateBlob'])
        self.assertEqual(json.loads(blobs.read(original_blob)), raw)

    def test_child_receipts_keep_parent_source_incomplete_until_every_child_is_verified(self):
        source, fact = self.ready_fact()
        text = 'Moedinhas 7A+\n' + 'History text. '*90
        with connect() as db:
            db.execute('UPDATE pages SET text=%s,web_evidence=NULL WHERE id=%s', (text, fact['page_id']))
            parent = add_unit(db, fact['version_id'], 'extract', uid(), {
                'pageId': str(fact['page_id']), 'recipe': semantics.RECIPE, 'text': text})
            unit = db.execute('SELECT * FROM units WHERE id=%s', (parent,)).fetchone()
            workflows.split_text_work(db, unit, 'agent_timeout')
            children = db.execute('SELECT receipt FROM units WHERE id=%s', (parent,)).fetchone()['receipt']['childUnits']
        for index, child in enumerate(children):
            with patch('rockingest_engine.semantics.request', return_value={
                    'output': test_engine.interpretation(), 'provider': {'fixture': True}}):
                workflows.attempt_unit(child, 0)
            with connect() as db:
                verification = db.execute("SELECT id FROM units WHERE kind='verify' AND input_key=%s", (child,)).fetchone()['id']
                self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])
            with patch('rockingest_engine.semantics.review', return_value={
                    'output': {'accepted': True, 'issues': []}, 'provider': {'fixture': True}}):
                workflows.attempt_unit(str(verification), 0)
            with connect() as db:
                complete = db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at']
                if index == 0:
                    self.assertIsNone(complete)
                else:
                    self.assertIsNotNone(complete)

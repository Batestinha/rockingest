"""The verified sector climb inventory settles matching readings; isolated PostgreSQL only."""
import io
import unittest
from unittest.mock import patch

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import climb_assembly as assembly, climb_assessment as assessment, climb_work as work
from rockingest_engine import climb_inventory as inventory, fact_revisions, guide_outline as outline
from rockingest_engine import blobs, climb_omission_evidence as original
from rockingest_engine.db import connect, digest, uid
import test_guide_outline as outline_tests


def _climb(id, rock, name='Synthetic climb'):
    return {'id': id, 'rockId': rock, 'kind': 'PROBLEM', 'label': None, 'name': name, 'grade': None,
            'evidence': [{'pageNumber': 1, 'quote': name}]}


def _reading(subject, disposition, climb=None, facts='NOT_APPLICABLE'):
    return {'subjectId': subject, 'disposition': disposition, 'climbId': climb, 'facts': facts, 'reason': 'Synthetic'}


class ClimbInventoryRulesTests(unittest.TestCase):
    def test_a_reading_belongs_to_the_one_sector_its_parents_reach(self):
        region, area, sector, other, cliff = uid(), uid(), uid(), uid(), uid()
        structure = {'nodes': {region: {'kind': 'REGION', 'parentSubjectId': None}, area: {'kind': 'AREA', 'parentSubjectId': region},
                               sector: {'kind': 'SECTOR', 'parentSubjectId': area}, other: {'kind': 'SECTOR', 'parentSubjectId': area},
                               cliff: {'kind': 'CLIFF', 'parentSubjectId': sector}},
                     'legacy': {'cliff-reading': cliff, 'area-reading': area, 'rejected': None}, 'legacyRocks': {'rock': other}}
        self.assertEqual(inventory.climb_sector(structure, {'cliff-reading'}), sector)
        self.assertEqual(inventory.climb_sector(structure, {'cliff-reading', 'area-reading'}), sector)
        self.assertEqual(inventory.climb_sector(structure, {'rock'}), other)
        self.assertIsNone(inventory.climb_sector(structure, {'cliff-reading', 'rock'}), 'two sectors decide nothing')
        self.assertIsNone(inventory.climb_sector(structure, {'rejected', 'unknown'}))

    def test_structure_rules_hold_one_primary_reading_per_climb(self):
        data = {'pages': [{'pageNumber': 1}], 'rocks': [{'id': 'r1'}], 'readings': [{'subjectId': 'a'}, {'subjectId': 'b'}, {'subjectId': 'c'}]}
        good = {'climbs': [_climb('c1', 'r1')], 'readings': [_reading('a', 'SAME_CLIMB', 'c1', 'MATCH'),
                _reading('b', 'DUPLICATE', 'c1'), _reading('c', 'NOT_A_CLIMB')], 'summary': ''}
        self.assertEqual(inventory.structural_errors(data, good), [])
        bad = {'climbs': [_climb('c1', 'r9'), _climb('c2', None)], 'readings': [_reading('a', 'SAME_CLIMB', 'c1', 'MATCH'),
               _reading('b', 'SAME_CLIMB', 'c1', 'NOT_APPLICABLE'), _reading('c', 'DUPLICATE', 'c2')], 'summary': ''}
        errors = ' '.join(inventory.structural_errors(data, bad))
        for expected in ('rockId must be a supplied rock', 'only SAME_CLIMB states MATCH', 'only one reading is SAME_CLIMB',
                         "a DUPLICATE needs the climb's SAME_CLIMB reading"):
            self.assertIn(expected, errors)
        self.assertIn('every reading must be assigned', ' '.join(inventory.structural_errors(data, {**good, 'readings': good['readings'][:2]})))

    def test_decisions_settle_only_matching_readings(self):
        structure = {'verificationId': 'v1', 'readings': {'a': {'disposition': 'SAME_CLIMB', 'climbId': 'c1', 'facts': 'MATCH'},
            'b': {'disposition': 'DUPLICATE', 'climbId': 'c1', 'facts': 'NOT_APPLICABLE'},
            'c': {'disposition': 'SAME_CLIMB', 'climbId': 'c2', 'facts': 'MISMATCH'},
            'd': {'disposition': 'UNRESOLVED', 'climbId': None, 'facts': 'NOT_APPLICABLE'},
            'e': {'disposition': 'OUTSIDE_SECTOR', 'climbId': None, 'facts': 'NOT_APPLICABLE'}}}
        self.assertEqual(inventory.decision(structure, 'a'), ('settled', 'v1'))
        self.assertEqual(inventory.decision(structure, 'b'), 'climb_inventory_duplicate')
        self.assertEqual(inventory.decision(structure, 'c'), 'climb_inventory_mismatch')
        self.assertEqual(inventory.decision(structure, 'e'), 'climb_inventory_outside_sector')
        self.assertIsNone(inventory.decision(structure, 'd'))
        self.assertIsNone(inventory.decision(structure, 'unlisted'))

    def test_patches_and_correction_scope(self):
        previous = {'climbs': [_climb('c1', 'r1'), _climb('c2', 'r1')], 'readings': [_reading('a', 'SAME_CLIMB', 'c1', 'MATCH'),
                    _reading('b', 'SAME_CLIMB', 'c2', 'MATCH'), _reading('c', 'UNRESOLVED')], 'summary': 'old'}
        patch = {'changedClimbs': [_climb('c1', 'r1', 'Renamed')], 'removedClimbIds': ['c2'],
                 'changedReadings': [_reading('b', 'DUPLICATE', 'c1')], 'summary': ''}
        merged = inventory.merge(previous, patch)
        self.assertEqual([c['id'] for c in merged['climbs']], ['c1'])
        self.assertEqual(merged['climbs'][0]['name'], 'Renamed')
        self.assertEqual([r['disposition'] for r in merged['readings']], ['SAME_CLIMB', 'DUPLICATE', 'UNRESOLVED'])
        scope = inventory.scope({'answeredFindings': [{'target': 'reading:c'}], 'patch': patch}, merged)
        self.assertEqual(scope, {'climbs': ['c1', 'c2'], 'readings': ['a', 'b', 'c']})
        self.assertFalse(inventory.in_scope({'target': 'climb:c9'}, scope))
        leave = {'target': 'reading:a', 'problem': 'Cannot tell which climb', 'resolution': 'UNRESOLVE_READING'}
        self.assertEqual(inventory.unresolve(merged, [leave])['readings'][0]['disposition'], 'UNRESOLVED')
        self.assertIsNone(inventory.unresolve(merged, [{**leave, 'resolution': 'CORRECT'}]))


class RequirementWorkIdTests(outline_tests.GuideOutlineTests):
    def test_a_requirement_joins_new_and_stored_unit_ids(self):
        from uuid import UUID
        from rockingest_engine import climb_requirements as requirements
        from rockingest_engine.db import add_unit
        f = self.fixture()
        with connect() as db:
            new = add_unit(db, f['version'], 'climb_access_assess', 'synthetic-' + uid(), {})
            stored = db.execute('SELECT id FROM units WHERE id=%s', (new,)).fetchone()['id']
            other = add_unit(db, f['version'], 'climb_access_verify', 'synthetic-' + uid(), {})
            # The approach classification joined a new unit id (text) with a verification read back (UUID).
            row = requirements.require(db, f['version'], 'approach:synthetic', 'approach-classification', {'a': 1},
                                       work_ids=[str(other), stored])
            self.assertEqual(sorted(str(w) for w in row['work_ids']), sorted([str(other), str(stored)]))
            self.assertIsInstance(row['work_ids'][0], UUID)
            db.rollback()


class ClimbInventoryRepeatTests(unittest.TestCase):
    def test_a_finding_the_reader_cannot_fix_leaves_only_its_climb_unresolved(self):
        proposal = {'climbs': [_climb('c1', 'r1'), _climb('c2', 'r1')], 'readings': [_reading('a', 'SAME_CLIMB', 'c1', 'MATCH'),
                    _reading('b', 'DUPLICATE', 'c1'), _reading('c', 'SAME_CLIMB', 'c2', 'MATCH')], 'summary': ''}
        stubborn = {'target': 'climb:c1', 'problem': 'The grade is still truncated', 'resolution': 'CORRECT'}
        answered = {'answeredFindings': [stubborn], 'patch': {}}
        settled = inventory.settle_repeats(proposal, [stubborn], answered, 3)
        self.assertEqual([c['id'] for c in settled['climbs']], ['c2'])
        self.assertEqual([r['disposition'] for r in settled['readings']], ['UNRESOLVED', 'UNRESOLVED', 'SAME_CLIMB'])
        self.assertEqual(inventory.structural_errors({'pages': [{'pageNumber': 1}], 'rocks': [{'id': 'r1'}],
            'readings': [{'subjectId': s} for s in 'abc']}, settled), [])
        self.assertIsNone(inventory.settle_repeats(proposal, [stubborn], answered, 2), 'earlier rounds still correct')
        fresh = {**stubborn, 'target': 'climb:c2'}
        self.assertIsNone(inventory.settle_repeats(proposal, [stubborn, fresh], answered, 4), 'a new finding is corrected')
        self.assertIsNone(inventory.settle_repeats(proposal, [{**stubborn, 'target': 'inventory'}],
                                                   {'answeredFindings': [{'target': 'inventory'}]}, 4))


class ClimbInventoryTests(outline_tests.GuideOutlineTests):
    def test_sector_reader_and_independent_verifier_receive_captured_originals(self):
        import json
        from rockingest_engine.db import add_unit

        f = self.fixture()
        sector = uid()
        structure = {'nodes': {sector: {'name': 'Map-only sector', 'kind': 'SECTOR'}}, 'legacy': {}}
        originals = []
        with connect() as db:
            for number in range(9, 16):
                raster = io.BytesIO()
                Image.new('RGB', (8, 8), (number, 0, 0)).save(raster, 'PNG')
                sha = blobs.put(raster.getvalue())
                originals.append({'pageNumber': number, 'sha256': sha})
                unit = add_unit(db, f['version'], 'page', str(number), {})
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                    VALUES(%s,%s,%s,%s,'Captured original',%s,%s,%s,%s)''',
                    (uid(), f['version'], unit, number, 'Map label or sparse OCR', f['sha'], f['sha'], sha))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            with patch.object(inventory, 'outline_pages', return_value=set(range(9, 16))):
                self.assertIsNone(inventory.ensure(db, version, structure, sector))
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                              (f['version'], inventory.READ)).fetchone()
        selected = originals[:6]
        proposal = {'climbs': [], 'readings': [], 'summary': 'Fixture proposal, not proof'}
        verdict = {'verified': False, 'findings': [], 'summary': 'Map label does not establish inventory'}
        for kind, output in ((inventory.READ, proposal), (inventory.VERIFY, verdict)):
            with patch('rockingest_engine.provider.invoke',
                    return_value={'output': output, 'provider': {}}) as invoke:
                unit = read if kind == inventory.READ else verify
                result = inventory.perform(unit)
                self.assertEqual(invoke.call_args.kwargs['image_blobs'], [p['sha256'] for p in selected])
                self.assertEqual(unit['input']['inventoryInput']['originalImages'], selected)
                self.assertEqual(unit['input']['inputSha256'], inventory.wire_digest(unit['input']['inventoryInput']))
                prompt = invoke.call_args.args[1]
                self.assertIn('A map label or cross-reference alone', prompt)
                self.assertEqual(json.loads(prompt[prompt.index('{"sector":'):])['sector']['originalImages'],
                                 selected)
                if kind == inventory.READ:
                    with connect() as db:
                        inventory.commit(db, unit, result)
                        verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                                            (f['version'], inventory.VERIFY)).fetchone()
    def pending_fact(self, f, field, value):
        """A required fact still under review keeps its reading unsettled."""
        citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': 'Synthetic named climb',
                    'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
        with connect() as db:
            fact_id = uid()
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,'problem','Synthetic climb',%s,%s,%s,%s,%s,true,'synthetic')''',
                (fact_id, f['version'], f['page'], f['unit'], f['subject'], field, Jsonb(value), Jsonb(citation), digest(fact_id), f['sha']))
            observation = fact_revisions.observation_id(db, f['source'], f['subject'], field + ':' + fact_id)
            fact_revisions.materialize(db, db.execute('SELECT * FROM facts WHERE id=%s', (fact_id,)).fetchone(),
                                       subject_id=f['subject'], observation=observation)

    def test_verified_inventory_settles_a_matching_reading_and_holds_its_duplicate(self):
        f = self.fixture()
        twin = self.fixture(f)
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        for climb in (f, twin):
            self.relation({**f, 'subject': climb['rock'], 'subject_kind': 'boulder'}, sector)
            self.pending_fact(climb, 'source_name', 'A reading still under native review')
        with connect() as db:
            # No automatic review: the pending facts stay under review.
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=false WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            jobs = [db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (c['subject'],)).fetchone()['id'] for c in (f, twin)]
        self.complete(jobs[0], owner)
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'},
            {'subjectId': twin['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        state = self.complete(jobs[0], owner)
        self.assertIn('unfinished_subject:' + f['subject'], state['errors'])
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
            # One climb workflow remains, so adopting the outline already turned on the sector inventory.
            self.assertEqual(db.execute('SELECT climb_inventory_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()
                             ['climb_inventory_policy'], inventory.POLICY)
            self.assertEqual(inventory.change(db, f['source'], 'synthetic-opt-in', apply=True)['from'], inventory.POLICY)
        state = self.complete(jobs[0], owner)
        self.assertIn('unfinished_subject:' + f['subject'], state['errors'])
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.READ)).fetchone()
            data = read['input']['inventoryInput']
            self.assertEqual({r['subjectId'] for r in data['readings']}, {f['subject'], twin['subject']})
            self.assertEqual({r['id'] for r in data['rocks']}, {f['rock'], twin['rock']})
            self.assertTrue(db.execute(f"SELECT {work.preparation_sql('u')} ok FROM units u WHERE u.id=%s", (read['id'],)).fetchone()['ok'],
                            'the waiting climb makes its sector inventory dispatchable')
            proposal = {'climbs': [_climb('c1', f['rock'])], 'readings': [_reading(f['subject'], 'SAME_CLIMB', 'c1', 'MATCH'),
                        _reading(twin['subject'], 'DUPLICATE', 'c1')], 'summary': 'One problem printed twice'}
            inventory.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.VERIFY)).fetchone()
            self.assertTrue(db.execute(f"SELECT {work.preparation_sql('u')} ok FROM units u WHERE u.id=%s", (verify['id'],)).fetchone()['ok'],
                            'the check is dispatchable without re-completing the waiting climbs')
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            sector_subject = read['input']['sectorSubjectId']
            self.assertIsNotNone(inventory.adopted(db, f['version'], sector_subject))
        self.assertEqual(self.complete(jobs[1], owner)['blocker'], ['climb_inventory_duplicate'])
        self.complete(jobs[0], owner)
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
            for unit in db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'", (f['version'],)).fetchall():
                answer = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, answer)
                check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, check, answer)
        state = self.complete(jobs[0], owner)
        with connect() as db:
            rows = db.execute('SELECT * FROM climb_outbox WHERE assembly_id=%s', (state['assembly_id'],)).fetchall()
            self.assertEqual(len(rows), 1, state['blocker'])
            candidate = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s', (rows[0]['assembly_id'],)).fetchone()['candidate']
            self.assertEqual(candidate['inventorySubjects'], [f['subject']])
            self.assertEqual(candidate['climbInventory'][f['subject']]['verificationId'], str(verify['id']))
            receipt = db.execute('''SELECT receipt FROM climb_requirements WHERE version_id=%s AND resource_key=%s AND receipt IS NOT NULL
                ORDER BY created_at DESC LIMIT 1''', (f['version'], 'subject:' + f['subject'])).fetchone()['receipt']
            self.assertEqual(receipt['climbInventory']['verificationId'], str(verify['id']))
            db.commit(); db.execute('SET TRANSACTION READ ONLY')
            with patch.object(assembly, 'snapshot', return_value=owner):
                proof = assembly.proof(db, {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                                            'idempotencyKey': str(rows[0]['id']), 'payloadSha256': rows[0]['payload_sha256']})
            self.assertEqual(proof['payloadSha256'], rows[0]['payload_sha256'])


class ClimbInventoryCorrectionTests(ClimbInventoryTests):
    def test_a_matched_reading_missing_the_printed_grade_gets_the_verified_value(self):
        f = self.fixture()
        other = self.fixture(f)
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        for climb in (f, other):
            self.relation({**f, 'subject': climb['rock'], 'subject_kind': 'boulder'}, sector)
            self.pending_fact(climb, 'source_name', 'A reading still under native review')
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=false WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            jobs = [db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (c['subject'],)).fetchone()['id'] for c in (f, other)]
        self.complete(jobs[0], owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'},
            {'subjectId': other['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        with connect() as db:
            inventory.change(db, f['source'], 'synthetic-opt-in', apply=True)
        self.complete(jobs[0], owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.READ)).fetchone()
            graded = {**_climb('c1', f['rock']), 'grade': '6a+'}
            # The second reading's rock differs from the guide's: a structural difference stays held.
            moved = {**_climb('c2', f['rock'], 'Ocean arete'), 'grade': '5'}
            proposal = {'climbs': [graded, moved], 'readings': [_reading(f['subject'], 'SAME_CLIMB', 'c1', 'MISMATCH'),
                        _reading(other['subject'], 'SAME_CLIMB', 'c2', 'MISMATCH')], 'summary': 'Two problems'}
            inventory.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.VERIFY)).fetchone()
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            row = inventory.adopted(db, f['version'], read['input']['sectorSubjectId'])
            self.assertEqual(row['structure']['readings'][f['subject']]['corrected'], ['grade'])
            self.assertEqual(inventory.decision(row['structure'], f['subject']), ('settled', str(verify['id'])))
            self.assertEqual(inventory.decision(row['structure'], other['subject']), 'climb_inventory_rock_conflict')
            self.assertEqual(row['structure']['readings'][other['subject']]['held'],
                             {'reason': 'rock_conflict', 'inventoryRockId': f['rock'], 'readingRockId': other['rock']})
            grade = db.execute("""SELECT f.value,q.input->>'system' sys FROM facts f JOIN decisions d ON d.fact_id=f.id
                JOIN decision_requests q ON q.id=d.request_id WHERE f.subject_key=%s AND f.field='grade' AND f.recipe=%s""",
                (f['subject'], inventory.POLICY)).fetchone()
            self.assertEqual(grade['value'], '6a+')
            self.assertEqual(grade['sys'], inventory.REASON)
            self.assertEqual(inventory.apply_corrections(db, db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone(), row), [],
                             'corrections apply once')
            # Judged again on its current facts, a reading still on another stated rock stays held.
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            structure = work.outline_structure(db, version)
            self.assertEqual(inventory.reassess(db, version, structure, row, other['subject']), 'climb_inventory_rock_conflict')
            # Once the rock is not in conflict (here: the guide states none) and the name agrees, the printed
            # grade is corrected for that reading alone and it settles.
            reading = inventory.current_reading(db, f['version'], structure, other['subject'])
            freed = {**row, 'inventory': {**row['inventory'], 'climbs': [
                {**c, 'rockId': None, 'name': reading['name'], 'label': reading['label']} if c['id'] == 'c2' else c for c in row['inventory']['climbs']]}}
            self.assertEqual(inventory.reassess(db, version, structure, freed, other['subject']), ('settled', str(verify['id'])))
            settled = inventory.adopted(db, f['version'], read['input']['sectorSubjectId'])['structure']['readings'][other['subject']]
            self.assertEqual((settled['facts'], settled.get('corrected')), ('MATCH', ['grade']))


def _rock(id, name=None, where='the block left of the path'):
    return {'id': id, 'kind': 'BOULDER', 'name': name, 'evidence': [{'pageNumber': 1, 'quote': 'Synthetic named climb'}],
            'whereabouts': {'pageNumber': 1, 'quote': where} if where else None}


class ClimbInventoryMismatchRulesTests(unittest.TestCase):
    def classify(self, climb, reading):
        row = {'read_unit_id': 'u', 'inventory': {'climbs': [{'id': 'c1', 'evidence': [{'pageNumber': 1, 'quote': 'q'}], **climb}],
               'readings': [{'subjectId': 's1', 'disposition': 'SAME_CLIMB', 'climbId': 'c1', 'facts': 'MISMATCH'}]}}
        class Db:
            def execute(self, *args):
                class Row:
                    def fetchone(self):
                        return {'input': {'inventoryInput': {'readings': [{'subjectId': 's1', **reading}]}}}
                return Row()
        return inventory.mismatches(Db(), row)

    def test_a_rock_the_guide_does_not_state_is_not_a_conflict(self):
        corrections, held = self.classify({'rockId': None, 'name': 'Buracos', 'label': '9', 'grade': '6a+'},
                                          {'rockId': 'r1', 'name': None, 'label': '9', 'grade': None})
        self.assertEqual(corrections['s1']['fields'], {'name': 'Buracos', 'grade': '6a+'})
        self.assertEqual(held, {})
        corrections, held = self.classify({'rockId': 'r2', 'name': 'Buracos', 'label': '9', 'grade': '6a+'},
                                          {'rockId': None, 'name': 'Buracos', 'label': '9', 'grade': None})
        self.assertEqual(corrections['s1']['fields'], {'grade': '6a+'})

    def sector(self, pairs, extra_reading=None):
        """An inventory and its matched readings from (name, list label, reading name, topo label) pairs."""
        climbs = {f'c{i}': {'id': f'c{i}', 'name': n, 'label': l, 'grade': None, 'rockId': None,
                            'evidence': [{'pageNumber': 1, 'quote': 'q'}]} for i, (n, l, _, _) in enumerate(pairs)}
        readings = {f's{i}': {'subjectId': f's{i}', 'name': rn, 'label': rl, 'grade': None, 'rockId': None}
                    for i, (_, _, rn, rl) in enumerate(pairs)}
        entries = [{'subjectId': f's{i}', 'climbId': f'c{i}', 'disposition': 'SAME_CLIMB', 'facts': 'MISMATCH'}
                   for i in range(len(pairs))]
        if extra_reading:
            readings['sx'] = {'subjectId': 'sx', **extra_reading}
            entries.append({'subjectId': 'sx', 'climbId': extra_reading['climbId'], 'disposition': 'SAME_CLIMB', 'facts': 'MISMATCH'})
        return climbs, readings, entries

    def test_names_fold_case_accents_punctuation_and_annotations(self):
        self.assertEqual(inventory._identity('Améli'), inventory._identity('Ameli'))
        self.assertEqual(inventory._identity('Atracção pelo Grotesco'), inventory._identity('Atraccao pelo grotesco'))
        self.assertEqual(inventory._identity('Normandia (collapsed)'), inventory._identity('NORMANDIA'))
        self.assertNotEqual(inventory._identity('Cor de Rosa II (variants)'), inventory._identity('Cor de rosa (variante)'))
        kind, fields = inventory.classify({'name': 'Améli', 'label': '4', 'grade': None, 'rockId': None},
                                          {'name': 'Ameli', 'label': '4', 'grade': None, 'rockId': None})
        self.assertEqual((kind, fields), ('correct', {'name': 'Améli'}))
        kind, fields = inventory.classify({'name': 'Normandia (collapsed)', 'label': None, 'grade': None, 'rockId': None},
                                          {'name': 'NORMANDIA', 'label': None, 'grade': None, 'rockId': None})
        self.assertEqual(kind, 'match', 'an annotated name is never published as the printed form')

    def test_a_systematic_label_offset_settles_identity_only(self):
        pairs = [('Via do canto', '11', 'Via do canto', '4'), ('Covil', '14', 'Covil', '11'),
                 ('Diagonal', '9', 'Diagonal', '3'), ('Minimalista', '6', 'Minimalista', '6')]
        climbs, readings, entries = self.sector(pairs)
        offset = inventory.label_offset(climbs, readings, entries)
        self.assertEqual((offset['pairs'], offset['disagree'], offset['systematic']), (4, 3, True))
        notes = {}
        kind, fields = inventory.classify(climbs['c0'], readings['s0'], offset, notes)
        self.assertEqual((kind, fields), ('correct', {'source_label': '11'}), "the climb keeps the list's label")
        self.assertEqual(notes['labelOffset'], {'inventoryLabel': '11', 'readingLabel': '4', 'sector': {'pairs': 4, 'disagree': 3}})
        # Without the sector's statistics (or below two thirds) a label-only difference stays held.
        self.assertEqual(inventory.classify(climbs['c0'], readings['s0'])[1]['reason'], 'identity_doubt')
        lone = inventory.label_offset(*self.sector([pairs[0], ('Covil', '14', 'Covil', '14'), ('Diagonal', '9', 'Diagonal', '9')]))
        self.assertFalse(lone['systematic'])
        self.assertFalse(inventory.label_offset(*self.sector(pairs[:2]))['systematic'], 'fewer than three pairs')
        # A name another matched reading also carries is not unique: it stays held.
        climbs, readings, entries = self.sector(pairs, {'climbId': 'c3', 'name': 'Via do Canto', 'label': '2',
                                                        'grade': None, 'rockId': None})
        offset = inventory.label_offset(climbs, readings, entries)
        self.assertEqual(inventory.classify(climbs['c0'], readings['s0'], offset)[1]['reason'], 'identity_doubt')
        # A different name never settles, whatever the offset.
        climbs, readings, entries = self.sector(pairs)
        offset = inventory.label_offset(climbs, readings, entries)
        other = {**readings['s1'], 'name': 'Covil II'}
        self.assertEqual(inventory.classify(climbs['c1'], other, offset)[1]['reason'], 'identity_doubt')

    def test_two_stated_rocks_or_another_printed_name_stay_held_with_their_reason(self):
        _, held = self.classify({'rockId': 'r2', 'name': 'A', 'label': '1', 'grade': None},
                                {'rockId': 'r1', 'name': 'A', 'label': '1', 'grade': None})
        self.assertEqual(held['s1']['reason'], 'rock_conflict')
        corrections, held = self.classify({'rockId': None, 'name': 'Um, dois tres e forca!', 'label': '14', 'grade': '6a'},
                                          {'rockId': 'r1', 'name': '1,2,3 e forca', 'label': '13', 'grade': None})
        self.assertEqual((corrections, held['s1']['reason']), ({}, 'identity_doubt'), 'another name is never corrected as a typo')
        corrections, held = self.classify({'rockId': None, 'name': 'A', 'label': '1', 'grade': None},
                                          {'rockId': None, 'name': 'a!', 'label': '1', 'grade': 'V'})
        self.assertEqual((corrections, held['s1']['reason']), ({}, 'unprinted_value'))
        self.assertEqual(inventory.decision({'readings': {'s1': {'disposition': 'SAME_CLIMB', 'facts': 'MISMATCH',
            'held': held['s1']}}, 'verificationId': 'v'}, 's1'), 'climb_inventory_unprinted_value')


class ClimbInventoryRockRulesTests(unittest.TestCase):
    def test_new_rocks_are_located_used_and_never_a_supplied_rock_again(self):
        data = {'pages': [{'pageNumber': 1}], 'rocks': [{'id': 'known', 'name': 'Bloco Grande'}],
                'climbs': [{'id': 'c1'}, {'id': 'c2'}, {'id': 'c3'}]}
        good = {'rocks': [_rock('r1')], 'assignments': [{'climbId': 'c1', 'rockId': 'r1', 'reason': 'x'},
                {'climbId': 'c2', 'rockId': 'known', 'reason': 'x'}, {'climbId': 'c3', 'rockId': None, 'reason': 'x'}], 'summary': ''}
        self.assertEqual(inventory.rock_errors(data, good), [])
        bad = {'rocks': [_rock('r1', where=None), _rock('r2', 'bloco  grande'), _rock('r3')],
               'assignments': [{'climbId': 'c1', 'rockId': 'r1', 'reason': 'x'}, {'climbId': 'c2', 'rockId': 'r2', 'reason': 'x'},
                               {'climbId': 'c2', 'rockId': 'r9', 'reason': 'x'}], 'summary': ''}
        errors = ' '.join(inventory.rock_errors(data, bad))
        for expected in ("an unnamed rock needs the guide's whereabouts", 'is a supplied rock', 'no climb is on it',
                         'every supplied climb must be assigned exactly once', 'rockId must be a supplied rock, a new rock or null'):
            self.assertIn(expected, errors)

    def test_a_placement_comes_from_the_inventory_or_its_verified_rock_reading(self):
        row = {'structure': {'verificationId': 'v1', 'readings': {'a': {'disposition': 'SAME_CLIMB', 'climbId': 'c1'},
               'b': {'disposition': 'SAME_CLIMB', 'climbId': 'c2'}, 'd': {'disposition': 'DUPLICATE', 'climbId': 'c1'}},
               'climbs': {'c1': {'rockId': 'known'}, 'c2': {'rockId': None}}}}
        self.assertEqual(inventory.current_placement(row, 'a'), ('known', 'v1'))
        self.assertEqual(inventory.current_placement(row, 'b'), (None, None), 'its rock reading is still pending')
        self.assertEqual(inventory.current_placement(row, 'd'), (None, None))
        row['structure']['rocks'] = {'verificationId': 'v2', 'rocks': {'new': {}}, 'assignments': {'c2': 'new'}}
        self.assertEqual(inventory.current_placement(row, 'b'), ('new', 'v2'))

    def test_a_text_only_placement_that_left_climbs_unplaced_is_read_again(self):
        # Cabo da Roca 2026-11-15: the text-only reading placed none of Boulder do Abano's problems.
        row = {'structure': {'rocks': None}}
        self.assertTrue(inventory.rocks_pending(row))
        row['structure']['rocks'] = {'verificationId': 'v1', 'rocks': {}, 'assignments': {'c1': None}}
        self.assertEqual(inventory.recipe(row['structure']['rocks']), 'rocks-v1')
        self.assertTrue(inventory.rocks_pending(row))
        row['structure']['rocks']['assignments'] = {'c1': 'rock'}
        self.assertFalse(inventory.rocks_pending(row), 'a placement that placed every climb stands')
        row['structure']['rocks'] = {'verificationId': 'v2', 'recipe': inventory.ROCK_RECIPE, 'rocks': {}, 'assignments': {'c1': None}}
        self.assertFalse(inventory.rocks_pending(row), 'a current reading that placed nothing is final')


class ClimbInventoryRockTests(ClimbInventoryTests):
    def test_a_climb_read_only_in_its_sector_is_owned_by_the_rock_the_inventory_verifies(self):
        # Cabo da Roca 2026-11-15: 133 climb readings stated only their sector and never had a rock.
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        self.relation(f, sector)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=false WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        # The outline states no rock in the sector: the climb's earlier rock reading is not one.
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'NOT_A_PLACE', 'nodeId': None, 'reason': 'not a rock of the guide'}])
        with connect() as db:
            inventory.change(db, f['source'], 'synthetic-opt-in', apply=True)
        self.complete(job, owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.READ)).fetchone()
            sector_subject = read['input']['sectorSubjectId']
            proposal = {'climbs': [_climb('c1', None)], 'readings': [_reading(f['subject'], 'SAME_CLIMB', 'c1', 'MATCH')],
                        'summary': 'One problem, no rock supplied'}
            inventory.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.VERIFY)).fetchone()
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
        state = self.complete(job, owner)
        self.assertEqual((state['climb']['ownership'], state['climb']['rockId']), ('SECTOR', None))
        with connect() as db:
            rocks = db.execute("SELECT * FROM units WHERE version_id=%s AND kind=%s AND input->>'stage'='rocks'",
                               (f['version'], inventory.READ)).fetchone()
            self.assertIsNotNone(rocks, 'the inventory plans the rock reading of its matched climb')
            self.assertEqual(rocks['input']['rocksInput']['recipe'], inventory.ROCK_RECIPE)
            self.assertIn('imagePages', rocks['input']['rocksInput'])
            self.assertEqual([c['id'] for c in rocks['input']['rocksInput']['climbs']], ['c1'])
            self.assertEqual(rocks['input']['rocksInput']['rocks'], [], 'a reading the outline rejected is not offered as a rock')
            self.assertTrue(db.execute(f"SELECT {work.preparation_sql('u')} ok FROM units u WHERE u.id=%s", (rocks['id'],)).fetchone()['ok'])
            answer = {'rocks': [_rock('r1')], 'assignments': [{'climbId': 'c1', 'rockId': 'r1', 'reason': 'Printed under the block'}],
                      'summary': 'One unnamed block'}
            inventory.commit(db, rocks, {**answer, 'provider': {}})
            check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind=%s AND input->>'stage'='rocks'",
                               (f['version'], inventory.VERIFY)).fetchone()
            inventory.commit(db, check, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            row = inventory.adopted(db, f['version'], sector_subject)
            rock = next(iter(row['structure']['rocks']['rocks']))
            self.assertEqual(row['structure']['rocks']['assignments'], {'c1': rock})
            self.assertEqual(inventory.current_placement(row, f['subject']), (rock, str(check['id'])))
            facts = {r['field']: r['value'] for r in db.execute('''SELECT f.field,f.value FROM facts f
                JOIN source_entity_bindings b ON b.entity_key=f.subject_key JOIN decisions d ON d.fact_id=f.id AND d.decision='approved'
                WHERE b.source_subject_id=%s''', (rock,)).fetchall()}
            self.assertEqual(facts['subject_relation']['targetSourceSubjectId'], sector_subject)
            self.assertEqual(facts['location_description'], 'the block left of the path')
            self.assertNotIn('name', facts, 'an unnamed rock gets no invented name')
        state = self.complete(job, owner)
        self.assertNotIn('physical_rock_unresolved', state['blocker'] or [])
        with connect() as db:
            candidate = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s', (state['assembly_id'],)).fetchone()['candidate']
            kinds = {r['fields']['kind'] for r in candidate['records']}
            self.assertIn('BOULDER', kinds)
            self.assertIn(rock, candidate['dependencies'])
            self.assertEqual(candidate['rockPlacement']['rockId'], rock)
            self.assertIn(rock, candidate['inventorySubjects'], 'the new rock owes no native review')
            self.assertTrue(assembly.inventory_current(db, f['version'], candidate))
            self.assertFalse(assembly.inventory_current(db, f['version'], {**candidate, 'rockPlacement':
                             {**candidate['rockPlacement'], 'verificationId': uid()}}), 'a changed placement is not sealed')

    def test_an_earlier_placement_that_left_the_climb_unplaced_is_read_again_and_replaced(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        self.relation(f, sector)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=false WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'NOT_A_PLACE', 'nodeId': None, 'reason': 'not a rock of the guide'}])
        with connect() as db:
            inventory.change(db, f['source'], 'synthetic-opt-in', apply=True)
        self.complete(job, owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.READ)).fetchone()
            sector_subject = read['input']['sectorSubjectId']
            inventory.commit(db, read, {'climbs': [_climb('c1', None)], 'readings': [_reading(f['subject'], 'SAME_CLIMB', 'c1', 'MATCH')],
                                        'summary': '', 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.VERIFY)).fetchone()
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            # A text-only reading (no recipe recorded) placed nothing.
            row = inventory.adopted(db, f['version'], sector_subject)
            db.execute('UPDATE climb_inventories SET structure=%s WHERE version_id=%s AND sector_subject_id=%s',
                       (Jsonb({**row['structure'], 'rocks': {'verificationId': uid(), 'readUnitId': uid(), 'rocks': {},
                                                             'assignments': {'c1': None}}}), f['version'], sector_subject))
        state = self.complete(job, owner)
        self.assertEqual((state['climb']['ownership'], state['climb']['rockId']), ('SECTOR', None))
        with connect() as db:
            reading = db.execute('''SELECT * FROM units WHERE version_id=%s AND kind=%s AND input->>'stage'='rocks'
                AND input#>>'{rocksInput,recipe}'=%s''', (f['version'], inventory.READ, inventory.ROCK_RECIPE)).fetchone()
            self.assertIsNotNone(reading, 'the current recipe reads the unplaced climb again')
            waits = db.execute('''SELECT r.resource_key FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
                JOIN climb_work w ON w.id=d.work_id AND d.generation=greatest(w.completed_generation,w.queued_generation)
                WHERE w.id=%s AND r.kind=%s''', (job, inventory.ROCK_REQUIREMENT)).fetchall()
            self.assertEqual([w['resource_key'].rsplit(':', 1)[1] for w in waits], [inventory.ROCK_RECIPE],
                             'the climb waits for the new reading, not the earlier receipt')
            inventory.commit(db, reading, {'rocks': [_rock('r1', 'Boulder Exemplo', None)],
                                           'assignments': [{'climbId': 'c1', 'rockId': 'r1', 'reason': 'Listed under it'}],
                                           'summary': '', 'provider': {}})
            check = db.execute('''SELECT * FROM units WHERE version_id=%s AND kind=%s AND input->>'stage'='rocks'
                AND input#>>'{rocksInput,recipe}'=%s''', (f['version'], inventory.VERIFY, inventory.ROCK_RECIPE)).fetchone()
            inventory.commit(db, check, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            row = inventory.adopted(db, f['version'], sector_subject)
            self.assertEqual(row['structure']['rocks']['recipe'], inventory.ROCK_RECIPE)
            rock = row['structure']['rocks']['assignments']['c1']
            self.assertIsNotNone(rock)
            named = db.execute('''SELECT f.value FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
                WHERE b.source_subject_id=%s AND f.field='name' ''', (rock,)).fetchone()
            self.assertEqual(named['value'], 'Boulder Exemplo', 'a printed rock name is kept as printed')
        state = self.complete(job, owner)
        self.assertNotIn('physical_rock_unresolved', state['blocker'] or [])


def _answer(climb, page, **statuses):
    return [{'climbId': climb, 'element': element, 'status': status, 'reason': 'Synthetic ' + status.lower(),
             'where': 'the left boulder, label 1' if status == 'PRESENT' else '', 'pageIds': [page]}
            for element, status in statuses.items()]


class SharedPhotoRulesTests(unittest.TestCase):
    def test_outstanding_group_line_still_holds_a_climb_with_verified_name_and_photo_absence(self):
        elements = ['name', 'photograph', 'line']
        questions = [{'elements': [element], 'pages': []} for element in elements]
        photograph = {'element': 'photograph', 'assessmentId': 'verified-photo', 'reason': 'No photograph',
                      'evidenceSha256': 'photo-evidence'}
        version = {'id': 'edition', 'capture_closed': True, 'sha256': 'source-sha'}
        holds = {}
        with (patch.object(original, 'questions', return_value=questions),
              patch('rockingest_engine.climb_work.outline_structure', return_value={'present': True}),
              patch.object(original, 'shared_photo', return_value={'present': True}),
              patch.object(assessment, 'shared_photo_omissions', return_value=([photograph], {'line'}, set())),
              patch.object(assessment, 'ask', return_value={'element': 'name'}) as ask):
            proof = assessment.omissions(None, version, {'missing': elements}, plan=False, outstanding=holds)
        self.assertIsNone(proof)
        self.assertEqual(holds, {'line': 'Shared source absence verification is pending'})
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(ask.call_args.args[3]['elements'], ['name'])

    def test_groups_partition_every_inventory_climb_and_ignore_completion(self):
        climbs = {f'c{i:02d}': _climb(f'c{i:02d}', None) for i in range(45)}
        readings = {f's{i}': _reading(f's{i}', 'SAME_CLIMB', f'c{i:02d}', 'MATCH') for i in range(45)}
        readings['dup'] = _reading('dup', 'DUPLICATE', 'c03')
        row = {'structure': {'climbs': climbs, 'readings': readings, 'inventorySha256': 'x'}}
        first, last = original.climb_group(row, 's3'), original.climb_group(row, 's44')
        self.assertEqual((first['index'], len(first['members'])), (0, original.GROUP_SIZE))
        self.assertEqual((last['index'], last['members']), (2, ['c40', 'c41', 'c42', 'c43', 'c44']))
        self.assertEqual(first['subjects']['c03'], ['s3'], 'a duplicate reading is not the climb\'s own subject')
        self.assertIsNone(original.climb_group(row, 'dup'))
        self.assertIsNone(original.climb_group(row, 'unknown'))

    def test_only_two_agreeing_absences_settle_a_climb(self):
        own = {'p1', 'p2'}
        entries = lambda **s: assessment.shared_entries({'assessments': _answer('c1', 'p1', **s)})
        absent = entries(photograph='ABSENT')
        self.assertEqual(assessment.slice_outcome(absent, absent, 'c1', 'photograph', own), 'absent')
        self.assertEqual(assessment.slice_outcome(None, None, 'c1', 'photograph', own), 'waiting')
        self.assertEqual(assessment.slice_outcome(absent, None, 'c1', 'photograph', own), 'waiting')
        self.assertEqual(assessment.slice_outcome(absent, entries(photograph='UNRESOLVED'), 'c1', 'photograph', own), 'fallback')
        self.assertEqual(assessment.slice_outcome(absent, entries(photograph='PRESENT'), 'c1', 'photograph', own), 'present')
        self.assertEqual(assessment.slice_outcome(entries(photograph='PRESENT'), None, 'c1', 'photograph', own), 'present')
        self.assertEqual(assessment.slice_outcome(entries(photograph='UNRESOLVED'), None, 'c1', 'photograph', own), 'fallback')
        self.assertEqual(assessment.slice_outcome(absent, absent, 'c2', 'photograph', own), 'fallback', 'no answer for the climb')
        foreign = assessment.shared_entries({'assessments': _answer('c1', 'p9', photograph='PRESENT')})
        self.assertEqual(assessment.slice_outcome(foreign, None, 'c1', 'photograph', own), 'fallback',
                         'a neighbour\'s picture is never credited to this climb')
        vague = assessment.shared_entries({'assessments': [{**_answer('c1', 'p1', photograph='PRESENT')[0], 'where': ' '}]})
        self.assertEqual(assessment.slice_outcome(vague, None, 'c1', 'photograph', own), 'fallback')

    def test_every_listed_climb_and_element_is_answered_once(self):
        data = {'climbs': [{'id': 'c1'}, {'id': 'c2'}], 'elements': ['photograph', 'line']}
        full = [*_answer('c1', 'p', photograph='ABSENT', line='ABSENT'), *_answer('c2', 'p', photograph='ABSENT', line='ABSENT')]
        self.assertTrue(assessment.shared_complete(data, full))
        self.assertFalse(assessment.shared_complete(data, full[:3]))
        self.assertFalse(assessment.shared_complete(data, [*full[:3], full[0]]))
        self.assertIsNone(assessment.shared_entries({'assessments': [*full, full[0]]}), 'a duplicate answer is malformed')


class SharedPhotoOmissionTests(ClimbInventoryTests):
    def test_present_line_binds_recovery_to_its_own_requirement_on_either_reading(self):
        from rockingest_engine import climb_requirements as requirements
        from rockingest_engine.db import add_unit
        f = self.fixture()
        with connect() as db, db.transaction(force_rollback=True):
            key = 'shared-photo-' + uid()
            data = {'climbSubjects': {'c1': [f['subject']]}}
            assess = add_unit(db, f['version'], 'climb_assess', key, data)
            verify = add_unit(db, f['version'], 'climb_verify_absence', key, data)
            recovery = add_unit(db, f['version'], 'review_interpretation', 'recover-' + key, {})
            def requirement(climb, element):
                return requirements.require(db, f['version'], climb, 'omission:' + element,
                                            {'climbId': climb}, work_ids=[assess])
            line = requirement('c1', 'line')
            photo = requirement('c1', 'photograph')
            neighbour = requirement('c2', 'line')
            result = {'assessments': _answer('c1', f['page'], line='PRESENT', photograph='ABSENT')}
            for unit_id in (verify, assess, verify):
                unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
                with patch.object(assessment, 'recover_missing', return_value=[recovery]) as recover:
                    assessment.recover_shared(db, unit, result)
                self.assertEqual(recover.call_args.kwargs['shared_omission'],
                                 {'assessmentId': assess, 'climbId': 'c1', 'kinds': ['omission:line']})
                row = db.execute('SELECT state,receipt,work_ids FROM climb_requirements WHERE id=%s',
                                 (line['id'],)).fetchone()
                self.assertEqual((row['state'], row['receipt']), ('pending', None))
                self.assertCountEqual(map(str, row['work_ids']), [assess, recovery])
            for other in (photo, neighbour):
                ids = db.execute('SELECT work_ids FROM climb_requirements WHERE id=%s', (other['id'],)).fetchone()
                self.assertEqual(list(map(str, ids['work_ids'])), [assess])

    def adopted_climb(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        self.relation({**f, 'subject': f['rock'], 'subject_kind': 'boulder'}, sector)
        self.pending_fact(f, 'source_name', 'A reading still under native review')
        picture = io.BytesIO()
        Image.new('RGB', (40, 40), (90, 90, 90)).save(picture, 'PNG')
        with connect() as db:
            db.execute('UPDATE pages SET image_blob=%s WHERE id=%s', (blobs.put(picture.getvalue()), f['page']))
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=false WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
        self.adopt_single_sector(f, [
            {'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'sector'},
            {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'boulder'}])
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
            inventory.change(db, f['source'], 'synthetic-opt-in', apply=True)
        self.complete(job, owner)
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.READ)).fetchone()
            inventory.commit(db, read, {'climbs': [_climb('c1', f['rock'])], 'summary': 'One problem',
                                        'readings': [_reading(f['subject'], 'SAME_CLIMB', 'c1', 'MATCH')], 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], inventory.VERIFY)).fetchone()
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
        self.complete(job, owner)
        with connect() as db:
            self.receive_pending_partial(db, f['version'], owner)
        return f, owner, job

    def questions(self, f, policy, job=None):
        """Unanswered questions; with a job, only those its current requirements owe."""
        from rockingest_engine import climb_requirements as requirements
        with connect() as db:
            owed = '' if job is None else f''' AND id IN (SELECT unnest(r.work_ids) FROM climb_work w
                JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={requirements.current_generation_sql()}
                JOIN climb_requirements r ON r.id=d.requirement_id WHERE w.id='{job}')'''
            return db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'
                AND input->>'questionPolicy'=%s AND receipt IS NULL"""+owed+" ORDER BY ordinal", (f['version'], policy)).fetchall()

    def test_one_group_question_settles_photograph_and_line_for_its_climbs(self):
        f, owner, job = self.adopted_climb()
        shared = self.questions(f, original.SHARED_PHOTO_POLICY)
        self.assertEqual(len(shared), 1)
        self.assertEqual([c['id'] for c in shared[0]['input']['climbs']], ['c1'])
        self.assertEqual(shared[0]['input']['elements'], ['photograph', 'line'])
        self.assertFalse([u for u in self.questions(f, original.POLICY, job) if u['input']['elements'][0] in ('photograph', 'line')],
                         'no per-climb photograph or line question is owed')
        answer = {'assessments': _answer('c1', f['page'], photograph='ABSENT', line='ABSENT')}
        with connect() as db:
            assessment.commit(db, shared[0], answer)
            check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                               (f['version'], shared[0]['input_key'])).fetchone()
            self.assertIsNotNone(check)
            assessment.commit(db, check, answer)
            for unit in self.questions(f, original.POLICY):
                proposal = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, proposal)
                other = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, other, proposal)
        state = self.complete(job, owner)
        with connect() as db:
            rows = db.execute('SELECT * FROM climb_outbox WHERE assembly_id=%s', (state['assembly_id'],)).fetchall()
            self.assertEqual(len(rows), 1, state['blocker'])
            omissions = {o['element']: o for o in rows[0]['payload']['records'][0]['fields']['climb']['omissions']}
            self.assertEqual(omissions['photograph']['assessmentId'], str(check['id']))
            self.assertEqual(omissions['line']['assessmentId'], str(check['id']))

    def test_an_unclear_check_asks_the_climbs_own_question_instead(self):
        f, owner, job = self.adopted_climb()
        shared = self.questions(f, original.SHARED_PHOTO_POLICY)[0]
        with connect() as db:
            assessment.commit(db, shared, {'assessments': _answer('c1', f['page'], photograph='ABSENT', line='ABSENT')})
            check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                               (f['version'], shared['input_key'])).fetchone()
            assessment.commit(db, check, {'assessments': _answer('c1', f['page'], photograph='UNRESOLVED', line='ABSENT')})
        state = self.complete(job, owner)
        own = [u['input']['elements'][0] for u in self.questions(f, original.POLICY, job)]
        self.assertIn('photograph', own, state['blocker'])
        self.assertNotIn('line', own, 'a line the group settled is not asked again')
        with connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s', (f['version'],)).fetchone())
            for unit in self.questions(f, original.POLICY):
                proposal = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, proposal)
                other = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, other, proposal)
        state = self.complete(job, owner)
        with connect() as db:
            rows = db.execute('SELECT * FROM climb_outbox WHERE assembly_id=%s', (state['assembly_id'],)).fetchall()
            self.assertEqual(len(rows), 1, 'the unanswered group requirement no longer holds the climb: %s' % state['blocker'])
            omissions = {o['element']: o for o in rows[0]['payload']['records'][0]['fields']['climb']['omissions']}
            self.assertNotEqual(omissions['photograph']['assessmentId'], str(check['id']), 'its own question settled it')
            self.assertEqual(omissions['line']['assessmentId'], str(check['id']))


def load_tests(loader, tests, pattern):
    """Only this module's own tests; the inherited outline and delivery suites run in their modules."""
    suite = unittest.TestSuite()
    for case in (ClimbInventoryRulesTests, ClimbInventoryRepeatTests, ClimbInventoryTests, ClimbInventoryCorrectionTests, RequirementWorkIdTests,
                 ClimbInventoryRockRulesTests, ClimbInventoryRockTests, SharedPhotoRulesTests, SharedPhotoOmissionTests,
                 ClimbInventoryMismatchRulesTests):
        for name in sorted(vars(case)):
            if name.startswith('test_'):
                suite.addTest(case(name))
    return suite

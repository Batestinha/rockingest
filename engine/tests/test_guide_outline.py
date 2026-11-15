"""The verified guide outline replaces container readings; isolated PostgreSQL only."""
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assembly as assembly, climb_assessment as assessment, climb_work as work
from rockingest_engine import fact_revisions, guide_outline as outline
from rockingest_engine.db import connect, uid
from psycopg.types.json import Jsonb
from test_climb_delivery import ClimbDeliveryTests


def _data(legacy):
    return {'textPages': [{'pageNumber': 1}], 'imageDocuments': [], 'legacyPlaces': legacy,
            'mapInventory': {'results': []}}


def _node(id, kind, parent, name=None, maps='ABSENT'):
    return {'id': id, 'kind': kind, 'name': name or id.title(), 'aliases': [], 'parentId': parent,
            'evidence': [{'pageNumber': 1, 'quote': (name or id) + ' printed in the guide'}],
            'whereabouts': None, 'pageNumbers': [1],
            'guideMaps': {'status': maps, 'pageNumbers': [1] if maps == 'PRESENT' else [],
                          'reason': 'The guide prints no map of this place'}}


class GuideOutlineRulesTests(unittest.TestCase):
    def test_structure_rules_reject_wrong_levels_empty_containers_and_unassigned_readings(self):
        legacy = [{'subjectId': uid(), 'kind': 'sector'}, {'subjectId': uid(), 'kind': 'boulder'}]
        good = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a')],
                'legacy': [{'subjectId': legacy[0]['subjectId'], 'disposition': 'SAME_PLACE', 'nodeId': 's', 'reason': 'x'},
                           {'subjectId': legacy[1]['subjectId'], 'disposition': 'INSIDE', 'nodeId': 's', 'reason': 'x'}],
                'summary': ''}
        self.assertEqual(outline.structural_errors(_data(legacy), good), [])
        wrong = {**good, 'nodes': [_node('r', 'REGION', None), _node('s', 'SECTOR', 'r')]}
        errors = outline.structural_errors(_data(legacy), {**wrong, 'legacy': good['legacy']})
        self.assertTrue(any('must be inside a AREA' in e for e in errors))
        empty = {**good, 'nodes': [*good['nodes'], _node('b', 'AREA', 'r')]}
        self.assertTrue(any('empty area' in e for e in outline.structural_errors(_data(legacy), empty)))
        missing = {**good, 'legacy': good['legacy'][:1]}
        self.assertTrue(any('assigned exactly once' in e for e in outline.structural_errors(_data(legacy), missing)))
        inside_sector = {**good, 'legacy': [good['legacy'][0], {**good['legacy'][1], 'subjectId': legacy[0]['subjectId']}]}
        self.assertTrue(outline.structural_errors(_data(legacy), inside_sector))
        foreign_page = {**good, 'nodes': [{**good['nodes'][0], 'evidence': [{'pageNumber': 99, 'quote': 'x'}]}, *good['nodes'][1:]]}
        self.assertTrue(any('not in this source' in e for e in outline.structural_errors(_data(legacy), foreign_page)))

    def test_overrides_place_rocks_and_climbs_without_choosing_between_competing_sectors(self):
        region, area, sector, other = uid(), uid(), uid(), uid()
        nodes = {region: {'parentSubjectId': None}, area: {'parentSubjectId': region},
                 sector: {'parentSubjectId': area}, other: {'parentSubjectId': area}}
        reading, twin, heading, rejected, rock, climb, lost = (uid() for _ in range(7))
        structure = {'nodes': nodes, 'legacy': {reading: sector, twin: sector, heading: area, rejected: None},
                     'legacyRocks': {rock: sector}}
        result = outline.parent_overrides(structure, {
            rock: {reading, heading},          # the rock the outline placed keeps its sector
            climb: {twin, heading, rejected},  # duplicate spelling and its area: the sector is more specific
            lost: {reading, other}})           # two different sectors stay unresolved
        self.assertEqual(result, {rock: sector, climb: sector})

    def test_container_map_statement_is_the_verified_outline_or_an_explicit_blocker(self):
        version = {'id': uid(), 'source_id': uid(), 'sha256': 'a' * 64}
        subject = uid()
        structure = {'nodes': {subject: {'nodeId': 's', 'guideMaps': {'status': 'ABSENT', 'pageNumbers': [], 'reason': 'No map'}}},
                     'verificationId': uid(), 'outlineSha256': 'b' * 64}
        record = {'id': 'sector-record', 'fields': {'sources': [{'sourceId': str(version['source_id']), 'subjectId': subject}], 'media': []}}
        absent = outline.container_maps(structure, record, version)
        self.assertEqual(absent['status'], 'ABSENT')
        self.assertEqual(absent['assessment']['assessmentId'], structure['verificationId'])
        structure['nodes'][subject]['guideMaps'] = {'status': 'PRESENT', 'pageNumbers': [3], 'reason': 'Map'}
        self.assertTrue(outline.container_maps(structure, record, version).startswith('container_outline_maps_pending:'))
        structure['nodes'][subject]['guideMaps'] = {'status': 'UNRESOLVED', 'pageNumbers': [], 'reason': '?'}
        self.assertTrue(outline.container_maps(structure, record, version).startswith('container_outline_maps_unresolved:'))
        self.assertIsNone(outline.container_maps(structure, {**record, 'fields': {**record['fields'], 'sources': []}}, version))


class GuideOutlineTests(ClimbDeliveryTests):
    def legacy(self, f, kind, name):
        place = {**f, 'subject': uid(), 'subject_kind': kind}
        citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': name,
                    'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
        with connect() as db:
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (place['subject'], f['source']))
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,%s,%s,'','[]',%s)",
                       (place['subject'], f['version'], kind, name, Jsonb(citation)))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)', (place['subject'], place['subject']))
            place['observation'] = fact_revisions.observation_id(db, f['source'], place['subject'], 'name')
        self.add_fact(place, 'name', name)
        return place

    def relation(self, child, parent):
        self.add_fact(child, 'subject_relation', {'schemaVersion': 1, 'contract': 'source.subject-relation.v1',
                                                  'relation': 'parent', 'targetSourceSubjectId': parent['subject']})

    def complete(self, job, owner):
        with connect() as db:
            generation = db.execute('SELECT generation FROM climb_work WHERE id=%s', (job,)).fetchone()['generation']
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s', (job,))
        with patch.object(assembly, 'snapshot', return_value=owner):
            work.complete(str(job), generation)
        with connect() as db:
            return db.execute('SELECT * FROM climb_work WHERE id=%s', (job,)).fetchone()

    def test_verified_outline_replaces_competing_container_readings_and_seals_one_climb(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        rock = {**f, 'subject': f['rock'], 'subject_kind': 'boulder'}
        sector = self.legacy(f, 'sector', 'Praia do Exemplo')
        twin = self.legacy(f, 'sector', 'Praia Exemplo')
        heading = self.legacy(f, 'area', 'Cabo Exemplo')
        self.relation(rock, sector); self.relation(rock, heading); self.relation(twin, heading)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s,auto_publish=true WHERE id=%s',
                       (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        state = self.complete(job, owner)
        self.assertEqual(state['blocker'], ['guide_outline_pending'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_assemblies WHERE subject_id=%s', (f['subject'],)).fetchone()['n'], 0)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            listed = {p['subjectId'] for p in read['input']['outlineInput']['legacyPlaces']}
            self.assertEqual(listed, {sector['subject'], twin['subject'], heading['subject'], f['rock']})
            # The climb's current requirements make the outline units dispatchable.
            self.assertTrue(db.execute(f"SELECT {work.preparation_sql('u')} ok FROM units u WHERE u.id=%s", (read['id'],)).fetchone()['ok'])
            proposal = {'nodes': [_node('region', 'REGION', None, 'Cabo Exemplo'), _node('area', 'AREA', 'region', 'Praia Grande Exemplo'),
                                  _node('sector', 'SECTOR', 'area', 'Praia do Exemplo')],
                        'legacy': [{'subjectId': sector['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'same sector'},
                                   {'subjectId': twin['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'sector', 'reason': 'other spelling'},
                                   {'subjectId': heading['subject'], 'disposition': 'SAME_PLACE', 'nodeId': 'region',
                                    'reason': 'the guide title, read as an area'},
                                   {'subjectId': f['rock'], 'disposition': 'INSIDE', 'nodeId': 'sector', 'reason': 'numbered boulder'}],
                        'summary': 'One region, one area, one sector'}
            outline.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(read['id']))).fetchone()
            self.assertIsNotNone(verify)
            outline.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Checked', 'provider': {}})
            adopted = outline.adopted(db, f['version'])
            self.assertEqual(str(adopted['verify_unit_id']), str(verify['id']))
            nodes = adopted['structure']['nodes']
            self.assertEqual(sorted(n['kind'] for n in nodes.values()), ['AREA', 'REGION', 'SECTOR'])
            # Outline facts are approved system derivations, not human approvals.
            unapproved = db.execute('''SELECT count(*) n FROM facts f WHERE f.version_id=%s AND f.recipe=%s
                AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)''', (f['version'], outline.POLICY)).fetchone()['n']
            self.assertEqual(unapproved, 0)
        state = self.complete(job, owner)
        with connect() as db:
            units = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'", (f['version'],)).fetchall()
            self.assertTrue(units, state['blocker'])
            for unit in units:
                proposal = {'assessments': [{'element': unit['input']['elements'][0], 'status': 'ABSENT',
                    'reason': 'Isolated synthetic original omits this element', 'pageIds': [f['page']]}]}
                assessment.commit(db, unit, proposal)
                check = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                                   (f['version'], unit['input_key'])).fetchone()
                assessment.commit(db, check, proposal)
        state = self.complete(job, owner)
        with connect() as db:
            rows = db.execute('SELECT * FROM climb_outbox WHERE version_id=%s', (f['version'],)).fetchall()
            self.assertEqual(len(rows), 1, state['blocker'])
            payload = rows[0]['payload']
            records = {r['fields']['kind']: r for r in payload['records']}
            self.assertEqual(sorted(records), ['AREA', 'BOULDER', 'PROBLEM', 'REGION', 'SECTOR'])
            self.assertEqual(records['SECTOR']['fields']['name'], 'Praia do Exemplo')
            self.assertEqual(records['SECTOR']['fields']['parentId'], records['AREA']['id'])
            self.assertEqual(records['AREA']['fields']['parentId'], records['REGION']['id'])
            self.assertEqual(records['BOULDER']['fields']['parentId'], records['SECTOR']['id'])
            for kind in ('SECTOR', 'AREA', 'REGION'):
                maps = records[kind]['fields']['container']['guideMaps']
                self.assertEqual(maps['status'], 'ABSENT')
                self.assertEqual(maps['assessment']['assessmentId'], str(verify['id']))
                self.assertIn(str(verify['id']), payload['assembly']['assessmentIds'])
            # Neither competing legacy container reading was delivered.
            names = {r['fields']['name'] for r in payload['records']}
            self.assertNotIn('Praia Exemplo', names)
            before = db.execute('SELECT count(*) n FROM units').fetchone()['n']
            db.commit(); db.execute('SET TRANSACTION READ ONLY')
            with patch.object(assembly, 'snapshot', return_value=owner):
                proof = assembly.proof(db, {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                                            'idempotencyKey': str(rows[0]['id']), 'payloadSha256': rows[0]['payload_sha256']})
            self.assertEqual(proof['payloadSha256'], rows[0]['payload_sha256'])
            self.assertEqual(db.execute('SELECT count(*) n FROM units').fetchone()['n'], before)

    def test_rejected_or_invalid_outline_is_corrected_not_adopted(self):
        f = self.fixture()
        _, _, owner, _ = self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,structure_policy=%s WHERE id=%s', (work.POLICY, outline.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
        self.complete(job, owner)
        with connect() as db:
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.READ)).fetchone()
            legacy = [{'subjectId': p['subjectId'], 'disposition': 'INSIDE', 'nodeId': 's', 'reason': 'rock'}
                      for p in read['input']['outlineInput']['legacyPlaces']]
            invalid = {'nodes': [_node('r', 'REGION', None), _node('s', 'SECTOR', 'r')], 'legacy': legacy, 'summary': ''}
            outline.commit(db, read, {**invalid, 'provider': {}})
            self.assertIsNone(db.execute('SELECT 1 FROM units WHERE version_id=%s AND kind=%s', (f['version'], outline.VERIFY)).fetchone(),
                              'A proposal failing deterministic rules is not sent for review')
            second = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                                (f['version'], outline.READ, '%:1')).fetchone()
            self.assertTrue(any('must be inside a AREA' in x['problem'] for x in second['input']['findings']))
            valid = {'nodes': [_node('r', 'REGION', None), _node('a', 'AREA', 'r'), _node('s', 'SECTOR', 'a')], 'legacy': legacy, 'summary': ''}
            outline.commit(db, second, {**valid, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                                (f['version'], outline.VERIFY, str(second['id']))).fetchone()
            finding = {'target': 'node:a', 'problem': 'The guide names this area differently', 'correction': 'Use the printed name'}
            outline.commit(db, verify, {'verified': False, 'findings': [finding], 'summary': 'Rejected', 'provider': {}})
            self.assertIsNone(outline.adopted(db, f['version']))
            third = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input_key LIKE %s',
                               (f['version'], outline.READ, '%:2')).fetchone()
            self.assertEqual(third['input']['findings'], [finding])
            self.assertEqual(third['input']['previous']['nodes'][1]['id'], 'a')

    def test_opt_in_is_read_only_until_applied_and_authors_nothing(self):
        f = self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY, f['source']))
            work.discover(db, f['version'])
            before = db.execute('SELECT generation FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['generation']
            counts = lambda: [db.execute(f'SELECT count(*) n FROM {t}').fetchone()['n'] for t in ('facts', 'decisions', 'units')]
            facts = counts()
            proposal = outline.change(db, f['source'], f['version'], uid())
            self.assertFalse(proposal['applied'])
            self.assertIsNone(db.execute('SELECT structure_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()['structure_policy'])
            applied = outline.change(db, f['source'], f['version'], uid(), apply=True)
            self.assertTrue(applied['applied'])
            self.assertEqual(db.execute('SELECT structure_policy FROM sources WHERE id=%s', (f['source'],)).fetchone()['structure_policy'], outline.POLICY)
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['generation'], before + 1)
            self.assertEqual(counts(), facts)


if __name__ == '__main__':
    unittest.main()

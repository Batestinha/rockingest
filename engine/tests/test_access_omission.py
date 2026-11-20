"""A sector whose source states no approach: asked of the originals, verified, delivered only behind its gate."""
import json
import unittest
from unittest.mock import patch

from rockingest_engine import access_omission as omission
from rockingest_engine.climb_preparation import access_gate

ENTRY = {'element': 'approach', 'reason': 'Pages 12 and 13 give the beach parking and the boulders; no walk.',
         'sourceDocumentId': 'v', 'sourceSha256': 's', 'assessmentId': '6d6ad3c8-1b0f-5c8e-9a51-1d2a3b4c5d6e',
         'evidenceSha256': 'e'}
STRUCTURE = {'nodes': {'adraga': {'kind': 'SECTOR', 'name': 'Praia Adraga', 'parentSubjectId': 'area'},
                       'area': {'kind': 'AREA', 'name': 'Praia da Adraga', 'parentSubjectId': None}},
             'legacy': {}, 'legacyRocks': {}}


def candidate(missing=('approach', 'parking_connection', 'sector_border'), approaches=(), parkings=('parking-1',)):
    sector = {'id': 'sector-1', 'evidenceIds': ['rev-2', 'rev-1'],
              'fields': {'kind': 'SECTOR', 'name': 'Praia Adraga', 'sources': [{'sourceId': 'src', 'subjectId': 'adraga'}]}}
    return {'id': 'climb-1', 'errors': [], 'records': [{'id': 'climb-1', 'fields': {'kind': 'PROBLEM'}}, sector],
            'access': {'sectorId': 'sector-1', 'complete': False, 'parkingIds': list(parkings),
                       'approachIds': list(approaches), 'missing': list(missing)}}


class OnlyAKnownFieldIsEverSent(unittest.TestCase):
    def test_the_field_must_sit_beside_a_sector_s_container(self):
        fields = {'type': 'object', 'properties': {'container': {}, 'approachNotStated': {'type': 'object'}}}
        self.assertTrue(omission._record_fields_know({'definitions': {'RecordFields': fields}}))
        self.assertFalse(omission._record_fields_know({'properties': {'approachNotStated': {}}}), 'not a record')
        self.assertFalse(omission._record_fields_know({'properties': {'container': {}}}), 'a 2.4.3 record')

    def test_this_build_s_2_4_4_contract_knows_it_so_only_the_switch_holds_it(self):
        omission.contract_accepts.cache_clear()
        try:
            self.assertTrue(omission.contract_accepts(), 'the 2.4.4 schema copy declares approachNotStated')
        finally:
            omission.contract_accepts.cache_clear()

    def test_the_switch_is_read_by_its_own_indexed_resource(self):
        seen = []

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))

                class R:
                    def fetchone(self):
                        return None
                return R()
        self.assertFalse(omission.switched_on(Db()))
        sql, params = seen[0]
        self.assertIn('resource_id=%s AND action=%s', sql)
        self.assertEqual(params, (omission.SWITCH_RESOURCE, omission.SWITCH))
        with patch.object(omission, 'contract_accepts', return_value=True), \
                patch('rockingest_engine.db.audit') as audit:
            omission.switch(Db(), True, 'e7', 'request-1')
        self.assertEqual(audit.call_args.args[2:4], (omission.SWITCH, omission.SWITCH_RESOURCE))
        self.assertEqual(audit.call_args.args[4], {'enabled': True, 'by': 'e7', 'requestId': 'request-1'})

    def test_the_switch_cannot_be_turned_on_for_a_contract_that_rejects_the_field(self):
        with patch.object(omission, 'contract_accepts', return_value=False), \
                patch('rockingest_engine.db.audit') as audit:
            with self.assertRaises(ValueError):
                omission.switch(object(), True, 'e7', 'request')
            audit.assert_not_called()

    def test_off_by_default_and_the_latest_row_decides(self):
        class Db:
            def __init__(self, row):
                self.row = row

            def execute(self, sql, params=None):
                row = self.row

                class R:
                    def fetchone(self):
                        return row
                return R()
        self.assertFalse(omission.switched_on(Db(None)))
        self.assertTrue(omission.switched_on(Db({'details': {'enabled': True}})))
        self.assertFalse(omission.switched_on(Db({'details': {'enabled': False}})))


class OwedOnlyForAParkedSectorWithNoWalk(unittest.TestCase):
    def test_a_sector_with_its_parking_and_no_approach_is_asked(self):
        found = omission.owed(candidate(), STRUCTURE)
        self.assertEqual((found[0]['id'], found[1]), ('sector-1', 'adraga'))

    def test_a_parking_the_source_does_not_give_stays_held(self):
        self.assertIsNone(omission.owed(candidate(missing=('parking', 'approach', 'parking_connection')), STRUCTURE))
        held = candidate(missing=('parking', 'approach', 'parking_connection'), parkings=())
        access_gate(held)
        self.assertEqual(held['errors'], ['sector_access_incomplete:approach,parking,parking_connection:sector-1'])

    def test_a_sector_with_an_approach_is_never_asked(self):
        self.assertIsNone(omission.owed(candidate(missing=('parking_connection',), approaches=('a-1',)), STRUCTURE))
        self.assertIsNone(omission.owed(candidate(missing=()), STRUCTURE))

    def test_a_sector_outside_the_outline_is_never_asked(self):
        self.assertIsNone(omission.owed(candidate(), {'nodes': {}, 'legacy': {}}))
        self.assertIsNone(omission.owed(candidate(), None))


class AVerifiedVerdictCompletesOnlyTheApproach(unittest.TestCase):
    def settle(self, work, *, enabled, settled=True, entry=ENTRY):
        notes = []
        with patch.object(omission, 'reading_settled', return_value=settled), \
                patch.object(omission, 'delivery_enabled', return_value=enabled), \
                patch.object(omission, 'noted', side_effect=lambda db, v, s, n, e, delivered: notes.append(delivered)), \
                patch('rockingest_engine.sector_access.enabled', return_value=True), \
                patch('rockingest_engine.climb_omission_evidence.shared_approach', return_value={'elements': ['approach']}), \
                patch('rockingest_engine.climb_assessment.ask', return_value=entry) as ask:
            result = omission.settle(object(), {'id': 'v', 'capture_closed': True}, work, STRUCTURE)
        return result, notes, ask

    def test_dark_the_verdict_is_recorded_and_the_climb_stays_held(self):
        work = candidate()
        result, notes, _ask = self.settle(work, enabled=False)
        self.assertIsNone(result)
        self.assertEqual(notes, [False])
        self.assertNotIn('approachNotStated', work['records'][1]['fields'])
        access_gate(work)
        # Without an outline there is no border to arrive at (access_gate): the approach holds it.
        self.assertEqual(work['errors'], ['sector_access_incomplete:approach,parking_connection:sector-1'])

    def test_enabled_the_sector_states_it_and_its_climbs_leave(self):
        work = candidate()
        result, notes, _ask = self.settle(work, enabled=True)
        self.assertEqual(result, ENTRY)
        self.assertEqual(notes, [True])
        self.assertEqual(work['records'][1]['fields']['approachNotStated'], {'evidenceIds': ['rev-1', 'rev-2']})
        self.assertEqual((work['access']['missing'], work['access']['complete']), ([], True))
        self.assertEqual(work['accessOmissions'], [ENTRY], 'its assessment is delivered with the climb')
        access_gate(work)
        self.assertEqual(work['errors'], [])

    def test_a_pending_or_unverified_question_changes_nothing(self):
        work = candidate()
        result, notes, _ask = self.settle(work, enabled=True, entry=None)
        self.assertIsNone(result)
        self.assertEqual(notes, [])
        self.assertEqual(work['access']['missing'], ['approach', 'parking_connection', 'sector_border'])

    def test_the_sector_s_own_reading_comes_first(self):
        work = candidate()
        result, _notes, ask = self.settle(work, enabled=True, settled=False)
        self.assertIsNone(result)
        ask.assert_not_called()

    def test_a_question_too_large_to_ask_holds_the_climb_visibly(self):
        work = candidate()
        with patch.object(omission, 'reading_settled', return_value=True), \
                patch('rockingest_engine.sector_access.enabled', return_value=True), \
                patch('rockingest_engine.climb_omission_evidence.shared_approach',
                      side_effect=ValueError('climb_shared_location_bound')):
            self.assertIsNone(omission.settle(object(), {'id': 'v', 'capture_closed': True}, work, STRUCTURE))
        self.assertEqual(work['errors'], ['sector_approach_question_bound:sector-1'])

    def test_a_verdict_without_evidence_to_cite_is_not_sent(self):
        work = candidate()
        work['records'][1]['evidenceIds'] = []
        self.assertFalse(omission.cleared(work, work['records'][1], ENTRY))
        self.assertNotIn('approachNotStated', work['records'][1]['fields'])
        self.assertEqual(work['access']['missing'], ['approach', 'parking_connection', 'sector_border'])


class TheQuestionIsTheSectorsAccess(unittest.TestCase):
    def test_a_shared_approach_question_has_its_own_scope(self):
        from rockingest_engine import climb_omission_evidence as original
        self.assertIn('walk to this sector', original.SHARED_SCOPES['approach'])
        self.assertIs(original.SHARED_SCOPES['location'], original.SHARED_LOCATION_SCOPE)

    def test_every_page_keeps_its_image_since_a_photo_or_topo_can_draw_the_walk(self):
        # Praia Adraga (Cabo da Roca, 2026-11-20): its 13 pictures went text only, so the answer was UNRESOLVED.
        from rockingest_engine import climb_omission_evidence as original

        class Rows(list):
            def fetchall(self):
                return list(self)

        class Db:
            def execute(self, sql, params=None):
                if 'DISTINCT f.page_id' in sql:
                    return Rows([{'page_id': 'p1'}, {'page_id': 'p2'}])
                return Rows([{'id': 'p1', 'number': 1, 'sha256': 's1', 'image_blob': 'photo-blob', 'text': '', 'title': 'Bloco', 'url': None},
                             {'id': 'p2', 'number': 2, 'sha256': 's2', 'image_blob': 'map-blob', 'text': '', 'title': 'Mapa', 'url': None}])
        with patch.object(original, 'sector_members', return_value={'adraga'}), \
                patch('rockingest_engine.sector_access.shared_places', return_value=None), \
                patch('rockingest_engine.original_signals.annotate', side_effect=lambda db, version, pages: pages):
            question = original.shared_approach(Db(), {'id': 'v'}, STRUCTURE, {'id': 'sector-1', 'fields': {'name': 'Praia Adraga'}}, 'adraga')
        self.assertEqual([p['image_blob'] for p in question['pages']], ['photo-blob', 'map-blob'])
        self.assertFalse(any(p.get('imageOmitted') for p in question['pages']))
        self.assertNotIn('imageOmitted', json.dumps(original.manifest(question['pages'])), 'a new question, not the text-only one')

    def test_present_recovers_the_access_readings_not_the_grades(self):
        from rockingest_engine.climb_omission_evidence import recovery_targets
        graph = {'claims': [{'id': 'c1', 'field': 'access'}, {'id': 'c2', 'field': 'grade'},
                            {'id': 'c3', 'field': 'approach_route'}], 'features': []}
        published = {'claim:c1', 'claim:c2', 'claim:c3', 'entity:e1'}
        self.assertEqual(recovery_targets(graph, ['approach'], published), ['claim:c1', 'claim:c3', 'entity:e1'])

    def test_a_sector_with_no_parent_area_shares_nothing_and_never_fails_the_pass(self):
        from rockingest_engine import sector_access
        lone = {'nodes': {'lone': {'kind': 'SECTOR', 'name': 'Lone', 'parentSubjectId': None}}, 'legacy': {}, 'legacyRocks': {}}
        self.assertEqual(sector_access.shared_lines(object(), {'id': 'v'}, lone, {'subject': 'lone'}, {'lone'},
                                                    {'size': 0, 'seen': set()}), ([], {}))


if __name__ == '__main__':
    unittest.main()

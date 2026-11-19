"""Deterministic facility assembly on synthetic statements: no database, no owner, no real gym data."""
import unittest
from datetime import datetime, timedelta, timezone

from rockingest_engine import facility_assembly as assembly
from rockingest_engine.db import stable_id

SOURCES = {name: stable_id('synthetic-source', name) for name in ('directory', 'operator', 'index', 'other')}


def statement(source, *, key='v1', relation='DIRECTORY', ids=(), checked='2026-11-12T10:00:00.000Z', url=None, **values):
    reading_id = stable_id('reading', source, checked)
    base = {'key': key, 'name': 'Synthetic Wall', 'relation': relation, 'subject': True,
            'ids': [{'source': s, 'id': i, 'strong': s in ('ROCK_CLIMBING_PORTUGAL', 'OSM', 'BOARD_DIRECTORY')} for s, i in ids],
            'website': None, 'address': None, 'position': None, 'status': 'UNKNOWN', 'plannedDate': None,
            'access': 'UNKNOWN', 'accessNote': '', 'openingHours': None,
            'capabilities': {'bouldering': None, 'lead': None, 'topRope': None, 'autoBelay': None}, 'boards': [],
            'pages': {'name': [1]}, 'sourceId': SOURCES[source], 'readingId': reading_id,
            'versionId': stable_id('version', source, checked), 'sha256': 'a' * 64,
            'verifyUnitId': stable_id('verify', source, checked), 'times': {1: checked},
            'urls': {1: url or f'https://{source}.example/'}, 'checkedAt': checked}
    for field, value in values.items():
        if field == 'capabilities':
            base['capabilities'] = {**base['capabilities'], **value}
        else:
            base[field] = value
        if field in ('website', 'address', 'position', 'status', 'access', 'openingHours', 'capabilities', 'boards'):
            base['pages'][field] = [1]
    return base


POINT = {'point': [-9.1, 38.5], 'uncertaintyMetres': 30, 'linkId': 'L1'}
RCP = ('ROCK_CLIMBING_PORTUGAL', 'synthetic-wall')
HOST = ('OPERATOR', 'synthetic-wall.example')


class MergeTests(unittest.TestCase):
    def test_listing_slugs_join_sources_and_a_host_joins_the_operator_site(self):
        directory = statement('directory', ids=[RCP, HOST], position=POINT)
        index = statement('index', ids=[RCP])
        operator = statement('operator', relation='OPERATOR', ids=[HOST])
        unrelated = statement('other', ids=[('ROCK_CLIMBING_PORTUGAL', 'another-wall')])
        components, banned = assembly.merge([directory, index, operator, unrelated])
        self.assertEqual(banned, set())
        self.assertEqual(sorted(len(c) for c in components), [1, 3])

    def test_a_host_shared_by_two_listed_venues_identifies_neither(self):
        first = statement('directory', ids=[RCP, HOST])
        second = statement('index', ids=[('ROCK_CLIMBING_PORTUGAL', 'second-wall'), HOST])
        operator = statement('operator', relation='OPERATOR', ids=[HOST])
        components, banned = assembly.merge([first, second, operator])
        self.assertEqual(banned, {assembly.alias(*HOST)})
        self.assertEqual(len(components), 3)
        lone = next(c for c in components if c[0]['sourceId'] == SOURCES['operator'])
        _, _, blocker = assembly.identify(lone, banned, assembly.owner_index({}), {}, set())
        self.assertEqual(blocker['code'], 'facility_identity_ambiguous')

    def test_pages_sharing_only_an_operator_host_stay_apart_unless_the_owner_names_one_venue(self):
        first = statement('operator', relation='OPERATOR', ids=[HOST])
        second = statement('other', relation='OPERATOR', ids=[HOST])
        components, banned = assembly.merge([first, second])
        self.assertEqual((len(components), banned), (2, set()))
        components, _ = assembly.merge([first, second], {assembly.alias(*HOST): 'owner-venue'})
        self.assertEqual(len(components), 1)

    def test_a_page_bridging_two_listed_venues_through_weak_identities_joins_neither(self):
        social = ('OPERATOR', 'instagram:synthetic.wall')
        first = statement('directory', ids=[RCP, HOST])
        second = statement('index', ids=[('ROCK_CLIMBING_PORTUGAL', 'second-wall'), social])
        bridge = statement('operator', relation='OPERATOR', ids=[HOST, social])
        components, banned = assembly.merge([first, second, bridge])
        self.assertEqual(banned, {assembly.alias(*HOST), assembly.alias(*social)})
        self.assertEqual(len(components), 3)

    def test_aliases_one_owner_venue_holds_link_their_statements(self):
        # People merged two listed venues in Rockdev: the surviving venue holds both listings.
        first = statement('directory', ids=[RCP])
        second = statement('index', ids=[('ROCK_CLIMBING_PORTUGAL', 'second-wall')])
        venues = {assembly.alias(*RCP): 'seed-venue', assembly.alias('ROCK_CLIMBING_PORTUGAL', 'second-wall'): 'seed-venue'}
        components, banned = assembly.merge([first, second], venues)
        self.assertEqual((len(components), banned), (1, set()))

    def test_the_owner_alias_encoding_matches_encode_uri_component(self):
        self.assertEqual(assembly.alias('BOARD_DIRECTORY', 'cruxcoach:Synthetic Gym:Tension'),
                         'facility:BOARD_DIRECTORY:cruxcoach%3ASynthetic%20Gym%3ATension')
        self.assertEqual(assembly.alias('OSM', 'node/1'), 'facility:OSM:node%2F1')


class IdentityTests(unittest.TestCase):
    def owner(self, aliases_by_record, heads=()):
        return assembly.owner_index({'facilities': [{'id': r, 'aliases': a} for r, a in aliases_by_record.items()],
                                     'heads': list(heads)})

    def test_a_new_venue_needs_a_strong_identity(self):
        listed = [statement('directory', ids=[RCP, HOST])]
        facility_id, record_id, blocker = assembly.identify(listed, set(), self.owner({}), {}, set())
        self.assertIsNone(blocker)
        self.assertEqual(facility_id, stable_id('rocksuite-facility', assembly.alias(*RCP)))
        self.assertEqual(record_id, facility_id)
        weak = [statement('operator', relation='OPERATOR', ids=[HOST])]
        self.assertEqual(assembly.identify(weak, set(), self.owner({}), {}, set())[2]['code'], 'facility_identity_weak')

    def test_an_owner_venue_is_found_by_any_alias_and_two_are_a_conflict(self):
        weak = [statement('operator', relation='OPERATOR', ids=[HOST])]
        owner = self.owner({'seed-venue': [assembly.alias(*HOST)]})
        facility_id, record_id, blocker = assembly.identify(weak, set(), owner, {}, set())
        self.assertEqual((record_id, blocker), ('seed-venue', None))
        both = [statement('directory', ids=[RCP, HOST])]
        owner = self.owner({'seed-venue': [assembly.alias(*HOST)], 'other-venue': [assembly.alias(*RCP)]})
        self.assertEqual(assembly.identify(both, set(), owner, {}, set())[2]['code'], 'facility_identity_conflict')

    def test_a_gym_people_created_in_rockdev_is_never_updated(self):
        listed = [statement('directory', ids=[RCP])]
        index = assembly.owner_index({'facilities': [{'id': 'person-gym', 'aliases': [assembly.alias(*RCP)], 'createdByHuman': True}],
                                      'heads': []})
        facility_id, record_id, blocker = assembly.identify(listed, set(), index, {}, set())
        self.assertEqual((record_id, blocker['code']), ('person-gym', 'facility_person_owned'))
        self.assertIsNotNone(facility_id)

    def test_a_venue_keeps_the_facility_id_of_its_head(self):
        listed = [statement('directory', ids=[RCP])]
        head = {'facilityId': 'f-1', 'recordId': 'seed-venue', 'revision': 2, 'revisionId': 'r-2', 'operation': 'UPSERT'}
        owner = self.owner({'seed-venue': [assembly.alias(*RCP)]}, [head])
        self.assertEqual(assembly.identify(listed, set(), owner, {}, set())[:2], ('f-1', 'seed-venue'))
        self.assertEqual(assembly.identify(listed, set(), owner, {}, {'f-1'})[2]['code'], 'facility_identity_split')
        self.assertEqual(assembly.identify(listed, set(), owner, {}, set(), {'seed-venue'})[2]['code'], 'facility_identity_split')


class MergedVenueTests(unittest.TestCase):
    def test_a_venue_people_merged_keeps_its_most_established_facility(self):
        heads = [{'facilityId': 'f-b', 'recordId': 'venue', 'revision': 3, 'revisionId': 'rb', 'operation': 'UPSERT'},
                 {'facilityId': 'f-a', 'recordId': 'venue', 'revision': 3, 'revisionId': 'ra', 'operation': 'UPSERT'},
                 {'facilityId': 'f-c', 'recordId': 'venue', 'revision': 9, 'revisionId': 'rc', 'operation': 'WITHDRAW'}]
        index = assembly.owner_index({'facilities': [], 'heads': heads})
        self.assertEqual(index['byRecord']['venue']['facilityId'], 'f-a')
        self.assertEqual(index['shared'], {'venue': ['f-b']})


class BuildTests(unittest.TestCase):
    def component(self):
        directory = statement('directory', ids=[RCP, HOST], position=POINT, address='1 Example Street', website='https://synthetic-wall.example/',
                              status='OPEN', openingHours='Mon–Fri 10:00–22:00', capabilities={'bouldering': True, 'lead': True},
                              boards=['SPRAY', 'QUANTUM'], url='https://rockclimbingportugal.com/gyms/gym/synthetic-wall')
        operator = statement('operator', relation='OPERATOR', ids=[HOST], checked='2026-11-19T09:00:00.000Z',
                             status='OPEN', access='PUBLIC', accessNote='Anyone may buy a day pass.',
                             capabilities={'lead': False}, openingHours='Mon–Sun 09:00–23:00')
        return [directory, operator]

    def test_the_operator_wins_and_the_directory_fills_what_it_leaves_unknown(self):
        built, blocker = assembly.build(self.component(), set(), 'record-1', '2026-11-19T12:00:00.000Z')
        self.assertIsNone(blocker)
        content = built['content']
        facility = content['fields']['facility']
        self.assertEqual((facility['status'], facility['access'], facility['openingHours']), ('OPEN', 'PUBLIC', 'Mon–Sun 09:00–23:00'))
        self.assertEqual((facility['bouldering'], facility['lead']), (True, False))
        self.assertEqual((facility['address'], facility['boards']), ('1 Example Street', ['SPRAY', 'QUANTUM']))
        self.assertEqual(facility['verifiedAt'], '2026-11-19T09:00:00.000Z')
        self.assertEqual([r['checkedAt'] for r in facility['references']], ['2026-11-19T09:00:00.000Z', '2026-11-12T10:00:00.000Z'])
        self.assertEqual(facility['externalIds'], [{'source': 'ROCK_CLIMBING_PORTUGAL', 'id': 'synthetic-wall'},
                                                   {'source': 'OPERATOR', 'id': 'synthetic-wall.example'}])
        self.assertEqual(content['aliases'], sorted([assembly.alias(*RCP), assembly.alias(*HOST)]))
        self.assertEqual(content['fields']['spatial']['precision'], 'APPROXIMATE')
        operator, directory = (stable_id('reading', s, t) for s, t in (('operator', '2026-11-19T09:00:00.000Z'),
                                                                               ('directory', '2026-11-12T10:00:00.000Z')))
        self.assertEqual(content['factEvidence']['access'], [operator])
        self.assertEqual(content['factEvidence']['address'], [directory])
        self.assertEqual(content['fields']['spatial']['evidenceIds'], [directory])
        record = {'fields': content['fields'], 'aliases': content['aliases'], 'evidenceIds': content['evidenceIds'],
                  'factEvidence': content['factEvidence']}
        self.assertEqual(assembly.facility_errors(record, '2026-11-19T12:00:00.000Z'), [])

    def test_no_verification_without_one_reading_establishing_status_and_admission(self):
        directory, operator = self.component()
        operator['status'] = 'UNKNOWN'
        del operator['pages']['status']
        built, _ = assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z')
        facility = built['content']['fields']['facility']
        self.assertEqual((facility['status'], facility['access'], facility['verifiedAt']), ('OPEN', 'PUBLIC', None))

    def test_a_venue_without_a_map_position_is_placed_by_its_geocoded_address(self):
        from rockingest_engine.facility_reading import address_key
        directory, operator = self.component()
        directory['position'] = None
        self.assertEqual(assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z'),
                         (None, {'code': 'facility_geocode_pending'}))
        key = address_key(directory['address'])
        found = {key: {'status': 'found', 'point': [-9.2, 38.6], 'uncertainty_metres': 50.0}}
        built, _ = assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z', found)
        spatial = built['content']['fields']['spatial']
        self.assertEqual((spatial['point']['coordinates'], spatial['horizontalUncertaintyMetres'], spatial['precision']),
                         ([-9.2, 38.6], 50.0, 'APPROXIMATE'))
        self.assertEqual(spatial['evidenceIds'], [directory['readingId']])
        missing = {key: {'status': 'not_found', 'point': None, 'uncertainty_metres': None}}
        self.assertEqual(assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z', missing),
                         (None, {'code': 'facility_position_unknown'}))
        directory['address'] = None
        self.assertEqual(assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z')[1],
                         {'code': 'facility_position_unknown'})

    def test_a_map_link_beats_a_geocoded_address_whatever_the_precedence(self):
        from rockingest_engine.facility_reading import address_key
        directory, operator = self.component()
        operator['address'] = '9 Operator Road'
        found = {address_key('9 Operator Road'): {'status': 'found', 'point': [-9.3, 38.7], 'uncertainty_metres': 50.0}}
        built, _ = assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z', found)
        self.assertEqual(built['content']['fields']['spatial']['point']['coordinates'], [-9.1, 38.5])

    def test_boards_yield_to_a_higher_source_excluding_bouldering(self):
        directory, operator = self.component()
        operator['capabilities']['bouldering'] = False
        built, _ = assembly.build([directory, operator], set(), 'record-1', '2026-11-19T12:00:00.000Z')
        facility = built['content']['fields']['facility']
        self.assertEqual((facility['bouldering'], facility['boards']), (False, []))
        self.assertNotIn('boards', built['content']['factEvidence'])


class EnvelopeRulesTests(unittest.TestCase):
    def payload(self):
        built, _ = assembly.build(BuildTests.component(None), set(), 'record-1', '2026-11-19T12:00:00.000Z')
        content = built['content']
        return {'schemaVersion': 1, 'contract': assembly.CONTRACT, 'idempotencyKey': stable_id('k'), 'facilityId': stable_id('f'),
                'revision': 1, 'revisionId': stable_id('r'), 'previousRevisionId': None, 'operation': 'UPSERT',
                'assembly': {'id': stable_id('a'), 'recipe': assembly.RECIPE, 'rulesVersion': 1, 'dependencySha256': 'b' * 64,
                             'completedAt': '2026-11-19T12:00:00.000Z', 'assessmentIds': built['assessmentIds']},
                'record': {'id': 'record-1', 'revision': 1, 'fields': content['fields'], 'aliases': content['aliases'],
                           'evidenceIds': content['evidenceIds'], 'factEvidence': content['factEvidence']},
                'sources': content['sources'], 'approvals': []}

    def test_an_assembled_envelope_meets_the_facility_rules(self):
        self.assertEqual(assembly.rules_errors(self.payload()), [])
        self.assertEqual(assembly.schema_errors('rocksuite_facility_contribution_v1', self.payload()), [])

    def test_the_owner_schema_refuses_unknown_keys(self):
        payload = self.payload()
        payload['record']['fields']['facility']['plannedDate'] = '2027'
        self.assertEqual(assembly.rules_errors(payload)[0], 'facility_schema_invalid')

    def test_the_rules_the_owner_enforces_are_checked_before_sending(self):
        cases = {
            'facility_alias_not_explicit': lambda p: p['record']['aliases'].pop(),
            'facility_reference_required': lambda p: p['record']['fields']['facility'].update(references=[], verifiedAt=None),
            'facility_verification_unsupported': lambda p: p['record']['fields']['facility'].update(verifiedAt='2026-11-18T00:00:00.000Z'),
            'facility_status_evidence_required': lambda p: p['record']['factEvidence'].pop('status'),
            'facility_position_evidence_required': lambda p: p['record']['fields']['spatial'].update(evidenceIds=[]),
            'facility_external_id_format': lambda p: p['record']['fields']['facility']['externalIds'].append(
                {'source': 'OPERATOR', 'id': 'https://x.example/'}),
            'facility_revision_lineage': lambda p: p.update(revision=2),
            'facility_record_shape': lambda p: p['record']['fields'].update(description='Copied prose'),
        }
        for code, change in cases.items():
            payload = self.payload()
            change(payload)
            self.assertIn(code, assembly.rules_errors(payload), code)


class ContentReadingTests(unittest.TestCase):
    def test_a_failed_capture_or_a_rejected_reading_keeps_the_last_verified_content(self):
        def row(number, state, evidence):
            return {'id': f'r{number}', 'version_id': f'v{number}', 'state': state, 'evidence_sha256': evidence, 'recipe': 'x'}
        rows = [row(4, 'unverified', 'c'), row(3, 'no_evidence', 'n'), row(2, 'verified', 'b'), row(1, 'verified', 'b'),
                row(0, 'verified', 'a')]
        entry = assembly.runs({'s': rows})['s']
        self.assertEqual(entry['content']['id'], 'r2')
        self.assertEqual([r['id'] for r in entry['run']], ['r2', 'r1'])


class BasisTests(unittest.TestCase):
    def runs(self, checked):
        row = {'version_id': stable_id('v1'), 'checked_at': checked, 'id': stable_id('reading-v1')}
        newer = {'version_id': stable_id('v2'), 'checked_at': checked + timedelta(days=7), 'id': stable_id('reading-v2')}
        return {SOURCES['directory']: {'content': newer, 'run': [newer, row]}}

    def delivered(self):
        return {'payload': {'revisionId': 'rev-1', 'sources': [{'sourceId': SOURCES['directory'], 'sourceDocumentId': stable_id('v1'),
                                                                 'sha256': 'a' * 64}]}}

    def test_identical_captures_keep_the_delivered_basis_until_it_is_thirty_days_old(self):
        at = datetime(2026, 11, 19, 12, tzinfo=timezone.utc)
        head = {'operation': 'UPSERT', 'revisionId': 'rev-1'}
        kept = assembly.keep_basis(self.delivered(), head, {SOURCES['directory']}, self.runs(at - timedelta(days=10)), at)
        self.assertEqual(str(kept[SOURCES['directory']]['version_id']), stable_id('v1'))
        self.assertIsNone(assembly.keep_basis(self.delivered(), head, {SOURCES['directory']}, self.runs(at - timedelta(days=31)), at))
        self.assertIsNone(assembly.keep_basis(self.delivered(), {**head, 'revisionId': 'rev-0'}, {SOURCES['directory']},
                                              self.runs(at - timedelta(days=10)), at))
        changed = self.runs(at - timedelta(days=10))
        changed[SOURCES['directory']]['run'] = changed[SOURCES['directory']]['run'][:1]  # The evidence changed since v1.
        self.assertIsNone(assembly.keep_basis(self.delivered(), head, {SOURCES['directory']}, changed, at))


if __name__ == '__main__':
    unittest.main()

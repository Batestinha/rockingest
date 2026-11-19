"""Facility reading rules on synthetic evidence: no database, no provider calls, no real gym data."""
import unittest

from rockingest_engine import facility_reading as reading

DIRECTORY = 'https://rockclimbingportugal.com/gyms/gym/synthetic-wall'
OPERATOR = 'https://www.synthetic-wall.example/'


def cite(page, quote):
    return {'page': page, 'quote': quote}


def data():
    return {'policy': reading.POLICY, 'recipe': reading.RECIPE, 'sourceUrl': DIRECTORY, 'truncated': False,
            'documents': [{'page': 1, 'url': DIRECTORY, 'title': 'Synthetic Wall - Listing', 'language': 'en', 'truncated': False,
                           'text': 'Synthetic Wall\nOpening hours\nMonday to Friday 10:00 to 22:00\n'
                                   'Open in Google Maps ⟦L1⟧\nAddress\n1 Example Street, Exampletown\n'
                                   'Climbing types\nBouldering\nFeatures\nSpray wall\nWebsite ⟦L2⟧\n'
                                   'Day pass for everyone at 10 euros, no booking needed'}],
            'links': [{'id': 'L1', 'page': 1, 'text': 'Open in Google Maps',
                       'url': 'https://www.google.com/maps/search/?api=1&query=38.5,-9.1', 'mapPoint': [-9.1, 38.5]},
                      {'id': 'L2', 'page': 1, 'text': 'Website', 'url': OPERATOR}]}


def venue(**changes):
    value = {'key': 'v1', 'name': 'Synthetic Wall', 'nameEvidence': cite(1, 'Synthetic Wall'), 'relation': 'DIRECTORY',
             'subject': True, 'links': [{'role': 'MAP', 'link': 'L1'}, {'role': 'WEBSITE', 'link': 'L2'}],
             'address': {'value': '1 Example Street, Exampletown', 'evidence': cite(1, '1 Example Street')},
             'status': {'value': 'OPEN', 'plannedDate': None, 'evidence': cite(1, 'Monday to Friday 10:00 to 22:00')},
             'access': {'value': 'PUBLIC', 'note': 'Anyone may buy a day pass; booking is not required.',
                        'evidence': cite(1, 'Day pass for everyone at 10 euros')},
             'openingHours': {'value': 'Mon–Fri 10:00–22:00', 'evidence': cite(1, 'Monday to Friday 10:00 to 22:00')},
             'capabilities': [{'capability': 'BOULDERING', 'offered': True, 'evidence': cite(1, 'Bouldering')}],
             'boards': [{'board': 'SPRAY', 'evidence': cite(1, 'Spray wall')}]}
    value.update(changes)
    return value


class IdentityDerivationTests(unittest.TestCase):
    def test_directory_listing_slugs_and_osm_elements_are_read_from_their_urls(self):
        self.assertEqual(reading.rcp_slug(DIRECTORY), 'synthetic-wall')
        self.assertEqual(reading.rcp_slug('https://rockclimbingportugal.com/en/gyms/gym/42/'), '42')
        self.assertIsNone(reading.rcp_slug('https://rockclimbingportugal.com/articles/synthetic-wall'))
        self.assertIsNone(reading.rcp_slug('https://example.org/gyms/gym/synthetic-wall'))
        self.assertEqual(reading.osm_element('https://www.openstreetmap.org/node/123'), 'node/123')
        self.assertIsNone(reading.osm_element('https://www.openstreetmap.org/#map=12/38/-9'))

    def test_an_operator_is_its_own_host_or_profile_and_never_a_platform(self):
        self.assertEqual(reading.operator_id('http://WWW.Synthetic-Wall.example/en/'), ('OPERATOR', 'synthetic-wall.example'))
        self.assertEqual(reading.operator_id('https://links.synthetic-wall.example/'), ('OPERATOR', 'links.synthetic-wall.example'))
        self.assertEqual(reading.operator_id('https://synthetic-wall.example/pt-pt/'), ('OPERATOR', 'synthetic-wall.example'))
        # One venue's page deep in a host (a municipality's site, say) is not that operator's website.
        self.assertIsNone(reading.operator_id('https://city.example/sports/venues/synthetic-wall'))
        self.assertIsNone(reading.operator_id('https://synthetic-wall.example/about/'))
        self.assertEqual(reading.operator_id('https://www.instagram.com/Synthetic.Wall?igsh=abc'), ('OPERATOR', 'instagram:synthetic.wall'))
        self.assertEqual(reading.operator_id('https://m.facebook.com/SyntheticWall/'), ('OTHER', 'facebook:SyntheticWall'))
        for platform in ('https://www.google.com/maps/place/x', 'https://wellhub.com/pt-pt/search/partners/x/',
                         'https://www.facebook.com/profile.php?id=1', 'https://synthetic-wall.example:8443/', 'mailto:a@b.c'):
            self.assertIsNone(reading.operator_id(platform), platform)

    def test_a_map_link_states_a_point_and_a_camera_view_does_not(self):
        self.assertEqual(reading.map_point('https://www.google.com/maps/search/?api=1&query=38.5,-9.1'), [-9.1, 38.5])
        self.assertIsNone(reading.map_point('https://www.google.com/maps/@38.5,-9.1,15z'))
        self.assertIsNone(reading.map_point('https://www.google.com/maps/search/?api=1&query=Synthetic+Wall'))


class ReadingRulesTests(unittest.TestCase):
    def test_hours_are_normalized_or_left_unknown(self):
        self.assertEqual(reading.normalized_hours('Mon-Fri 10:00-22:00; Sat, Sun 10:00–18:00'),
                         'Mon–Fri 10:00–22:00; Sat, Sun 10:00–18:00')
        self.assertEqual(reading.normalized_hours('Mon–Wed 09:00–12:00, 14:00–22:00; Sun closed'),
                         'Mon–Wed 09:00–12:00, 14:00–22:00; Sun closed')
        for prose in ('Every day from morning to evening', 'Segunda-feira: 11:00 – 22:00', 'Mon–Fri 25:00–26:00'):
            self.assertIsNone(reading.normalized_hours(prose), prose)

    def test_an_admission_note_is_a_paraphrase(self):
        documents = data()['documents']
        self.assertFalse(reading.copied('Anyone may buy a day pass; booking is not required.', documents))
        self.assertTrue(reading.copied('A day pass for everyone at 10 euros, no booking needed', documents))

    def test_unquoted_and_unknown_values_are_removed_before_the_check(self):
        proposal = {'venues': [venue(
            links=[{'role': 'MAP', 'link': 'L1'}, {'role': 'WEBSITE', 'link': 'L9'}],
            address={'value': 'Elsewhere 2', 'evidence': cite(1, 'Elsewhere 2')},
            access={'value': 'PUBLIC', 'note': 'Day pass for everyone at 10 euros, no booking needed',
                    'evidence': cite(1, 'Day pass for everyone')},
            openingHours={'value': 'Weekdays until late', 'evidence': cite(1, 'Monday to Friday')},
            capabilities=[{'capability': 'LEAD', 'offered': True, 'evidence': cite(1, 'Lead climbing')}]),
            venue(key='v1'), venue(key='v2', nameEvidence=cite(1, 'A name the page does not print'))], 'summary': ''}
        cleaned, findings = reading.clean(data(), proposal)
        self.assertEqual([v['key'] for v in cleaned['venues']], ['v1'])
        kept = cleaned['venues'][0]
        self.assertEqual(kept['links'], [{'role': 'MAP', 'link': 'L1'}])
        self.assertIsNone(kept['address'])
        self.assertEqual((kept['access']['value'], kept['access']['note']), ('PUBLIC', ''))
        self.assertIsNone(kept['openingHours'])
        self.assertEqual(kept['capabilities'], [])
        targets = {f['target'] for f in findings}
        self.assertTrue({'venue:v1:link:L9', 'venue:v1:address', 'venue:v1:access', 'venue:v1:openingHours',
                         'venue:v1:capability:LEAD', 'venue:v1', 'venue:v2:name'} <= targets, targets)

    def test_the_independent_check_leaves_each_disputed_value_unknown(self):
        proposal = {'venues': [venue(), venue(key='v2', name='Second Wall')], 'summary': ''}
        findings = [{'target': 'venue:v1:status', 'problem': 'x', 'correction': 'y'},
                    {'target': 'venue:v1:link:L2', 'problem': 'x', 'correction': 'y'},
                    {'target': 'venue:v1:board:SPRAY', 'problem': 'x', 'correction': 'y'},
                    {'target': 'venue:v2:name', 'problem': 'x', 'correction': 'y'},
                    {'target': 'venue:v7', 'problem': 'x', 'correction': 'y'},
                    {'target': 'reading', 'problem': 'a venue is missing', 'correction': 'y'}]
        venues, applied, advisory, missing = reading.apply_findings(proposal, findings)
        self.assertEqual([v['key'] for v in venues], ['v1'])
        self.assertEqual(venues[0]['status']['value'], 'UNKNOWN')
        self.assertEqual(venues[0]['links'], [{'role': 'MAP', 'link': 'L1'}])
        self.assertEqual(venues[0]['boards'], [])
        self.assertEqual(venues[0]['access']['value'], 'PUBLIC')
        self.assertTrue(missing)
        self.assertEqual([f['target'] for f in advisory], ['venue:v7'])
        self.assertEqual(len(applied), 5)


class GeocodeTests(unittest.TestCase):
    def result(self, rank, lon, lat):
        return {'place_rank': rank, 'lon': str(lon), 'lat': str(lat)}

    def test_only_a_street_or_finer_match_places_a_venue(self):
        self.assertEqual(reading.classify([self.result(30, -9.1, 38.5)]), ('found', [-9.1, 38.5], 50.0, 30))
        self.assertEqual(reading.classify([self.result(26, -9.1, 38.5)])[:3], ('found', [-9.1, 38.5], 300.0))
        self.assertEqual(reading.classify([self.result(16, -9.1, 38.5)])[0], 'not_found')  # a town is too coarse
        self.assertEqual(reading.classify([])[0], 'not_found')

    def test_matches_far_apart_are_ambiguous(self):
        self.assertEqual(reading.classify([self.result(30, -9.1, 38.5), self.result(27, -8.6, 41.1)])[0], 'ambiguous')
        self.assertEqual(reading.classify([self.result(30, -9.1, 38.5), self.result(27, -9.1001, 38.5001)])[0], 'found')

    def test_an_address_key_ignores_spacing_and_case(self):
        self.assertEqual(reading.address_key('1 Example  Street, Town'), reading.address_key('1 example street, town'))


class StatementTests(unittest.TestCase):
    def test_ids_website_and_position_are_derived_from_cited_links(self):
        [statement] = reading.derive(data(), [venue()])
        self.assertEqual(statement['ids'], [{'source': 'ROCK_CLIMBING_PORTUGAL', 'id': 'synthetic-wall', 'strong': True},
                                            {'source': 'OPERATOR', 'id': 'synthetic-wall.example', 'strong': False}])
        self.assertEqual(statement['website'], OPERATOR)
        self.assertEqual(statement['position'], {'point': [-9.1, 38.5], 'uncertaintyMetres': 30, 'linkId': 'L1'})
        self.assertEqual(statement['capabilities'], {'bouldering': True, 'lead': None, 'topRope': None, 'autoBelay': None})
        self.assertEqual(statement['boards'], ['SPRAY'])
        self.assertEqual(statement['pages']['position'], [1])

    def test_an_operator_page_identifies_its_one_venue_by_host(self):
        evidence = data()
        evidence['documents'][0]['url'] = OPERATOR
        [statement] = reading.derive(evidence, [venue(relation='OPERATOR', links=[])])
        self.assertEqual(statement['ids'], [{'source': 'OPERATOR', 'id': 'synthetic-wall.example', 'strong': False}])

    def test_a_weak_identity_two_venues_of_one_reading_claim_identifies_neither(self):
        evidence = data()
        evidence['documents'][0]['text'] += '\nSecond Wall'
        statements = reading.derive(evidence, [venue(subject=False, links=[{'role': 'WEBSITE', 'link': 'L2'}]),
                                               venue(key='v2', name='Second Wall', nameEvidence=cite(1, 'Second Wall'),
                                                     subject=False, links=[{'role': 'WEBSITE', 'link': 'L2'}])])
        self.assertEqual([s['ids'] for s in statements], [[], []])
        self.assertEqual(statements[0]['website'], OPERATOR)

    def test_disagreeing_map_links_establish_no_position(self):
        evidence = data()
        evidence['links'].append({'id': 'L3', 'page': 1, 'text': 'Directions', 'url': 'https://maps.example/far',
                                  'mapPoint': [-8.0, 41.0]})
        [statement] = reading.derive(evidence, [venue(links=[{'role': 'MAP', 'link': 'L1'}, {'role': 'MAP', 'link': 'L3'}])])
        self.assertIsNone(statement['position'])

    def test_the_evidence_digest_ignores_capture_times(self):
        self.assertEqual(reading.evidence_sha256(data()), reading.evidence_sha256(data()))
        changed = data()
        changed['documents'][0]['text'] += '\nTemporarily closed'
        self.assertNotEqual(reading.evidence_sha256(data()), reading.evidence_sha256(changed))

    def test_output_schemas_are_strict(self):
        for schema in (reading.proposal_schema(), reading.verdict_schema()):
            stack = [schema]
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    if node.get('type') == 'object':
                        self.assertFalse(node['additionalProperties'])
                        self.assertEqual(set(node['required']), set(node['properties']))
                    self.assertNotIn('uniqueItems', node)
                    stack.extend(node.values())
                elif isinstance(node, list):
                    stack.extend(node)


if __name__ == '__main__':
    unittest.main()

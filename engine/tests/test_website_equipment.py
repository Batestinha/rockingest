from collections import Counter
import unittest
from unittest.mock import patch
from uuid import UUID

import foreground_website_rows
from rockingest_engine import web_sector_reading


VERSION = str(UUID(int=1))
PAGE = str(UUID(int=2))
SHA = 'a' * 64
SOURCE = 'https://publisher.test/boulders'


class WebsiteEquipmentTests(unittest.TestCase):
    def stage(self, **columns):
        fields = dict.fromkeys(web_sector_reading.CATALOGUE_FIELDS, '')
        fields.update({'#': '1', 'Sub Sector': 'Wall', 'Route Name': 'Traverse', 'Type': 'Boulder', **columns})
        text = ' | '.join(f'{header}: {value}' for header, value in fields.items())
        page = {'id': PAGE, 'version_id': VERSION, 'number': 1, 'text': text, 'sha256': SHA, 'url': SOURCE}
        source = {'sourceUrl': SOURCE, 'sourceSha256': SHA, 'block': 'table-row-1'}
        record = {'collection': 'routes', 'sourceRowId': 'route-1'}
        reading = {'fields': fields, 'publisherRecord': record, 'citation': source}
        counts = Counter()
        with (patch.object(foreground_website_rows, 'register_entities', side_effect=lambda _, graph, __: {
                    graph['entities'][0]['key']: 'subject'}),
              patch.object(foreground_website_rows, 'persist') as persist):
            entity, _ = foreground_website_rows.row_facts(None, {'id': VERSION}, page, 'unit',
                                                           reading, {'text': text}, counts, None, None)
        facts = {call.kwargs['slot']: call.args[3] for call in persist.call_args_list
                 if call.args[3]['field'] == 'equipment_condition'}
        for fact in facts.values():
            self.assertEqual(fact['citation']['locator']['sourceBlock'], source)
            self.assertEqual(fact['citation']['locator']['publisherRecord'], record)
            self.assertEqual(fact['citation']['sourceText'], text.strip())
        self.assertEqual(counts['equipment_condition'], len(facts))
        self.assertTrue({'roped_climb', 'bolts', 'rebolted_at', 'rebolted_by'}.isdisjoint(
            call.args[3]['field'] for call in persist.call_args_list))
        return entity['kind'], facts

    def test_explicit_no_bolts_and_no_rebolting_bind_their_own_table_columns(self):
        columns = {'Bolt Conditions': 'No bolts', 'Rebolted': 'No'}
        kind, first = self.stage(**columns)
        self.assertEqual(kind, 'problem')
        for column, literal in columns.items():
            fact = first['equipment_condition:' + column]
            self.assertEqual(fact['citation']['locator']['sourceColumn'], column)
            self.assertEqual(fact['value'], f'{column}: {literal}')
        self.assertEqual(len({fact['id'] for fact in first.values()}), 2)
        self.assertEqual(self.stage(**columns), (kind, first))

    def test_absence_unknown_and_unrelated_text_do_not_supply_equipment(self):
        for value in ('', 'Unknown', '?'):
            with self.subTest(value=value):
                self.assertEqual(self.stage(**{'Bolt Conditions': value, 'Rebolted': value,
                    'Route Name': 'No bolts'}), ('problem', {}))
        _, facts = self.stage(**{'Bolt Conditions': 'Unknown', 'Rebolted': 'No'})
        self.assertEqual(list(facts), ['equipment_condition:Rebolted'])

    def test_route_preserves_its_identical_existing_citation_format_and_value(self):
        kind, facts = self.stage(Type='Single', **{'Bolt Conditions': 'Good', 'Rebolted': 'Yes (2020)'})
        self.assertEqual(kind, 'route')
        self.assertEqual([fact['value'] for fact in facts.values()], ['Bolt Conditions: Good', 'Rebolted: Yes (2020)'])
        self.assertTrue(all('sourceColumn' not in fact['citation']['locator'] for fact in facts.values()))

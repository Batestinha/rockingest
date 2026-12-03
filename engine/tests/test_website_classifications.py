from collections import Counter
import unittest
from unittest.mock import patch
from uuid import UUID

import foreground_website_rows
from rockingest_engine import climbing_core, web_sector_reading


VERSION = str(UUID(int=1))
PAGE = str(UUID(int=2))
SOURCE = 'https://publisher.test/routes'
SHA = 'a' * 64


class WebsiteClassificationTests(unittest.TestCase):
    def stage(self, **columns):
        fields = dict.fromkeys(web_sector_reading.CATALOGUE_FIELDS, '')
        fields.update({'#': '1', 'Sub Sector': 'Wall', 'Route Name': 'Traverse', **columns})
        text = ' | '.join(f'{header}: {value}' for header, value in fields.items())
        block = {'text': text}
        page = {'id': PAGE, 'version_id': VERSION, 'number': 1, 'text': text, 'sha256': SHA, 'url': SOURCE}
        reading = {'fields': fields, 'publisherRecord': {'collection': 'routes', 'sourceRowId': 'route-1'},
                   'citation': {'sourceUrl': SOURCE, 'sourceSha256': SHA, 'block': 'table-row-1'}}
        counts = Counter()
        with (patch.object(foreground_website_rows, 'register_entities', side_effect=lambda _, graph, __: {
                    graph['entities'][0]['key']: 'subject'}),
              patch.object(foreground_website_rows, 'persist') as persist):
            entity, _ = foreground_website_rows.row_facts(None, {'id': VERSION}, page, 'unit',
                                                           reading, block, counts, None, None)
        classifications, scalars = {}, {}
        for call in persist.call_args_list:
            fact = call.args[3]
            if fact['field'] == 'record_information':
                climbing_core.validate_claim(entity['kind'], fact['field'], fact['value'])
                entry, = fact['value']['classifications']
                self.assertEqual(call.kwargs['slot'], 'record_information:' + entry['kind'].title())
                self.assertEqual(fact['citation']['locator']['sourceColumn'], entry['kind'].title())
                self.assertEqual(fact['citation']['locator']['sourceBlock'], reading['citation'])
                self.assertEqual(fact['citation']['locator']['publisherRecord'], reading['publisherRecord'])
                self.assertEqual(fact['citation']['sourceText'], text.strip())
                classifications[entry['kind']] = fact
            else:
                scalars[fact['field']] = fact['value']
        self.assertEqual(counts['record_information'], len(classifications))
        return entity['kind'], classifications, scalars

    def test_keeps_exact_separate_adventure_and_aid_style_with_multipitch_type(self):
        for style in ('Adventure', 'Aid'):
            with self.subTest(style=style):
                kind, rows, scalars = self.stage(Style=style, Type='Multipitch')
                self.assertEqual(kind, 'route')
                self.assertEqual({key: fact['value']['classifications'][0]['text'] for key, fact in rows.items()},
                                 {'STYLE': style, 'TYPE': 'Multipitch'})
                self.assertTrue({'discipline', 'pitch_count', 'equipment_condition', 'description'}.isdisjoint(scalars))
                self.assertEqual(self.stage(Style=style, Type='Multipitch'), (kind, rows, scalars))

    def test_normalized_styles_and_single_pitch_remain_available(self):
        for original, normalized in (('Traditional', 'trad'), ('Sport', 'sport')):
            with self.subTest(style=original):
                _, rows, scalars = self.stage(Style=original, Type='Single')
                self.assertEqual(rows['STYLE']['value']['classifications'][0]['text'], original)
                self.assertEqual(scalars['discipline'], normalized)
                self.assertEqual(scalars['pitch_count'], 1)
        kind, rows, scalars = self.stage(Style='Boulder', Type='Boulder')
        self.assertEqual(kind, 'problem')
        self.assertEqual({entry['value']['classifications'][0]['text'] for entry in rows.values()}, {'Boulder'})
        self.assertNotIn('pitch_count', scalars)

    def test_no_classification_for_placeholders_and_unrelated_uses_of_the_words(self):
        _, rows, scalars = self.stage(Style='Unknown', Type='?', **{'Sub Sector': 'Adventure', 'Route Name': 'Aid'})
        self.assertEqual(rows, {})
        self.assertNotIn('discipline', scalars)
        self.assertNotIn('pitch_count', scalars)

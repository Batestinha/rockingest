"""Marks and receipt labels for a delivery that still needs a person. No database."""
import unittest

from rockingest_engine.pending_delivery import doubtful, fact_passed, stamp_unverified


def row(revision, field, **payload):
    return {'payload': {'revisionId': revision, 'field': field, 'operation': 'upsert', **payload}}


def record(evidence, fields, **extra):
    return {'evidenceIds': evidence, 'fields': fields, **extra}


class StampTests(unittest.TestCase):
    def test_a_doubtful_name_is_marked_and_does_not_hold_the_climb(self):
        records = [record(['rev-name'], {'name': 'Unverified reading of the climb'})]
        marked, held = stamp_unverified(records, [row('rev-name', 'name', uncertain=True)])
        self.assertEqual((marked, held), (True, False))
        self.assertEqual(records[0]['unverified'], [{'field': 'name', 'reason': 'DOUBTFUL'}])

    def test_a_location_hint_without_other_whereabouts_holds(self):
        records = [record(['rev-where'], {'climb': {'locationHint': 'left of the cave'}})]
        marked, held = stamp_unverified(records, [row('rev-where', 'location_description', uncertain=True)])
        self.assertEqual((marked, held), (False, True))
        self.assertNotIn('unverified', records[0])

    def test_a_location_hint_beside_a_rock_is_marked(self):
        records = [record(['rev-where'], {'climb': {'locationHint': 'left of the cave', 'ownership': 'ROCK', 'rockId': 'rock-1'}})]
        marked, held = stamp_unverified(records, [row('rev-where', 'location_description',
                                                      verificationNote='Open review finding: two readings')])
        self.assertEqual((marked, held), (True, False))
        self.assertEqual(records[0]['unverified'], [{
            'field': 'climb', 'key': 'locationHint', 'reason': 'SETTLED_UNREVIEWED',
            'note': 'Open review finding: two readings'}])

    def test_an_unknown_field_and_an_unmarkable_characteristic_hold(self):
        records = [record(['rev-kind', 'rev-char'], {
            'kind': 'BOULDER',
            'characteristics': [{'key': 'MADE_UP', 'value': 'yes'}, {'key': 'QUALITY', 'value': 'good'}],
        })]
        marked, held = stamp_unverified(records, [
            row('rev-kind', 'kind', uncertain=True),
            row('rev-char', 'characteristic', uncertain=True, value={'key': 'MADE_UP'}),
        ])
        self.assertTrue(held)
        self.assertFalse(marked)

    def test_a_shown_markable_characteristic_is_marked(self):
        records = [record(['rev-char'], {'characteristics': [{'key': 'QUALITY', 'value': 'good'}]})]
        marked, held = stamp_unverified(records, [row('rev-char', 'characteristic:QUALITY', uncertain=True)])
        self.assertEqual((marked, held), (True, False))
        self.assertEqual(records[0]['unverified'], [{'field': 'characteristics', 'key': 'QUALITY', 'reason': 'DOUBTFUL'}])

    def test_a_revision_no_record_cites_does_not_hold(self):
        records = [record(['other'], {'name': 'Shown name'})]
        marked, held = stamp_unverified(records, [row('rev-missing', 'name', uncertain=True)])
        self.assertEqual((marked, held), (False, False))
        self.assertNotIn('unverified', records[0])

    def test_a_dropped_description_does_not_hold(self):
        records = [record(['rev-text'], {'name': 'Shown name', 'description': ''})]
        marked, held = stamp_unverified(records, [row('rev-text', 'description', uncertain=True, value='the text')])
        self.assertEqual((marked, held), (False, False))
        self.assertNotIn('unverified', records[0])

    def test_a_missing_protection_style_holds_the_discipline(self):
        records = [record(['rev-style'], {'roped': {'gearNotes': 'quickdraws'}})]
        marked, held = stamp_unverified(records, [row('rev-style', 'climbing_discipline', uncertain=True)])
        self.assertEqual((marked, held), (False, True))

    def test_a_reference_record_is_not_a_place_to_mark(self):
        records = [record(['rev-name'], {'name': 'Already stored'}, referenceRevision=4)]
        marked, held = stamp_unverified(records, [row('rev-name', 'name', uncertain=True)])
        self.assertEqual((marked, held), (False, False))
        self.assertNotIn('unverified', records[0])

    def test_one_hold_keeps_the_climb_even_when_another_field_is_marked(self):
        records = [record(['rev-name', 'rev-kind'], {'name': 'Named', 'kind': 'BOULDER'})]
        marked, held = stamp_unverified(records, [
            row('rev-name', 'name', uncertain=True),
            row('rev-kind', 'parentId', uncertain=True),
        ])
        self.assertEqual((marked, held), (True, True))
        self.assertEqual(records[0]['unverified'], [{'field': 'name', 'reason': 'DOUBTFUL'}])

    def test_marks_are_unique_and_a_line_break_drops_the_note(self):
        records = [record(['rev-name'], {'name': 'Named', 'printedLabel': 'Named'})]
        marked, held = stamp_unverified(records, [
            row('rev-name', 'name', uncertain=True, verificationNote='first line\nsecond'),
            row('rev-name', 'name', uncertain=True),
            row('rev-name', 'source_label', uncertain=True),
        ])
        self.assertEqual((marked, held), (True, False))
        self.assertEqual(records[0]['unverified'], [
            {'field': 'name', 'reason': 'DOUBTFUL'},
            {'field': 'printedLabel', 'reason': 'DOUBTFUL'}])

    def test_a_retraction_and_an_empty_alternative_are_not_doubts(self):
        self.assertFalse(doubtful({'operation': 'upsert', 'value': {'type': 'source_alternatives', 'value': None, 'alternatives': []}}))
        self.assertTrue(doubtful({'uncertain': False, 'verificationNote': 'Open review finding'}))
        records = [record(['rev-name'], {'name': 'Named'})]
        marked, held = stamp_unverified(records, [row('rev-name', 'name', operation='retract', uncertain=True)])
        self.assertEqual((marked, held), (False, False))


class ReceiptLabelTests(unittest.TestCase):
    def test_an_unchanged_name_passes_and_a_changed_one_does_not(self):
        self.assertIs(fact_passed('name', [{'field': 'name', 'changed': False}]), True)
        self.assertIs(fact_passed('name', [{'field': 'name', 'changed': True}]), False)

    def test_a_receipt_that_does_not_mention_the_fact_says_nothing(self):
        self.assertIsNone(fact_passed('name', [{'field': 'grade', 'changed': True}]))
        self.assertIsNone(fact_passed('media', [{'field': 'name', 'changed': False}]))
        self.assertIsNone(fact_passed('grade', []))

    def test_one_changed_part_of_a_shared_field_rejects_the_fact(self):
        fields = [{'field': 'roped', 'changed': False}, {'field': 'information', 'changed': True}]
        self.assertIs(fact_passed('first_ascent', fields), False)
        self.assertIs(fact_passed('opened_by', [{'field': 'information', 'changed': False}]), True)
        self.assertIs(fact_passed('characteristic:QUALITY', [{'field': 'characteristics', 'changed': True}]), False)


if __name__ == '__main__':
    unittest.main()

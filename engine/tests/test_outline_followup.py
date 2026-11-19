"""Readings made after the outline was adopted are assigned by a verified, additive follow-up (Cabo, 2026-11-19)."""
import unittest

from rockingest_engine import guide_outline as outline


def node(id, kind, parent, name=None, page=1):
    return {'id': id, 'kind': kind, 'name': name or id.title(), 'aliases': [], 'parentId': parent,
            'evidence': [{'pageNumber': page, 'quote': (name or id) + ' printed in the guide'}], 'whereabouts': None,
            'guideMaps': {'status': 'UNRESOLVED', 'pageNumbers': [], 'reason': 'Not assessed for rocks'}}


OUTLINE = {'nodes': [node('region', 'REGION', None), node('area', 'AREA', 'region'), node('estreita', 'SECTOR', 'area', 'Baía Estreita'),
                     node('cova-estreita', 'CLIFF', 'estreita', 'Cova da Estreita')],
           'legacy': [{'subjectId': 'old', 'disposition': 'SAME_PLACE', 'nodeId': 'estreita', 'reason': 'the sector'}], 'summary': ''}
DATA = {'pageNumbers': '1-40', 'legacyPlaces': [
    {'subjectId': 'cova-reading', 'kind': 'sector', 'name': 'Cova da Estreia'},
    {'subjectId': 'unnamed-cliff', 'kind': 'cliff', 'name': 'Unnamed cliff'}]}


def patch(*legacy, nodes=(), removed=()):
    return {'changedNodes': list(nodes), 'removedNodeIds': list(removed), 'changedLegacy': list(legacy), 'summary': ''}


def assign(subject, disposition, node_id, reason='reason'):
    return {'subjectId': subject, 'disposition': disposition, 'nodeId': node_id, 'reason': reason}


class AFollowUpOnlyAddsAndAssignsEachNewReadingOnce(unittest.TestCase):
    def test_a_spelling_of_an_outline_place_and_a_new_rock_pass(self):
        ok = patch(assign('cova-reading', 'SAME_PLACE', 'cova-estreita', 'route-table spelling of Cova da Estreita'),
                   assign('unnamed-cliff', 'SAME_PLACE', 'assobio'), nodes=[node('assobio', 'CLIFF', 'estreita', 'Ponta do Assobio', 12)])
        self.assertEqual(outline.followup_errors(DATA, OUTLINE, ok), [])
        inside = patch(assign('cova-reading', 'UNRESOLVED', None), assign('unnamed-cliff', 'INSIDE', 'estreita'))
        self.assertEqual(outline.followup_errors(DATA, OUTLINE, inside), [], 'a rock reading may stay its own rock in a sector')

    def test_the_settled_outline_is_never_changed_or_removed(self):
        both = (assign('cova-reading', 'SAME_PLACE', 'cova-estreita'), assign('unnamed-cliff', 'NOT_A_PLACE', None))
        self.assertTrue(any('only adds nodes' in e for e in outline.followup_errors(
            DATA, OUTLINE, patch(*both, nodes=[node('estreita', 'SECTOR', 'area', 'Renamed')]))))
        self.assertTrue(any('never removes' in e for e in outline.followup_errors(DATA, OUTLINE, patch(*both, removed=['cova-estreita']))))

    def test_every_new_reading_exactly_once_and_only_those(self):
        one = assign('cova-reading', 'SAME_PLACE', 'cova-estreita')
        self.assertTrue(any("missing ['unnamed-cliff']" in e for e in outline.followup_errors(DATA, OUTLINE, patch(one))))
        extra = patch(one, assign('unnamed-cliff', 'NOT_A_PLACE', None), assign('old', 'NOT_A_PLACE', None))
        self.assertTrue(any('exactly once' in e for e in outline.followup_errors(DATA, OUTLINE, extra)),
                        'an already assigned reading is not the follow-up\'s')
        twice = patch(one, one, assign('unnamed-cliff', 'NOT_A_PLACE', None))
        self.assertTrue(any('exactly once' in e for e in outline.followup_errors(DATA, OUTLINE, twice)))

    def test_levels_pages_and_dispositions_follow_the_reader_rules(self):
        rest = assign('cova-reading', 'SAME_PLACE', 'cova-estreita')
        wrong_level = patch(rest, assign('unnamed-cliff', 'SAME_PLACE', 'x'), nodes=[node('x', 'SECTOR', 'estreita')])
        self.assertTrue(any('must be inside a AREA' in e for e in outline.followup_errors(DATA, OUTLINE, wrong_level)))
        unknown_page = patch(rest, assign('unnamed-cliff', 'SAME_PLACE', 'x'), nodes=[node('x', 'CLIFF', 'estreita', page=99)])
        self.assertTrue(any('not in this source' in e for e in outline.followup_errors(DATA, OUTLINE, unknown_page)))
        self.assertTrue(any('INSIDE is only' in e for e in outline.followup_errors(
            DATA, OUTLINE, patch(assign('cova-reading', 'INSIDE', 'estreita'), assign('unnamed-cliff', 'NOT_A_PLACE', None)))),
            'a sector reading is never a rock inside a sector')
        self.assertTrue(any('need an existing node' in e for e in outline.followup_errors(
            DATA, OUTLINE, patch(rest, assign('unnamed-cliff', 'SAME_PLACE', 'nowhere')))))
        self.assertTrue(any('adds no region' in e for e in outline.followup_errors(
            DATA, OUTLINE, patch(rest, assign('unnamed-cliff', 'NOT_A_PLACE', None), nodes=[node('r2', 'REGION', None)]))))


class TheMaintenancePassChecksAtMostEveryTenMinutes(unittest.TestCase):
    def test_throttled_per_version(self):
        from unittest.mock import patch as mock
        calls = []
        outline._followup_checked.clear()
        with mock.object(outline, 'followup', side_effect=lambda db, version: calls.append(version['id'])):
            outline.maintain_followup(None, {'id': 'v1'})
            outline.maintain_followup(None, {'id': 'v1'})
            outline.maintain_followup(None, {'id': 'v2'})
        self.assertEqual(calls, ['v1', 'v2'])


if __name__ == '__main__':
    unittest.main()

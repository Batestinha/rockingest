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


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class ImagePagesAreDescribedAndUnplacedReadingsStayOpen(unittest.TestCase):
    """Cabo da Roca, 2026-11-20: 14 of the first round's 26 unresolved readings were "page not supplied", each a picture
    of a sector page (page 1872, /sectores/ponta-do-assobio)."""
    PAGES = [{'id': 'p1871', 'number': 1871, 'url': 'https://www.cabodaroca.pt/sectores/ponta-do-assobio',
              'title': 'Ponta do Assobio', 'text': 'Ponta do Assobio. Vias...', 'has_image': False},
             {'id': 'p1872', 'number': 1872, 'url': 'https://www.cabodaroca.pt/sectores/ponta-do-assobio',
              'title': 'Ponta do Assobio', 'text': '', 'has_image': True},
             {'id': 'p1999', 'number': 1999, 'url': 'https://static.wixstatic.com/media/x.jpg', 'title': '', 'text': '',
              'has_image': True}]

    def db(self):
        pages = self.PAGES

        class Db:
            def execute(self, sql, params=None):
                if 'FROM pages' in sql:
                    return Rows(pages)
                if 'GROUP BY kind' in sql:
                    return Rows([])
                return Rows([{'page_id': 'p1872', 'field': 'subject_relation', 'value': {'relation': 'parent'}},
                             {'page_id': 'p1871', 'field': 'name', 'value': 'Unnamed cliff'}])
        return Db()

    def test_a_reading_s_picture_pages_are_described_by_the_page_they_come_from(self):
        row = {'outline': {'nodes': []}}
        reading = {'key': 'k', 'source_subject_id': 'b7108438', 'kind': 'cliff', 'name': 'Unnamed cliff'}
        data = outline.followup_input(self.db(), {'id': 'v'}, row, [reading])
        self.assertEqual([t['pageNumber'] for t in data['textPages']], [1871])
        self.assertEqual(data['imageDocuments'], [{'title': 'Ponta do Assobio', 'pages': '1872', 'count': 1,
                                                   'documents': ['https://www.cabodaroca.pt/sectores/ponta-do-assobio']}])

    def test_an_unresolved_follow_up_reading_is_not_settled(self):
        patch = {'changedNodes': [], 'removedNodeIds': [],
                 'changedLegacy': [{'subjectId': 'a', 'disposition': 'SAME_PLACE', 'nodeId': 'cova-estreita'},
                                   {'subjectId': 'b', 'disposition': 'UNRESOLVED', 'nodeId': None}]}
        applied, open_ = outline.settled_followup(patch)
        self.assertEqual([a['subjectId'] for a in applied['changedLegacy']], ['a'])
        self.assertEqual([a['subjectId'] for a in open_], ['b'], 'Left unassigned for a later round, never recorded as rejected')



class AFollowUpAutoWriterCanBeStoppedInOneCommand(unittest.TestCase):
    def switch(self, *actions):
        class Db:
            def execute(self, sql, params=None):
                return Rows([{'action': actions[-1]}] if actions else [])
        return outline.followup_apply_enabled(Db(), 'cabo')

    def test_the_later_of_enabled_and_disabled_decides(self):
        self.assertFalse(self.switch())
        self.assertTrue(self.switch(outline.FOLLOWUP_ENABLED))
        self.assertFalse(self.switch(outline.FOLLOWUP_ENABLED, outline.FOLLOWUP_DISABLED), 'A disable stops it at once')
        self.assertTrue(self.switch(outline.FOLLOWUP_DISABLED, outline.FOLLOWUP_ENABLED), 'Only an explicit apply restarts it')

    def test_disable_writes_its_row_and_applies_nothing(self):
        from unittest.mock import patch

        class Db:
            def execute(self, sql, params=None):
                return Rows([{'id': 'v', 'source_id': 'cabo'}])

            def fetchone(self):
                return None
        audits = []
        with patch.object(outline, 'adopted', return_value={'outline': {'nodes': []}}), \
                patch.object(outline, 'unassigned', return_value=[]), \
                patch.object(outline, 'pending_followup', return_value=None), \
                patch.object(outline, 'followup_apply_enabled', return_value=True), \
                patch.object(outline, 'apply_followup') as applied, \
                patch.object(outline, 'audit', side_effect=lambda db, actor, action, resource, details: audits.append(action)):
            result = outline.followup_change(Db(), 'cabo', 'request-1', disable=True)
        self.assertEqual(audits, [outline.FOLLOWUP_DISABLED])
        self.assertEqual((result['enabled'], result['applied'], result['disabled']), (False, False, True))
        applied.assert_not_called()
        with self.assertRaises(ValueError):
            outline.followup_change(Db(), 'cabo', 'request-1', apply=True, disable=True)



class EveryOutlineNodeHasItsOwnIdentity(unittest.TestCase):
    """Peninha (2026-11-20): "Boulder I" and "Boulder I'" are two rocks of sector Peninha Nova; plain names dropped the
    prime, gave both one entity key, and the adoption's delivery refused the duplicate revision on every try."""
    NODES = [{'id': 'peninha', 'kind': 'REGION', 'name': 'Peninha', 'parentId': None},
             {'id': 'peninha-area', 'kind': 'AREA', 'name': 'Peninha', 'parentId': 'peninha'},
             {'id': 'peninha-nova', 'kind': 'SECTOR', 'name': 'Peninha Nova', 'parentId': 'peninha-area'},
             {'id': 'peninha-nova-boulder-i', 'kind': 'BOULDER', 'name': 'Boulder I', 'parentId': 'peninha-nova'},
             {'id': 'peninha-nova-boulder-i-prime', 'kind': 'BOULDER', 'name': "Boulder I'", 'parentId': 'peninha-nova'}]

    def test_two_rocks_whose_plain_names_meet_keep_two_identities(self):
        paths = outline.node_paths(self.NODES)
        self.assertEqual(len({tuple(p) for p in paths.values()}), len(self.NODES))
        self.assertEqual(paths['peninha-nova-boulder-i'][-1], 'boulder:boulder i', 'The first keeps its plain path')
        self.assertEqual(paths['peninha-nova-boulder-i-prime'][-1], 'boulder:boulder i#peninha-nova-boulder-i-prime')

    def test_an_outline_without_a_collision_keeps_every_key_it_has(self):
        paths = outline.node_paths(self.NODES[:4])
        self.assertEqual(paths['peninha-nova-boulder-i'],
                         ['region:peninha', 'area:peninha', 'sector:peninha nova', 'boulder:boulder i'])

    def test_a_follow_up_node_colliding_with_the_outline_is_told_apart_and_so_are_its_children(self):
        added = [{'id': 'new-i', 'kind': 'BOULDER', 'name': 'Boulder  I', 'parentId': 'peninha-nova'},
                 {'id': 'new-i-face', 'kind': 'CLIFF', 'name': 'Face', 'parentId': 'new-i'}]
        paths = outline.node_paths([*self.NODES[:4], *added])
        self.assertEqual(paths['peninha-nova-boulder-i'][-1], 'boulder:boulder i', 'The settled node is unchanged')
        self.assertEqual(paths['new-i'][-1], 'boulder:boulder i#new-i')
        self.assertEqual(paths['new-i-face'][-2:], ['boulder:boulder i#new-i', 'cliff:face'])


class MainWallReadingsGetWhatTheOutlineAlreadyAssigned(unittest.TestCase):
    """Train 16f (sidecar-e7, 2026-11-21): Cabo's main-wall readings "Parede do Espinhaço" / "Parede Principal" and an unmapped
    "Espinhaço" stayed UNRESOLVED ("matches the sector and its main wall") although another "Parede Principal" reading was
    already assigned to CLIFF Espinhaço. The round is now told that, and what each reading holds."""
    def db(self):
        class Db:
            def execute(self, sql, params=None):
                if 'FROM pages' in sql:
                    return Rows([{'id': 'p28', 'number': 28, 'url': 'u', 'title': 'Espinhaço', 'text': 'The massive Espinhaço cliff.',
                                  'has_image': False}])
                if 'FROM guide_outline_nodes' in sql:
                    return Rows([{'node_id': 'espinhaco-wall', 'subject_id': 'wall-subject'},
                                 {'node_id': 'espinhaco', 'subject_id': 'sector-subject'}])
                if 'source_subject_id::text=ANY' in sql:
                    return Rows([{'name': 'Parede Principal', 'kind': 'cliff', 'source_subject_id': 'assigned-pp'},
                                 {'name': 'Espinhaço', 'kind': 'sector', 'source_subject_id': 'assigned-sector'},
                                 {'name': 'Espinhaço', 'kind': 'sector', 'source_subject_id': 'assigned-as-wall'}])
                if 'GROUP BY kind' in sql:
                    return Rows([{'kind': 'route', 'n': 16}] if params[1] == 'pp-key' else [])
                return Rows([])
        return Db()

    ROW = {'outline': {'nodes': [{'id': 'espinhaco', 'kind': 'SECTOR', 'name': 'Espinhaço', 'parentId': None},
                                 {'id': 'espinhaco-wall', 'kind': 'CLIFF', 'name': 'Espinhaço', 'parentId': 'espinhaco'}]},
           'structure': {'legacy': {'assigned-pp': 'wall-subject', 'assigned-sector': 'sector-subject', 'assigned-as-wall': 'wall-subject'}}}

    def test_a_reading_is_shown_where_same_name_readings_went_and_what_it_holds(self):
        readings = [{'key': 'pp-key', 'source_subject_id': 'unassigned-pp', 'kind': 'cliff', 'name': 'Parede Principal'},
                    {'key': 'esp-key', 'source_subject_id': 'unassigned-esp', 'kind': 'sector', 'name': 'Espinhaço'},
                    {'key': 'pe-key', 'source_subject_id': 'unassigned-pe', 'kind': 'cliff', 'name': 'Parede do Espinhaço'}]
        places = {p['name'] + ':' + p['kind']: p for p in outline.followup_input(self.db(), {'id': 'v'}, self.ROW, readings)['legacyPlaces']}
        self.assertEqual(places['Parede Principal:cliff']['sameNameAssigned'], ['espinhaco-wall'])
        self.assertEqual(places['Parede Principal:cliff']['holds'], {'route': 16})
        self.assertEqual(places['Espinhaço:sector']['sameNameAssigned'], ['espinhaco', 'espinhaco-wall'], 'two nodes: the other rules decide')
        self.assertNotIn('sameNameAssigned', places['Parede do Espinhaço:cliff'])

    def test_a_placeholder_name_gets_no_same_name_hint(self):
        row = {**self.ROW, 'structure': {'legacy': {'assigned-pp': 'wall-subject'}}}

        class Db:
            def execute(self, sql, params=None):
                if 'source_subject_id::text=ANY' in sql:
                    return Rows([{'name': 'Unnamed boulder', 'kind': 'boulder', 'source_subject_id': 'assigned-pp'}])
                if 'FROM guide_outline_nodes' in sql:
                    return Rows([{'node_id': 'espinhaco-wall', 'subject_id': 'wall-subject'}])
                return Rows([])
        reading = {'key': 'u-key', 'source_subject_id': 'u', 'kind': 'boulder', 'name': 'Unnamed boulder'}
        self.assertNotIn('sameNameAssigned', outline.followup_input(Db(), {'id': 'v'}, row, [reading])['legacyPlaces'][0])

    def test_the_rules_say_a_wall_is_a_rock_and_same_name_is_same_place_unless_its_pages_differ(self):
        for prompt in (' '.join(outline.FOLLOWUP_RULES.split()), ' '.join(outline.FOLLOWUP_VERIFY.split())):
            self.assertIn('"sameNameAssigned"', prompt)
            self.assertIn('unless its own pages place it elsewhere', prompt)
            self.assertIn('never the sector of that name', prompt)
            self.assertIn('routes are always on cliffs', prompt)

    def test_an_unresolved_outline_reading_holding_climbs_is_asked_again(self):
        seen = {}

        class Db:
            def execute(self, sql, params=None):
                seen['sql'], seen['params'] = sql, params
                return Rows([])
        row = {'outline': {'legacy': [{'subjectId': 'esp-sector-reading', 'disposition': 'UNRESOLVED', 'nodeId': None},
                                      {'subjectId': 'pp-reading', 'disposition': 'SAME_PLACE', 'nodeId': 'espinhaco-wall'}]},
               'structure': {'nodes': {'node-subject': {}}}}
        outline.unassigned(Db(), {'id': 'v'}, row)
        assigned, unresolved = seen['params'][2], seen['params'][3]
        self.assertEqual((assigned, unresolved), (['node-subject', 'pp-reading'], ['esp-sector-reading']))
        self.assertIn("c.kind IN ('route','problem','pitch')", seen['sql'], 'only when it holds climbs')

    def test_the_round_key_carries_the_rules_version_so_it_is_planned_again_once(self):
        import inspect
        self.assertGreaterEqual(outline.FOLLOWUP_RULES_VERSION, 2)
        self.assertIn("'rules': FOLLOWUP_RULES_VERSION", inspect.getsource(outline.followup))


if __name__ == '__main__':
    unittest.main()

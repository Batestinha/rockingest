"""A place the owner holds under one record is never sent again under another (Serra da Freita, 2026-11-21: an outline
written after delivery re-identified the delivered sector, area and region; only a colliding parking alias kept a second
set of containers from the owner)."""
import inspect
import unittest

from rockingest_engine import climb_assembly
from rockingest_engine.climb_assembly import changed_chain, reparented_existing, unresolved_context_identity

SOURCE = 'a37230ff-ae85-4623-8b03-01c23b9ed225'
OLD, NODE, LEGACY = 'e1e6d8bf', 'a7ba38bb-node', '2883ac15-legacy'


def owner(kind='SECTOR'):
    return {'aliases': [[f'climbing_ingest:{SOURCE}:{LEGACY}', OLD], [f'{SOURCE}:{LEGACY}', OLD]],
            'records': [{'record': {'id': OLD, 'kind': kind}, 'contributions': []}], 'heads': []}


def candidate(sector_id, sources=(NODE, LEGACY), source=SOURCE, **extra):
    sector = {'id': sector_id, 'aliases': [f'climbing_ingest:{SOURCE}:{NODE}'], **extra,
              'fields': {'kind': 'SECTOR', 'sources': [{'sourceId': source, 'subjectId': s} for s in sources]}}
    climb = {'id': 'climb', 'aliases': [], 'fields': {'kind': 'PROBLEM', 'sources': [{'sourceId': SOURCE, 'subjectId': 'c1'}]}}
    return {'records': [climb, sector], 'errors': []}


class OnePlaceOneRecord(unittest.TestCase):
    def test_the_serra_da_freita_shape_is_held(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), owner(), SOURCE),
                         ['context_identity_unresolved:4a0cd923'])

    def test_the_place_kept_on_its_delivered_record_goes(self):
        self.assertEqual(unresolved_context_identity(candidate(OLD), owner(), SOURCE), [])

    def test_a_genuinely_new_place_goes(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', sources=(NODE,)), owner(), SOURCE), [])
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), {'aliases': [], 'records': []}, SOURCE), [])

    def test_a_reading_held_as_another_kind_is_not_this_place(self):
        # An earlier rock reading inside the sector (INSIDE) is the boulder's record, not a second sector.
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), owner('BOULDER'), SOURCE), [])

    def test_another_sources_subject_and_a_reference_are_not_judged_here(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', source='other-source'), owner(), SOURCE), [])
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', referenceRevision=3), owner(), SOURCE), [])

    def test_checked_before_the_assembly_state_is_decided(self):
        source = inspect.getsource(climb_assembly.persist_candidate)
        guard = source.index("unresolved_context_identity(candidate, owner, version['source_id'])")
        self.assertLess(guard, source.index("state = 'failed' if any(e.startswith('assembly_failed:')"))
        self.assertLess(guard, source.index('queue(db, version, payload, owner)'))


def chain(**ids):
    records = [{'id': 'climb', 'fields': {'kind': 'PROBLEM'}, 'aliases': ['climbing_ingest:s:c']}]
    for kind, value in ids.items():
        record_id, *flags = value if isinstance(value, tuple) else (value,)
        record = {'id': record_id, 'fields': {'kind': kind.upper()}, 'aliases': [] if 'placeholder' in flags else [f'climbing_ingest:s:{record_id}']}
        if 'reference' in flags:
            record = {**record, 'aliases': [], 'referenceRevision': 2}
        records.append(record)
    return records


class APlaceADeliveredClimbSitsInKeepsItsRecord(unittest.TestCase):
    def candidate(self, retired=(), **ids):
        return {'id': 'climb', 'records': chain(**ids), 'retireLegacyContext': [{'id': r} for r in retired], 'errors': []}

    def test_a_re_identified_or_renamed_container_waits_with_its_reason(self):
        delivered = chain(region='eeb63bff', area='76286810', sector='e1e6d8bf')
        got = changed_chain(self.candidate(region='b44783aa', area='76286810', sector='4a0cd923'), delivered)
        self.assertEqual(got, ['context_identity_changed:REGION:eeb63bff->b44783aa', 'context_identity_changed:SECTOR:e1e6d8bf->4a0cd923'])
        # pdurso: the delivered region "Serra da Estrela" would become the outline's "Pedra do Urso".
        self.assertEqual(changed_chain(self.candidate(region='1776c092'), chain(region='f5a4f7b1')),
                         ['context_identity_changed:REGION:f5a4f7b1->1776c092'])

    def test_the_same_places_or_a_climb_never_delivered_go(self):
        self.assertEqual(changed_chain(self.candidate(sector='e1e6d8bf'), chain(sector='e1e6d8bf')), [])
        self.assertEqual(changed_chain(self.candidate(sector='4a0cd923'), None), [])

    def test_leaving_a_placeholder_or_a_retired_record_and_a_new_level_are_not_changes(self):
        self.assertEqual(changed_chain(self.candidate(sector='380f3205'), chain(sector=('ca0aa577', 'placeholder'))), [])
        self.assertEqual(changed_chain(self.candidate(retired=['e1e6d8bf'], sector='4a0cd923'), chain(sector='e1e6d8bf')), [])
        self.assertEqual(changed_chain(self.candidate(sector='e1e6d8bf', cliff='bb2ff01d'), chain(sector='e1e6d8bf')), [])
        self.assertEqual(changed_chain(self.candidate(sector='e1e6d8bf'), chain(sector='e1e6d8bf', area='76286810')), [])

    def test_a_reference_replaced_by_a_new_container_waits(self):
        self.assertEqual(changed_chain(self.candidate(area='439e3730'), chain(area=('other-source-area', 'reference'))),
                         ['context_identity_changed:AREA:other-source-area->439e3730'])

    def test_checked_before_any_record_revision_is_written(self):
        source = inspect.getsource(climb_assembly.persist_candidate)
        check = source.index("changed = changed_chain(candidate, delivered['records'] if delivered else None, dict(owner.get('aliases') or []))")
        self.assertLess(check, source.index('INSERT INTO climb_record_revisions'))
        self.assertLess(check, source.index('queue(db, version, payload, owner)'))
        self.assertIn("('pending', Jsonb(candidate), identifier)", source[check:check + 400])


class ABoulderAndACliffAreOneRock(unittest.TestCase):
    """sidecar-e7, 2026-11-21: an outline correcting a delivered boulder to a cliff (or back) must not put a second
    rock beside the first; the user's rule (11-20) keeps the record through a kind correction."""

    def test_a_rock_read_again_as_the_other_kind_waits(self):
        candidate = {'id': 'climb', 'records': chain(sector='s1', cliff='new-cliff'), 'retireLegacyContext': [], 'errors': []}
        self.assertEqual(changed_chain(candidate, chain(sector='s1', boulder='live-boulder')),
                         ['context_identity_changed:ROCK:live-boulder->new-cliff'])
        same = {'id': 'climb', 'records': chain(sector='s1', cliff='live-boulder'), 'retireLegacyContext': [], 'errors': []}
        self.assertEqual(changed_chain(same, chain(sector='s1', boulder='live-boulder')), [], 'the kept record, kind corrected')

    def test_the_owners_boulder_and_a_new_cliff_for_the_same_reading_is_held(self):
        rock = {'id': 'new-cliff', 'aliases': [], 'fields': {'kind': 'CLIFF', 'sources': [{'sourceId': SOURCE, 'subjectId': LEGACY}]}}
        self.assertEqual(unresolved_context_identity({'records': [rock]}, owner('BOULDER'), SOURCE),
                         ['context_identity_unresolved:new-cliff'])
        sector = {'id': 'new-sector', 'aliases': [], 'fields': {'kind': 'SECTOR', 'sources': [{'sourceId': SOURCE, 'subjectId': LEGACY}]}}
        self.assertEqual(unresolved_context_identity({'records': [sector]}, owner('BOULDER'), SOURCE), [], 'a rock inside a sector')


class AnArchivedTwinIsAMergeNotAHold(unittest.TestCase):
    """Cabo, 2026-11-21: archived twins (region d145ff1b, cliff b25b984c) still own legacy aliases of live records;
    holding every climb sent to the live record would stop the source for a merge's work."""

    def snapshot(self, ours_stage='DEVELOPMENT_ADVANCED', theirs_stage='ARCHIVED', ours=True):
        records = [{'record': {'id': OLD, 'kind': 'SECTOR', 'stage': theirs_stage}, 'contributions': []}]
        if ours:
            records.append({'record': {'id': 'live-sector', 'kind': 'SECTOR', 'stage': ours_stage}, 'contributions': []})
        return {'aliases': owner()['aliases'], 'records': records, 'heads': []}

    def test_sent_to_the_live_record_beside_an_archived_twin_goes(self):
        self.assertEqual(unresolved_context_identity(candidate('live-sector'), self.snapshot(), SOURCE), [])

    def test_a_new_record_beside_an_archived_twin_or_a_live_one_beside_a_live_twin_waits(self):
        self.assertEqual(unresolved_context_identity(candidate('brand-new'), self.snapshot(ours=False), SOURCE),
                         ['context_identity_unresolved:brand-new'], 'a new record would revive or duplicate')
        self.assertEqual(unresolved_context_identity(candidate('live-sector'), self.snapshot(theirs_stage='DEVELOPMENT_ADVANCED'), SOURCE),
                         ['context_identity_unresolved:live-sector'], 'two live records: a real duplicate')

    def test_our_own_archived_record_revived_beside_archived_holders_goes(self):
        # Cabo's Ultramar shape: our sector and the other holder of its reading are both archived; nothing live holds it.
        self.assertEqual(unresolved_context_identity(candidate('live-sector'), self.snapshot(ours_stage='ARCHIVED'), SOURCE), [])
        self.assertEqual(unresolved_context_identity(candidate('live-sector'),
                                                     self.snapshot(ours_stage='ARCHIVED', theirs_stage='DEVELOPMENT_ADVANCED'), SOURCE),
                         ['context_identity_unresolved:live-sector'], 'a live other holder: reviving would duplicate it')


class AMergedRecordIsTheSamePlace(unittest.TestCase):
    def test_a_delivered_record_merged_into_the_new_one_is_no_change(self):
        # Placa Deitada: delivered on b25b984c, which the owner merges into the live cb4871ec.
        candidate = {'id': 'climb', 'records': chain(sector='s1', cliff='cb4871ec'), 'retireLegacyContext': [], 'errors': []}
        delivered = chain(sector='s1', cliff='b25b984c')
        self.assertEqual(changed_chain(candidate, delivered, {'b25b984c': 'cb4871ec'}), [])
        self.assertEqual(changed_chain(candidate, delivered, {}), ['context_identity_changed:ROCK:b25b984c->cb4871ec'])
        self.assertEqual(changed_chain(candidate, delivered, {'b25b984c': 'elsewhere'}),
                         ['context_identity_changed:ROCK:b25b984c->cb4871ec'], 'merged into another record')


class ALivePlaceIsNotMovedUnderANewOne(unittest.TestCase):
    """Peninha, 2026-11-21: never-delivered climbs would have moved the live AREA "Peninha" from the region
    "Serra de Sintra" to a new region "Peninha"."""

    def owner(self, stage='DEVELOPMENT_ADVANCED', placeholder_parent=False):
        aliases = [] if placeholder_parent else [['climbing_ingest:s:serra-de-sintra', '48a640f1']]
        return {'aliases': aliases, 'heads': [], 'records': [
            {'record': {'id': 'd6923aee', 'kind': 'AREA', 'parentId': '48a640f1', 'stage': stage}, 'contributions': []},
            {'record': {'id': '48a640f1', 'kind': 'REGION', 'parentId': None, 'stage': 'DEVELOPMENT_ADVANCED'}, 'contributions': []},
            {'record': {'id': 'other-region', 'kind': 'REGION', 'parentId': None, 'stage': 'DEVELOPMENT_ADVANCED'}, 'contributions': []}]}

    def candidate(self, parent):
        return {'records': [{'id': 'climb', 'fields': {'kind': 'PROBLEM', 'parentId': 'rock'}},
                            {'id': 'd6923aee', 'fields': {'kind': 'AREA', 'parentId': parent}},
                            {'id': '804b3083', 'fields': {'kind': 'REGION', 'parentId': None}}]}

    def test_the_peninha_shape_waits(self):
        self.assertEqual(reparented_existing(self.candidate('804b3083'), self.owner()),
                         ['context_parent_changed:d6923aee:48a640f1->804b3083'])

    def test_the_same_parent_a_move_between_held_records_or_an_archived_record_go(self):
        self.assertEqual(reparented_existing(self.candidate('48a640f1'), self.owner()), [])
        self.assertEqual(reparented_existing(self.candidate('other-region'), self.owner()), [])
        self.assertEqual(reparented_existing(self.candidate('804b3083'), self.owner('ARCHIVED')), [])

    def test_leaving_a_generated_placeholder_is_not_a_move(self):
        # A live boulder leaving "Unlocated · sector" (no source alias) for the guide's own new sector.
        self.assertEqual(reparented_existing(self.candidate('804b3083'), self.owner(placeholder_parent=True)), [])

    def test_leaving_a_referenced_region_another_source_read_is_a_move(self):
        # The live area sits under a region this source only references (not among its records, no alias here).
        owner = {'aliases': [], 'heads': [], 'records': [
            {'record': {'id': 'd6923aee', 'kind': 'AREA', 'parentId': 'book-region', 'stage': 'DEVELOPMENT_ADVANCED'}, 'contributions': []}]}
        self.assertEqual(reparented_existing(self.candidate('804b3083'), owner),
                         ['context_parent_changed:d6923aee:book-region->804b3083'])

    def test_checked_with_the_identity_guard(self):
        source = inspect.getsource(climb_assembly.persist_candidate)
        self.assertIn("moved = reparented_existing(candidate, owner)", source)
        self.assertIn("passed = set(approved_moves(db, moved, candidate))", source)
        self.assertIn("unresolved_context_identity(candidate, owner, version['source_id']) + moved", source)


RECORD, OLD_AREA, GROUP, REGION = ('c2b62a3c-0000-5000-8000-000000000001', '261fe570-0000-5000-8000-000000000002',
                                   '5c145ff8-0000-5000-8000-000000000003', '48a640f1-0000-5000-8000-000000000004')


class Decisions:
    """The audit rows the guard reads: (resource, action, from, to) -> the latest decision's details."""

    def __init__(self, *decisions):
        self.rows = {(d['record'], d['from'], d['to']): d for d in decisions}
        self.asked = []

    def execute(self, sql, params):
        self.asked.append((sql, params))
        resource, action, old, new = params
        assert action == climb_assembly.MOVE_DECIDED
        found = self.rows.get((resource, old, new))
        return type('Result', (), {'fetchone': lambda self: found and {'details': found}})()


class AnApprovedMovePasses(unittest.TestCase):
    """Purgatório, 2026-11-21: the guide's group "10.5 Prison, Fortaleza & Terraço" becomes an AREA beside Tapada (the
    user's 11-08 four-level rule, pp. 438-439). The owner holds the sector Prison under Tapada and cannot judge the move;
    a person's recorded decision on exactly this reading lets it pass (sidecar-e7)."""

    def candidate(self, group_name='Prison, Fortaleza & Terraço', group_parent=REGION):
        return {'records': [{'id': 'climb', 'fields': {'kind': 'PROBLEM', 'parentId': 'rock'}},
                            {'id': RECORD, 'fields': {'kind': 'SECTOR', 'name': 'Prison', 'parentId': GROUP}},
                            {'id': GROUP, 'fields': {'kind': 'AREA', 'name': group_name, 'parentId': group_parent}},
                            {'id': REGION, 'referenceRevision': 'r1'}]}

    def hold(self):
        return f'context_parent_changed:{RECORD}:{OLD_AREA}->{GROUP}'

    def decision(self, candidate, decision='approved', digest=None):
        return {'decision': decision, 'record': RECORD, 'from': OLD_AREA, 'to': GROUP,
                'digest': digest or climb_assembly.move_digest(candidate, RECORD, GROUP)}

    def test_an_approval_for_this_reading_passes_the_move(self):
        candidate = self.candidate()
        self.assertEqual(climb_assembly.approved_moves(Decisions(self.decision(candidate)), [self.hold()], candidate), [self.hold()])

    def test_no_decision_still_holds(self):
        self.assertEqual(climb_assembly.approved_moves(Decisions(), [self.hold()], self.candidate()), [])

    def test_a_re_read_that_changes_the_move_lapses_the_approval(self):
        approved = Decisions(self.decision(self.candidate()))
        for changed in (self.candidate(group_name='Prison & Fortaleza'), self.candidate(group_parent='another-region')):
            self.assertEqual(climb_assembly.approved_moves(approved, [self.hold()], changed), [], changed)

    def test_other_fields_of_the_records_take_no_part(self):
        candidate = self.candidate()
        approved = Decisions(self.decision(candidate))
        candidate['records'][1]['fields']['servedByParking'] = 'p1'
        self.assertEqual(climb_assembly.approved_moves(approved, [self.hold()], candidate), [self.hold()])

    def test_the_latest_decision_revoked_holds_again(self):
        candidate = self.candidate()
        self.assertEqual(climb_assembly.approved_moves(Decisions(self.decision(candidate, 'revoked')), [self.hold()], candidate), [])

    def test_an_approval_covers_only_its_own_move(self):
        candidate = self.candidate()
        other = f'context_parent_changed:{RECORD}:{OLD_AREA}->elsewhere-0000'
        decided = Decisions(self.decision(candidate))
        self.assertEqual(climb_assembly.approved_moves(decided, [self.hold(), other], candidate), [self.hold()])
        self.assertEqual(climb_assembly.approved_moves(decided, ['context_identity_unresolved:x'], candidate), [])


if __name__ == '__main__':
    unittest.main()

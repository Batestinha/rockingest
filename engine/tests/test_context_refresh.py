"""Context refresh (e7, 2026-11-21): a delivered climb held on content keeps pinning walks its sector no longer has
(Ponta Atlântica: 4 routes held on unverified values kept 7 stale approaches, so users saw 11 walks instead of 4). The
climb's last delivered head goes again with its values unchanged, minus any retracted, and the sector's CURRENT context
as a newer sibling delivery carries it, releasing the stale records. Only context and retractions may differ."""
import unittest

from rockingest_engine import climb_retraction as refresh
from rockingest_engine.climb_assembly import EvidenceChanged, stable_id, wire_digest

STALE = ['12e44765', 'ab7c24b3', 'e4e97be4', '3511fdeb', '6749708c', '7fb10b84', '9236be24']
CURRENT = ['a1', 'a2', 'a3', 'a4']


def record(identifier, kind, revision, **fields):
    return {'id': identifier, 'revision': revision, 'aliases': [], 'replaces': [], 'evidenceIds': [],
            'fields': {'kind': kind, 'name': identifier, **fields}}


def payload(climb_id, approaches, revision_id, *, sector_revision=2, gear='Good', climb_kind='ROUTE'):
    climb = record(climb_id, climb_kind, 3, climb={'sectorId': 'sector'}, description='A fine slab.',
                   roped={'gearNotes': gear, 'boltCount': None, 'schemaVersion': 1})
    records = [climb, record('rock-' + climb_id, 'CLIFF', 1), record('sector', 'SECTOR', sector_revision, container={'access': approaches}),
               record('area', 'AREA', 2)] + [record(a, 'APPROACH', 1) for a in approaches]
    return {'schemaVersion': 2, 'contract': 'c', 'idempotencyKey': 'k-' + revision_id, 'sourceId': 'src', 'sourceDocumentId': 'v1',
            'sourceSha256': 'h', 'climbId': climb_id, 'revision': 4, 'revisionId': revision_id, 'previousRevisionId': None,
            'operation': 'UPSERT', 'records': records, 'approvals': [], 'sources': [], 'releaseContextIds': [], 'withdrawal': None,
            'retireLegacyContext': [], 'assembly': {'id': 'a-' + revision_id, 'recipe': 'x', 'rulesVersion': 6, 'dependencySha256': 'd',
                                                     'completedAt': 't', 'assessmentIds': []}}


BASE = payload('route', STALE, 'r4')
SIBLING = payload('sibling', CURRENT, 's9', sector_revision=5)
HEAD = {'climb_id': 'route', 'operation': 'UPSERT', 'revision': 4, 'revision_id': 'r4',
        'context_ids': [r['id'] for r in BASE['records'] if r['id'] != 'route']}


def revisions(*payloads):
    out = {}
    for p in payloads:
        for r in p['records']:
            out[r['id']] = {'revision': r['revision'], 'accepted_revision': r['revision'],
                            'content_sha256': wire_digest({k: v for k, v in r.items() if k != 'revision'})}
    return out


def build(base=BASE, held=(), current=SIBLING, revs=None):
    return refresh.build(base, HEAD, list(held), revs if revs is not None else revisions(base, SIBLING), current=current,
                         next_revision=lambda record_id, hashed: 3 if hashed == wire_digest({k: v for k, v in base['records'][0].items()
                                                                                              if k != 'revision'}) else 4,
                         stable_id=stable_id, wire_digest=wire_digest)


class PontaAtlanticasStaleWalksLeave(unittest.TestCase):
    def test_a_the_seven_stale_walks_are_released_and_the_four_current_ones_go(self):
        envelope, reason = build()
        self.assertIsNone(reason)
        sent = envelope['payload']
        approaches = sorted(r['id'] for r in sent['records'] if r['fields']['kind'] == 'APPROACH')
        self.assertEqual(approaches, CURRENT)
        self.assertEqual(sorted(sent['releaseContextIds']), sorted(STALE))
        climb = next(r for r in sent['records'] if r['id'] == 'route')
        self.assertEqual((climb['fields'], climb['revision']), (BASE['records'][0]['fields'], 3), 'its values and revision unchanged')
        self.assertEqual(next(r for r in sent['records'] if r['id'] == 'sector'), SIBLING['records'][2], "the sibling's sector, exactly")
        self.assertIn('rock-route', [r['id'] for r in sent['records']], 'its own rock stays')
        self.assertNotIn('rock-sibling', [r['id'] for r in sent['records']])
        self.assertEqual(envelope['retraction']['contextFrom'], {'revisionId': 's9'})

    def test_b_a_head_already_current_sends_nothing(self):
        current = payload('route', CURRENT, 'r4')
        self.assertEqual(refresh.build(current, {**HEAD, 'context_ids': []}, [], revisions(current, SIBLING), current=SIBLING,
                                       next_revision=lambda *_: 3, stable_id=stable_id, wire_digest=wire_digest), (None, 'context_current'))

    def test_c_a_retraction_and_a_context_change_together(self):
        envelope, reason = build(held=[('f1', 'protection', 'Good')])
        self.assertIsNone(reason)
        climb = next(r for r in envelope['payload']['records'] if r['id'] == 'route')
        self.assertEqual(climb['fields']['roped']['gearNotes'], '')
        self.assertEqual(climb['revision'], 4, 'a changed climb record takes its next revision')
        self.assertEqual(sorted(envelope['payload']['releaseContextIds']), sorted(STALE))
        self.assertEqual(envelope['retraction']['heldFactIds'], ['f1'])

    def test_a_re_identified_container_or_an_unaccepted_sibling_record_is_never_swapped(self):
        moved = payload('sibling', CURRENT, 's9')
        moved['records'][3] = record('other-area', 'AREA', 2)
        self.assertEqual(build(current=moved, revs=revisions(BASE, moved)), (None, 'context_identity_changed'))
        revs = revisions(BASE, SIBLING)
        revs['a1'] = {**revs['a1'], 'accepted_revision': None}
        self.assertEqual(build(revs=revs), (None, 'context_unsettled'))


class TheSealProvesOnlyContextAndRetractionsDiffer(unittest.TestCase):
    def db(self, base, sibling):
        class R:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

            def fetchall(self):
                return []

        class Db:
            def execute(self, sql, params=None):
                if 'climb_outbox' in sql:
                    return R({'payload': sibling if params[0] == 'sibling-outbox' else base})
                return R(None)
        return Db()

    def candidate(self, envelope):
        return {'retraction': {**envelope['retraction'], 'baseOutboxId': 'base-outbox', 'contextOutboxId': 'sibling-outbox'}}

    def test_the_refresh_as_built_passes(self):
        envelope, _ = build()
        refresh.verify(self.db(BASE, SIBLING), {'payload': envelope['payload']}, self.candidate(envelope))

    def test_d_a_value_differing_from_the_head_is_refused(self):
        envelope, _ = build()
        changed = {**envelope['payload'], 'records': [
            {**r, 'fields': {**r['fields'], 'description': 'A different slab.'}} if r['id'] == 'route' else r
            for r in envelope['payload']['records']]}
        with self.assertRaises(EvidenceChanged):
            refresh.verify(self.db(BASE, SIBLING), {'payload': changed}, self.candidate(envelope))

    def test_a_context_record_not_the_siblings_or_a_foreign_release_is_refused(self):
        envelope, _ = build()
        altered = {**envelope['payload'], 'records': [
            {**r, 'fields': {**r['fields'], 'name': 'Invented walk'}} if r['id'] == 'a1' else r for r in envelope['payload']['records']]}
        with self.assertRaises(EvidenceChanged):
            refresh.verify(self.db(BASE, SIBLING), {'payload': altered}, self.candidate(envelope))
        foreign = {**envelope['payload'], 'releaseContextIds': [*envelope['payload']['releaseContextIds'], 'someone-elses']}
        with self.assertRaises(EvidenceChanged):
            refresh.verify(self.db(BASE, SIBLING), {'payload': foreign}, self.candidate(envelope))


class WhichHeadsAreStale(unittest.TestCase):
    def test_older_heads_whose_walks_differ_from_the_sectors_newest(self):
        heads = [{'source_id': 's', 'climb_id': c, 'op': 'UPSERT', 'sector': 'pa', 'delivered_at': t, 'access': a}
                 for c, t, a in (('old1', 1, STALE), ('old2', 2, STALE), ('new', 9, CURRENT), ('same', 5, CURRENT))]
        heads.append({'source_id': 's', 'climb_id': 'gone', 'op': 'WITHDRAW', 'sector': 'pa', 'delivered_at': 10, 'access': []})
        self.assertEqual(refresh.stale_heads(heads), [('s', 'old1'), ('s', 'old2')])


if __name__ == '__main__':
    unittest.main()

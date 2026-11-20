"""A retired reviewer's approval of a value the owner already holds is restored, paced, and only that (2026-11-20)."""
import unittest
from unittest.mock import patch

import test_engine as fixtures
from psycopg.types.json import Jsonb
from rockingest_engine import auto_publish, fact_revisions
from rockingest_engine.db import connect, uid


class TheWakeIsPaced(unittest.TestCase):
    """reconfirm takes whole subjects while the climbs they wake fit the window's room."""

    def run_pass(self, wakes, recent=0, facts_per_subject=2):
        facts = [{'id': f'{s}-{i}', 'reconfirm_subject': s, 'fact_sha256': 'x'} for s in wakes for i in range(facts_per_subject)]
        delivered = {}

        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return {'n': recent} if 'sum((details' in sql else {'?column?': 1}
                return R()
        with patch.object(auto_publish, 'reconfirmable', return_value=facts), \
                patch.object(auto_publish, 'lapsed_versions', return_value=frozenset({'v'})), \
                patch.object(auto_publish, 'woken', return_value={s: set(c) for s, c in wakes.items()}), \
                patch.object(auto_publish, 'deliver', side_effect=lambda db, version, chosen, reason: delivered.update(
                    facts=chosen, reason=reason) or 'request-1'), \
                patch.object(auto_publish, 'audit') as audit:
            auto_publish._reconfirm_empty.clear()
            auto_publish._reconfirm_list.clear()
            request = auto_publish.reconfirm(Db(), {'id': 'v', 'source_id': 's'})
        return request, delivered, audit

    def test_subjects_are_taken_whole_until_the_room_is_full(self):
        wakes = {'a': [f'a{i}' for i in range(200)], 'b': [f'b{i}' for i in range(150)], 'c': ['c1'], 'd': []}
        request, delivered, audit = self.run_pass(wakes)
        self.assertEqual(request, 'request-1')
        self.assertEqual({f['reconfirm_subject'] for f in delivered['facts']}, {'a', 'c', 'd'}, 'b would pass 300')
        self.assertEqual(delivered['reason'], auto_publish.RECONFIRM_REASON)
        self.assertEqual(audit.call_args.args[4]['climbs'], 201)

    def test_a_subject_larger_than_the_room_goes_alone_into_an_empty_window(self):
        request, delivered, _ = self.run_pass({'big': [f'x{i}' for i in range(500)], 'small': ['s1']})
        self.assertEqual({f['reconfirm_subject'] for f in delivered['facts']}, {'big'})
        request, delivered, _ = self.run_pass({'big': [f'x{i}' for i in range(500)]}, recent=10)
        self.assertIsNone(request, 'not into a window already used')

    def test_a_full_window_waits(self):
        request, delivered, _ = self.run_pass({'a': ['a1']}, recent=auto_publish.RECONFIRM_CLIMBS)
        self.assertIsNone(request)
        self.assertEqual(delivered, {})


class TheListIsReadOnceAWindow(unittest.TestCase):
    """ingestion speed, 2026-11-20: the full read cost 5-9 s and 3.4 GB of buffers a call on Cabo da Roca."""

    def passes(self, clocks, still_current=None):
        facts = [{'id': f'{s}-0', 'reconfirm_subject': s, 'fact_sha256': 'x'} for s in ('a', 'b', 'c')]
        reads, delivered = [], []

        def reconfirmable(db, version_id, source_id, limit=None, only=None):
            reads.append(only)
            if only is None:
                return list(facts)
            return [f for f in facts if f['id'] in only and (still_current is None or f['id'] in still_current)]

        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return {'n': 0} if 'sum((details' in sql else {'?column?': 1}
                return R()
        auto_publish._reconfirm_empty.clear()
        auto_publish._reconfirm_list.clear()
        with patch.object(auto_publish, 'reconfirmable', side_effect=reconfirmable), \
                patch.object(auto_publish, 'lapsed_versions', return_value=frozenset({'v'})), \
                patch.object(auto_publish, 'woken', return_value={'a': {'w' + str(i) for i in range(200)},
                                                                  'b': {'x' + str(i) for i in range(200)}, 'c': {'y'}}), \
                patch.object(auto_publish, 'deliver', side_effect=lambda db, version, chosen, reason: delivered.append(
                    [f['id'] for f in chosen]) or 'request'), patch.object(auto_publish, 'audit'):
            for at in clocks:
                auto_publish.reconfirm(Db(), {'id': 'v', 'source_id': 's'}, clock=lambda: at)
        return reads, delivered

    def test_batches_come_from_one_read_and_each_is_checked_again_before_it_leaves(self):
        reads, delivered = self.passes([0, 1, 2])
        self.assertEqual([r is None for r in reads].count(True), 1, 'one full read in the window, even once it is done')
        self.assertEqual(delivered, [['a-0', 'c-0'], ['b-0']], 'whole subjects within the room, then the rest')
        self.assertEqual(sorted(sorted(r) for r in reads if r is not None), [['a-0', 'c-0'], ['b-0']])

    def test_a_fact_decided_since_the_read_is_not_reconfirmed(self):
        _reads, delivered = self.passes([0], still_current={'c-0'})
        self.assertEqual(delivered, [['c-0']])

    def test_the_list_is_read_again_after_its_window(self):
        reads, _delivered = self.passes([0, auto_publish.RECONFIRM_REREAD_SECONDS + 1])
        self.assertEqual([r is None for r in reads].count(True), 2)


class OnlyVersionsWithALapsedApproval(unittest.TestCase):
    """b9, 2026-11-20: ~90 automatic versions, nearly all with nothing lapsed, were each read every window."""

    def setUp(self):
        auto_publish._lapsed_versions.update(at=None, ids=frozenset())
        auto_publish._reconfirm_empty.clear()
        auto_publish._reconfirm_list.clear()

    def db(self, versions, seen):
        class Rows(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return {'n': 0}

        class Db:
            def execute(self, sql, params=None):
                if 'FROM retired_reviewers rr JOIN decisions' in sql:
                    seen.append(sql)
                    return Rows({'version_id': v} for v in versions)
                return Rows([{'?column?': 1}])
        return Db()

    def test_a_version_with_nothing_lapsed_is_never_read(self):
        seen = []
        with patch.object(auto_publish, 'reconfirmable', side_effect=AssertionError('read a version with nothing lapsed')):
            self.assertIsNone(auto_publish.reconfirm(self.db(['other'], seen), {'id': 'v', 'source_id': 's'}, clock=lambda: 0))

    def test_the_set_is_read_once_a_window_for_every_source(self):
        seen = []
        db = self.db(['v1'], seen)
        with patch.object(auto_publish, 'reconfirmable', return_value=[]):
            for version, at in (('v1', 0), ('v2', 1), ('v3', 2), ('v1', auto_publish.RECONFIRM_REREAD_SECONDS + 3)):
                auto_publish.reconfirm(db, {'id': version, 'source_id': 's'}, clock=lambda at=at: at)
        self.assertEqual(len(seen), 2, 'once, and again after its window')


class Restored(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    def setUp(self):
        # The versions with a lapsed approval are cached for a window (auto_publish.lapsed_versions); each fixture is new.
        auto_publish._lapsed_versions.update(at=None, ids=frozenset())
        fixtures.PersistenceTests.setUp(self)
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def lapsed(self, db, *, delivered=True, same=True, uncertain=False, automatic=True, uploader=True):
        """A ready fact approved by a since retired reviewer, its subject held by an open reading."""
        source, base = self.ready_fact()
        version = db.execute('SELECT * FROM versions WHERE id=%s', (base['version_id'],)).fetchone()
        subject = fact_revisions.bind_subject(db, source['id'], {'key': base['subject_key']})
        fact_revisions.materialize(db, base, subject_id=subject,
                                   observation=fact_revisions.observation_id(db, source['id'], subject, base['field']))
        fact = db.execute('SELECT * FROM facts WHERE id=%s', (base['id'],)).fetchone()
        reviewer, request = uid(), uid()
        db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256,state,authorization_id)
            VALUES(%s,%s,%s,'a',%s,'{}','a','committed',%s)''', (request, source['id'], reviewer, Jsonb({'kind': 'review'}), uid()))
        db.execute('''INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id,workflow_id,state)
            VALUES(%s,%s,'{}','a',%s,'w',%s)''', (request, version['id'], uid(), 'delivered' if delivered else 'reviewed'))
        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
            VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,'')''', (uid(), request, fact['id'], reviewer,
            fact['fact_sha256'] if same else 'b' * 64, fact['evidence_sha256'], Jsonb(fact['value'])))
        db.execute('''INSERT INTO retired_reviewers(user_id,reason,evidence,request_id) VALUES(%s,'Retired fixture cohort','{}','fixture')''',
                   (reviewer,))
        root, revision = uid(), uid()
        db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active') ON CONFLICT DO NOTHING", (version['id'],))
        db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
            VALUES(%s,%s,'fixture:held',%s,'[]',1,'repairing')''', (root, version['id'], 'a' * 64))
        db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
            VALUES(%s,%s,%s,%s,'[]')''', (revision, root, base['unit_id'], 'b' * 64))
        db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
            VALUES(%s,'claim:held','c',%s,%s)''', (root, fact['id'], revision))
        db.execute('UPDATE facts SET uncertain=%s WHERE id=%s', (uncertain, fact['id']))
        db.execute('UPDATE sources SET auto_publish=%s,actor_id=%s WHERE id=%s',
                   (automatic, source['actor_id'] if uploader else None, source['id']))
        auto_publish._reconfirm_empty.clear()
        auto_publish._reconfirm_list.clear()
        return version, db.execute('SELECT * FROM facts WHERE id=%s', (fact['id'],)).fetchone(), reviewer

    def ids(self, rows):
        return {str(r['id']) for r in rows}

    def test_unchanged_delivered_and_clean_is_reconfirmed_without_waiting_for_settlement(self):
        with connect() as db:
            version, fact, reviewer = self.lapsed(db)
            self.assertNotIn(str(fact['id']), self.ids(auto_publish.clean_facts(db, version['id'])), 'its subject is held')
            self.assertIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])))
            request = auto_publish.reconfirm(db, version)
            self.assertTrue(request)
            decision = db.execute('''SELECT d.*,q.input,q.payload FROM decisions d JOIN decision_requests q ON q.id=d.request_id
                WHERE d.fact_id=%s AND d.request_id=%s''', (fact['id'], request)).fetchone()
            self.assertTrue(decision['note'].startswith('Automatic: reconfirmed'))
            self.assertEqual(decision['fact_sha256'], fact['fact_sha256'], 'the exact value the owner holds')
            self.assertTrue(decision['input'].get('system'))
            self.assertNotEqual(str(decision['actor_id']), reviewer, 'never the retired reviewer')
            self.assertNotEqual(decision['payload']['submittedByUserId'], reviewer)
            self.assertEqual(self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])) & {str(fact['id'])}, set(),
                             'a system decision never lapses')
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action=%s", (version['id'], auto_publish.RECONFIRMED)).fetchone())
            db.rollback()

    def test_a_changed_value_a_doubt_or_a_never_delivered_approval_stays_open(self):
        for case in ({'same': False}, {'uncertain': True}, {'delivered': False}):
            with connect() as db:
                version, fact, _ = self.lapsed(db, **case)
                self.assertNotIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])), case)
                self.assertIsNone(auto_publish.reconfirm(db, version), case)
                self.assertNotIn(str(fact['id']), self.ids(auto_publish.clean_facts(db, version['id'])), 'still waits for settlement')
                db.rollback()

    def test_a_source_reviewing_every_record_keeps_them_for_a_person(self):
        with connect() as db:
            version, fact, _ = self.lapsed(db, automatic=False)
            self.assertIsNone(auto_publish.reconfirm(db, version))
            self.assertFalse(db.execute("SELECT 1 FROM decisions WHERE fact_id=%s AND note LIKE 'Automatic:%%'", (fact['id'],)).fetchone())
            db.rollback()

    def test_a_later_revision_goes_the_normal_way(self):
        with connect() as db:
            version, fact, _ = self.lapsed(db)
            successor = db.execute('UPDATE facts SET value=%s WHERE id=%s RETURNING *', (Jsonb('7B'), fact['id'])).fetchone()
            subject = db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (fact['subject_key'],)).fetchone()
            revision = db.execute('SELECT observation_id FROM source_fact_revisions WHERE id=%s', (fact['delivery_revision_id'],)).fetchone()
            fact_revisions.materialize(db, successor, subject_id=str(subject['source_subject_id']),
                                       observation=str(revision['observation_id']), successor=True)
            self.assertNotIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])),
                             'not the value the retired reviewer approved')
            db.rollback()

    def test_the_stand_in_submitter_is_never_a_retired_reviewer_while_a_current_one_exists(self):
        with connect() as db:
            version, fact, reviewer = self.lapsed(db)
            request = auto_publish.reconfirm(db, version)
            payload = db.execute('SELECT payload FROM decision_requests WHERE id=%s', (request,)).fetchone()['payload']
            uploader = str(db.execute('SELECT actor_id FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['actor_id'])
            self.assertEqual(payload['submittedByUserId'], uploader)
            # The next system delivery stands in the same person: a reconfirmation ("Automatic:") is never the stand-in.
            from rockingest_engine.place_positions import deliver
            other = db.execute('SELECT * FROM facts WHERE id=%s', (fact['id'],)).fetchone()
            again = deliver(db, version, [other], 'fixture next delivery')
            self.assertEqual(db.execute('SELECT payload FROM decision_requests WHERE id=%s', (again,)).fetchone()['payload']['submittedByUserId'], uploader)
            db.rollback()

    def test_without_a_current_decider_or_uploader_the_retired_stand_in_is_kept_and_said_once(self):
        with connect() as db:
            version, fact, reviewer = self.lapsed(db, uploader=False)
            request = auto_publish.reconfirm(db, version)
            self.assertTrue(request, 'deliveries never stop for it')
            payload = db.execute('SELECT payload FROM decision_requests WHERE id=%s', (request,)).fetchone()['payload']
            self.assertEqual(payload['submittedByUserId'], reviewer)
            said = db.execute("SELECT details FROM audit WHERE resource_id=%s AND action='facts.stand_in_retired'", (version['id'],)).fetchall()
            self.assertEqual([s['details']['reason'] for s in said], ['stand-in: no current decider or uploader'])
            db.rollback()


class SentBack(unittest.TestCase):
    """A person's rejection answers the whole statement: no automatic approval brings its value back (2026-11-20)."""
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    def setUp(self):
        # The versions with a lapsed approval are cached for a window (auto_publish.lapsed_versions); each fixture is new.
        auto_publish._lapsed_versions.update(at=None, ids=frozenset())
        fixtures.PersistenceTests.setUp(self)
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact
    lapsed = Restored.lapsed
    ids = Restored.ids

    def sent_back(self, db, fact, *, decision='rejected', value=None):
        """Cabo da Roca, 11-13: another fact restates the observation at a later revision, and a person rejects it."""
        restated = self.restate(db, fact, value)
        person, request = uid(), uid()
        db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256,state,authorization_id)
            VALUES(%s,(SELECT source_id FROM versions WHERE id=%s),%s,'a',%s,'{}','a','committed',%s)''',
            (request, fact['version_id'], person, Jsonb({'kind': 'review'}), uid()))
        # Hours before anything approves the statement again (one transaction's now() never moves).
        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'Preserve the separate column meanings',now()-interval '3 hours')''',
            (uid(), request, restated['id'], person, decision, restated['fact_sha256'], restated['evidence_sha256'], Jsonb(restated['value'])))
        return restated

    def restate(self, db, fact, value=None):
        """Another fact stating the same observation, as the next revision."""
        revision = db.execute('SELECT observation_id,payload FROM source_fact_revisions WHERE id=%s',
                              (fact['delivery_revision_id'],)).fetchone()
        other = uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
            fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)''',
            (other, fact['version_id'], fact['page_id'], fact['unit_id'], fact['subject_key'], fact['subject_kind'], fact['subject_name'],
             fact['field'], Jsonb(fact['value'] if value is None else value), Jsonb(fact['citation']), 'd' * 32 + other[:32],
             fact['evidence_sha256'], fact['recipe']))
        fact_revisions.materialize(db, db.execute('SELECT * FROM facts WHERE id=%s', (other,)).fetchone(),
                                   subject_id=revision['payload']['sourceSubjectId'], observation=str(revision['observation_id']),
                                   successor=True)
        return db.execute('SELECT * FROM facts WHERE id=%s', (other,)).fetchone()

    def predicate(self, db, fact):
        return db.execute(f"SELECT {auto_publish.sent_back('r')} answered FROM source_fact_revisions r WHERE r.id=%s",
                          (fact['delivery_revision_id'],)).fetchone()['answered']

    def test_a_statement_a_person_sent_back_is_never_approved_again(self):
        import inspect
        for decision in ('rejected', 'corrected'):
            with connect() as db:
                version, fact, _ = self.lapsed(db)
                self.assertFalse(self.predicate(db, fact))
                self.assertIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])))
                self.sent_back(db, fact, decision=decision)
                self.assertTrue(self.predicate(db, fact), decision)
                self.assertNotIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])),
                                 'the owner holds the value, but a person answered the statement')
                self.assertIsNone(auto_publish.reconfirm(db, version))
                db.rollback()
        # Every automatic approval path asks the same question, whatever the mode.
        self.assertEqual(inspect.getsource(auto_publish.clean_facts).count("AND NOT {sent_back('r')}"), 1)
        self.assertEqual(inspect.getsource(auto_publish.reconfirmable).count("AND NOT {sent_back('r')}"), 1)

    def test_restating_the_rejected_value_later_is_held_and_a_new_value_is_not(self):
        with connect() as db:
            version, fact, _ = self.lapsed(db)
            self.sent_back(db, fact)
            # label_nature, 11-13: the same name restated with its place's new kind, as a later revision.
            again = self.restate(db, fact)
            self.assertTrue(self.predicate(db, again), 'the very value a person rejected')
            corrected = self.restate(db, fact, value='Bolt conditions: good; rebolted: yes')
            self.assertFalse(self.predicate(db, corrected), 'the corrected reading the person asked for goes on')
            db.rollback()

    def test_an_earlier_answer_or_a_system_one_holds_nothing(self):
        with connect() as db:
            version, fact, _ = self.lapsed(db)
            restated = self.sent_back(db, fact)
            # The person's answer was about revision 2; the corrected reading that follows it (revision 3) goes on.
            self.assertFalse(self.predicate(db, restated), 'its own decision already answers it')
            db.execute("UPDATE decision_requests SET input='{\"system\": \"fixture\"}' WHERE id=(SELECT request_id FROM decisions WHERE fact_id=%s)",
                       (restated['id'],))
            self.assertFalse(self.predicate(db, fact), 'only a person answers for the statement')
            db.rollback()

    def test_a_census_lists_and_a_withdrawal_restores_the_persons_answer(self):
        from rockingest_engine import approval_withdrawal as withdrawal, climb_assembly
        from rockingest_engine.place_positions import deliver
        with connect() as db:
            version, fact, _ = self.lapsed(db)
            self.sent_back(db, fact)
            # What happened on 11-15 and at 17:45:58: an automatic approval of the earlier revision, after the rejection.
            request = deliver(db, version, [fact], 'fixture approval after a rejection')
            revision = str(fact['delivery_revision_id'])
            self.assertIn(revision, {str(r['revision_id']) for r in climb_assembly.approved_rows(db, version['id'], revision_ids=True)})
            rows, by_source = withdrawal.census(db)
            mine = [r for r in rows if str(r['fact_id']) == str(fact['id'])]
            self.assertEqual(len(mine), 1)
            self.assertTrue(mine[0]['automatic'] and mine[0]['same_value'] and not mine[0]['withdrawn'])
            self.assertEqual(str(mine[0]['request_id']), request)
            self.assertGreaterEqual(by_source[str(version['source_id'])]['automatic'], 1)
            preview = withdrawal.withdraw(db, 'Restore the rejection', 'withdraw-fixture')
            self.assertFalse(preview['applied'])
            self.assertIsNone(db.execute('SELECT 1 FROM withdrawn_approvals WHERE decision_id=%s', (mine[0]['decision_id'],)).fetchone(),
                              'a preview writes nothing')
            with self.assertRaises(ValueError):
                withdrawal.withdraw(db, ' ', 'withdraw-fixture', apply=True)
            applied = withdrawal.withdraw(db, 'Restore the rejection', 'withdraw-fixture', apply=True)
            self.assertIn(str(mine[0]['decision_id']), {w['decisionId'] for w in applied['withdrawing']})
            kept = db.execute('SELECT * FROM withdrawn_approvals WHERE decision_id=%s', (mine[0]['decision_id'],)).fetchone()
            self.assertEqual((kept['reason'], kept['request_id'], kept['evidence']['answer']), ('Restore the rejection', 'withdraw-fixture', 'rejected'))
            self.assertTrue(db.execute('SELECT 1 FROM decisions WHERE id=%s', (mine[0]['decision_id'],)).fetchone(), 'never a silent delete')
            self.assertTrue(db.execute('SELECT 1 FROM audit WHERE action=%s AND details->>%s=%s',
                                       (withdrawal.WITHDRAWN, 'requestId', 'withdraw-fixture')).fetchone())
            self.assertNotIn(revision, {str(r['revision_id']) for r in climb_assembly.approved_rows(db, version['id'], revision_ids=True)},
                             'the approval is history: no climb cites it')
            self.assertNotIn(str(fact['id']), self.ids(auto_publish.reconfirmable(db, version['id'], version['source_id'])),
                             'and nothing approves the value again')
            again = withdrawal.withdraw(db, 'Restore the rejection', 'withdraw-fixture-2', apply=True)
            self.assertNotIn(str(mine[0]['decision_id']), {w['decisionId'] for w in again['withdrawing']}, 'once')
            db.rollback()

    def test_a_persons_own_approval_after_a_rejection_is_theirs_and_is_kept(self):
        from rockingest_engine import approval_withdrawal as withdrawal
        with connect() as db:
            version, fact, _ = self.lapsed(db)
            restated = self.sent_back(db, fact)
            person, request = uid(), uid()
            db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256,state,authorization_id)
                VALUES(%s,%s,%s,'a',%s,'{}','a','committed',%s)''', (request, version['source_id'], person, Jsonb({'kind': 'review'}), uid()))
            decision = uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,'')''', (decision, request, fact['id'], person, fact['fact_sha256'],
                                                                fact['evidence_sha256'], Jsonb(fact['value'])))
            self.assertTrue(restated)
            rows, _ = withdrawal.census(db)
            self.assertIn(decision, {str(r['decision_id']) for r in rows if not r['automatic']}, 'listed')
            applied = withdrawal.withdraw(db, 'Restore the rejection', 'withdraw-fixture', apply=True)
            self.assertNotIn(decision, {w['decisionId'] for w in applied['withdrawing']}, 'never withdrawn')
            db.rollback()



class TheStandInIsReadFromTheSourcesHumanRequests(unittest.TestCase):
    """b9, 2026-11-20: the stand-in submitter scanned every decision on each automatic delivery (twice on Cabo)."""

    def test_both_reads_go_through_the_sources_human_requests(self):
        import inspect
        from rockingest_engine import place_positions
        source = inspect.getsource(place_positions.deliver)
        start, end = source.index('stand_in = db.execute('), source.index("if actor is None and newest")
        reads = source[start:end]
        self.assertEqual(reads.count("FROM decision_requests q JOIN decisions d ON d.request_id=q.id"), 2)
        self.assertEqual(reads.count("NOT (q.input ? 'system')"), 2, 'the decision_requests_human partial index')
        self.assertNotIn('FROM decisions d JOIN facts f', reads)


if __name__ == '__main__':
    unittest.main()

import json
"""The parent reads its attachments' pages as its own evidence (contract decision A, 2026-11-19)."""
import unittest
from unittest.mock import patch

from rockingest_engine import source_attachments as attachments

SITE = 'https://www.example-guide.pt/'
SECTOR = SITE + 'sectors/a-sector'
TOPOS = 'https://www.example-guide.pt/_files/ugd/a1b2c3_fedcba9876543210fedcba9876543210.pdf'
OTHER = 'https://climbing-federation.example.org/documents/anchors.pdf'


class ACitationNamesTheDocumentHoldingItsPage(unittest.TestCase):
    def test_an_attachment_page_cites_the_attachment_and_any_other_page_is_unchanged(self):
        from rockingest_engine.interpretation_publish import source_citation
        anchor = {'id': 'a1', 'kind': 'text', 'text': 'Big Line 6a', 'sourceSha256': 'a' * 64}
        own = {'id': 'p1', 'number': 3, 'title': 'Sector', 'version_id': 'parent-version'}
        attached = {'id': 'p2', 'number': 1, 'title': 'Topos', 'version_id': 'attachment-version'}
        self.assertEqual(source_citation('parent-version', anchor, own, None)['sourceDocumentId'], 'parent-version')
        self.assertEqual(source_citation('parent-version', anchor, attached, None)['sourceDocumentId'], 'attachment-version')
        # A page row without its version keeps the old citation (and its digest).
        legacy = {k: v for k, v in own.items() if k != 'version_id'}
        self.assertEqual(source_citation('parent-version', anchor, legacy, None),
                         source_citation('parent-version', anchor, own, None))


class TheParentReadsItsAttachments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from rockingest_engine.db import migrate
        migrate()

    def guide(self, db):
        from rockingest_engine.db import uid, add_unit, stable_id
        from rockingest_engine import climb_work
        from rockingest_engine.knowledge import RECIPE
        parent, version, own_page = uid(), uid(), uid()
        db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,climb_workflow)
            VALUES(%s,%s,'web','Synthetic guide',%s,%s)""", (parent, parent, SITE, climb_work.POLICY))
        db.execute('INSERT INTO versions(id,source_id,number,current,capture_closed) VALUES(%s,%s,1,true,true)', (version, parent))
        captured = add_unit(db, version, 'capture', SECTOR, {'url': SECTOR})
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256)
            VALUES(%s,%s,%s,1,%s,'A sector','A sector. Topos (PDF).',%s,%s)''', (own_page, version, captured, SECTOR, 'f' * 64, 'c' * 64))
        db.execute("INSERT INTO interpretation_runs(version_id,recipe,state,completed_at) VALUES(%s,%s,'complete',now())", (version, RECIPE))
        own_unit = uid()
        db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
            VALUES(%s,%s,'web:sector',%s,%s,7,'complete')""", (own_unit, version, 'd' * 64, '["%s"]' % own_page))
        db.execute('UPDATE versions SET complete_at=now() WHERE id=%s', (version,))
        for url in (TOPOS, OTHER):
            pdf = stable_id(parent, url)
            db.execute('INSERT INTO discovered_pdfs(id,source_id,url,label) VALUES(%s,%s,%s,%s)', (pdf, parent, url, 'Topos'))
            db.execute('INSERT INTO pdf_referrers(pdf_id,version_id,page_url,label) VALUES(%s,%s,%s,%s)', (pdf, version, SECTOR, 'Topos'))
        db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id,blocker) VALUES(%s,%s,%s,%s,%s)',
                   (uid(), parent, version, uid(), '["original_linked_document:1"]'))
        return parent, version, own_page, own_unit

    def attachment_version(self, db, child, number, text):
        from rockingest_engine.db import uid, add_unit
        version = uid()
        db.execute('UPDATE versions SET current=false WHERE source_id=%s', (child,))
        # After the version adoption made (choose_pdf), and any edition before this one.
        db.execute('''INSERT INTO versions(id,source_id,number,current,capture_closed,complete_at,media_type)
            SELECT %s,%s,coalesce(max(number),0)+1,true,true,now(),'application/pdf' FROM versions WHERE source_id=%s''',
            (version, child, child))
        unit = add_unit(db, version, 'page', '1', {'number': 1})
        db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (unit,))
        page = uid()
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
            VALUES(%s,%s,%s,1,'Topos',%s,%s,%s)''', (page, version, unit, text, 'f' * 64, ('e%d' % number) * 32))
        return version, page

    def test_extension_retirement_wake_and_the_photo_guard(self):
        from rockingest_engine.db import connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, own_unit = self.guide(db)
            row = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
            evidence = [{'id': own_page}]
            # Before adoption the source's own topos are unread; the third-party PDF never counts.
            self.assertEqual(signals.absence_blockers(db, dict(row), 'photograph', evidence), ['original_linked_document:1'])
            self.assertEqual(signals.absence_blockers(db, dict(row), 'location', []), [], 'not a location question')
            self.assertEqual(attachments.adopt(db, version), 1)
            child = db.execute('SELECT id FROM sources WHERE parent_id=%s', (parent,)).fetchone()['id']
            # Captured but not yet read by the parent: still unread.
            first, first_page = self.attachment_version(db, child, 1, 'Sector topo: 1 Big Line 6a, 2 Small Line 5c.')
            self.assertEqual(signals.absence_blockers(db, dict(row), 'line', evidence), ['original_linked_document:1'])
            # The parent's run reads it: only units from the attachment's pages are added, once.
            self.assertEqual(attachments.extend(db, row), 1)
            units = db.execute('SELECT * FROM interpretation_units WHERE version_id=%s ORDER BY ordinal', (version,)).fetchall()
            self.assertEqual([u['source_key'] for u in units], ['web:sector', attachments.unit_key(first, 'pdf:1')])
            self.assertEqual(units[0]['state'], 'complete', "the parent's own unit is untouched")
            self.assertGreater(units[1]['ordinal'], units[0]['ordinal'])
            anchors = db.execute('SELECT DISTINCT page_id FROM evidence_anchors WHERE interpretation_id=%s', (units[1]['id'],)).fetchall()
            self.assertEqual([str(a['page_id']) for a in anchors], [str(first_page)])
            run = db.execute('SELECT * FROM interpretation_runs WHERE version_id=%s', (version,)).fetchone()
            self.assertEqual(run['state'], 'active')
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (version,)).fetchone()['complete_at'])
            # Bounded: a second pass adds nothing and does not re-open anything.
            db.execute("UPDATE interpretation_runs SET state='complete',completed_at=now() WHERE version_id=%s", (version,))
            self.assertEqual(attachments.extend(db, row), 0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_runs WHERE version_id=%s', (version,)).fetchone()['state'], 'complete')
            # Once those units are finished, the photo absence may be judged, and waiting climbs wake once.
            db.execute("UPDATE interpretation_units SET state='complete' WHERE id=%s", (units[1]['id'],))
            before = db.execute('SELECT generation FROM climb_work WHERE version_id=%s', (version,)).fetchone()['generation']
            attachments.extend(db, row)
            attachments.extend(db, row)
            after = db.execute('SELECT generation FROM climb_work WHERE version_id=%s', (version,)).fetchone()['generation']
            self.assertEqual(after, before + 1)
            self.assertEqual(signals.absence_blockers(db, dict(row), 'photograph', evidence), [])
            # Read is not enough: a small own topo's PICTURES are shown to the photo and line questions,
            # after their own pages, once each; text pages and other elements keep their evidence.
            from rockingest_engine import climb_omission_evidence as original
            own = db.execute('SELECT id,number,sha256,image_blob,text,title,url FROM pages WHERE id=%s', (own_page,)).fetchall()
            self.assertEqual(original.attached_documents(db, dict(row), 'line', own), own, 'a text page is not a picture')
            db.execute('UPDATE pages SET image_blob=%s WHERE id=%s', ('9' * 64, first_page))
            shown = original.attached_documents(db, dict(row), 'line', own)
            self.assertEqual([str(p['id']) for p in shown], [str(own_page), str(first_page)])
            self.assertEqual(original.attached_documents(db, dict(row), 'location', own), own, 'location keeps its evidence')
            self.assertEqual(original.attached_documents(db, dict(row), 'photograph', shown), shown, 'once each')
            # A document too large to show whole is never cut short: nothing is shown, and its reading accounts for it.
            with patch.object(signals, 'SHOWN_PICTURES', 0):
                self.assertEqual(original.attached_documents(db, dict(row), 'line', own), own)
            # A line its reading found but tied to nothing holds only the climb it could be (its printed label).
            # One native re-check first; still untied, it stays held and parked: never an accepted absence.
            from rockingest_engine.db import uid, add_unit
            from psycopg.types.json import Jsonb
            work = add_unit(db, version, 'understand', 'synthetic-' + str(first_page), {})
            revision = uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'[]')''', (revision, units[1]['id'], work, 'a' * 64))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, units[1]['id']))
            db.execute('''INSERT INTO topo_features(id,interpretation_id,revision_id,feature_key,image_sha256,kind,label,geometry,relationships,citation)
                VALUES(%s,%s,%s,'line-7',%s,'route_line','7',%s,%s,'{}')''', (uid(), units[1]['id'], revision, '9' * 64,
                Jsonb({'type': 'LineString', 'coordinates': [[0.1, 0.2], [0.3, 0.4]]}), Jsonb({'featureKeys': [], 'subjectKeys': []})))
            generation = lambda: db.execute('SELECT generation FROM climb_work WHERE version_id=%s', (version,)).fetchone()['generation']  # noqa: E731
            before = generation()
            for _ in range(2):
                attachments.extend(db, db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone())
            self.assertEqual(generation(), before + 1, 'a change in untied lines wakes the held climbs once')
            seven, other = {'name': 'Big Line', 'printedLabel': '7'}, {'name': 'Small Line', 'printedLabel': '2'}
            guard = lambda who, climb: signals.absence_blockers(  # noqa: E731
                db, dict(db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()), 'photograph', evidence,
                identity=who, climb=climb)
            self.assertEqual(guard(other, 'climb-2'), [], 'a line labelled for another climb never holds this one')
            self.assertEqual(guard(seven, 'climb-7'), ['original_linked_document_unbound:1'])
            fresh = dict(db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone())
            (feature,) = signals.matched_loose(db, fresh, evidence, seven)
            with patch('rockingest_engine.climb_recovery.recheck', return_value={'id': 'synthetic'}) as asked:
                signals.request_loose_recheck(db, fresh, feature, 'climb-7', seven)
            asked.assert_called_once()
            self.assertEqual(guard(seven, 'climb-7'), ['original_linked_document_unbound:1'], 'held until the re-check is reviewed')
            # Reviewed (a newer revision, complete) and still untied: parked, visible, never absent.
            newer = uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'[]')''', (newer, units[1]['id'], add_unit(db, version, 'understand', 'synthetic-2', {}), 'b' * 64))
            db.execute("UPDATE topo_features SET revision_id=%s WHERE revision_id=%s", (newer, revision))
            db.execute("UPDATE interpretation_units SET revision_id=%s,state='complete' WHERE id=%s", (newer, units[1]['id']))
            self.assertEqual(guard(seven, 'climb-7'), ['original_linked_document_unbound_parked:1'])
            fresh = dict(db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone())
            self.assertIn('untied lines labelled 7', signals.unreadable_note(signals.unreadable_documents(db, fresh, 'photograph', evidence)))
            (feature,) = signals.matched_loose(db, fresh, evidence, seven)
            # A re-check that could not be asked is parked the same way, never accepted.
            with patch('rockingest_engine.climb_recovery.recheck', return_value=None):
                self.assertTrue(signals.request_loose_recheck(db, fresh, feature, 'climb-8', {'printedLabel': '7'}))
            self.assertEqual(guard({'printedLabel': '7'}, 'climb-8'), ['original_linked_document_unbound_parked:1'])
            # With an escalation route configured, the next step is ONE escalated re-check of the page, not parking.
            with patch('rockingest_engine.topo_cleanup_recovery.escalation_route', return_value=True):
                self.assertEqual(guard(seven, 'climb-7'), ['original_linked_document_unbound:1'])
                fresh = dict(db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone())
                (feature,) = signals.matched_loose(db, fresh, evidence, seven)
                self.assertEqual(signals.loose_state(db, fresh, feature), 'escalate')
                with patch('rockingest_engine.climb_recovery.recheck', return_value={'id': 'synthetic'}) as escalated:
                    self.assertTrue(signals.request_loose_recheck(db, fresh, feature, 'climb-7', seven, escalation=True))
                    self.assertFalse(signals.request_loose_recheck(db, fresh, feature, 'climb-9', seven, escalation=True),
                                     'one re-check per page and revision, whichever climb asks')
                self.assertTrue(escalated.call_args.kwargs['escalation'])
                self.assertEqual(signals.loose_state(db, fresh, feature), 'pending')
            self.assertEqual(guard(seven, 'climb-7'), ['original_linked_document_unbound:1'], 'held while escalated')
            # Once identity work ties the line, nothing holds the climb.
            tied, subject = 'tied-' + str(uid()), uid()
            db.execute('UPDATE topo_features SET relationships=%s WHERE revision_id=%s',
                       (Jsonb({'featureKeys': [], 'subjectKeys': [tied]}), newer))
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                VALUES(%s,%s,'route','Big Line','7','[]','{}')""", (tied, version))
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject, parent))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)', (tied, subject))
            self.assertEqual(guard(seven, 'climb-7'), [])
            # A new attachment version retires the old units' facts and is read afresh.
            second, _ = self.attachment_version(db, child, 2, 'Sector topo, second edition.')
            self.assertEqual(attachments.extend(db, row), 1)
            states = {u['source_key']: u['state'] for u in db.execute(
                'SELECT source_key,state FROM interpretation_units WHERE version_id=%s', (version,)).fetchall()}
            self.assertEqual(states[attachments.unit_key(first, 'pdf:1')], 'excluded')
            self.assertEqual(states[attachments.unit_key(second, 'pdf:1')], 'pending')
            self.assertEqual(signals.absence_blockers(db, dict(row), 'photograph', evidence), ['original_linked_document:1'])
            db.rollback()


class Counting:
    """A database session that counts the statements it runs."""
    def __init__(self, db):
        self.db, self.statements = db, 0

    def execute(self, *args, **kwargs):
        self.statements += 1
        return self.db.execute(*args, **kwargs)


class DocumentsThatCannotBeReadOrHoldNothing(TheParentReadsItsAttachments):
    def adopted(self, db):
        parent, version, own_page, own_unit = self.guide(db)
        row = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
        self.assertEqual(attachments.adopt(db, version), 1)
        child = db.execute('SELECT id FROM sources WHERE parent_id=%s', (parent,)).fetchone()['id']
        download = db.execute("""SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
            WHERE v.source_id=%s AND u.kind='download'""", (child,)).fetchone()
        return parent, version, own_page, row, child, download

    def test_only_the_source_s_own_gap_is_an_absence_and_our_failures_hold(self):
        """Split by WHO failed (review 2026-11-19): a document the website says is gone is the source's gap;
        anything WE could not read is never its absence."""
        from rockingest_engine.db import connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            evidence = [{'id': own_page}]
            guard = lambda: signals.absence_blockers(db, dict(row), 'photograph', evidence)  # noqa: E731
            gone = lambda: signals.unreadable_documents(db, dict(row), 'line', evidence)  # noqa: E731
            self.assertEqual(guard(), ['original_linked_document:1'], 'adopted, not yet captured')
            db.execute("UPDATE units SET error_code='capture_response_deadline',attempt=1 WHERE id=%s", (download['id'],))
            self.assertEqual(guard(), ['original_linked_document:1'], 'a passing failure still waits')
            # Gone from the website: the source's own gap. Accepted, and the absence names it.
            for code in ('website_http_404', 'website_http_410'):
                db.execute('UPDATE units SET error_code=%s,attempt=1 WHERE id=%s', (code, download['id']))
                self.assertEqual(guard(), [], code)
                self.assertEqual(gone(), [{'url': TOPOS, 'reason': 'no longer available from the source: ' + code}])
            self.assertIn('no longer available', signals.unreadable_note(gone()))
            # Ours: a bot challenge, another website answer, a fourth failure of any kind. Held, never absent.
            for code, attempt in (('website_bot_challenge', 1), ('website_http_403', 1), ('capture_response_deadline', 4)):
                db.execute('UPDATE units SET error_code=%s,attempt=%s WHERE id=%s', (code, attempt, download['id']))
                self.assertEqual(guard(), ['original_linked_document_unreadable:' + code], code)
                self.assertEqual(gone(), [], code)
            # A download no reader opens is ours too: held, and fetched again later (refetch_unreadable).
            db.execute("""UPDATE units SET error_code=NULL,attempt=0,completed_at=now(),
                receipt='{"refused": {"code": "download_unsupported_type", "media": "image/avif"}}' WHERE id=%s""", (download['id'],))
            self.assertEqual(guard(), ['original_linked_document_unreadable:download_unsupported_type'])
            self.assertEqual(gone(), [])
            self.assertEqual(signals.unreadable_documents(db, dict(row), 'location', evidence), [], 'only photographs and lines')
            db.rollback()

    def test_a_failed_adoption_is_ours_and_holds(self):
        from rockingest_engine.db import connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'), \
                patch('rockingest_engine.intake.choose_pdf', side_effect=RuntimeError('synthetic adoption failure')):
            parent, version, own_page, own_unit = self.guide(db)
            row = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
            self.assertEqual(attachments.adopt(db, version), 0)
            self.assertEqual(signals.absence_blockers(db, dict(row), 'line', [{'id': own_page}]),
                             ['original_linked_document_unreadable:adoption_failed'])
            db.rollback()

    def test_a_refused_download_is_fetched_again_with_backoff(self):
        from rockingest_engine.db import connect
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'), \
                patch('rockingest_engine.db.schedule_next'):
            parent, version, own_page, row, child, download = self.adopted(db)
            db.execute("""UPDATE units SET completed_at=now(),
                receipt='{"refused": {"code": "download_unsupported_type", "media": "image/avif"}}' WHERE id=%s""", (download['id'],))
            versions = lambda: db.execute('SELECT count(*) n FROM versions WHERE source_id=%s', (child,)).fetchone()['n']  # noqa: E731
            self.assertEqual(attachments.refetch_unreadable(db, version), 0, 'not before the first hour')
            db.execute("UPDATE units SET completed_at=now()-interval '2 hours' WHERE id=%s", (download['id'],))
            self.assertEqual(attachments.refetch_unreadable(db, version), 1)
            self.assertEqual(versions(), 2)
            current = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (child,)).fetchone()['id']
            self.assertIsNotNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='download'", (current,)).fetchone())
            # The new version is not refused (yet): nothing more is fetched until it answers and its own backoff passes.
            self.assertEqual(attachments.refetch_unreadable(db, version), 0)
            self.assertEqual(versions(), 2)
            db.rollback()

    def test_a_capture_that_will_keep_failing_wakes_the_parent_once(self):
        from rockingest_engine.db import connect
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            generation = lambda: db.execute('SELECT generation FROM climb_work WHERE version_id=%s', (version,)).fetchone()['generation']  # noqa: E731
            before = generation()
            self.assertFalse(attachments.capture_failed(db, {**download, 'error_code': None, 'attempt': 0}, 'capture_response_deadline'))
            self.assertTrue(attachments.capture_failed(db, {**download, 'error_code': None, 'attempt': 0}, 'website_http_404'))
            self.assertFalse(attachments.capture_failed(db, {**download, 'error_code': 'website_http_404', 'attempt': 1}, 'website_http_404'),
                             'the same answer again wakes nothing')
            self.assertTrue(attachments.capture_failed(db, {**download, 'error_code': 'capture_response_deadline', 'attempt': 3},
                                                       'capture_response_deadline'), 'a fourth failure settles it')
            self.assertEqual(generation(), before + 2)
            db.rollback()

    def test_only_the_document_s_own_capture_makes_it_unreadable_and_its_recovery_wakes_the_parent(self):
        """Cabo, 2026-11-19: a looping book-region reading on the attachment's version (worker_recovery, attempt 20)
        held 16 climbs as original_linked_document_unreadable; and when it ended nothing judged them again."""
        from rockingest_engine.db import add_unit, connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            evidence = [{'id': own_page}]
            guard = lambda: signals.absence_blockers(db, dict(row), 'photograph', evidence)  # noqa: E731
            other = add_unit(db, download['version_id'], 'map_calibration', 'book-v2:synthetic', {'stage': 'book', 'sourceIds': [str(child)]})
            db.execute("UPDATE units SET error_code='worker_recovery',attempt=20 WHERE id=%s", (other,))
            self.assertEqual(guard(), ['original_linked_document:1'], 'other work on its version says nothing about reading it')
            generation = lambda: db.execute('SELECT generation FROM climb_work WHERE version_id=%s', (version,)).fetchone()['generation']  # noqa: E731
            before = generation()
            source = {'id': child, 'scope': attachments.SCOPE}
            self.assertFalse(attachments.capture_recovered(db, {**download, 'error_code': None}, source), 'a first success wakes nothing')
            self.assertFalse(attachments.capture_recovered(db, {'kind': 'map_calibration', 'error_code': 'worker_recovery'}, source))
            self.assertFalse(attachments.capture_recovered(db, {**download, 'error_code': 'capture_response_deadline'}, {'id': parent, 'scope': 'web'}))
            self.assertTrue(attachments.capture_recovered(db, {**download, 'error_code': 'capture_response_deadline'}, source),
                            'a capture that had been failing and is now read wakes the climbs held beside it')
            self.assertEqual(generation(), before + 1)
            db.rollback()

    def test_a_hold_whose_reason_is_gone_is_judged_again_once(self):
        """Never stall: 16 Cabo climbs stayed held as unreadable:worker_recovery after the failing work ended."""
        from rockingest_engine.db import connect
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            hold = lambda code: db.execute("""UPDATE climb_work SET blocker=%s::jsonb,completed_generation=generation
                WHERE version_id=%s""", (json.dumps(['original_linked_document_unreadable:' + code]), version))  # noqa: E731
            # Still unreadable for that reason: nothing to do.
            db.execute("UPDATE units SET error_code='capture_response_deadline',attempt=4 WHERE id=%s", (download['id'],))
            hold('capture_response_deadline')
            self.assertEqual(attachments.reconcile_unreadable(db, version), 0)
            # The reason is gone (the capture stopped failing, or the hold came from other work): judged again, once.
            db.execute("UPDATE units SET error_code=NULL,attempt=0 WHERE id=%s", (download['id'],))
            climbs = db.execute('SELECT count(*) n FROM climb_work WHERE version_id=%s', (version,)).fetchone()['n']
            self.assertGreater(climbs, 0)
            self.assertEqual(attachments.reconcile_unreadable(db, version), climbs)
            self.assertEqual(attachments.reconcile_unreadable(db, version), 0, 'already waiting to be judged')
            hold('worker_recovery')
            self.assertEqual(attachments.reconcile_unreadable(db, version), climbs)
            db.rollback()

    def test_an_attachment_with_nothing_to_read_is_read_once(self):
        from rockingest_engine.db import connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            empty = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (child,)).fetchone()['id']
            db.execute('UPDATE versions SET capture_closed=true,complete_at=now() WHERE id=%s', (empty,))
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s", (empty,))
            self.assertEqual(attachments.extend(db, row), 0)
            self.assertEqual(attachments.extend(db, row), 0)
            extended = db.execute("""SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.attachment_extended'
                AND details->>'attachmentVersion'=%s""", (version, str(empty))).fetchone()['n']
            self.assertEqual(extended, 1, 'read once, not every pass')
            self.assertEqual(db.execute('SELECT state FROM interpretation_runs WHERE version_id=%s', (version,)).fetchone()['state'],
                             'complete', 'nothing was added, so nothing re-opens')
            self.assertEqual(signals.absence_blockers(db, dict(row), 'photograph', [{'id': own_page}]), [])
            db.rollback()

    def test_the_guard_reads_the_documents_once_per_completion(self):
        from rockingest_engine.db import connect
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, row, child, download = self.adopted(db)
            completion, counted = dict(row), Counting(db)
            for slice_ in range(5):
                signals.absence_blockers(counted, completion, 'photograph', [{'id': own_page}])
                signals.unreadable_documents(counted, completion, 'line', [{'id': own_page}])
                if slice_ == 0:
                    first = counted.statements
            self.assertEqual(counted.statements, first, 'every further slice of the completion reads nothing')
            db.rollback()


class SupersededAttachmentPagesAndReopenedAbsences(TheParentReadsItsAttachments):
    def test_retired_pages_facts_stop_counting_and_their_climbs_are_assembled_again(self):
        from psycopg.types.json import Jsonb
        from rockingest_engine.db import connect, uid, add_unit
        from rockingest_engine.current_publications import active_sql
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, own_unit = self.guide(db)
            row = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
            attachments.adopt(db, version)
            child = db.execute('SELECT id FROM sources WHERE parent_id=%s', (parent,)).fetchone()['id']
            first, first_page = self.attachment_version(db, child, 1, 'Sector topo: 1 Big Line 6a.')
            self.assertEqual(attachments.extend(db, row), 1)
            unit = db.execute('SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s',
                              (version, attachments.unit_key(first, '%'))).fetchone()
            # A fact the parent read from the attachment page, about one climb.
            subject, entity, work, fact = uid(), uid(), add_unit(db, version, 'extract', 'synthetic', {}), uid()
            db.execute("INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)", (subject, parent))
            db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                VALUES(%s,%s,'problem','Big Line','','[]','{}')""", (entity, version))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)', (entity, subject))
            db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,'problem','Big Line','name','"Big Line"','{}',%s,%s,true,'synthetic')""",
                (fact, version, first_page, work, entity, 'a' * 64, 'b' * 64))
            revision = uid()
            db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'{}')""", (revision, unit['id'], work, 'c' * 64))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, unit['id']))
            db.execute("""INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                VALUES(%s,'subject:big-line','d',%s,%s)""", (unit['id'], fact, revision))
            db.execute("""INSERT INTO interpretation_projection_heads(interpretation_id,revision_id,evidence_blob,policy,
                active_fact_ids,pending_fact_ids,required_targets) VALUES(%s,%s,%s,'synthetic',%s,'[]','[]')""",
                (unit['id'], revision, unit['evidence_blob'], Jsonb([fact])))
            active = lambda: bool(db.execute(f'SELECT 1 FROM facts f WHERE f.id=%s AND {active_sql()}', (fact,)).fetchone())  # noqa: E731
            db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id) VALUES(%s,%s,%s,%s)', (uid(), parent, version, subject))
            generation = lambda: db.execute('SELECT generation FROM climb_work WHERE subject_id=%s', (subject,)).fetchone()['generation']  # noqa: E731
            self.assertTrue(active())
            before = generation()
            # A second edition of the topos replaces the first: its page's fact no longer counts.
            self.attachment_version(db, child, 2, 'Sector topo, second edition.')
            self.assertEqual(attachments.extend(db, row), 1)
            self.assertFalse(active(), 'no current fact cites a superseded attachment page')
            self.assertGreater(generation(), before, 'the climb that used it is assembled again')
            db.rollback()

    def test_an_absence_accepted_beside_an_unreadable_document_is_asked_again_once_it_is_read(self):
        from rockingest_engine.db import connect, uid
        from rockingest_engine import original_signals as signals
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            parent, version, own_page, own_unit = self.guide(db)
            row = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
            attachments.adopt(db, version)
            child = db.execute('SELECT id FROM sources WHERE parent_id=%s', (parent,)).fetchone()['id']
            db.execute("INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id) VALUES(%s,%s,%s,%s,'climb-7')",
                       (uid(), parent, version, uid()))
            gone = [{'url': TOPOS, 'reason': 'website_http_404'}]
            self.assertTrue(signals.remember_unreadable(db, row, 'climb-7', 'photograph', gone))
            self.assertFalse(signals.remember_unreadable(db, row, 'climb-7', 'photograph', gone), 'remembered once')
            generation = lambda: db.execute("SELECT generation FROM climb_work WHERE climb_id='climb-7'").fetchone()['generation']  # noqa: E731
            before = generation()
            # The document is captured after all and the parent reads it.
            first, _ = self.attachment_version(db, child, 1, 'Sector topo: 1 Big Line 6a.')
            attachments.extend(db, row)
            db.execute("UPDATE interpretation_units SET state='complete' WHERE version_id=%s AND source_key LIKE %s",
                       (version, attachments.unit_key(first, '%')))
            attachments.extend(db, row)
            self.assertEqual(generation(), before + 1, 'the climb asks again')
            attachments.extend(db, row)
            self.assertEqual(generation(), before + 1, 'once')
            db.rollback()


for _name in [name for name in dir(TheParentReadsItsAttachments) if name.startswith('test_')]:
    for _subclass in (DocumentsThatCannotBeReadOrHoldNothing, SupersededAttachmentPagesAndReopenedAbsences):
        setattr(_subclass, _name, None)


if __name__ == '__main__':
    unittest.main()

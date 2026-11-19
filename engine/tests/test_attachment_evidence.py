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
        db.execute('''INSERT INTO versions(id,source_id,number,current,capture_closed,complete_at,media_type)
            VALUES(%s,%s,%s,true,true,now(),'application/pdf')''', (version, child, number))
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
            self.assertEqual(signals.absence_blockers(db, row, 'photograph', evidence), ['original_linked_document:1'])
            self.assertEqual(signals.absence_blockers(db, row, 'location', []), [], 'not a location question')
            self.assertEqual(attachments.adopt(db, version), 1)
            child = db.execute('SELECT id FROM sources WHERE parent_id=%s', (parent,)).fetchone()['id']
            # Captured but not yet read by the parent: still unread.
            first, first_page = self.attachment_version(db, child, 1, 'Sector topo: 1 Big Line 6a, 2 Small Line 5c.')
            self.assertEqual(signals.absence_blockers(db, row, 'line', evidence), ['original_linked_document:1'])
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
            self.assertEqual(signals.absence_blockers(db, row, 'photograph', evidence), [])
            # A new attachment version retires the old units' facts and is read afresh.
            second, _ = self.attachment_version(db, child, 2, 'Sector topo, second edition.')
            self.assertEqual(attachments.extend(db, row), 1)
            states = {u['source_key']: u['state'] for u in db.execute(
                'SELECT source_key,state FROM interpretation_units WHERE version_id=%s', (version,)).fetchall()}
            self.assertEqual(states[attachments.unit_key(first, 'pdf:1')], 'excluded')
            self.assertEqual(states[attachments.unit_key(second, 'pdf:1')], 'pending')
            self.assertEqual(signals.absence_blockers(db, row, 'photograph', evidence), ['original_linked_document:1'])
            db.rollback()


if __name__ == '__main__':
    unittest.main()

"""A source's own linked documents are captured as attachments that never deliver climbs."""
import unittest
from unittest.mock import patch

from rockingest_engine import source_attachments as attachments

SITE = 'https://www.example-guide.pt/'
OWN_MEDIA = 'https://static.example-builder.com/media/a1b2c3_0123456789abcdef0123456789abcdef~mv2.jpg'
OWN_UPLOAD = 'https://a1b2c3d4-0000-4000-8000-000000000000.files-host.com/ugd/a1b2c3_fedcba9876543210fedcba9876543210.pdf'
SAME_FILE_ON_SITE = 'https://www.example-guide.pt/_files/ugd/a1b2c3_fedcba9876543210fedcba9876543210.pdf'
SITE_PDF = 'https://example-guide.pt/docs/topos-of-a-sector.pdf'
THIRD_PARTY = 'https://climbing-federation.example.org/documents/anchors.pdf'
PROXY = 'https://www.example-guide.pt/_next/image?url=%2Fassets%2Fposter.jpg&w=1920'


def page(db, version, number, url, text, *, image=None, container=None):
    """A captured page with its own capture unit (one page per unit)."""
    from rockingest_engine.db import add_unit, uid
    unit = add_unit(db, version, 'asset' if image else 'capture', url, {'url': url})
    identifier = uid()
    db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256,image_blob,container_page_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''', (identifier, version, unit, number, url, 'Page %d' % number, text,
                                                     'f' * 64, ('%02d' % number) * 32, image, container))
    return identifier


class WhatBelongsToTheSource(unittest.TestCase):
    def test_one_site_whatever_its_host_spelling(self):
        self.assertEqual(attachments.site('https://www.example-guide.pt/a'), 'example-guide.pt')
        self.assertEqual(attachments.site('http://files.example-guide.pt/b'), 'example-guide.pt')
        self.assertEqual(attachments.site('https://shop.example.com.pt/x'), 'example.com.pt')

    def test_only_documents_a_person_opens(self):
        for url in (SITE_PDF, OWN_UPLOAD, OWN_MEDIA, 'https://example-guide.pt/topo.PNG', 'https://example-guide.pt/TOPO.PDF'):
            self.assertTrue(attachments.document(url), url)
        for url in (PROXY, 'https://example-guide.pt/sector', 'https://www.youtube.com/embed/abc',
                    'https://www.googletagmanager.com/ns.html?id=GTM-1', 'geo:38.1,-9.1'):
            self.assertFalse(attachments.document(url), url)

    def test_own_by_site_or_by_the_upload_account_the_site_itself_uses(self):
        known = {attachments.account(OWN_MEDIA)}
        self.assertEqual(known, {'a1b2c3'})
        self.assertTrue(attachments.own(SITE_PDF, SITE, set()))
        self.assertTrue(attachments.own(OWN_UPLOAD, SITE, known))
        self.assertFalse(attachments.own(OWN_UPLOAD, SITE, set()), 'an upload host alone is not the site')
        self.assertFalse(attachments.own(THIRD_PARTY, SITE, known))
        self.assertFalse(attachments.own(PROXY, SITE, known))


class APictureDownloadsAsThatPicture(unittest.TestCase):
    def fetch(self, url, media, body):
        import httpx
        from rockingest_engine import capture
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200,
                headers={'content-type': media}, content=body))) as client:
            return capture.fetch(url, pdf_consent=True, image_only=capture.picture_url(url), client=client,
                                 validate=lambda x: x)

    def test_a_chosen_picture_keeps_its_type_and_a_chosen_pdf_must_stay_one(self):
        from rockingest_engine import capture
        picture = self.fetch(OWN_MEDIA, 'image/jpeg', b'\xff\xd8\xffjpeg')
        self.assertEqual(capture.downloaded_media(picture), 'image/jpeg')
        document = self.fetch(SITE_PDF, 'application/pdf', b'%PDF-1.7 body')
        self.assertEqual(capture.downloaded_media(document), 'application/pdf')
        with self.assertRaisesRegex(capture.CaptureError, 'selected_pdf_changed_type'):
            self.fetch(SITE_PDF, 'text/html', b'<html>moved</html>')
        # Whatever a picture's address serves comes back: a type no reader opens is settled by the caller.
        for media, body in (('text/html', b'<html>not a picture</html>'), ('image/avif', b'avif'), ('image/svg+xml', b'<svg/>')):
            served = self.fetch(OWN_MEDIA, media, body)
            self.assertIsNone(capture.downloaded_media(served), media)

    def test_the_bytes_decide_and_the_label_only_when_they_say_nothing_known(self):
        from rockingest_engine import capture
        jpeg, png = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00', b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
        webp = b'RIFF\x24\x00\x00\x00WEBPVP8 '
        # A real JPEG is a JPEG, however it is labelled.
        for media in ('application/octet-stream', 'image/jpg', 'image/pjpeg', 'image/png', 'text/plain'):
            self.assertEqual(capture.downloaded_media(self.fetch(OWN_MEDIA, media, jpeg)), 'image/jpeg', media)
        self.assertEqual(capture.downloaded_media(self.fetch(OWN_MEDIA, 'application/octet-stream', png)), 'image/png')
        self.assertEqual(capture.downloaded_media(self.fetch(OWN_MEDIA, 'application/octet-stream', webp)), 'image/webp')
        self.assertEqual(capture.downloaded_media(self.fetch(OWN_MEDIA, 'image/jpeg', b'%PDF-1.7 body')), 'application/pdf')
        # Bytes that say nothing known: the label decides, and a type no reader opens is refused.
        self.assertEqual(capture.downloaded_media(self.fetch(OWN_MEDIA, 'image/pjpeg', b'\x00\x01unknown')), 'image/jpeg')
        avif = b'\x00\x00\x00\x1cftypavif\x00\x00\x00\x00'
        for media, body in (('application/octet-stream', avif), ('image/avif', avif), ('image/jpeg; q=1', b''),
                            ('image/svg+xml', b'<svg xmlns="http://www.w3.org/2000/svg"/>'), ('text/html', b'<!doctype html>')):
            served = self.fetch(OWN_MEDIA, media, body)
            self.assertEqual(capture.downloaded_media(served), 'image/jpeg' if media.startswith('image/jpeg') else None, media)

    def test_a_stored_download_is_judged_by_its_stored_bytes(self):
        import os
        import tempfile
        from rockingest_engine import blobs, capture
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': root}):
            jpeg = blobs.put(b'\xff\xd8\xff\xe0 a synthetic jpeg')
            self.assertEqual(capture.downloaded_media({'blob': jpeg, 'media': 'application/octet-stream'}), 'image/jpeg')
            unknown = blobs.put(b'\x00\x00\x00\x1cftypavif')
            self.assertIsNone(capture.downloaded_media({'blob': unknown, 'media': 'image/avif'}))


def child_attachment(db, url, climbs=True):
    """A guide with climb work, and one of its own linked documents adopted as an attachment."""
    from rockingest_engine.db import uid, add_unit
    from rockingest_engine import climb_work
    parent, parent_version, child, child_version = uid(), uid(), uid(), uid()
    db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,climb_workflow)
        VALUES(%s,%s,'web','Synthetic guide',%s,%s)""", (parent, parent, SITE, climb_work.POLICY))
    db.execute('INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,1,true)', (parent_version, parent))
    work = uid()
    if climbs:
        db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id,blocker) VALUES(%s,%s,%s,%s,%s)',
                   (work, parent, parent_version, uid(), '["original_linked_document:1"]'))
    db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,scope,parent_id)
        VALUES(%s,%s,'file','Topo',%s,%s,%s)""", (child, child, url, attachments.SCOPE, parent))
    db.execute('INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,1,true)', (child_version, child))
    unit = add_unit(db, child_version, 'download', url, {'url': url})
    return parent_version, work, child, child_version, unit


class ADownloadNoReaderOpensSettles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from rockingest_engine.db import migrate
        migrate()

    def test_an_unsupported_type_is_a_settled_audited_failure_that_wakes_the_parent(self):
        from rockingest_engine.db import connect
        from rockingest_engine import blobs, workflows, capture
        with connect() as db, patch.object(workflows, 'schedule_next'):
            parent_version, work, child, child_version, unit_id = child_attachment(db, OWN_MEDIA)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
            source = db.execute('SELECT * FROM sources WHERE id=%s', (child,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (child_version,)).fetchone()
            before = db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation']
            result = {'url': OWN_MEDIA, 'blob': blobs.put(b'avif body'), 'media': 'image/avif', 'pdf_download': False}
            workflows.commit_result(db, unit, source, version, result)
            settled = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
            self.assertEqual(settled['receipt']['refused'], {'code': capture.UNSUPPORTED_DOWNLOAD, 'media': 'image/avif'})
            self.assertIsNone(settled['retry_at'], 'never asked again')
            self.assertIsNone(db.execute('SELECT original_blob FROM versions WHERE id=%s', (child_version,)).fetchone()['original_blob'])
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='file'", (child_version,)).fetchone())
            audit = db.execute("SELECT details FROM audit WHERE action='source.download_refused' AND resource_id=%s", (child,)).fetchone()
            self.assertEqual((audit['details']['media'], audit['details']['code']), ('image/avif', capture.UNSUPPORTED_DOWNLOAD))
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation'], before + 1)
            db.rollback()

    def test_a_real_picture_labelled_as_anything_becomes_the_original(self):
        from rockingest_engine.db import connect
        from rockingest_engine import blobs, workflows
        with connect() as db, patch.object(workflows, 'schedule_next'):
            _, _, child, child_version, unit_id = child_attachment(db, OWN_MEDIA, climbs=False)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (unit_id,)).fetchone()
            source = db.execute('SELECT * FROM sources WHERE id=%s', (child,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (child_version,)).fetchone()
            for media in ('application/octet-stream', 'image/jpg', 'image/pjpeg'):
                result = {'url': OWN_MEDIA, 'blob': blobs.put(b'\xff\xd8\xff\xe0 synthetic jpeg'), 'media': media, 'pdf_download': False}
                with db.transaction(force_rollback=True):
                    workflows.commit_result(db, unit, source, version, result)
                    receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (unit_id,)).fetchone()['receipt']
                    self.assertNotIn('refused', receipt, media)
                    self.assertEqual(db.execute('SELECT media_type FROM versions WHERE id=%s', (child_version,)).fetchone()['media_type'],
                                     'image/jpeg', media)
                    self.assertIsNotNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='file'", (child_version,)).fetchone())
            db.rollback()

    def test_a_jpeg_original_reaches_its_pages_as_a_jpeg(self):
        import io
        from PIL import Image
        from rockingest_engine.db import connect
        from rockingest_engine import workflows, capture
        picture = io.BytesIO()
        Image.new('RGB', (320, 200), 'white').save(picture, 'JPEG')
        with connect() as db:
            _, _, _, child_version, unit_id = child_attachment(db, OWN_MEDIA, climbs=False)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
        served = {'url': OWN_MEDIA, 'data': picture.getvalue(), 'media': 'image/jpeg', 'pdf_download': False}
        with patch.object(capture, 'fetch', return_value=served) as fetch, patch.object(workflows, 'schedule_next'):
            self.assertEqual(workflows.attempt_unit(str(unit_id), 0), {'committed': True})
            self.assertTrue(fetch.call_args.kwargs['image_only'], 'a picture address downloads as that picture')
            with connect() as db:
                version = db.execute('SELECT * FROM versions WHERE id=%s', (child_version,)).fetchone()
                self.assertEqual(version['media_type'], 'image/jpeg')
                (file_unit,) = db.execute("SELECT id FROM units WHERE version_id=%s AND kind='file'", (child_version,)).fetchall()
            self.assertEqual(workflows.attempt_unit(str(file_unit['id']), 0), {'committed': True})
            with connect() as db:
                (page_unit,) = db.execute("SELECT id FROM units WHERE version_id=%s AND kind='page'", (child_version,)).fetchall()
            self.assertEqual(workflows.attempt_unit(str(page_unit['id']), 0), {'committed': True})
        with connect() as db:
            (page,) = db.execute('SELECT * FROM pages WHERE version_id=%s', (child_version,)).fetchall()
            self.assertEqual(page['number'], 1)
            self.assertIsNotNone(page['image_blob'], 'the picture is its page')
            self.assertEqual(db.execute('SELECT media_type FROM versions WHERE id=%s', (child_version,)).fetchone()['media_type'], 'image/jpeg')


class AttachmentsAreCapturedAndNeverDeliver(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from rockingest_engine.db import migrate
        migrate()

    def test_adoption_and_the_delivery_gates(self):
        from rockingest_engine.db import connect, uid, stable_id, add_unit
        from rockingest_engine import climb_assembly, climb_work
        source, version = uid(), uid()
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,climb_workflow)
                VALUES(%s,%s,'web','Synthetic guide',%s,%s)""", (source, source, SITE, climb_work.POLICY))
            db.execute('INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,1,true)', (version, source))
            rows = {}
            db.execute('INSERT INTO discovered_pdfs(id,source_id,url,label) VALUES(%s,%s,%s,%s)', (uid(), source, SITE_PDF, 'Topos'))
            self.assertEqual(attachments.adopt(db, version), 0, 'a source without climbs has nothing to serve')
            db.execute('DELETE FROM discovered_pdfs WHERE source_id=%s', (source,))
            db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id) VALUES(%s,%s,%s,%s)', (uid(), source, version, uid()))
            document = page(db, version, 1, SITE + 'sector', 'Sector page')
            page(db, version, 2, OWN_MEDIA, '', image='b' * 64, container=document)
            for url in (OWN_UPLOAD, SAME_FILE_ON_SITE, SITE_PDF, THIRD_PARTY, PROXY):
                rows[url] = stable_id(source, url)
                db.execute('INSERT INTO discovered_pdfs(id,source_id,url,label) VALUES(%s,%s,%s,%s)', (rows[url], source, url, 'Topos'))
                db.execute('INSERT INTO pdf_referrers(pdf_id,version_id,page_url,label) VALUES(%s,%s,%s,%s)',
                           (rows[url], version, SITE + 'sector', 'Topos'))
            self.assertEqual(attachments.adopt(db, version), 3)
            decided = {r['url']: r for r in db.execute('SELECT * FROM discovered_pdfs WHERE source_id=%s', (source,)).fetchall()}
            # The same file on the site and on its upload host is one attachment, taken from the site.
            self.assertEqual(decided[OWN_UPLOAD]['child_id'], decided[SAME_FILE_ON_SITE]['child_id'])
            self.assertEqual(decided[THIRD_PARTY]['decision'], 'pending')
            self.assertEqual(decided[PROXY]['decision'], 'pending')
            children = db.execute('SELECT * FROM sources WHERE parent_id=%s ORDER BY url', (source,)).fetchall()
            self.assertEqual(len(children), 2)
            self.assertEqual({c['scope'] for c in children}, {attachments.SCOPE})
            self.assertEqual(attachments.adopt(db, version), 0, 'adoption happens once')
            child = children[0]
            child_version = db.execute('SELECT id FROM versions WHERE source_id=%s', (child['id'],)).fetchone()['id']
            # Read and kept, but no climb work, no assembly request and no outbox entry of its own.
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (climb_work.POLICY, child['id']))
            self.assertFalse(climb_work.enabled(db, child_version))
            climb_assembly.request(db, child_version)
            self.assertIsNone(db.execute('SELECT 1 FROM climb_assembly_requests WHERE version_id=%s', (child_version,)).fetchone())
            with self.assertRaisesRegex(ValueError, 'attachment_never_delivers'):
                climb_assembly.queue(db, {'id': child_version, 'source_id': child['id']}, {})
            self.assertTrue(climb_work.enabled(db, version), 'the parent keeps its climb work')
            # Capture-only: its parent reads it, so it has no categorisation, no run of its own,
            # and settles once its own capture work is done.
            from rockingest_engine import interpretation
            from rockingest_engine.source_categorization import KIND
            kinds = {r['kind'] for r in db.execute('SELECT kind FROM units WHERE version_id=%s', (child_version,)).fetchall()}
            self.assertNotIn(KIND, kinds)
            self.assertIn('download', kinds)
            row = db.execute('SELECT * FROM versions WHERE id=%s', (child_version,)).fetchone()
            self.assertFalse(interpretation.prepare(db, row))
            self.assertIsNone(db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s', (child_version,)).fetchone())
            db.execute('UPDATE versions SET capture_closed=true WHERE id=%s', (child_version,))
            self.assertFalse(interpretation.completion(db, child_version), 'its download is still owed')
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s", (child_version,))
            self.assertTrue(interpretation.completion(db, child_version))
            db.rollback()


    def test_a_document_from_the_links_reader_becomes_an_attachment(self):
        try:
            from rockingest_engine import source_map_links
        except ImportError:
            self.skipTest('links reader not on this branch')
        from rockingest_engine.db import connect, uid, add_unit
        from rockingest_engine import climb_work
        from psycopg.types.json import Jsonb
        source, version = uid(), uid()
        topo = 'https://static.example-builder.com/media/a1b2c3_00112233445566778899aabbccddeeff~mv2.jpg'
        topo_pdf = 'https://a1b2c3d4-0000-4000-8000-000000000000.files-host.com/ugd/a1b2c3_99887766554433221100ffeeddccbbaa.pdf'
        with connect() as db, patch('rockingest_engine.intake.schedule_next'), patch('rockingest_engine.intake.enqueue'):
            db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,climb_workflow)
                VALUES(%s,%s,'web','Synthetic guide',%s,%s)""", (source, source, SITE, climb_work.POLICY))
            db.execute('INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,1,true)', (version, source))
            db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id) VALUES(%s,%s,%s,%s)', (uid(), source, version, uid()))
            document = page(db, version, 1, SITE + 'sector', 'Sector page')
            page(db, version, 2, OWN_MEDIA, '', image='b' * 64, container=document)
            unit = add_unit(db, version, source_map_links.UNIT_KIND, source_map_links.UNIT_VERSION, {'stage': source_map_links.STAGE})
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb({'policy': source_map_links.POLICY,
                'complete': True, 'pages': [{'pageId': document, 'number': 1, 'url': SITE + 'sector', 'links': [
                    {'kind': 'document', 'format': 'jpg', 'href': topo, 'text': 'topo'},
                    {'kind': 'document', 'format': 'pdf', 'href': topo_pdf, 'text': 'topos'},
                    {'kind': 'document', 'format': 'pdf', 'href': THIRD_PARTY, 'text': 'anchors'}]}]}), unit))
            self.assertEqual(attachments.adopt(db, version), 2)
            child = db.execute('SELECT * FROM sources WHERE parent_id=%s AND url=%s', (source, topo_pdf)).fetchone()
            self.assertEqual(child['scope'], attachments.SCOPE)
            pictures = db.execute('SELECT * FROM sources WHERE parent_id=%s AND url=%s', (source, topo)).fetchall()
            self.assertEqual(len(pictures), 1, 'a linked picture is an attachment too')
            self.assertIsNone(db.execute('SELECT 1 FROM discovered_pdfs WHERE source_id=%s AND url=%s', (source, THIRD_PARTY)).fetchone(),
                              'a third-party document is not even offered')
            db.rollback()


if __name__ == '__main__':
    unittest.main()

"""Web guides' topo photos go out with their approved climb lines, provisional, revision by revision (B5, 2026-11-12)."""
import io
import unittest

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, web_topos
from rockingest_engine.db import connect, uid
from test_roped_grades_db import RopedGradesDatabaseTests


class WebTopoDatabaseTests(RopedGradesDatabaseTests):
    def photo_page(self, db, version):
        page = db.execute('SELECT * FROM pages WHERE version_id=%s ORDER BY number LIMIT 1', (version['id'],)).fetchone()
        buffer = io.BytesIO(); Image.new('RGB', (1200, 1600), (120, 110, 100)).save(buffer, 'JPEG'); image = blobs.put(buffer.getvalue())
        from rockingest_engine.db import add_unit
        identifier = uid()
        unit = add_unit(db, version['id'], 'capture', 'web-topo-fixture:' + identifier, {'pageId': identifier})
        columns = [c['column_name'] for c in db.execute("""SELECT column_name FROM information_schema.columns
            WHERE table_name='pages' AND table_schema=current_schema() ORDER BY ordinal_position""").fetchall()]
        values = {**page, 'id': identifier, 'unit_id': unit, 'number': page['number'] + 500, 'image_blob': image, 'width': 1200, 'height': 1600,
                  'container_page_id': page['id'], 'title': 'Captured image'}
        db.execute(f"INSERT INTO pages({','.join(columns)}) VALUES({','.join(['%s'] * len(columns))})",
                   [Jsonb(values[c]) if isinstance(values[c], (dict, list)) else values[c] for c in columns])
        return identifier

    def line(self, db, version, route, page_id, label, approved):
        from rockingest_engine import fact_revisions as revisions
        import test_engine
        key, subject_id = route
        identifier = uid()
        value = {'kind': 'route_line', 'type': 'topo_feature', 'label': label, 'geometry': {'type': 'polyline', 'points': [{'x': 0.4, 'y': 0.3}, {'x': 0.42, 'y': 0.6}]}}
        db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
            SELECT %s,version_id,%s,unit_id,%s,'route',%s,'topo_line',%s,citation,%s,evidence_sha256,false,true,'fixture' FROM facts WHERE version_id=%s LIMIT 1""",
                   (identifier, page_id, key, label, Jsonb(value), identifier.replace('-', '')[:32] * 2, version['id']))
        if approved:
            db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                SELECT %s,%s,id,%s,'approved',fact_sha256,evidence_sha256,value FROM facts WHERE id=%s""", (uid(), uid(), test_engine.ACTOR, identifier))
        return identifier

    def test_approved_route_lines_go_out_on_their_captured_photo(self):
        version, routes, problem, grades = self.crag()
        with connect() as db:
            db.execute("UPDATE sources SET kind='web' WHERE id=%s", (version['source_id'],))
            page = self.photo_page(db, version)
            self.line(db, version, routes['Sport'], page, '1', approved=True)
            self.line(db, version, routes['Roman'], page, '2', approved=False)
            self.assertEqual([v['id'] for v in web_topos.due(db)], [version['id']])
            self.assertEqual(web_topos.queue(db, version), 1)
            row = db.execute('SELECT * FROM source_topos WHERE version_id=%s', (version['id'],)).fetchone()
            payload = row['payload']
            self.assertTrue(payload['provisional'])
            self.assertEqual([line['label'] for line in payload['lines']], ['1'])
            self.assertEqual(payload['lines'][0]['points'], [{'x': 0.4, 'y': 0.3}, {'x': 0.42, 'y': 0.6}])
            self.assertEqual((payload['width'], payload['height'], payload['mimeType']), (1200, 1600, 'image/jpeg'))
            # Nothing new: no second photo.
            self.assertEqual(web_topos.due(db), [])
            self.assertEqual(web_topos.queue(db, version), 0)
            # A line approved later goes out as the photo's next revision, repeating the first.
            self.line(db, version, routes['Aid'], page, '3', approved=True)
            self.assertEqual(web_topos.queue(db, version), 1)
            latest = db.execute('SELECT revision,payload FROM source_topos WHERE version_id=%s ORDER BY revision DESC LIMIT 1', (version['id'],)).fetchone()
            self.assertEqual(latest['revision'], 2)
            self.assertEqual([line['label'] for line in latest['payload']['lines']], ['1', '3'])

    def test_guidebook_page_lines_resolve_the_exact_asset_not_the_review_page(self):
        version, routes, problem, grades = self.crag()
        with connect() as db:
            db.execute("UPDATE sources SET kind='web' WHERE id=%s", (version['source_id'],))
            asset_id = self.photo_page(db, version)
            asset = db.execute('SELECT * FROM pages WHERE id=%s', (asset_id,)).fetchone()
            review_id = asset['container_page_id']
            db.execute("UPDATE units SET kind='asset' WHERE id=%s", (asset['unit_id'],))
            db.execute('UPDATE pages SET container_page_id=NULL WHERE id=%s', (asset_id,))
            # Current facts point at a combined guidebook page for review, while
            # their geometry belongs to the hash-bound original photo.
            line = self.line(db, version, routes['Sport'], review_id, '1', approved=True)
            db.execute("UPDATE facts SET value=value||%s::jsonb WHERE id=%s",
                       (Jsonb({'imageSha256': asset['image_blob']}), line))
            unapproved = self.line(db, version, routes['Roman'], review_id, '2', approved=False)
            db.execute("UPDATE facts SET value=value||%s::jsonb WHERE id=%s",
                       (Jsonb({'imageSha256': asset['image_blob']}), unapproved))
            missing = self.line(db, version, routes['Aid'], review_id, '3', approved=True)
            db.execute("UPDATE facts SET value=value||%s::jsonb WHERE id=%s",
                       (Jsonb({'imageSha256': 'f' * 64}), missing))
            self.assertEqual([v['id'] for v in web_topos.due(db)], [version['id']])
            self.assertEqual(web_topos.queue(db, version), 1)
            payload = db.execute('SELECT payload FROM source_topos WHERE version_id=%s', (version['id'],)).fetchone()['payload']
            self.assertEqual(payload['imageSha256'], asset['image_blob'])
            self.assertEqual([item['label'] for item in payload['lines']], ['1'])
            self.assertEqual(payload['lines'][0]['points'], [{'x': 0.4, 'y': 0.3}, {'x': 0.42, 'y': 0.6}])
            self.assertEqual(web_topos.queue(db, version), 0)
            self.assertEqual(web_topos.due(db), [])

    def test_approved_topo_still_waits_for_unsettled_subject_evidence(self):
        version, routes, problem, grades = self.crag()
        with connect() as db:
            db.execute("UPDATE sources SET kind='web' WHERE id=%s", (version['source_id'],))
            page = self.photo_page(db, version)
            self.line(db, version, routes['Sport'], page, '1', approved=True)
            db.execute('UPDATE facts SET ready=false WHERE id=%s', (grades['Sport'],))
            self.assertEqual(web_topos.queue(db, version), 0)
            db.execute('UPDATE facts SET ready=true WHERE id=%s', (grades['Sport'],))
            self.assertEqual(web_topos.queue(db, version), 1)


if __name__ == '__main__':
    unittest.main()

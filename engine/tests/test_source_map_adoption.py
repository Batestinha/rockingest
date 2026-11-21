"""Independent persistence boundaries for reviewed source-map media adoption.

Synthetic pages and native rendering stay inside the isolated test container.
No provider, owner, or real source-map intake is contacted.
"""
import copy
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, place_positions, source_maps, source_map_spreads as spreads
from rockingest_engine import source_map_adoption as adoption
from rockingest_engine.db import add_unit, audit, canonical, connect, digest, stable_id, uid
from test_engine import PersistenceTests


class _Bitmap:
    def __init__(self, size, colour): self.size, self.colour = size, colour
    def to_pil(self): return Image.new('RGB', self.size, self.colour)
    def close(self): pass


class _Page:
    def __init__(self, colour): self.colour = colour
    def get_size(self): return (20, 30)
    def render(self, scale): return _Bitmap((round(20 * scale), round(30 * scale)), self.colour)
    def close(self): pass


class _Document:
    def __enter__(self): return self
    def __exit__(self, *args): self.close()
    def get_toc(self, **kwargs): return iter(())
    def __getitem__(self, index): return _Page(('red', 'blue', 'green', 'yellow', 'purple', 'orange')[index])
    def close(self): pass


class SourceMapAdoptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        temporary = TemporaryDirectory(prefix='map-adoption-owner-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.staging = self.directory / 'review'
        self.staging.mkdir()
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': str(self.directory / 'evidence')}))
        self.patches.enter_context(patch('pypdfium2.PdfDocument', side_effect=lambda *_: _Document()))
        self.patches.enter_context(patch.object(source_maps, 'PDF_RENDER_SCALE', 2))
        self.source, self.version, self.subject, self.other_subject = (uid() for _ in range(4))
        def finish_fixture():
            # Global publisher tests must not inherit another test's unfinished
            # synthetic queue item. The isolated database itself is disposable.
            with connect() as db:
                db.execute("UPDATE source_maps SET state='delivered' WHERE version_id=%s AND state='pending'", (self.version,))
        self.addCleanup(finish_fixture)
        self.key, self.other_key = 'sector:' + uid(), 'sector:' + uid()
        self.pages, self.units = {}, {}
        self.original = blobs.put(b'%PDF-synthetic-renderer-only')
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name,auto_publish) VALUES(%s,%s,'file','Fixture guide',NULL)",
                       (self.source, uid()))
            db.execute('''INSERT INTO versions(id,source_id,number,sha256,original_blob,capture_closed,complete_at,media_type)
                VALUES(%s,%s,1,%s,%s,true,now(),'application/pdf')''', (self.version, self.source, self.original, self.original))
            for number in range(1, 7):
                page, unit = uid(), add_unit(db, self.version, 'fixture', str(number), {})
                image = io.BytesIO()
                with Image.new('RGB', (40, 60), (number * 30, 40, 80)) as pixels:
                    pixels.save(image, 'PNG')
                sha = blobs.put(image.getvalue())
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height)
                    VALUES(%s,%s,%s,%s,'Fixture','',%s,%s,%s,40,60)''',
                    (page, self.version, unit, number, sha, sha, sha))
                db.execute('''INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail)
                    VALUES(%s,%s,%s,'{"isMap":true}','fitted','{}')''', (page, self.version, unit))
                self.pages[number], self.units[number] = page, unit
            for key, subject in ((self.key, self.subject), (self.other_key, self.other_subject)):
                db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject, self.source))
                db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,'sector','Fixture','S','[]','{}')",
                           (key, self.version))
                db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)', (key, subject))
                fact = self._fact(db, key, 3, 'name', 'Fixture sector', 'sector')
                db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                    VALUES(%s,%s,%s,%s,'approved',%s,%s,'"Fixture sector"','Existing human review')''',
                    (uid(), uid(), fact, uid(), digest(['name', key]), digest(['evidence', key])))
            # The target is page 3, while its facing page 2 ranks first and has
            # more markers. Page 5 and the other sector's page 3 must survive.
            for key, numbers in ((self.key, ((2, 3), (3, 2), (5, 2))),
                                 (self.other_key, ((3, 2),))):
                for number, count in numbers:
                    for index in range(count):
                        boulder, label = 'boulder:' + uid(), str(index + 1)
                        left = .3 if key == self.key else .65
                        db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation) VALUES(%s,%s,'boulder','Boulder',%s,%s,'[]','{}')",
                                   (boulder, self.version, label, key))
                        self._fact(db, boulder, number, 'map_position', {'label': label,
                            'geometry': {'points': [{'x': left + index * .05, 'y': .3},
                                                    {'x': left + .05 + index * .05, 'y': .5}]}}, 'boulder')
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            # Seed an actual legacy delivery: the current inventory pipeline must
            # not be used to manufacture the historical input of an adoption.
            selected = source_maps.select(source_maps._markers(db, self.version),
                                          {self.key: 'sector', self.other_key: 'sector'})
            legacy = spreads.classify(db, self.version, selected)
            planned = {key: {'kind': 'sector', 'subject': subject, 'maps': legacy[key]}
                       for key, subject in ((self.key, self.subject), (self.other_key, self.other_subject))}
            self.assertEqual(source_maps.build(db, version, planned), 2)
            db.execute("UPDATE source_maps SET state='delivered',delivered_at=now() WHERE version_id=%s", (self.version,))
            db.execute('INSERT INTO source_map_plans(version_id,inputs_sha,planned_at) VALUES(%s,%s,now())',
                       (self.version, source_maps.input_digest(db, self.version)))
            self.base = adoption._current_set(db, self.version, self.key)
            self.other = adoption._current_set(db, self.version, self.other_key)
            chosen = source_maps.select(source_maps._markers(db, self.version), {self.key: 'sector'})
            target = next(item for item in chosen[self.key] if item['page'] == 3)
            context = spreads.contexts(db, self.version, chosen)[(str(target['page_id']), tuple(target['crop']))]['input']
            page_scope = [{key: page[value] for key, value in (
                ('id', 'id'), ('number', 'number'), ('sha256', 'sha256'), ('imageBlob', 'image_blob'),
                ('width', 'width'), ('height', 'height'))} for page in context['pages']]
            map_ids = {item['page']: item['mapId'] for item in self.base['payload']['maps']}
            self.job = {'id': uid(), 'kind': 'map_spread', 'scope': {
                'source': {'id': self.source, 'versionId': self.version, 'kind': 'file',
                           'autoPublish': None, 'effectiveAutoPublish': True}, 'pages': page_scope},
                'input': {'targetPageId': str(target['page_id']), 'targetCrop': target['crop'],
                          'sourceSubjectId': self.subject, 'mapId': map_ids[3]}}
            self.reading = {'classification': 'SPLIT', 'confidence': .98, 'targetPrintedPage': 27,
                'facingPage': 2, 'facingPrintedPage': 26, 'targetMapBox': [0, .1, .95, .8],
                'facingMapBox': [.05, .1, .95, .8], 'gutterContact': True, 'continuesDrawing': True,
                'facingHasMapContent': True, 'continuity': 'Synthetic road continues at the same gutter height.',
                'evidence': 'Both synthetic halves show the same road and outline.'}
            self.batch = uid()
            manifest = {'jobs': [self.job]}
            audit(db, None, 'source.evidence_review.prepared', self.batch,
                  {'manifestBlob': blobs.put(canonical(manifest)), 'manifestSha256': digest(manifest)})
            self.completed = {'batchId': self.batch, 'jobSha256': digest(self.job), 'kind': 'map_spread',
                'applied': False, 'followupJobs': 0, 'outputBlob': blobs.put(canonical(self.reading)),
                'assessment': spreads.decision(context, self.reading),
                'provider': {'provider': 'xai', 'model': 'fixture', 'attemptId': uid(), 'connectionId': uid()}}
            audit(db, None, 'source.evidence_review.completed', self.job['id'], self.completed)
        self.request = {'protocol': adoption.PROTOCOL, 'adoptionId': uid(), 'evidenceJobId': self.job['id'],
                        'coveredMapIds': [map_ids[3], map_ids[2]]}
        record = {'id': uid(), 'revision': 9, 'kind': 'SECTOR', 'visibility': 'MEMBERS',
            'sources': [{'sourceId': self.source, 'subjectId': self.subject}],
            'stateSha256': 'c' * 64, 'correctionsCanonicalSha256': 'd' * 64}
        self.owner = {'protocol': adoption.OWNER_PROTOCOL, 'observedAt': self.now(), 'records': [record],
            'aliases': [{'alias': name, 'recordId': record['id']} for name in
                (self.source + ':' + self.subject, 'climbing_ingest:' + self.source + ':' + self.subject)]}

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def _fact(self, db, key, number, field, value, kind):
        identifier = uid()
        sha = digest([field, key])
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            field,value,citation,fact_sha256,evidence_sha256,ready)
            VALUES(%s,%s,%s,%s,%s,%s,'Fixture',%s,%s,'{}',%s,%s,true)''',
            (identifier, self.version, self.pages[number], self.units[number], key, kind, field, Jsonb(value),
             sha, digest(['evidence', key])))
        return identifier

    def proof(self):
        result = copy.deepcopy(self.owner)
        result['observedAt'] = self.now()
        return result

    def preview(self, request=None, proof=None):
        with connect() as db:
            result = adoption.preview(db, request or self.request, proof or self.proof(), self.staging)
            self.assertEqual(db.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'], 'on')
            return result

    def adopt(self, plan=None, proof=None):
        plan = plan or self.preview()
        with connect() as db:
            result = adoption.adopt(db, plan, digest(plan), proof or self.proof(), self.staging)
        return plan, result

    def snapshots(self, *, media=False):
        # Small schema-only test data, never a production scan.
        tables = (*place_positions.TOKEN_TABLES, 'sources', 'versions', 'pages', 'feedback',
                  'decision_requests')
        if media: tables += ('source_maps', 'source_map_plans', 'audit')
        with connect() as db:
            found = {table: db.execute("SELECT count(*) AS n,md5(coalesce(string_agg(row_to_json(t)::text,'' "
                "ORDER BY row_to_json(t)::text),'')) AS sha FROM " + table + ' t').fetchone() for table in tables}
            # The workflows that exist, never their status: a workflow an earlier test started may still finish while
            # this one runs (sidecar-e7's host QA, 2026-11-21: at 1-2 CPUs a PENDING workflow turned SUCCESS between the
            # preview's two snapshots). A workflow the preview itself created still changes this.
            found['dbos.workflow_status'] = db.execute("SELECT count(*) AS n,md5(coalesce(string_agg(workflow_uuid||':'||"
                "coalesce(name,''),',' ORDER BY workflow_uuid),'')) AS sha FROM dbos.workflow_status").fetchone()
            return found

    def test_snapshots_ignore_another_test_s_workflow_finishing_but_catch_any_write(self):
        earlier = 'fixture-earlier-test-' + uid()
        with connect() as db:
            db.execute("INSERT INTO dbos.workflow_status(workflow_uuid,status,name) VALUES(%s,'PENDING','fixture')", (earlier,))
        def forget():
            with connect() as db:
                db.execute("DELETE FROM dbos.workflow_status WHERE workflow_uuid LIKE 'fixture-%'")
        self.addCleanup(forget)
        before = self.snapshots(media=True)
        with connect() as db:
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS',updated_at=updated_at+1 WHERE workflow_uuid=%s", (earlier,))
        self.assertEqual(before, self.snapshots(media=True), "another test's workflow finishing is not this preview's write")
        with connect() as db:
            db.execute("INSERT INTO dbos.workflow_status(workflow_uuid,status,name) VALUES(%s,'ENQUEUED','fixture')",
                       ('fixture-preview-' + uid(),))
        self.assertNotEqual(before, self.snapshots(media=True), 'a workflow created between the snapshots is caught')
        before = self.snapshots(media=True)
        with connect() as db:
            db.execute("UPDATE pages SET title='Fixture, changed' WHERE version_id=%s AND number=3", (self.version,))
        self.assertNotEqual(before, self.snapshots(media=True), 'a write between the snapshots is still caught')

    def test_preview_is_strict_read_only_and_never_writes_evidence_or_calls_bulk_build(self):
        before = self.snapshots(media=True)
        with patch.object(blobs, 'put', side_effect=AssertionError('preview wrote production evidence')), \
             patch.object(source_maps, 'build', side_effect=AssertionError('preview used bulk set builder')):
            plan = self.preview()
        self.assertEqual(before, self.snapshots(media=True))
        self.assertTrue(plan['replacement']['changed'])
        self.assertEqual(plan['classification']['pages'], [2, 3])
        self.assertEqual(len(plan['renderedImages']), 2)
        self.assertTrue(all((self.staging / meta['file']).is_file() for meta in plan['renderedImages']))

    def test_adopt_changes_only_complete_target_media_and_preserves_position_tokens_and_reviews(self):
        before = self.snapshots()
        with connect() as db:
            token = place_positions._read_version_tokens(db, [self.version])
        with patch.object(source_maps, 'build', side_effect=AssertionError('subset builder would erase omitted places')):
            plan, receipt = self.adopt()
        self.assertFalse(receipt['replayed'])
        self.assertEqual(before, self.snapshots())
        with connect() as db:
            self.assertEqual(token, place_positions._read_version_tokens(db, [self.version]))
            self.assertEqual(self.other, adoption._current_set(db, self.version, self.other_key))
            current = adoption._current_set(db, self.version, self.key)
        untouched = next(item for item in self.base['payload']['maps'] if item['page'] == 5)
        self.assertEqual(current['payload']['maps'][-1], untouched)
        self.assertEqual(current['images'][-1], self.base['images'][-1])
        self.assertEqual(len(current['payload']['maps']), 2)
        self.assertEqual(current['payload']['maps'][0]['markers'], 3)
        self.assertEqual(current['payload']['maps'][0]['citation'], 'Fixture guide, pp. 26–27 (original guide map)')
        self.assertEqual(current['payload'], plan['replacement']['payload'])

    def test_repeat_adoption_is_zero_blob_revision_and_audit_writes(self):
        plan, _ = self.adopt()
        before = self.snapshots(media=True)
        with patch.object(blobs, 'put', side_effect=AssertionError('repeat adoption wrote a blob')):
            _, receipt = self.adopt(plan)
        self.assertTrue(receipt['replayed'])
        self.assertEqual(before, self.snapshots(media=True))

    def test_reviewed_maps_require_all_protected_originals_and_queue_only_the_named_set(self):
        from rockingest_engine import guide_access_rollout as rollout, source_map_figures as figures
        self.adopt()
        owner=self.proof()
        def figure(n):
            return {'page':n,'markers':0,'ownerRefs':['one'],'spread':{'pages':[n],'classification':'WHOLE',
                    'crops':{str(n):[0,0,1,1]},'printedPages':None,'fullPagePresentation':True,'joins':[]}}
        publication={'places':{self.key:[figure(2),figure(3)]},'complete':True,'completePages':[2,3,5],'unresolvedPages':[]}
        with connect() as db, patch.object(figures,'publication',return_value=publication):
            with self.assertRaisesRegex(ValueError,'cover_protected_originals'):
                rollout.reviewed_maps(db,self.version,self.subject,owner)
            publication['places'][self.key].append(figure(5))
            preview=rollout.reviewed_maps(db,self.version,self.subject,owner)
            before=adoption._current_set(db,self.version,self.other_key)
            receipt=rollout.reviewed_maps(db,self.version,self.subject,owner,preview['sha256'])
            self.assertTrue(receipt['applied'])
            latest=adoption._current_set(db,self.version,self.key)
            self.assertEqual([m['page'] for m in latest['payload']['maps']],[2,3,5])
            self.assertEqual(adoption._current_set(db,self.version,self.other_key)['id'],before['id'])
            self.assertTrue(rollout.reviewed_maps(db,self.version,self.subject,owner,preview['sha256'])['replayed'])

    def test_normal_planner_preserves_adoption_and_has_no_first_rebuild_revision(self):
        plan, _ = self.adopt()
        before = self.snapshots(media=True)
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            planned = source_maps.plan(db, version)
            self.assertTrue(all(place['preserve'] for place in planned.values()))
            from rockingest_engine import source_map_figures
            with patch.object(source_map_figures, 'publication', return_value={
                    'places': {}, 'complete': True, 'completePages': [], 'unresolvedPages': []}), \
                 patch.object(blobs, 'put', side_effect=AssertionError('protected planner wrote a blob')):
                planned = source_maps.plan(db, version)
                self.assertTrue(planned[self.key]['preserve'])
                # Keep the unrelated legacy fixture explicitly; this test covers
                # adoption lineage, not replacement of its other sector's maps.
                planned[self.other_key] = {'preserve': True}
                self.assertEqual(source_maps.build(db, version, planned), 0)
        self.assertEqual(before, self.snapshots(media=True))

    def test_fresh_owner_revision_alias_correction_and_visibility_changes_reject_before_storage(self):
        plan = self.preview()
        for field, value in (('revision', 10), ('correctionsCanonicalSha256', 'e' * 64),
                             ('visibility', 'PRIVATE'), ('stateSha256', 'f' * 64)):
            changed = self.proof(); changed['records'][0][field] = value
            with self.subTest(field=field), patch.object(blobs, 'put') as put:
                with self.assertRaisesRegex(RuntimeError, 'map_adoption_'):
                    self.adopt(plan, changed)
                put.assert_not_called()
        changed = self.proof(); changed['aliases'][0]['recordId'] = uid()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_owner_alias_changed'):
            self.adopt(plan, changed)
        stale = self.proof()
        stale['observedAt'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_owner_proof_stale'):
            self.adopt(plan, stale)

    def test_publication_hold_and_pdf_or_title_change_reject_after_preview(self):
        plan = self.preview()
        changes = [("UPDATE sources SET auto_publish=false WHERE id=%s", self.source,
                    "UPDATE sources SET auto_publish=NULL WHERE id=%s"),
                   ("UPDATE sources SET display_name='Changed' WHERE id=%s", self.source,
                    "UPDATE sources SET display_name='Fixture guide' WHERE id=%s"),
                   ("UPDATE versions SET original_blob=repeat('a',64) WHERE id=%s", self.version,
                    "UPDATE versions SET original_blob=sha256 WHERE id=%s")]
        for sql, identifier, undo in changes:
            with self.subTest(sql=sql):
                with connect() as db: db.execute(sql, (identifier,))
                try:
                    with patch.object(blobs, 'put') as put:
                        with self.assertRaisesRegex(RuntimeError, 'map_adoption_'):
                            self.adopt(plan)
                        put.assert_not_called()
                finally:
                    with connect() as db: db.execute(undo, (identifier,))

    def test_unreviewed_or_conflicting_completed_evidence_cannot_be_adopted(self):
        with connect() as db:
            changed = {**self.completed, 'assessment': {**self.completed['assessment'], 'confidence': .1}}
            db.execute('UPDATE audit SET details=%s WHERE resource_id=%s AND action=%s',
                       (Jsonb(changed), self.job['id'], 'source.evidence_review.completed'))
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_reading_requires_review'):
            self.preview()
        with connect() as db:
            audit(db, None, 'source.evidence_review.completed', self.job['id'], self.completed)
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_evidence_receipt_missing_or_conflicting'):
            self.preview()

    def test_wrong_covered_figure_or_other_subject_is_not_erased(self):
        ids = {item['page']: item['mapId'] for item in self.base['payload']['maps']}
        for extra in (ids[5], self.other['payload']['maps'][0]['mapId']):
            request = copy.deepcopy(self.request)
            request['coveredMapIds'] = [ids[3], extra]
            with self.subTest(extra=extra), self.assertRaisesRegex(RuntimeError, 'map_adoption_'):
                self.preview(request=request)
        with connect() as db:
            self.assertEqual(self.base, adoption._current_set(db, self.version, self.key))
            self.assertEqual(self.other, adoption._current_set(db, self.version, self.other_key))

    def test_staged_image_tampering_rejects_before_any_media_write(self):
        plan = self.preview()
        path = self.staging / plan['renderedImages'][0]['file']
        path.write_bytes(b'corrupt')
        before = self.snapshots(media=True)
        with patch.object(blobs, 'put') as put:
            with self.assertRaisesRegex(RuntimeError, 'map_adoption_staging_changed'):
                self.adopt(plan)
            put.assert_not_called()
        self.assertEqual(before, self.snapshots(media=True))

    def test_exact_delivery_is_idempotent_and_never_sweeps_other_pending_sets(self):
        plan, _ = self.adopt()
        with connect() as db:
            db.execute("UPDATE source_maps SET state='pending' WHERE id=%s", (self.other['id'],))
        send = Mock(return_value={'sequence': 17, 'replayed': False})
        first = adoption.deliver(plan, digest(plan), self.proof(), send=send)
        second = adoption.deliver(plan, digest(plan), self.proof(), send=send)
        self.assertFalse(first['replayed']); self.assertTrue(second['replayed'])
        send.assert_not_called()
        self.assertEqual(first['state'],'CLIMB_ASSEMBLY_PENDING')
        with connect() as db:
            self.assertEqual(adoption._current_set(db, self.version, self.other_key)['state'], 'pending')

    def test_delivery_rechecks_owner_freshness_after_payload_reads(self):
        plan, _ = self.adopt()
        proof, send = self.proof(), Mock()
        proof['observedAt'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_owner_proof_stale'):
            adoption.deliver(plan, digest(plan), proof, send=send)
        send.assert_not_called()
        with connect() as db:
            self.assertEqual(adoption._current_set(db, self.version, self.key)['state'], 'pending')

    def test_delivery_is_serialized_with_an_active_map_version_operation(self):
        plan, _ = self.adopt()
        send = Mock()
        with connect() as db:
            source_maps.lock_version(db, self.version)
            with self.assertRaisesRegex(RuntimeError, 'map_adoption_delivery_busy'):
                adoption.deliver(plan, digest(plan), self.proof(), send=send)
        send.assert_not_called()

    def test_transport_failure_never_marks_success_or_retries(self):
        plan, _ = self.adopt()
        send = Mock(side_effect=TimeoutError('retired map-only transport'))
        result = adoption.deliver(plan, digest(plan), self.proof(), send=send)
        self.assertEqual(result['state'],'CLIMB_ASSEMBLY_PENDING')
        send.assert_not_called()
        with connect() as db:
            self.assertEqual(adoption._current_set(db,self.version,self.key)['state'],'pending')

    def test_global_sender_holds_adoption_and_its_future_revisions(self):
        plan, _ = self.adopt()
        send = Mock(return_value={'sequence': 18, 'replayed': False})
        self.assertEqual(source_maps.deliver_pending(send), 0)
        with connect() as db:
            row = adoption._current_set(db, self.version, self.key)
            revision = row['revision'] + 1
            payload = {**row['payload'], 'revision': revision}
            db.execute('''INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                VALUES(%s,%s,%s,%s,%s,%s,%s)''', (uid(), self.version, self.key, revision,
                row['content_sha256'], Jsonb(payload), Jsonb(row['images'])))
        self.assertEqual(source_maps.deliver_pending(send), 0)
        send.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_adopted_set_changed'):
            adoption.deliver(plan, digest(plan), self.proof(), send=send)
        send.assert_not_called()

    def test_native_original_change_after_adoption_blocks_delivery_and_replay(self):
        plan, _ = self.adopt()
        with connect() as db:
            db.execute("UPDATE pages SET sha256=repeat('e',64) WHERE id=%s", (self.pages[3],))
        send = Mock()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_'):
            adoption.deliver(plan, digest(plan), self.proof(), send=send)
        with patch.object(blobs, 'put') as put:
            with self.assertRaisesRegex(RuntimeError, 'map_adoption_'):
                self.adopt(plan)
            put.assert_not_called()
        send.assert_not_called()

    def successor(self, changes=None):
        """A later complete media set; only its unadopted figure changes."""
        with connect() as db:
            row = adoption._current_set(db, self.version, self.key)
            revision = row['revision'] + 1
            payload = copy.deepcopy(row['payload'])
            payload['revision'] = revision
            payload['maps'][-1]['citation'] = 'Fixture guide, p. 29 (original guide map)'
            if changes:
                changes(payload)
            identifier = uid()
            db.execute('''INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                VALUES(%s,%s,%s,%s,%s,%s,%s)''', (identifier, self.version, self.key, revision,
                digest(payload), Jsonb(payload), Jsonb(row['images'])))
        return identifier, payload

    def test_successor_requires_its_own_read_only_exact_review_then_delivers_once(self):
        adopted, _ = self.adopt()
        original_send = Mock(return_value={'sequence': 20, 'replayed': False})
        adoption.deliver(adopted, digest(adopted), self.proof(), send=original_send)
        identifier, payload = self.successor()
        # Owner state may legitimately advance, but cannot silently change
        # during a reviewed successor delivery and cannot retarget its identity.
        owner = self.proof()
        owner['records'][0].update(revision=10, stateSha256='e' * 64)
        before = self.snapshots(media=True)
        with patch.object(blobs, 'put', side_effect=AssertionError('successor preview wrote a blob')), \
             patch.object(source_maps, 'render_map', side_effect=AssertionError('successor preview rendered')):
            with connect() as db:
                plan = adoption.preview_delivery(db, adopted, digest(adopted), owner)
                self.assertEqual(db.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'], 'on')
        self.assertEqual(before, self.snapshots(media=True))
        self.assertEqual(plan['mapSet']['id'], identifier)
        self.assertEqual(plan['payload'], payload)
        self.assertEqual(plan['owner']['revision'], 10)
        send = Mock(return_value={'sequence': 21, 'replayed': False})
        self.assertEqual(source_maps.deliver_pending(send), 0)
        first = adoption.deliver(plan, digest(plan), owner, send=send)
        self.assertEqual(first['mapSetId'], identifier)
        send.assert_not_called()
        self.assertEqual(first['state'],'CLIMB_ASSEMBLY_PENDING')
        after = self.snapshots(media=True)
        again = adoption.deliver(plan, digest(plan), owner, send=send)
        self.assertTrue(again['replayed'])
        self.assertEqual(again['state'],'CLIMB_ASSEMBLY_PENDING')
        self.assertEqual(after, self.snapshots(media=True))
        send.assert_not_called()

    def test_successor_review_rejects_removed_adopted_figure_and_reintroduced_half(self):
        adopted, _ = self.adopt()
        old_half = next(item for item in self.base['payload']['maps'] if item['page'] == 2)
        for mutate in (lambda p: p['maps'].pop(0),
                       lambda p: p['maps'].append(copy.deepcopy(old_half))):
            identifier, _ = self.successor(mutate)
            try:
                with connect() as db:
                    with self.assertRaisesRegex(RuntimeError, 'map_adoption_(adopted_figure_changed|covered_half_reintroduced)'):
                        adoption.preview_delivery(db, adopted, digest(adopted), self.proof())
            finally:
                with connect() as db:
                    db.execute('DELETE FROM source_maps WHERE id=%s', (identifier,))

    def test_successor_plan_cannot_retarget_owner_or_accept_later_media_drift(self):
        adopted, _ = self.adopt()
        self.successor()
        changed = self.proof()
        changed['records'][0]['id'] = uid()
        for alias in changed['aliases']: alias['recordId'] = changed['records'][0]['id']
        with connect() as db:
            with self.assertRaisesRegex(RuntimeError, 'map_adoption_owner_binding_changed'):
                adoption.preview_delivery(db, adopted, digest(adopted), changed)
        with connect() as db:
            plan = adoption.preview_delivery(db, adopted, digest(adopted), self.proof())
        self.successor()
        send = Mock()
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_successor_binding_changed'):
            adoption.deliver(plan, digest(plan), self.proof(), send=send)
        send.assert_not_called()

    def test_successor_review_checks_every_adoption_for_the_same_subject(self):
        first, _ = self.adopt()
        adoption.deliver(first, digest(first), self.proof())
        with connect() as db:
            # Previously accepted adoption is the starting state for the second review.
            db.execute("UPDATE source_maps SET state='delivered' WHERE id=%s",(adoption._current_set(db,self.version,self.key)['id'],))
            current = adoption._current_set(db, self.version, self.key)
            old = next(item for item in current['payload']['maps'] if item['page'] == 5)
            chosen = source_maps.select(source_maps._markers(db, self.version), {self.key: 'sector'})
            candidate = next(item for item in chosen[self.key] if item['page'] == 5)
            context = spreads.contexts(db, self.version, chosen)[
                (str(candidate['page_id']), tuple(candidate['crop']))]['input']
            job = copy.deepcopy(self.job); job['id'] = uid()
            job['input'].update(targetPageId=str(candidate['page_id']), targetCrop=candidate['crop'], mapId=old['mapId'])
            job['scope']['pages'] = [{key: page[value] for key, value in (
                ('id', 'id'), ('number', 'number'), ('sha256', 'sha256'), ('imageBlob', 'image_blob'),
                ('width', 'width'), ('height', 'height'))} for page in context['pages']]
            reading = {**self.reading, 'classification': 'WHOLE', 'targetPrintedPage': 29,
                'facingPage': None, 'facingPrintedPage': None, 'facingMapBox': None,
                'continuesDrawing': False, 'gutterContact': False, 'facingHasMapContent': False}
            batch, manifest = uid(), {'jobs': [job]}
            audit(db, None, 'source.evidence_review.prepared', batch,
                  {'manifestBlob': blobs.put(canonical(manifest)), 'manifestSha256': digest(manifest)})
            audit(db, None, 'source.evidence_review.completed', job['id'], {**self.completed,
                'batchId': batch, 'jobSha256': digest(job), 'outputBlob': blobs.put(canonical(reading)),
                'assessment': spreads.decision(context, reading)})
        request = {**self.request, 'adoptionId': uid(), 'evidenceJobId': job['id'], 'coveredMapIds': [old['mapId']]}
        retargeted = self.proof(); retargeted['records'][0]['id'] = uid()
        for alias in retargeted['aliases']: alias['recordId'] = retargeted['records'][0]['id']
        with self.assertRaisesRegex(RuntimeError, 'map_adoption_owner_binding_changed'):
            self.preview(request=request, proof=retargeted)
        second, _ = self.adopt(self.preview(request=request))
        with connect() as db:
            reviewed = adoption.preview_delivery(db, first, digest(first), self.proof())
        self.assertEqual({item['adoptionId'] for item in reviewed['lineage']},
                         {first['request']['adoptionId'], second['request']['adoptionId']})
        # Anchoring to the first receipt cannot hide corruption of the second figure.
        for mutate in (lambda p: p['maps'].pop(-1),
                       lambda p: p['maps'][-1].update(crop=[0, 0, 1, 1])):
            identifier, _ = self.successor(mutate)
            try:
                with connect() as db:
                    with self.assertRaisesRegex(RuntimeError, 'map_adoption_adopted_figure_changed'):
                        adoption.preview_delivery(db, first, digest(first), self.proof())
            finally:
                with connect() as db: db.execute('DELETE FROM source_maps WHERE id=%s', (identifier,))

    def test_marker_context_change_holds_existing_artifacts_in_future_planner(self):
        self.adopt()
        before = self.snapshots(media=True)['source_maps']
        with connect() as db:
            db.execute("UPDATE facts SET value=jsonb_set(value,'{geometry,points}',%s::jsonb) WHERE version_id=%s AND page_id=%s AND field='map_position'",
                       (Jsonb([{'x': .7, 'y': .7}, {'x': .8, 'y': .8}]), self.version, self.pages[3]))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            with self.assertRaisesRegex(RuntimeError, 'map_adoption_adopted_context_changed'):
                source_maps.plan(db, version)
        self.assertEqual(before, self.snapshots(media=True)['source_maps'])


if __name__ == '__main__':
    unittest.main()

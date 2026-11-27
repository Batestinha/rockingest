"""Source inventories replace legacy sets through the ordinary persisted planner."""
import copy
import unittest
from unittest.mock import Mock, patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_requirements, guide_book_context, source_map_figures as figures, source_maps
from rockingest_engine.db import add_unit, connect, uid
from rockingest_engine.fact_revisions import wire_digest
from test_engine import only_source, save_settings
from test_source_map_adoption import SourceMapAdoptionTests


class SourceMapInventoryPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(SourceMapAdoptionTests.setUpClass.__func__)
    tearDownClass = classmethod(SourceMapAdoptionTests.tearDownClass.__func__)
    setUp = SourceMapAdoptionTests.setUp
    _fact = SourceMapAdoptionTests._fact
    now = staticmethod(SourceMapAdoptionTests.now)

    def test_a_cited_map_page_enters_inventory_without_a_marker(self):
        self.patches.enter_context(patch.object(guide_book_context, 'context', return_value=None))
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (self.source,))
            db.execute('DELETE FROM source_map_calibrations WHERE version_id=%s', (self.version,))
            db.execute("UPDATE facts SET superseded=true WHERE version_id=%s AND field='map_position'", (self.version,))
            work, subject, container = uid(), uid(), uid()
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)', (subject, self.source))
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id,completed_generation)
                          VALUES(%s,%s,%s,%s,%s,1)''', (work, self.source, self.version, subject, uid()))
            rows = db.execute('SELECT id,sha256 FROM pages WHERE version_id=%s AND number IN (2,3,4) ORDER BY number',
                              (self.version,)).fetchall()
            evidence = [{'id': str(row['id']), 'sha256': row['sha256']} for row in rows]
            evidence[-1]['sha256'] = '0' * 64  # Page 4 was cited with different pixels.
            dependency = wire_digest(evidence)
            question = {'element': 'guidebook_map', 'dependencySha256': dependency}
            data = {'climb': {'id': container}, 'evidence': evidence, 'dependencySha256': dependency}
            unit = add_unit(db, self.version, 'climb_assess', uid(), data)
            answer = {'element': 'guidebook_map', 'status': 'PRESENT',
                      'pageIds': [self.pages[2], self.pages[4], self.pages[5]]}  # Page 5 is outside the slice.
            receipt = {'assessments': [answer], 'dependencySha256': dependency, 'evidenceSha256': wire_digest(evidence)}
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(receipt), unit))
            req = climb_requirements.require(db, self.version, container, 'omission:guidebook_map',
                                             {'question': question, 'slice': wire_digest(evidence)}, work_ids=[unit])
            climb_requirements.attach(db, work, 1, [req])
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()

            def targets():
                return [item['input']['targetPdfPage'] for item in figures.inputs(db, self.version)]

            self.assertEqual(targets(), [2], 'the cited original requires a map inspection')
            result = figures.publication(db, self.version)
            self.assertEqual(result['unresolvedPages'], [2])
            self.assertEqual(result['places'], {})
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            self.assertEqual(figures.due(db, version), [])
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            with patch.object(figures, 'fallback_scope', return_value={'fixture': True}):
                self.assertEqual([w['input']['targetPdfPage'] for w in figures.due(db, version)], [2])

            db.execute('UPDATE sources SET climb_rollout_subjects=%s::uuid[] WHERE id=%s', ([uid()], self.source))
            self.assertEqual(targets(), [])
            db.execute('UPDATE sources SET climb_rollout_subjects=NULL WHERE id=%s', (self.source,))
            for changed in ({'evidenceSha256': 'wrong'}, {'dependencySha256': 'wrong'},
                            {'assessments': [{**answer, 'status': 'UNRESOLVED'}]}):
                db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({**receipt, **changed}), unit))
                self.assertEqual(targets(), [])
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(receipt), unit))
            db.execute("UPDATE climb_work SET state='imported' WHERE id=%s", (work,))
            self.assertEqual(targets(), [2])
            db.execute("UPDATE climb_work SET state='withdrawn' WHERE id=%s", (work,))
            self.assertEqual(targets(), [])

            db.execute("UPDATE climb_work SET state='blocked' WHERE id=%s", (work,))
            self.inventory(db, 2, self.key, split=False)
            db.execute('UPDATE climb_work SET completed_generation=2,generation=2 WHERE id=%s', (work,))
            self.assertIsNone(db.execute('SELECT 1 FROM climb_dependencies WHERE work_id=%s', (work,)).fetchone())
            self.assertEqual(targets(), [2], 'the inspected map survives completion of the requesting climb')
            self.assertEqual(figures.due(db, version), [])
            published = figures.publication(db, self.version)
            self.assertEqual([f['spread']['pages'] for f in published['places'][self.key]], [[2]])
            db.execute("UPDATE pages SET image_blob=%s WHERE id=%s", ('f' * 64, self.pages[2]))
            self.assertEqual(targets(), [])

    def test_rejected_unmarked_parking_map_is_recovered_and_published_by_ordinary_planning(self):
        save_settings(self, {'configuration': {}, 'revision': 1})
        book_reader = self.patches.enter_context(patch.object(guide_book_context, 'context', return_value=None))
        with connect() as db:
            db.execute("UPDATE versions SET media_type='application/pdf' WHERE id=%s", (self.version,))
            # Only the climbing page was calibrated. Its neighbouring parking
            # plan has no climbing markers and must not disappear from coverage.
            db.execute('DELETE FROM source_map_calibrations WHERE version_id=%s AND page_id<>%s',
                       (self.version, self.pages[2]))
            db.execute("UPDATE facts SET superseded=true WHERE version_id=%s AND field='map_position' AND page_id<>%s",
                       (self.version,self.pages[2]))
            wanted = figures.inputs(db, self.version)[0]
            context = wanted['input']
            owner = next(o['ref'] for o in context['owners'] if self.key in o['entityKeys'])
            climbing = {'targetPdfPage': 2, 'ownerRefs': [owner], 'ownershipConfidence': .99,
                'ownershipEvidence': 'Sector heading and named climbing objects.',
                'map': {'classification': 'WHOLE', 'confidence': .99, 'targetPrintedPage': 27,
                    'facingPage': None, 'facingPrintedPage': None, 'targetMapBox': [.05, .1, .9, .8],
                    'facingMapBox': None, 'gutterContact': False, 'continuesDrawing': False,
                    'facingHasMapContent': False, 'continuity': '', 'evidence': 'Complete climbing plan.'}}
            parking = copy.deepcopy(climbing)
            parking.update(targetPdfPage=1, ownershipConfidence=.84,
                           ownershipEvidence='P was initially mistaken for a climbing label.')
            parking['map']['targetPrintedPage'] = 26
            reading = {'pages': [{'pdfPage': p['number'], 'inspected': True, 'complete': True,
                                 'evidence': 'Full page inspected.'} for p in context['pages']],
                       'figures': [parking, climbing]}
            identifier = add_unit(db, self.version, 'map_calibration', wanted['key'], context)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            figures.commit(db, unit, {'reading': reading, 'provider': {'fixture': True}})
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            with patch.object(figures, 'fallback_scope', return_value={'fixture': True}):
                recovery = figures.due(db, version)
            self.assertEqual(len(recovery), 1)
            repair = recovery[0]
            self.assertEqual(repair['input']['targetPdfPage'], 1)
            self.assertEqual([p['number'] for p in repair['input']['pages']], [1, 2])
            self.assertEqual(figures.publication(db, self.version)['unresolvedPages'], [1])
            self.assertIsNone(db.execute('SELECT 1 FROM source_map_calibrations WHERE page_id=%s',
                                        (self.pages[1],)).fetchone())
            identifier = add_unit(db, self.version, 'map_calibration', repair['key'], repair['input'])
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            uncertain = copy.deepcopy(reading)
            uncertain['pages'] = uncertain['pages'][:2]
            uncertain['figures'][0]['ownershipEvidence'] = 'Parking recognized; untitled page needs section context.'
            figures.commit(db, unit, {'reading': uncertain, 'provider': {'fixture': True}})
            self.assertEqual(figures.due(db, version), [])
            paid = db.execute('SELECT input,receipt FROM units WHERE id=%s', (identifier,)).fetchone()
            context_evidence = {'source': 'original_pdf_bookmarks', 'originalSha256': version['original_blob'],
                'bookmarks': [{'level': 1, 'title': 'Fixture sector', 'pdfPage': 1}]}
            book_reader.return_value = context_evidence
            with patch.object(figures, 'fallback_scope', return_value={'fixture': True}):
                followup = figures.due(db, version)
            self.assertEqual(len(followup), 1)
            repair = followup[0]
            self.assertEqual(repair['input']['bookContext'], context_evidence)
            self.assertEqual(repair['input']['recovery']['previousReading'], uncertain)
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s', (identifier,)).fetchone(), paid)
            identifier = add_unit(db, self.version, 'map_calibration', repair['key'], repair['input'])
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            recovered = copy.deepcopy(reading)
            recovered['pages'] = recovered['pages'][:2]
            recovered['figures'][0].update(ownershipConfidence=.99,
                ownershipEvidence='Parking P, sector heading and the connecting approach identify the owner.')
            figures.commit(db, unit, {'reading': recovered, 'provider': {'fixture': True}})
            self.assertEqual(figures.due(db, version), [])
            publication = figures.publication(db, self.version)
            self.assertTrue(publication['complete'])
            drawings = publication['places'][self.key]
            self.assertEqual([f['spread']['pages'] for f in drawings], [[1],[2]])
            self.assertEqual([f['spread']['printedPages'] for f in drawings], [[26],[27]])
            plan = source_maps.plan(db, version)
            source_maps.build(db, version, plan)
            row = db.execute('SELECT payload FROM source_maps WHERE version_id=%s AND subject_key=%s '
                             'ORDER BY revision DESC LIMIT 1', (self.version, self.key)).fetchone()
            self.assertEqual([m['citation'] for m in row['payload']['maps']],
                ['Fixture guide, p. 26 (original guide map)','Fixture guide, p. 27 (original guide map)'])
            self.assertEqual(source_maps.build(db, version, plan), 0)

    def inventory(self, db, number, owner, split):
        wanted = next(w for w in figures.inputs(db, self.version) if w['input']['targetPdfPage'] == number)
        context = wanted['input']
        ref = next(o['ref'] for o in context['owners'] if owner in o['entityKeys'])
        reading = {'pages': [{'pdfPage': p['number'], 'inspected': True, 'complete': True, 'evidence': 'All figures accounted for.'}
                             for p in context['pages']],
            'figures': [{'targetPdfPage': number, 'ownerRefs': [ref], 'ownershipConfidence': .99,
                'ownershipEvidence': 'Title and the named boulders identify this sector.',
                'map': {'classification': 'SPLIT' if split else 'WHOLE', 'confidence': .99,
                    'targetPrintedPage': 26 if split else None, 'facingPage': number + 1 if split else None,
                    'facingPrintedPage': 27 if split else None, 'targetMapBox': [.05, .1, .95 if split else .9, .8],
                    'facingMapBox': [0, .1, .95, .8] if split else None,
                    'gutterContact': split, 'continuesDrawing': split, 'facingHasMapContent': split,
                    'continuity': 'The same trail and outline meet at the gutter.' if split else '',
                    'evidence': 'The complete original map figure.'}}]}
        identifier = add_unit(db, self.version, 'map_calibration', wanted['key'], context)
        unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
        figures.commit(db, unit, {'reading': reading, 'provider': {'fixture': True}})

    def test_the_digest_reads_through_indexes_and_still_sees_a_sectors_decision(self):
        # 2026-11-20: joined by version, every digest read all 266k decisions (and, on a large guide, every unit's input).
        import inspect
        from psycopg.types.json import Jsonb
        from rockingest_engine.db import uid
        text = inspect.getsource(source_maps.input_digest)
        self.assertIn("u.kind='map_calibration'", text)
        self.assertIn('CROSS JOIN LATERAL (SELECT d.id,d.decision,d.fact_sha256 FROM decisions d WHERE d.fact_id=f.id OFFSET 0) d', text)
        with connect() as db:
            fact = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_kind IN ('region','area','sector')
                ORDER BY id LIMIT 1""", (self.version,)).fetchone()
            self.assertIsNotNone(fact)
            before = source_maps.input_digest(db, self.version)
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''', (uid(), uid(), fact['id'], uid(), fact['fact_sha256'],
                fact['evidence_sha256'], Jsonb(fact['value'])))
            self.assertNotEqual(source_maps.input_digest(db, self.version), before, 'a decision on a sector fact is an input')
            db.rollback()

    def test_verified_spread_replaces_both_halves_and_wrong_owners_while_unread_maps_survive(self):
        with connect() as db:
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            decisions = db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n']
            before = source_maps.input_digest(db, self.version)
            self.inventory(db, 2, self.key, True)
            self.assertNotEqual(source_maps.input_digest(db, self.version), before)
            partial = source_maps.plan(db, version)
            self.assertTrue(partial[self.key]['preserve'])
            self.assertTrue(partial[self.other_key]['preserve'])
            self.assertEqual(source_maps.build(db, version, partial), 0)
            prior = db.execute('SELECT payload,images FROM source_maps WHERE id=%s', (self.base['id'],)).fetchone()
            self.assertEqual(prior['payload'], self.base['payload'])
            self.assertEqual(prior['images'], self.base['images'])
            self.inventory(db, 5, self.other_key, False)
            self.assertEqual(figures.due(db, version), [])
            planned = source_maps.plan(db, version)
            self.assertEqual(planned[self.key]['maps'][0]['spread']['pages'], [2, 3])
            self.assertEqual([m['page'] for m in planned[self.other_key]['maps']], [5])
            self.assertEqual(source_maps.build(db, version, planned), 2)
            rows = db.execute('SELECT subject_key,payload FROM source_maps WHERE version_id=%s AND revision=2',
                              (self.version,)).fetchall()
            payload = next(r['payload'] for r in rows if r['subject_key'] == self.key)
            self.assertEqual(payload['maps'][0]['citation'], 'Fixture guide, pp. 26–27 (original guide map)')
            self.assertGreater(payload['maps'][0]['full']['width'], payload['maps'][0]['full']['height'])
            self.assertEqual(len(payload['maps']), 1)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n'], decisions)
            self.assertEqual(source_maps.build(db, version, planned), 0)

    def test_partial_plan_is_acknowledged_without_repeated_rewrites_and_new_evidence_resumes_it(self):
        with connect() as db, only_source(self.source):
            self.inventory(db, 2, self.key, True)
            self.assertEqual(source_maps.maintain(db), 0)
            before = db.execute('SELECT count(*) AS n FROM source_maps WHERE version_id=%s', (self.version,)).fetchone()['n']
            with patch.object(source_maps, 'build') as build:
                self.assertIsNone(source_maps.maintain(db))
                build.assert_not_called()
            self.inventory(db, 5, self.other_key, False)
            self.assertEqual(source_maps.maintain(db), 2)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM source_maps WHERE version_id=%s', (self.version,)).fetchone()['n'], before + 2)

    def test_reading_only_one_half_cannot_replace_a_retained_joined_map(self):
        with connect() as db:
            self.inventory(db, 2, self.key, True)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            source_maps.build(db, version, source_maps.plan(db, version))
            row = db.execute('SELECT * FROM source_maps WHERE version_id=%s AND subject_key=%s ORDER BY revision DESC LIMIT 1',
                             (self.version, self.key)).fetchone()
            inventory = {'complete': False, 'completePages': [2], 'places': {
                self.key: [{'page': 2, 'spread': {'pages': [2]}}]}}
            result = source_maps.reconcile(self.version, inventory, {self.key: row})
            self.assertTrue(result[self.key]['preserve'])

    def test_unspent_legacy_work_moves_to_the_new_reader_without_a_model_call_or_approval(self):
        from rockingest_engine.db import digest
        with connect() as db:
            wanted = next(w for w in figures.inputs(db, self.version) if w['input']['targetPdfPage'] == 2)
            legacy = {**wanted['input'], 'recipe': figures.LEGACY_RECIPE, 'readerSha256': figures.LEGACY_READER}
            identifier = add_unit(db, self.version, 'map_calibration', figures.LEGACY_RECIPE+':'+digest(legacy), legacy)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            before = db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n']
        with patch.object(figures, 'fallback_scope', return_value={'fixture': True}), \
                patch('rockingest_engine.provider.invoke') as invoke:
            result = figures.perform(unit, {'revision': 1})
        invoke.assert_not_called()
        with connect() as db:
            receipt = figures.commit(db, unit, result)
            self.assertEqual(receipt['state'], 'superseded')
            replacement = db.execute('SELECT * FROM units WHERE id=%s', (receipt['replacementUnitId'],)).fetchone()
            self.assertEqual(replacement['input_key'], wanted['key'])
            self.assertEqual(replacement['input']['readerSha256'], figures.READER)
            self.assertIsNone(replacement['receipt'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n'], before)
            # Replaying the technical commit is idempotent.
            self.assertEqual(figures.commit(db, unit, result)['replacementUnitId'], receipt['replacementUnitId'])

    def test_unspent_current_question_replans_with_book_context_and_source_priority(self):
        with connect() as db:
            db.execute("UPDATE versions SET media_type='application/pdf' WHERE id=%s", (self.version,))
            with patch.object(guide_book_context, 'context', return_value=None):
                old = next(w for w in figures.inputs(db, self.version) if w['input']['targetPdfPage'] == 5)
            identifier = add_unit(db, self.version, 'map_calibration', old['key'], old['input'])
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            before = db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n']
        evidence = {'source': 'original_pdf_bookmarks', 'originalSha256': 'fixture',
                    'bookmarks': [{'level': 1, 'title': 'Fixture sector', 'pdfPage': 1}]}
        with patch.object(guide_book_context, 'context', return_value=evidence), \
             patch.object(figures, 'fallback_scope', return_value={'fixture': True}), \
             patch('rockingest_engine.provider.invoke') as invoke:
            result = figures.perform(unit, {'revision': 1})
        invoke.assert_not_called()
        with connect() as db:
            receipt = figures.commit(db, unit, result)
            self.assertEqual(receipt['reason'], 'unspent_book_context')
            replacement = db.execute('SELECT * FROM units WHERE id=%s', (receipt['replacementUnitId'],)).fetchone()
            self.assertEqual(replacement['input']['targetPdfPage'], 1)
            self.assertEqual(replacement['input']['bookContext'], evidence)
            self.assertIsNone(replacement['receipt'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (identifier,)).fetchone()['input'], old['input'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM agent_attempts WHERE unit_id=%s', (identifier,)).fetchone()['n'], 0)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM decisions').fetchone()['n'], before)
            self.assertEqual(figures.commit(db, unit, result)['replacementUnitId'], receipt['replacementUnitId'])

    def test_failed_render_is_not_acknowledged_and_is_retried_by_ordinary_upkeep(self):
        with connect() as db:
            self.inventory(db, 2, self.key, True)
            self.inventory(db, 5, self.other_key, False)
            before = db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s',
                                (self.version,)).fetchone()['inputs_sha']
            with only_source(self.source):
                with patch.object(source_maps, 'build', side_effect=OSError('transient render failure')):
                    self.assertIsNone(source_maps.maintain(db))
                self.assertEqual(db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s',
                                           (self.version,)).fetchone()['inputs_sha'], before)
                self.assertEqual(source_maps.maintain(db), 2)
            self.assertNotEqual(db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s',
                                          (self.version,)).fetchone()['inputs_sha'], before)

    def test_source_publication_hold_blocks_backfill_and_delivery_until_released(self):
        with connect() as db:
            self.inventory(db, 2, self.key, True)
            self.inventory(db, 5, self.other_key, False)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            source_maps.build(db, version, source_maps.plan(db, version))
            db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (self.source,))
        send = Mock(return_value={'accepted': True})
        with only_source(self.source):
            self.assertEqual(source_maps.deliver_pending(send), 0)
            send.assert_not_called()
            with connect() as db:
                self.assertIsNone(source_maps.maintain(db))
                db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (self.source,))
            self.assertEqual(source_maps.deliver_pending(send), 0)
            send.assert_not_called()

    def test_a_hold_changed_after_selection_is_rechecked_before_transport(self):
        with connect() as db:
            self.inventory(db, 2, self.key, True)
            self.inventory(db, 5, self.other_key, False)
            version = db.execute('SELECT * FROM versions WHERE id=%s', (self.version,)).fetchone()
            source_maps.build(db, version, source_maps.plan(db, version))
        read = source_maps.blobs.read
        def hold_after_image_read(sha):
            data = read(sha)
            with connect() as db:
                db.execute('UPDATE sources SET auto_publish=false WHERE id=%s AND auto_publish IS DISTINCT FROM false',
                           (self.source,))
            return data
        send = Mock()
        with only_source(self.source), patch.object(source_maps.blobs, 'read', side_effect=hold_after_image_read):
            self.assertEqual(source_maps.deliver_pending(send), 0)
        send.assert_not_called()


if __name__ == '__main__':
    unittest.main()

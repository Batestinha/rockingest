"""Source image aliases require real native proof, never URL-only acceptance."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, image_variants as variants, interpretation as engine, knowledge as k
from rockingest_engine.db import canonical, connect, digest, uid
from test_identity_comparisons import IdentityComparisonTests

ASSET = 'https://static.wixstatic.com/media/d3d205_' + 'a' * 32 + '~mv2.jpg'


def fit(width, height):
    return ASSET + f'/v1/fit/w_{width},h_{height},q_90,enc_avif,quality_auto/' + ASSET.rsplit('/', 1)[1]


class ImageVariantPolicyTests(unittest.TestCase):
    def test_only_known_full_frame_transforms_find_candidate_aliases(self):
        self.assertEqual(variants.asset_key(ASSET), variants.asset_key(fit(1000, 800)))
        for changed in [
            fit(1000, 800).replace('/fit/', '/fill/'),
            fit(1000, 800).replace('/fit/', '/crop/'),
            fit(1000, 800).replace('q_90,', 'blur_20,q_90,'),
            fit(1000, 800).replace('q_90,', 'rot_90,q_90,'),
            fit(1000, 800).replace('static.wixstatic.com', 'example.org'),
            fit(1000, 800) + '?version=changed',
            fit(1000, 800).replace('w_1000,', 'w_1000,w_500,'),
        ]:
            self.assertIsNone(variants.asset_key(changed), changed)
        self.assertNotEqual(variants.asset_key(ASSET), variants.asset_key(ASSET.replace('a' * 32, 'b' * 32)))

    def test_frame_ratio_guard_preserves_materially_different_views(self):
        self.assertTrue(variants.compatible_frames([{'width': 1806, 'height': 693},
                                                   {'width': 2186, 'height': 839}]))
        self.assertFalse(variants.compatible_frames([{'width': 1806, 'height': 693},
                                                    {'width': 2186, 'height': 1000}]))
        self.assertFalse(variants.compatible_frames([{'width': 0, 'height': 10}]))


class ImageVariantPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: IdentityComparisonTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: IdentityComparisonTests.tearDownClass.__func__(cls))
    setUp = IdentityComparisonTests.setUp
    tearDown = IdentityComparisonTests.tearDown
    fixture = IdentityComparisonTests.fixture
    execute = IdentityComparisonTests.execute
    next_work = IdentityComparisonTests.next_work
    accepted = IdentityComparisonTests.accepted
    finish_reviews = IdentityComparisonTests.finish_reviews
    pair = IdentityComparisonTests.pair

    def variants(self):
        first, second, version, _, _ = self.pair()
        with connect() as db:
            db.execute("UPDATE versions SET web_recipe='isolated-variant-fixture' WHERE id=%s", (version,))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            for root, size in [(first, 1000), (second, 2000)]:
                row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
                packet = json.loads(blobs.read(row['evidence_blob']))
                image = variants.primary_anchor(packet)
                image.update(width=size, height=size, originalImageSha256=image['imageSha256'],
                             sourceUrl=fit(size, size), sourceUrls=[fit(size, size)],
                             sourceBlock=uid(), sourceBlocks=[], occurrences=[])
                image['sourceBlocks'] = [image['sourceBlock']]
                packet['sourceKey'] = 'image:' + image['imageSha256']
                db.execute('UPDATE interpretation_units SET source_key=%s,evidence_blob=%s WHERE id=%s',
                           (packet['sourceKey'], blobs.put(canonical(packet)), root))
                db.execute('UPDATE evidence_anchors SET data=%s,content_sha256=%s WHERE interpretation_id=%s AND id=%s',
                           (Jsonb(image), digest(image), root, image['id']))
        # Source metadata is the controlled fixture input, before the native
        # baseline. Establish actual isolated native receipts for that input.
        for root in [first, second]:
            with connect() as db:
                row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
                packet = json.loads(blobs.read(row['evidence_blob']))
                graph = engine.graph_for(db, row)
                work = engine.work(db, row, 'review_interpretation', packet,
                                   targets=sorted(k.dependencies(graph, packet)), findings=[])
            self.execute(str(work), self.accepted(self.next_work(root)))
        return first, second, version

    def queue(self, version):
        with connect() as db:
            self.assertEqual(variants.refresh(db, version), 1)
            return db.execute("""SELECT * FROM units WHERE version_id=%s AND receipt IS NULL
                AND input ? 'imageVariantComparison'""", (version,)).fetchone()

    def test_pending_equivalence_does_not_exclude_or_accept_any_source(self):
        first, second, version = self.variants()
        with connect() as db:
            before = db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
        work = self.queue(version)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM interpretation_units WHERE version_id=%s AND state='excluded'",
                                        (version,)).fetchone()['n'], 0)
            self.assertEqual(before, db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertFalse(engine.completion(db, version))
        self.assertEqual(work['input']['rootId'], second)
        packet = json.loads(blobs.read(work['input']['evidenceBlob']))
        self.assertEqual({a['id'] for a in packet['anchors']}, {'i1', 'i2'})

    def test_native_rejection_retains_both_interpretations_and_paid_history(self):
        first, second, version = self.variants()
        with connect() as db:
            revisions = db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
        work = self.queue(version)
        verdict = self.accepted(work)
        verdict['checks'][0].update(status='rejected', reason='The second frame has a changed annotation.')
        self.execute(str(work['id']), verdict)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM interpretation_units WHERE version_id=%s AND state='excluded'",
                                        (version,)).fetchone()['n'], 0)
            self.assertEqual(revisions, db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            self.assertEqual(variants.refresh(db, version), 0)

    def test_actual_equivalence_still_requires_native_semantic_reconciliation(self):
        first, second, version = self.variants()
        with connect() as db:
            revisions = db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
            checks = db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            inputs = db.execute('SELECT id,input FROM units ORDER BY ordinal').fetchall()
        work = self.queue(version)
        self.execute(str(work['id']), self.accepted(work))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (first,)).fetchone()['state'], 'excluded')
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (second,)).fetchone()['state'], 'complete')
            self.assertEqual(revisions, db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            self.assertEqual(checks, db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            current = {r['id']: r['input'] for r in db.execute('SELECT id,input FROM units').fetchall()}
            self.assertTrue(all(current[r['id']] == r['input'] for r in inputs))
            self.assertTrue(any(f['target'] == 'graph' for f in engine.findings(db, second)))
            self.assertFalse(db.execute('''SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id IN (%s,%s) AND f.ready AND NOT f.superseded''', (first, second)).fetchone())
            primary = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (second,)).fetchone()
            peer = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (first,)).fetchone()
            self.assertTrue(set(peer['page_ids']) <= set(primary['page_ids']))
        review = self.next_work(second)
        with connect() as db:
            dispositions = [{'id': f['id'], 'status': 'resolved', 'reason': 'Inspected both originals and retained readings.'}
                            for f in engine.findings(db, second)]
        self.execute(str(review['id']), self.accepted(review, dispositions))
        self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (second,)).fetchone()['state'], 'complete')
            self.assertEqual(variants.refresh(db, version), 0)

    def test_alias_metadata_cannot_rewrite_a_native_source_obligation(self):
        first, second, version = self.variants()
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (second,)).fetchone()
            packet = json.loads(blobs.read(row['evidence_blob']))
            graph = engine.graph_for(db, row)
        before = k.dependencies(graph, packet)
        image = variants.primary_anchor(packet)
        image[variants.ALIASES] = [{'sourceUrls': [fit(1000, 1000)], 'sourceBlocks': [uid()]}]
        self.assertEqual(before, k.dependencies(graph, packet))
        image['sourceSha256'] = 'a genuinely changed original'
        self.assertNotEqual(before, k.dependencies(graph, packet))

    def test_human_decisions_defer_adoption(self):
        first, second, version = self.variants()
        with connect() as db:
            fact = db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND f.ready LIMIT 1''', (first,)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                       (uid(), uid(), fact['id'], uid(), fact['fact_sha256'], fact['evidence_sha256'], Jsonb(fact['value'])))
            self.assertEqual(variants.refresh(db, version), 0)

    def test_grouping_keeps_best_frame_and_all_unverified_source_occurrences(self):
        first, second, version = self.variants()
        with connect() as db:
            rows = db.execute('SELECT evidence_blob FROM interpretation_units WHERE version_id=%s ORDER BY ordinal', (version,)).fetchall()
        packets = [json.loads(blobs.read(r['evidence_blob'])) for r in rows]
        grouped = variants.group_packets(packets)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(variants.primary_anchor(grouped[0])['width'], 2000)
        self.assertEqual(sum(a['kind']=='image' for a in variants.ownership_anchors(grouped[0])), 2)
        self.assertTrue(any(a['kind']=='text' for a in variants.ownership_anchors(grouped[0])))
        self.assertEqual(len(variants.primary_anchor(grouped[0])[variants.CANDIDATES]), 1)

    def test_existing_paid_retry_is_not_retired_or_rewritten(self):
        first, second, version = self.variants()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            work=engine.work(db,row,'review_interpretation',packet,targets=['entity:3'],findings=[])
            db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'topo_verification',%s,'fixture','fixture',1,'{}','fixture','failed')""",
                       (uid(),work,uid()))
            before=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertEqual(variants.refresh(db,version),0)
            self.assertEqual(before,db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone())

    def test_group_owns_both_roots_while_native_comparison_is_pending(self):
        from rockingest_engine import interpretation_schedule as scheduler
        first, second, version = self.variants()
        comparison=self.queue(version)
        with connect() as db, db.transaction(force_rollback=True):
            # Other suite fixtures retain queued sources. Isolate admission
            # inside this rolled-back test transaction; fairness must not be
            # mistaken for a guarantee that this source is selected first.
            db.execute('UPDATE versions SET current=false WHERE id<>%s',(version,))
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            peer_work=engine.work(db,row,'review_interpretation',packet,targets=['entity:3'],findings=[])
            with patch.object(scheduler,'admission_reason',return_value=None),patch.object(scheduler,'enqueue') as dispatch:
                scheduler.schedule(db)
            self.assertTrue(dispatch.called)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(comparison['id'],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(peer_work,)).fetchone()['workflow_id'])

    def fresh_source(self,*,different=False,extra=False):
        import io
        from PIL import Image
        from test_web_languages import LanguagePersistenceTests
        from rockingest_engine.db import add_unit
        from rockingest_engine import interpretation_evidence as evidence
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            with patch.object(evidence,'prepare',return_value=True):
                _,version,captures=LanguagePersistenceTests.fixture(self,db)
            portuguese=captures[1]
            urls=[]
            frames=[(100,'red'),(200,'blue' if different else 'red')]
            if extra:frames.append((300,'red'))
            for size,color in frames:
                url=fit(size,size);urls.append(url)
                out=io.BytesIO();Image.new('RGB',(size,size),color).save(out,format='PNG')
                sha=blobs.put(out.getvalue());work=add_unit(db,version,'asset',url,{'url':url})
                db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(work,))
                db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height)
                    VALUES(%s,%s,%s,%s,'Variant','',%s,%s,%s,%s,%s)""",
                           (uid(),version,work,100+size,sha,sha,sha,size,size))
            image_block=portuguese['blocks'][1]
            db.execute("UPDATE web_blocks SET block=jsonb_set(block,'{assets}',%s) WHERE id=%s",
                       (Jsonb(urls),image_block))
            row=db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone()
            self.assertTrue(evidence.prepare(db,row))
            root=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE 'image:%%'",
                            (version,)).fetchone()
        return version,root

    def test_normal_source_preparation_admits_comparison_before_extraction(self):
        version,root=self.fresh_source()
        with connect() as db:
            source=db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone()
            self.assertTrue(engine.prepare(db,source))
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",
                            (str(root['id']),)).fetchall()
            self.assertEqual(len(work),1)
            self.assertIn(variants.COMPARISON,work[0]['input'])
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_revisions WHERE interpretation_id=%s',
                                        (root['id'],)).fetchone())

    def test_three_frames_compare_sequentially_before_single_extraction(self):
        version,root=self.fresh_source(extra=True)
        with connect() as db:self.assertEqual(len(variants.pairs(db,version)),2)
        first=self.queue(version)
        with connect() as db:self.assertEqual(variants.refresh(db,version),0)
        self.execute(str(first['id']),self.accepted(first))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                                        (root['id'],)).fetchone()['state'],'verifying')
        second=self.queue(version)
        self.execute(str(second['id']),self.accepted(second))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root['id'],)).fetchone()
            self.assertEqual(row['state'],'pending')
            self.assertEqual(len(variants.primary_anchor(json.loads(blobs.read(row['evidence_blob'])))[variants.ALIASES]),2)
            self.assertEqual(variants.refresh(db,version),0)

    def test_original_native_plan_and_late_peer_findings_are_retained(self):
        first,second,version=self.variants()
        plan=[{'kind':'review','scope':['entity:3'],'evidenceScope':['i2'],
               'instructions':'Inspect the printed route number.'}]
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            original=engine.work(db,row,'repair_interpretation',packet,findings=[],
                                 scope=['entity:3'],evidenceScope=['i2'],repairPlan=plan,
                                 instructions='Retain this actual native instruction.')
        work=self.queue(version)
        with connect() as db:
            peer=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            peer_packet=json.loads(blobs.read(peer['evidence_blob']))
            context={**next(a for a in peer_packet['anchors'] if a['kind']=='text'),
                     'id':'t-retained-peer-context','text':'Exact original contextual caption.'}
            peer_packet['anchors'].append(context)
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                       (blobs.put(canonical(peer_packet)),first))
            issue=k.finding('entity:3','name','identity','Late native finding.',['i1'],
                            'Inspect the original printed name.')
            engine.save_findings(db,peer,peer['revision_id'],[issue],'fixture_native')
        self.execute(str(work['id']),self.accepted(work))
        followup=self.next_work(second)
        self.assertEqual(followup['kind'],'repair_interpretation')
        self.assertEqual(followup['input']['scope'],['entity:3'])
        self.assertEqual(followup['input']['repairPlan'],plan)
        self.assertIn('Retain this actual native instruction.',followup['input']['instructions'])
        with connect() as db:
            packet=json.loads(blobs.read(followup['input']['evidenceBlob']))
            readings=packet[variants.RETAINED]
            self.assertEqual(readings[0]['findings'][0]['reason'],'Late native finding.')
            self.assertIn(context,packet['anchors'])
            self.assertNotIn(context['id'],packet['targets'])
            self.assertIn('replacedByImageVariantComparison',db.execute(
                'SELECT receipt FROM units WHERE id=%s',(original,)).fetchone()['receipt'])

    def test_missing_visual_verdict_resumes_both_sources_without_aliases(self):
        first,second,version=self.variants()
        work=self.queue(version)
        result=self.execute(str(work['id']),{'checks':[],'findings':[],'dispositions':[]})
        self.assertIsNone(result['imageVariantResult']['equivalent'])
        self.assertIsNotNone(result['provider']['attemptId'])
        with connect() as db:
            for root in [first,second]:
                row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
                self.assertEqual(row['state'],'complete')
                packet=json.loads(blobs.read(row['evidence_blob']))
                self.assertFalse(variants.primary_anchor(packet).get(variants.ALIASES))
            self.assertEqual(variants.refresh(db,version),0)

    def test_technical_failure_and_pause_do_not_trap_fresh_source(self):
        version,root=self.fresh_source()
        work=self.queue(version)
        work={**work,'attempt':1}
        with connect() as db:
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            self.assertFalse(variants.defer(db,work,'agent_timeout'))
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(work['id'],)).fetchone()['receipt'])
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            self.assertTrue(variants.defer(db,work,'agent_timeout'))
            roots=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE 'image:%%'",
                             (version,)).fetchall()
            self.assertEqual(len(roots),2)
            self.assertTrue(all(r['state']=='pending' for r in roots))
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',
                                        (root['id'],)).fetchone())
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(work['id'],)).fetchone()['receipt']
            self.assertIsNone(receipt['imageVariantResult']['equivalent'])
            self.assertEqual(variants.refresh(db,version),0)

    def test_late_human_decision_prevents_alias_adoption(self):
        first,second,version=self.variants()
        work=self.queue(version)
        with connect() as db:
            fact=db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND f.ready LIMIT 1''',(first,)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                       (uid(),uid(),fact['id'],uid(),fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
        self.execute(str(work['id']),self.accepted(work))
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM interpretation_units WHERE version_id=%s AND state='excluded'",
                                        (version,)).fetchone()['n'],0)
            self.assertTrue(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'])

    def _decide_fingerprint(self, db, version):
        from rockingest_engine.db import audit
        pair = variants.pairs(db, version)[0]
        audit(db, None, 'website.image_variant_decided', version, {
            'policy': variants.POLICY, 'fingerprint': pair['fingerprint'], 'equivalent': True,
            'adopted': True, 'primary': uid(), 'acceptedCoverage': False,
            'sourceValuesAuthored': False, 'nativeChecksAuthored': False})
        return pair

    def _released(self, db, version):
        return db.execute("""SELECT details FROM audit WHERE resource_id=%s
            AND action='website.image_variant_owner_released' ORDER BY id""", (version,)).fetchall()

    def test_decided_fingerprint_releases_a_fresh_root_that_still_needs_reading(self):
        version, root = self.fresh_source()
        with connect() as db:
            self._decide_fingerprint(db, version)
            self.assertEqual(variants.refresh(db, version, maximum=0), 0)
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root['id'],)).fetchone()
            self.assertEqual(row['state'], 'pending')
            self.assertIsNone(row['revision_id'])
            packet = json.loads(blobs.read(row['evidence_blob']))
            self.assertFalse(variants.primary_anchor(packet).get(variants.CANDIDATES))
            self.assertFalse(db.execute("""SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL
                AND input ? 'imageVariantComparison'""", (version,)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',
                                        (root['id'],)).fetchone())
            released = self._released(db, version)
            self.assertEqual(len(released), 1)
            self.assertEqual(released[0]['details']['state'], 'pending')
            self.assertEqual(released[0]['details']['rootId'], str(root['id']))
            self.assertEqual(released[0]['details']['reason'], 'decided_comparison_has_no_open_review')
            self.assertFalse(released[0]['details']['sourceValuesAuthored'])
            self.assertFalse(released[0]['details']['nativeChecksAuthored'])
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                                        (root['id'],)).fetchone()['state'], 'pending')
            self.assertEqual(len(self._released(db, version)), 1)

    def test_decided_fingerprint_excludes_a_root_whose_pages_are_already_read(self):
        version, root = self.fresh_source()
        with connect() as db:
            self._decide_fingerprint(db, version)
            db.execute("""INSERT INTO interpretation_units
                (id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
                VALUES(%s,%s,%s,%s,%s,0,'complete')""",
                       (uid(), version, 'covered:' + uid(), root['evidence_blob'], Jsonb(list(root['page_ids']))))
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                                        (root['id'],)).fetchone()['state'], 'excluded')
            released = self._released(db, version)
            self.assertEqual(released[0]['details']['state'], 'excluded')
            self.assertNotIn(root['id'], [pair['primary']['id'] for pair in variants.pairs(db, version)])
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertEqual(len(self._released(db, version)), 1)

    def test_open_review_or_revision_keeps_verifying_after_a_decided_fingerprint(self):
        from rockingest_engine.db import add_unit
        version, root = self.fresh_source()
        with connect() as db:
            self._decide_fingerprint(db, version)
            add_unit(db, version, 'understand', 'open-review-' + str(root['id']), {'rootId': str(root['id'])})
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                                        (root['id'],)).fetchone()['state'], 'verifying')
            self.assertEqual(self._released(db, version), [])
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE input->>'rootId'=%s", (str(root['id']),))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (uid(), root['id']))
            self.assertEqual(variants.refresh(db, version), 0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',
                                        (root['id'],)).fetchone()['state'], 'verifying')
            self.assertEqual(self._released(db, version), [])

    def test_protected_root_leaves_verifying_without_a_comparison(self):
        version, root = self.fresh_source()
        with connect() as db, patch.object(variants, 'protected', return_value=True):
            self.assertEqual(variants.refresh(db, version), 0)
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root['id'],)).fetchone()
            self.assertEqual(row['state'], 'pending')
            packet = json.loads(blobs.read(row['evidence_blob']))
            self.assertTrue(variants.primary_anchor(packet).get(variants.CANDIDATES))
            self.assertFalse(db.execute("""SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL
                AND input ? 'imageVariantComparison'""", (version,)).fetchone())
            self.assertEqual(self._released(db, version)[0]['details']['reason'], 'verification_has_no_open_review')
            self.assertEqual(self._released(db, version)[0]['details']['state'], 'pending')

    def test_fresh_source_waits_for_native_comparison_before_extracting_once(self):
        version,root=self.fresh_source()
        with connect() as db:
            self.assertEqual(root['state'],'verifying')
            self.assertIsNone(root['revision_id'])
        work=self.queue(version)
        self.execute(str(work['id']),self.accepted(work))
        with connect() as db:
            roots=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE 'image:%%'",
                             (version,)).fetchall()
            self.assertEqual(len(roots),1)
            self.assertEqual(roots[0]['state'],'pending')
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',(roots[0]['id'],)).fetchone())
            packet=json.loads(blobs.read(roots[0]['evidence_blob']))
            self.assertEqual(len(variants.primary_anchor(packet)[variants.ALIASES]),1)

    def test_fresh_native_rejection_splits_changed_frames_without_losing_capture(self):
        version,root=self.fresh_source(different=True)
        work=self.queue(version)
        verdict=self.accepted(work)
        verdict['checks'][0].update(status='rejected',reason='The originals show different contents.')
        self.execute(str(work['id']),verdict)
        with connect() as db:
            roots=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE 'image:%%'",
                             (version,)).fetchall()
            self.assertEqual(len(roots),2)
            self.assertTrue(all(r['state']=='pending' for r in roots))
            self.assertTrue(all(r['revision_id'] is None for r in roots))
            self.assertEqual(variants.refresh(db,version),0)
            self.assertFalse(engine.completion(db,version))

    def test_native_alias_projects_geometry_and_block_order_on_both_pages(self):
        from rockingest_engine import interpretation_publish as publish
        first,second,version=self.variants()
        work=self.queue(version);self.execute(str(work['id']),self.accepted(work))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            image=variants.primary_anchor(packet);alias=image[variants.ALIASES][0]
            document=uid()
            db.execute("""INSERT INTO review_documents(id,version_id,language,recipe,revision,outline,coverage,complete)
                VALUES(%s,%s,'pt','fixture','fixture','[]','{}',true)""",(document,version))
            originals=[(alias['sourceBlocks'][0],alias['sourceUrls'][0]),
                       (image['sourceBlocks'][0],image['sourceUrl'])]
            pages=[]
            for number,(block,url) in enumerate(originals,1):
                page=db.execute('SELECT * FROM pages WHERE version_id=%s AND number=%s',(version,number)).fetchone()
                pages.append(str(page['id']))
                web={'manifestSha256':'presentation-'+str(number),'assets':[],
                     'imageRegions':[{'blockId':block,'url':url,
                                      'boundingBox':{'x':.2,'y':.1,'width':.5,'height':.6}}]}
                db.execute('UPDATE pages SET web_evidence=%s,image_blob=%s WHERE id=%s',
                           (Jsonb(web),'rendered-page-'+str(number),page['id']))
                db.execute("""INSERT INTO review_document_pages(document_id,page_id,ordinal,section,source_blocks)
                    VALUES(%s,%s,%s,'{}',%s)""",(document,page['id'],number,Jsonb([block])))
            original={'sourceDocumentId':str(version),'pageId':image['pageId'],'sourceText':'line',
                      'locator':{'region':{'x':.1,'y':.2,'width':.3,'height':.4},
                                 'sourceBlock':image['sourceBlock'],
                                 'featureGeometry':{'type':'polyline','points':[{'x':.1,'y':.2},{'x':.4,'y':.6}]}}}
            cites=publish.projected_citations(db,version,image,original)
            self.assertEqual([c['pageId'] for c in cites],pages)
            self.assertEqual([c['locator']['sourceBlock'] for c in cites],[p[0] for p in originals])
            self.assertAlmostEqual(cites[0]['locator']['featureGeometry']['points'][0]['x'],.25)
            self.assertAlmostEqual(cites[0]['locator']['featureGeometry']['points'][0]['y'],.22)
            self.assertEqual(cites[0]['locator']['originalCitation'],original)
            self.assertEqual(cites[0]['locator']['imageVariantProjection']['nativeWorkId'],str(work['id']))

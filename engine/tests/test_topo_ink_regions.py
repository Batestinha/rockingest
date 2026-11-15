import copy
import io
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, climb_topos, climb_topo_review as steps
from rockingest_engine import topo_ink_regions as regions, topo_cleanup_recovery as recovery
from rockingest_engine.db import connect, uid
import test_climb_topo_review as fixtures


class InkRegionTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.TopoReviewStepsTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.TopoReviewStepsTests.tearDownClass.__func__(cls))
    fixture=fixtures.TopoReviewStepsTests.fixture
    incomplete=fixtures.TopoReviewStepsTests.incomplete
    verdict=fixtures.TopoReviewStepsTests.verdict
    legacy_localization=fixtures.TopoReviewStepsTests.legacy_localization

    def plan(self, db, unit):
        climb_topos.commit(db,unit,self.verdict())
        receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(unit['id'],)).fetchone()['receipt']
        return db.execute('SELECT * FROM units WHERE id=%s',(receipt['localizationId'],)).fetchone()

    def boxes(self):
        return {'reason':'Synthetic large label and distant small mark', 'regions':[
            {'reason':'Synthetic large white question mark','left':.5,'top':.05,'right':.85,'bottom':.3},
            {'reason':'Synthetic small white mark','left':.1,'top':.6,'right':.2,'bottom':.7}],
            'provider':{'attemptId':uid()}}

    def ink(self):
        return {'reason':'Synthetic printed stroke inside this crop','remainingInk':[
            {'reason':'Synthetic white ink','points':[{'x':.2,'y':.2},{'x':.8,'y':.2},
                {'x':.8,'y':.8},{'x':.2,'y':.8}]}],'provider':{'attemptId':uid()}}

    def test_timed_out_whole_image_localization_moves_to_region_work_once(self):
        f,unit,values=self.fixture(staged=True)
        with connect() as db:old=self.legacy_localization(db,unit)
        attempt=self.incomplete(old)
        with connect() as db:
            paid=db.execute('SELECT * FROM agent_attempts WHERE id=%s',(attempt,)).fetchone()
            climb_topos.plan(db,f['version'],values)
            retained=db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone()
            self.assertIsNotNone(retained['receipt'],'Partial ink work must be decomposed, not replayed')
            self.assertFalse(retained['receipt']['acceptedCoverage'])
            self.assertEqual(retained['input'],old['input']);self.assertEqual(retained['attempt'],42)
            fresh=db.execute('SELECT * FROM units WHERE id=%s',(retained['receipt']['replannedInkLocalization'],)).fetchone()
            self.assertEqual(fresh['input'][steps.KEY]['stage'],'ink_regions')
            self.assertEqual(regions.parent(db,fresh)['id'],unit['id'])
            climb_topos.plan(db,f['version'],values)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_verify'",(f['version'],)).fetchone()['n'],3)
            self.assertEqual(paid,db.execute('SELECT * FROM agent_attempts WHERE id=%s',(attempt,)).fetchone())
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})

    def test_new_localization_first_locates_regions_without_tracing_polygons(self):
        _,unit,_=self.fixture(staged=True)
        with connect() as db:plan=self.plan(db,unit)
        def respond(*args,**kw):
            result=self.boxes() if 'regions' in args[2]['properties'] else self.ink()
            return {'output':{k:v for k,v in result.items() if k!='provider'},'provider':result['provider']}
        with patch('rockingest_engine.provider.invoke',side_effect=respond) as native:
            climb_topos.perform(plan)
            self.assertIn('regions',native.call_args.args[2]['properties'])
            self.assertNotIn('remainingInk',native.call_args.args[2]['properties'])
            self.assertEqual(native.call_args.kwargs['image_blobs'],unit['input']['images'])
            self.assertNotIn('quality_first',native.call_args.kwargs)

    def test_rejected_legacy_mask_gets_fresh_region_work_without_changing_its_receipt(self):
        f,unit,values=self.fixture(staged=True)
        with connect() as db:
            old=self.legacy_localization(db,unit)
            proposal=self.ink()
            proposal['remainingInk'][0]['points']=[{'x':.2,'y':.2},{'x':.8,'y':.2},
                                                   {'x':.8,'y':.8},{'x':.2,'y':.8}]
            climb_topos.commit(db,old,proposal)
            previous=db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone()
            self.assertEqual(previous['receipt']['repairStatus'],'mask_rejected')
            climb_topos.plan(db,f['version'],values)
            plan=db.execute("SELECT * FROM units WHERE version_id=%s AND input_key=%s",(
                f['version'],regions.keys(unit['input_key'])[0])).fetchone()
            self.assertIsNotNone(plan,'A rejected localization needs different, smaller work')
            self.assertEqual(regions.parent(db,plan)['id'],unit['id'])
            self.assertNotIn('repairRegions',plan['input'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone(),previous)
            climb_topos.plan(db,f['version'],values)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_verify'",(f['version'],)).fetchone()['n'],3)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],)).fetchone()['n'],1)
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
            proposal=self.boxes();proposal['regions']=proposal['regions'][1:]
            climb_topos.commit(db,plan,proposal)
            part_id=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']['parts'][0]
            part=db.execute('SELECT * FROM units WHERE id=%s',(part_id,)).fetchone()
            climb_topos.commit(db,part,self.ink())
            joined=db.execute("SELECT * FROM units WHERE version_id=%s AND input_key=%s",(
                f['version'],regions.keys(unit['input_key'])[1])).fetchone()
            climb_topos.commit(db,joined,regions.combine(db,joined))
            retry=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",(
                f['version'],recovery.repair_key(unit['input_key'],1))).fetchone()
            self.assertEqual(retry['input']['repairRound'],1)
            self.assertEqual(len(retry['input']['repairRegions']),1)
            self.assertLess(retry['input']['repairRegions'][0]['points'][1]['x'],.2)
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})

    def test_exhausted_cleanup_budget_does_not_start_futile_localization(self):
        f,unit,values=self.fixture(staged=True)
        with connect() as db:
            data={**unit['input'],'repairRound':recovery.MAX_ROUNDS}
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(data),unit['id']))
            unit={**unit,'input':data}
            old=self.legacy_localization(db,unit)
            climb_topos.commit(db,old,self.ink())
            before=db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone()
            self.assertEqual(before['receipt']['repairStatus'],'budget_exhausted')
            climb_topos.plan(db,f['version'],values)
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone(),before)
            self.assertIsNone(db.execute("SELECT id FROM units WHERE version_id=%s AND input_key=%s",(
                f['version'],regions.keys(unit['input_key'])[0])).fetchone())

    def test_every_crop_must_finish_before_its_bound_union_can_request_cleanup(self):
        f,unit,values=self.fixture(staged=True)
        with connect() as db:
            plan=self.plan(db,unit);climb_topos.commit(db,plan,self.boxes())
            planned=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']
            self.assertGreater(len(planned['parts']),2)
            parts=[db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone() for identifier in planned['parts']]
            for number,part in enumerate(parts):
                box=part['input']['region']
                self.assertLessEqual((box['right']-box['left'])*(box['bottom']-box['top']),regions.PART_SHARE)
                for sha in part['input']['regionImages']:
                    with Image.open(io.BytesIO(blobs.read(sha))) as crop:
                        self.assertLess(crop.width*crop.height,200*200*recovery.MAX_REGION_SHARE)
                self.assertEqual(part['input']['images'],unit['input']['images'])
                climb_topos.commit(db,part,self.ink())
                self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
                self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],)).fetchone()['n'],1)
                joined=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",(f['version'],regions.keys(unit['input_key'])[1])).fetchone()
                self.assertEqual(bool(joined),number==len(parts)-1)
            proposed=regions.combine(db,joined)
            self.assertEqual(proposed['provider']['assembledNativeLocalizations'],planned['parts'])
            forged={**proposed,'remainingInk':[]}
            with self.assertRaisesRegex(ValueError,'topo_ink_union_binding'):
                regions.resolve(db,joined,forged)
            climb_topos.commit(db,joined,proposed)
            retry=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",(f['version'],recovery.repair_key(unit['input_key'],1))).fetchone()
            self.assertEqual(retry['input']['repairRegions'],proposed['remainingInk'])
            self.assertEqual(retry['input']['previousVerificationId'],str(joined['id']))
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})

    def test_crop_coordinates_are_mapped_to_the_exact_cleanup_frame(self):
        _,unit,_=self.fixture(staged=True)
        with connect() as db:
            plan=self.plan(db,unit);boxes=self.boxes();boxes['regions']=boxes['regions'][1:]
            climb_topos.commit(db,plan,boxes)
            identifier=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']['parts'][0]
            part=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            climb_topos.commit(db,part,self.ink())
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(part['id'],)).fetchone()['receipt']
            first=receipt['remainingInk'][0]['points'][0]
            self.assertAlmostEqual(first['x'],.12);self.assertAlmostEqual(first['y'],.62)
            forged=copy.deepcopy(part);forged['input']['cleanupId']=uid()
            with self.assertRaisesRegex(ValueError,'topo_ink_review_binding'):
                regions.commit(db,forged,self.ink())

    def test_empty_localization_never_accepts_a_photo_or_masks_a_rectangle(self):
        f,unit,values=self.fixture(staged=True)
        with connect() as db:
            plan=self.plan(db,unit)
            climb_topos.commit(db,plan,{'reason':'No reliable localization','regions':[],'provider':{}})
            joined=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",(f['version'],regions.keys(unit['input_key'])[1])).fetchone()
            climb_topos.commit(db,joined,regions.combine(db,joined))
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],)).fetchone()['n'],1)

    def test_empty_and_unbounded_work_regions_fail_closed(self):
        with self.assertRaisesRegex(ValueError,'topo_ink_region_empty'):
            regions.parts([{'left':.5,'right':.5,'top':.1,'bottom':.2,'reason':'Empty'}],100,100)
        with self.assertRaisesRegex(ValueError,'topo_ink_work_bound'):
            regions.parts([{'left':0,'right':1,'top':0,'bottom':1,'reason':'Unbounded whole photo'}],1000,1000)

    def test_two_parts_finishing_together_queue_exactly_one_union(self):
        f,unit,_=self.fixture(staged=True)
        with connect() as db:
            plan=self.plan(db,unit);proposal=self.boxes()
            proposal['regions']=[{'reason':'First small label','left':.1,'top':.1,'right':.2,'bottom':.2},
                                 {'reason':'Second small label','left':.6,'top':.6,'right':.7,'bottom':.7}]
            climb_topos.commit(db,plan,proposal)
            ids=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']['parts']
            self.assertEqual(len(ids),2)
        ready=threading.Barrier(2)
        def finish(identifier):
            with connect() as db:
                db.execute("SET LOCAL lock_timeout='4s'")
                part=db.execute('SELECT * FROM units WHERE id=%s FOR UPDATE',(identifier,)).fetchone()
                ready.wait(timeout=3)
                climb_topos.commit(db,part,self.ink())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=[pool.submit(finish,identifier) for identifier in ids]
            for result in results:result.result(timeout=10)
        with connect() as db:
            joined=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",(f['version'],regions.keys(unit['input_key'])[1])).fetchall()
            self.assertEqual(len(joined),1)
            self.assertEqual(len(regions.combine(db,joined[0])['remainingInk']),2)

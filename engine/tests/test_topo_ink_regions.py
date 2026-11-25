import copy
import io
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import jsonschema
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

    def test_partial_localizations_keep_consumers_asleep_but_descendants_runnable(self):
        from rockingest_engine import climb_work as work, climb_requirements as requirements
        f,unit,values=self.fixture(staged=True)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            job={'id':uid()}
            db.execute('INSERT INTO climb_work(id,source_id,version_id,subject_id) VALUES(%s,%s,%s,%s)',
                (job['id'],f['source'],f['version'],f['subject']))
            requirement=requirements.require(db,f['version'],'test-photo','photo-preparation',
                {'assetId':unit['input']['assetId']},work_ids=[unit['id']])
            requirements.attach(db,job['id'],1,[requirement])
            db.execute('UPDATE climb_work SET completed_generation=1,queued_generation=1 WHERE id=%s',(job['id'],))
            plan=self.plan(db,unit)
            def generation():
                return db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation']
            def advances():
                return db.execute("SELECT count(*) n FROM dbos.workflow_status WHERE name='advance_source'").fetchone()['n']
            before,queued=generation(),advances()
            climb_topos.commit(db,plan,self.boxes())
            self.assertEqual(generation(),before,'A work plan supplies no completed photo proof')
            self.assertEqual(advances(),queued)
            ids=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']['parts']
            parts=[db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone() for identifier in ids]
            self.assertEqual({str(p['id']) for p in work.eligible_units(db,parts)},set(ids))
            for part in parts:
                climb_topos.commit(db,part,self.ink())
                self.assertEqual(generation(),before,'Partial masks must not reassemble the waiting climb')
                self.assertEqual(advances(),queued)
            joined=db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s',
                (f['version'],regions.keys(unit['input_key'])[1])).fetchone()
            self.assertIsNotNone(joined)
            self.assertEqual(work.eligible_units(db,[joined]),[joined])
            climb_topos.commit(db,joined,regions.combine(db,joined))
            self.assertEqual(generation(),before,'Only an independently checked photo wakes the climb')
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',
                (joined['id'],)).fetchone()['receipt']['repairStatus'], 'queued')
            self.assertEqual(advances(),queued+1)
            pending=db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s',(requirement['id'],)).fetchone()
            self.assertEqual(pending,{'state':'pending','receipt':None})
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{},'Cleanup and independent review still remain')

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

    def test_an_out_of_bounds_crop_is_asked_anew_twice_then_settled_with_its_polygons(self):
        _,unit,_=self.fixture(staged=True)
        degenerate={'reason':'Synthetic stroke','remainingInk':[{'reason':'Synthetic dot','points':[
            {'x':.5,'y':.5},{'x':.5,'y':.5},{'x':.5,'y':.5}]}],'provider':{'attemptId':uid()}}
        with connect() as db:
            plan=self.plan(db,unit);boxes=self.boxes();boxes['regions']=boxes['regions'][1:]
            climb_topos.commit(db,plan,boxes)
            identifier=db.execute('SELECT receipt FROM units WHERE id=%s',(plan['id'],)).fetchone()['receipt']['parts'][0]
            part=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            for round_number in (1,2):
                with self.assertRaises(regions.Reask):
                    climb_topos.commit(db,part,copy.deepcopy(degenerate))
                self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(part['id'],)).fetchone()['receipt'])
                self.assertEqual(len(regions.rejections(db,part)),round_number)
            # The next request differs: the saved reply is not reused, and the reason is given.
            with patch('rockingest_engine.provider.invoke',return_value={'output':{k:v for k,v in degenerate.items() if k!='provider'},
                       'provider':{'attemptId':uid()}}) as asked:
                regions.perform(part,{'configuration':{}})
            self.assertIn('rejected locally',asked.call_args.args[1])
            climb_topos.commit(db,part,copy.deepcopy(degenerate))
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(part['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['rejectedLocally'],'topo_repair_region_bound')
            self.assertEqual(len(receipt['remainingInk']),1,'its polygons are kept, never dropped')
            joined=db.execute("SELECT * FROM units WHERE version_id=%s AND input_key=%s",
                              (unit['version_id'],regions.keys(unit['input_key'])[1])).fetchone()
            self.assertIsNotNone(joined,'the photo moves on to its union and its own mask check')

    def joined_parts(self, db, unit, boxes, count=1):
        plan = self.plan(db, unit)
        climb_topos.commit(db, plan, {'reason': 'Synthetic independent ink regions', 'regions': boxes, 'provider': {}})
        ids = db.execute('SELECT receipt FROM units WHERE id=%s', (plan['id'],)).fetchone()['receipt']['parts']
        for identifier in ids:
            part = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            result = self.ink()
            result['remainingInk'] = [copy.deepcopy(result['remainingInk'][0]) for _ in range(count)]
            climb_topos.commit(db, part, result)
        return db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s',
                          (unit['version_id'], regions.keys(unit['input_key'])[1])).fetchone(), ids

    def test_more_than_one_response_of_retained_ink_reaches_bounded_cleanup(self):
        f, unit, values = self.fixture(staged=True)
        boxes = [{'reason': 'Small ink', 'left': x, 'right': x+.1, 'top': x, 'bottom': x+.1} for x in (.1, .6)]
        with connect() as db, patch('rockingest_engine.provider.invoke') as native:
            joined, ids = self.joined_parts(db, unit, boxes, count=50)
            before = db.execute('SELECT id,input,receipt FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id', (ids,)).fetchall()
            result = regions.combine(db, joined)
            self.assertEqual(len(result['remainingInk']), 100)
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate({'reason': result['reason'], 'remainingInk': result['remainingInk']}, steps.INK_SCHEMA)
            climb_topos.commit(db, joined, result)
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (joined['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['repairStatus'], 'queued')
            self.assertEqual(receipt['outcome'], 'UNRESOLVED')
            retry = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'], recovery.repair_key(unit['input_key'], 1))).fetchone()
            self.assertEqual(retry['input']['repairRegions'], result['remainingInk'])
            self.assertEqual(retry['input']['repairRegionLimit'], len(ids)*recovery.REGIONS_SCHEMA['maxItems'])
            with patch('rockingest_engine.topo_repair._session'), \
                    patch('rockingest_engine.topo_repair.paint_out', side_effect=lambda session, rgb, mask, checkpoint: rgb), \
                    patch('rockingest_engine.topo_repair.clear_leftovers', side_effect=lambda session, rgb, fixed, *args: fixed), \
                    patch('rockingest_engine.topo_repair.display_photo', side_effect=lambda image: image):
                cleaned = climb_topos.clean(retry['input'], 'unused', lambda: None)
            self.assertTrue(cleaned['attempted'])
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertEqual(db.execute('SELECT id,input,receipt FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id', (ids,)).fetchall(), before)
            native.assert_not_called()
            # A larger union never relaxes a part's bound or its image binding.
            with db.transaction(force_rollback=True):
                broken = copy.deepcopy(before[0]['input']); broken['images'] = ['wrong-image']
                db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(broken), before[0]['id']))
                with self.assertRaisesRegex(ValueError, 'topo_ink_part_binding'):
                    regions.combine(db, joined)
            with db.transaction(force_rollback=True):
                broken = copy.deepcopy(before[0]['receipt']); broken['remainingInk'] *= 2
                db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(broken), before[0]['id']))
                with self.assertRaises(jsonschema.ValidationError):
                    regions.combine(db, joined)

    def test_busy_version_does_not_spend_the_completed_mask_sweep_interval(self):
        from rockingest_engine import topo_mask_recovery as masks
        f,unit,_=self.fixture(staged=True)
        boxes=[{'reason':'Synthetic label','left':.1,'right':.2,'top':.1,'bottom':.2}]
        with connect() as db:
            joined,_=self.joined_parts(db,unit,boxes)
            with patch.object(recovery,'mask',side_effect=ValueError('topo_repair_mask_bound')):
                climb_topos.commit(db,joined,regions.combine(db,joined))
            original=db.execute('SELECT * FROM units WHERE id=%s',(joined['id'],)).fetchone()
        with connect() as blocking:
            blocking.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(f['version'],))
            with connect() as db,db.transaction(force_rollback=True),patch.object(masks,'_swept',[float('-inf')]), \
                    patch('rockingest_engine.provider.invoke') as native:
                db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s',(f['source'],))
                self.assertEqual(masks.sweep(db,clock=lambda:0.0),0)
                self.assertIsNone(db.execute('SELECT 1 FROM audit WHERE action=%s AND resource_id=%s',
                                             (masks.ACTION,joined['id'])).fetchone())
                blocking.rollback()
                self.assertEqual(masks.sweep(db,clock=lambda:29.0),0,'Lock contention still has a bounded wait')
                self.assertEqual(masks.sweep(db,clock=lambda:30.0),1,
                                 'A skipped lock must not consume the ten-minute completed-sweep interval')
                self.assertEqual(masks.sweep(db,clock=lambda:31.0),0)
                self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(joined['id'],)).fetchone(),original)
                native.assert_not_called()

    def test_changed_mask_renderer_rechecks_real_union_once_without_acceptance_or_new_budget(self):
        from rockingest_engine import topo_mask_recovery as masks
        f, unit, values = self.fixture(staged=True)
        boxes = [{'reason': 'Synthetic label', 'left': .1, 'right': .2, 'top': .1, 'bottom': .2}]
        with connect() as db, db.transaction(force_rollback=True), patch('rockingest_engine.provider.invoke') as native:
            # Other fixtures share this disposable DB; isolate the bounded
            # sweep in this transaction, then restore them by rolling it back.
            db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s', (f['source'],))
            joined, ids = self.joined_parts(db, unit, boxes)
            result = regions.combine(db, joined)
            # Retain the actual commit shape of a former renderer rejection.
            with patch.object(recovery, 'mask', side_effect=ValueError('topo_repair_mask_bound')):
                climb_topos.commit(db, joined, result)
            old = db.execute('SELECT * FROM units WHERE id=%s', (joined['id'],)).fetchone()
            before = db.execute('SELECT * FROM units WHERE version_id=%s ORDER BY id', (f['version'],)).fetchall()
            self.assertEqual(old['receipt']['repairStatus'], 'mask_rejected')
            forged = {**old, 'receipt': {**old['receipt'], 'remainingInk': []}}
            with self.assertRaisesRegex(ValueError, 'topo_ink_union_binding'):
                masks.reconsider(db, forged)
            spent = {**old, 'input': {**old['input'], 'repairRound': recovery.MAX_ROUNDS}}
            self.assertFalse(masks.reconsider(db, spent), 'A renderer change cannot grant another corrective pass')
            with db.transaction(force_rollback=True):
                from rockingest_engine.db import add_unit
                later = add_unit(db, f['version'], 'climb_topo_verify',
                    steps.step_key(recovery.mask_key(unit['input_key'], 1), 'review'), old['input'])
                self.assertFalse(masks.reconsider(db, old), 'A later native review keeps ownership')
                self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (later,)).fetchone()['receipt'])
                self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",
                                           (f['version'],)).fetchone()['n'], 1)
            with patch.object(masks, '_swept', [float('-inf')]):
                self.assertEqual(masks.sweep(db, clock=lambda: 0.0), 1)
                self.assertEqual(masks.sweep(db, clock=lambda: 1.0), 0, 'Recovery is rate limited')
            self.assertFalse(masks.reconsider(db, old))
            self.assertFalse(masks.plan(db, f['version'], unit['input_key']))
            retry = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'], recovery.repair_key(unit['input_key'], 1))).fetchone()
            self.assertEqual(retry['input']['repairRound'], 1)
            self.assertEqual(retry['input']['repairRegions'], result['remainingInk'])
            self.assertEqual(retry['input']['imageBlob'], old['input']['imageBlob'])
            self.assertEqual(retry['input']['previousVerificationId'], str(old['id']))
            self.assertIsNone(retry['receipt'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',
                                       ([row['id'] for row in before],)).fetchall(), before)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            audit = db.execute('SELECT details FROM audit WHERE action=%s AND resource_id=%s',
                               (masks.ACTION, old['id'])).fetchone()['details']
            self.assertEqual(audit['status'], 'queued')
            self.assertFalse(audit['acceptedCoverage']); self.assertFalse(audit['budgetReset'])
            native.assert_not_called()

    def test_over_area_union_finishes_unresolved_without_an_identical_retry(self):
        f, unit, values = self.fixture(staged=True)
        boxes = [{'reason': 'Scattered ink', 'left': x, 'right': x+.1, 'top': y, 'bottom': y+.1}
                 for x in (.1, .3, .5, .7) for y in (.1, .3, .5, .7)]
        # More than 12% actual ink before dilation, at either source or display
        # size. Smaller polygons only exceeded the bound on the old tiny canvas.
        ink = self.ink()
        ink['remainingInk'][0]['points'] = [{'x':.05,'y':.05},{'x':.95,'y':.05},
                                           {'x':.95,'y':.95},{'x':.05,'y':.95}]
        with connect() as db, patch.object(self, 'ink', return_value=ink):
            joined, _ = self.joined_parts(db, unit, boxes)
            result = regions.combine(db, joined)
            with self.assertRaisesRegex(ValueError, 'topo_repair_mask_bound'):
                recovery.mask(recovery.paint_shape(unit['input']), result['remainingInk'])
            climb_topos.commit(db, joined, result)
            completed = db.execute('SELECT * FROM units WHERE id=%s', (joined['id'],)).fetchone()
            self.assertEqual(completed['receipt']['repairStatus'], 'mask_rejected')
            self.assertEqual(completed['receipt']['outcome'], 'UNRESOLVED')
            self.assertEqual(completed['error_code'], 'topo_verification_unresolved')
            self.assertIsNotNone(completed['completed_at'])
            self.assertIsNone(completed['retry_at'])
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'", (f['version'],)).fetchone()['n'], 1)
            from rockingest_engine import topo_mask_recovery as masks
            self.assertFalse(masks.reconsider(db, completed), 'Even the minimum fringe cannot authorize oversized ink')
            self.assertFalse(masks.reconsider(db, completed), 'The unchanged rejection is not recomputed indefinitely')
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s', (joined['id'],)).fetchone(), completed)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'", (f['version'],)).fetchone()['n'], 1)

    def test_a_native_verdict_cannot_claim_an_unvalidated_union_allowance(self):
        _, unit, _ = self.fixture()
        verdict = {**self.verdict(), 'remainingInk': self.ink()['remainingInk']*100,
                   'localization': {'assembledNativeLocalizations': [uid(), uid()]}}
        with connect() as db, self.assertRaises(jsonschema.ValidationError):
            climb_topos.commit(db, unit, verdict)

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

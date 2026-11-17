import copy
import io
import unittest
from unittest.mock import patch

from PIL import Image

from rockingest_engine import blobs, climb_topos, topo_cleanup_recovery as recovery, topo_repair
from rockingest_engine.topo_repair import LINE_TRACING_RECIPE


def region(x=.48, y=.7, w=.02, h=.02):
    return {'reason': 'Printed white route number remains', 'points': [
        {'x': x, 'y': y}, {'x': x + w, 'y': y},
        {'x': x + w, 'y': y + h}, {'x': x, 'y': y + h}]}


class CleanupRecoveryTests(unittest.TestCase):
    def setUp(self):
        image = io.BytesIO(); Image.new('RGB', (600, 400), 'gray').save(image, 'PNG')
        self.original = patch.object(blobs, 'read', return_value=image.getvalue())
        self.original.start(); self.addCleanup(self.original.stop)

    def test_native_mask_includes_the_bounded_antialiased_label_edge(self):
        # Native polygons trace the visible glyph. Leaving its faint outside
        # edge makes LaMa reconstruct the same printed label inside the hole.
        small = recovery.mask((1497, 993), [region(.5, .2, .02, .02)])
        self.assertTrue(small[310, 492], 'Include the label edge five pixels outside its traced glyph')
        self.assertFalse(small[310, 480], 'The margin must not become a whole rock corridor')

    def test_mask_is_small_and_bound_to_normalized_image_coordinates(self):
        small = recovery.mask((400, 600), [region()])
        large = recovery.mask((800, 1200), [region()])
        self.assertTrue(small[284, 294]);self.assertTrue(large[568, 588])
        self.assertFalse(small[300, 350]);self.assertLess(small.mean(), .002)
        self.assertLess(abs(small.mean() - large.mean()), .001)

    def test_rejects_a_whole_rock_mask_degenerate_polygon_and_large_total(self):
        for regions in ([region(0, 0, 1, 1)], [region(w=0)],
                        [region(x=x, y=y, w=.1, h=.1) for x in (.1, .3, .5, .7) for y in (.1, .3, .5, .7)]):
            with self.assertRaises(ValueError): recovery.mask((400, 600), regions)

    def test_optional_fringe_fits_the_same_bound_without_losing_native_ink(self):
        import cv2
        import numpy as np
        regions = [region(x=x, y=y, w=.075, h=.09)
                   for x in (.1, .3, .5, .7, .9) for y in (.1, .4, .7)]
        raw = np.zeros((2000, 2000), 'uint8')
        for entry in regions:
            points = np.array([[round(p['x']*1999), round(p['y']*1999)] for p in entry['points']], 'int32')
            cv2.fillPoly(raw, [points], 1)
        wide = cv2.dilate(raw, np.ones((17, 17), 'uint8'))
        minimum = cv2.dilate(raw, np.ones((9, 9), 'uint8'))
        self.assertGreater(wide.mean(), recovery.MAX_MASK_SHARE)
        self.assertLessEqual(minimum.mean(), recovery.MAX_MASK_SHARE)
        actual = recovery.mask(raw.shape, regions)
        self.assertTrue(np.all(actual >= minimum), 'Keep all proposed ink and the four-pixel fringe')
        self.assertLessEqual(actual.mean(), recovery.MAX_MASK_SHARE, 'The removal bound is unchanged')
        self.assertTrue(np.any(actual > minimum), 'Use the widest allowed fringe that fits')
        self.assertIn(recovery.mask_key('root', 1, 'topo-native-ink-margin-v1'), recovery.verification_keys('root'),
                      'Retained native mask work stays addressable after the recipe changes')

    def test_retry_reuses_original_and_keeps_all_prior_masks_and_evidence(self):
        data = {'imageBlob': 'immutable-original', 'assetId': 'asset', 'lines': [],
                'result': {'height': 400, 'width': 600, 'imageBlob': 'failed-cleanup'},
                'cleanupId': 'cleanup', 'images': ['immutable-original', 'failed-cleanup']}
        unit = {'id': 'verify', 'input_key': 'root', 'version_id': 'version', 'input': data}
        before = copy.deepcopy(unit)
        result = {'linesRegistered': True, 'rockPhotograph': True, 'remainingInk': [region()]}
        with patch.object(recovery, 'add_unit') as add:
            self.assertEqual(recovery.queue(None, unit, result), 'queued')
            retry = add.call_args.args[4]
            self.assertEqual(retry['imageBlob'], 'immutable-original')
            self.assertNotIn('result', retry);self.assertNotIn('images', retry)
            self.assertEqual(retry['previousVerificationId'], 'verify')
            self.assertEqual(retry['repairRound'], 1)
            self.assertEqual(add.call_args.args[3], recovery.repair_key('root', 1))
            second = {**unit, 'input': {**retry, 'result': data['result']}, 'input_key': 'retry'}
            self.assertEqual(recovery.queue(None, second, {**result, 'remainingInk': [region(x=.6)]}), 'queued')
            self.assertEqual(add.call_args.args[3], recovery.repair_key('root', 2))
            self.assertEqual(len(add.call_args.args[4]['repairRegions']), 2)
        self.assertEqual(unit, before)

    def test_exhausted_budget_and_wrong_source_binding_never_queue_or_accept(self):
        unit = {'input': {'repairRound': recovery.MAX_ROUNDS,'result':{'lineTracingRecipe':LINE_TRACING_RECIPE}}}
        result = {'linesRegistered': True, 'rockPhotograph': True, 'remainingInk': [region()]}
        with patch.object(recovery, 'add_unit') as add:
            self.assertEqual(recovery.queue(None, unit, result), 'budget_exhausted')
            self.assertIsNone(recovery.queue(None, unit, {**result, 'linesRegistered': False}))
            self.assertIsNone(recovery.queue(None, unit, {**result, 'rockPhotograph': False}))
            add.assert_not_called()

    def test_bound_localization_allowances_accumulate_without_relaxing_area_or_rounds(self):
        data = {'imageBlob': 'original', 'assetId': 'asset', 'lines': [],
                'result': {'height': 400, 'width': 600}, 'cleanupId': 'cleanup'}
        unit = {'id': 'join', 'input_key': 'root', 'version_id': 'version', 'input': data}
        result = {'linesRegistered': True, 'rockPhotograph': True, 'remainingInk': [region()]*100,
                  'localization': {'assembledNativeLocalizations': ['part-a', 'part-b']}}
        with patch.object(recovery, 'add_unit') as add:
            self.assertEqual(recovery.queue(None, unit, result), 'queued')
            retry = add.call_args.args[4]
            self.assertEqual(retry['repairRegionLimit'], 192)
            second = {**unit, 'input': {**retry, 'result': data['result']}}
            self.assertEqual(recovery.queue(None, second, result), 'queued')
            last = add.call_args.args[4]
            self.assertEqual(len(last['repairRegions']), 200)
            self.assertEqual(last['repairRegionLimit'], 384)
            add.reset_mock()
            self.assertEqual(recovery.queue(None, {**unit, 'input': {**last, 'result': data['result']}}, result), 'budget_exhausted')
            self.assertEqual(recovery.queue(None, unit, {**result, 'remainingInk': [region(0, 0, 1, 1)]}), 'mask_rejected')
            self.assertEqual(recovery.queue(None, unit, {k: v for k, v in result.items() if k != 'localization'}), 'mask_rejected')
            add.assert_not_called()

    def test_an_old_line_simplification_failure_gets_one_current_retrace_without_changing_source_lines(self):
        data={'imageBlob':'immutable-original','assetId':'asset','lines':[{'points':[{'x':.2,'y':.3},{'x':.4,'y':.5}]}],
              'result':{'height':400,'width':600,'imageBlob':'old-output'},'cleanupId':'cleanup',
              'images':['immutable-original','old-output']}
        unit={'id':'verify','input_key':'root','version_id':'version','input':data};before=copy.deepcopy(unit)
        verdict={'linesRegistered':False,'rockPhotograph':True,'remainingInk':[]}
        with patch.object(recovery,'add_unit') as add:
            self.assertEqual(recovery.queue(None,unit,verdict),'queued')
            retry=add.call_args.args[4]
            self.assertEqual(retry['imageBlob'],data['imageBlob']);self.assertEqual(retry['lines'],data['lines'])
            self.assertEqual(retry['repairReason'],'line_tracing_recipe_changed')
            self.assertEqual(retry['repairRegions'],[]);self.assertEqual(retry['repairRound'],1)
            add.reset_mock()
            current={**unit,'input':{**retry,'result':{**data['result'],'lineTracingRecipe':LINE_TRACING_RECIPE}}}
            self.assertIsNone(recovery.queue(None,current,verdict));add.assert_not_called()
            exhausted={**unit,'input':{**data,'repairRound':recovery.MAX_ROUNDS}}
            self.assertEqual(recovery.queue(None,exhausted,verdict),'budget_exhausted');add.assert_not_called()
        self.assertEqual(unit,before)

    def test_an_escalated_photo_gets_its_own_bounded_rounds_on_its_own_route_then_stops(self):
        # User 2026-11-16: when the budget is exhausted (3 rounds), escalate to a more intelligent model.
        escalation = {'policy': recovery.ESCALATION_POLICY, 'task': recovery.ESCALATION_TASK, 'fromVerificationId': 'spent'}
        data = {'imageBlob': 'immutable-original', 'assetId': 'asset', 'lines': [], 'repairRound': recovery.MAX_ROUNDS,
                'cleanupRootKey': 'root', 'escalation': escalation, 'cleanupId': 'cleanup',
                'result': {'height': 400, 'width': 600, 'imageBlob': 'cleanup'}, 'images': ['immutable-original', 'cleanup']}
        unit = {'id': 'verify', 'input_key': 'escalated', 'version_id': 'version', 'input': data}
        result = {'outcome': 'UNRESOLVED', 'linesRegistered': True, 'rockPhotograph': True, 'remainingInk': [region()]}
        self.assertEqual((recovery.task(data), recovery.call_limits(data)), ('topo_escalation', {'quality_first': True}))
        self.assertEqual((recovery.task({}), recovery.call_limits({})), ('topo_verification', {}),
                         'Ordinary verification keeps its route and call window')
        self.assertFalse(recovery.spent(data, result))
        with patch.object(recovery, 'add_unit') as add:
            self.assertEqual(recovery.queue(None, unit, result), 'queued')
            self.assertEqual(add.call_args.args[3], recovery.repair_key('root', recovery.MAX_ROUNDS + 1))
            self.assertEqual(add.call_args.args[4]['escalation'], escalation)
            self.assertEqual(add.call_args.args[4]['imageBlob'], 'immutable-original')
            add.reset_mock()
            last = {**unit, 'input': {**data, 'repairRound': recovery.MAX_ROUNDS + recovery.ESCALATION_ROUNDS}}
            self.assertEqual(recovery.queue(None, last, result), 'escalation_exhausted')
            self.assertTrue(recovery.spent(last['input'], result))
            self.assertIsNone(recovery.escalate(None, last), 'An escalation never escalates itself')
            add.assert_not_called()
        keys = recovery.verification_keys('root')
        self.assertIn(recovery.repair_key('root', recovery.MAX_ROUNDS + recovery.ESCALATION_ROUNDS), keys)
        self.assertIn(recovery.escalation_key('root', recovery.MAX_ROUNDS), keys)


class NativeCanvasTests(unittest.TestCase):
    def test_admitted_small_photo_mask_is_painted_on_the_same_canvas_without_second_upscale(self):
        image = io.BytesIO(); Image.new('RGB', (94, 84), 'gray').save(image, 'PNG')
        regions = [region(x=x, y=y) for x in (.1, .3, .5, .7, .9) for y in (.15, .4, .65)]
        with self.assertRaisesRegex(ValueError, 'topo_repair_mask_bound'):
            recovery.mask((84, 94), regions)
        data = {'imageBlob': 'original', 'lines': [], 'repairRegions': regions, 'repairRound': 1}
        before = copy.deepcopy(data)
        with patch.object(blobs, 'read', return_value=image.getvalue()) as read, \
             patch.object(blobs, 'put', return_value='new-output'), \
             patch.object(topo_repair, '_session', return_value=None), \
             patch.object(topo_repair, 'paint_out', side_effect=lambda session, rgb, mask, checkpoint: rgb.copy()) as paint, \
             patch.object(topo_repair, 'clear_leftovers', side_effect=lambda session, rgb, fixed, *args: fixed), \
             patch.object(topo_repair, 'display_photo', side_effect=AssertionError('Already enlarged once')):
            shape = (336, 376)
            admitted = recovery.mask(shape, regions)
            result = climb_topos.clean(data, 'unused-model', lambda: None)
            self.assertEqual(recovery.paint_shape(data), shape)
        self.assertEqual(shape, (336, 376))
        self.assertEqual(paint.call_args.args[1].shape[:2], shape)
        self.assertTrue((paint.call_args.args[2] == admitted).all())
        self.assertEqual((result['height'], result['width']), shape)
        self.assertTrue(result['attempted'])
        self.assertEqual(result['repairCanvasRecipe'], recovery.CANVAS_RECIPE)
        self.assertFalse(climb_topos.display_ready(result), 'A successful paint is not native acceptance')
        self.assertEqual(data, before)
        self.assertTrue(all(call.args == ('original',) for call in read.call_args_list))

    def test_canvas_keeps_the_painter_pixel_bound_before_allocating(self):
        self.assertEqual(recovery.paint_size(2186, 839), (4372, 1678))
        with self.assertRaisesRegex(ValueError, 'topo_cleanup_pixel_bound'):
            recovery.paint_size(5000, 900)
        with self.assertRaisesRegex(ValueError, 'topo_repair_mask_bound'):
            recovery.mask((336, 376), [region(x=x, y=y, w=.1, h=.1)
                for x in (.1, .3, .5, .7) for y in (.1, .3, .5, .7)])


if __name__ == '__main__': unittest.main()

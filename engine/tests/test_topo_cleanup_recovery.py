import copy
import unittest
from unittest.mock import patch

from rockingest_engine import topo_cleanup_recovery as recovery
from rockingest_engine.topo_repair import LINE_TRACING_RECIPE


def region(x=.48, y=.7, w=.02, h=.02):
    return {'reason': 'Printed white route number remains', 'points': [
        {'x': x, 'y': y}, {'x': x + w, 'y': y},
        {'x': x + w, 'y': y + h}, {'x': x, 'y': y + h}]}


class CleanupRecoveryTests(unittest.TestCase):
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


if __name__ == '__main__': unittest.main()

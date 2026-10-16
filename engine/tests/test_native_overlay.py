import copy
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from rockingest_engine import interpretation, knowledge as k, native_overlay


class NativeOverlayTests(unittest.TestCase):
    def sample(self):
        graph=k.empty_graph()
        graph['features']=[{'id':'line','anchorId':'image','kind':'route_line','label':'1',
            'geometry':{'type':'polyline','points':[{'x':.2,'y':.8},{'x':.2,'y':.4},{'x':.6,'y':.2}]},
            'subjectIds':[],'relatedFeatures':[],'meaning':'Provisional mapping'}]
        task={'input':{'responseKind':'understand','source':{'imageAttachments':[{'anchorId':'image','attachment':1}]},
            'candidate':graph,'baseRevision':'r1'},'images':[{'attachment':1,'file':'original.png'}]}
        return task,graph

    def test_exact_patch_is_rendered_without_modifying_source_candidate_or_patch(self):
        task,graph=self.sample();task['input']['responseKind']='repair_interpretation'
        delta={'baseRevision':'r1',**{'upsert'+key.title():[] for key in k.COLLECTIONS},
            **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        corrected=copy.deepcopy(graph['features'][0]);corrected['geometry']['points'][1]={'x':.5,'y':.4}
        delta['upsertFeatures']=[corrected];before=copy.deepcopy((task,delta))
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'input';source.mkdir();scratch=root/'scratch'
            Image.new('RGB',(100,100),'white').save(source/'original.png')
            original=(source/'original.png').read_bytes()
            candidate=native_overlay.candidate(task['input'],delta)
            receipt=native_overlay.render(task,candidate,source,scratch)
            self.assertTrue(receipt['diagnosticOnly'])
            with Image.open(receipt['images'][0]['overlay']) as overlay:
                self.assertNotEqual(overlay.getpixel((49,39)),(255,255,255))
            self.assertEqual((source/'original.png').read_bytes(),original)
            self.assertEqual((task,delta),before)
            delta['baseRevision']='wrong'
            with self.assertRaisesRegex(ValueError,'stale_revision'):
                native_overlay.candidate(task['input'],delta)

    def test_reviewer_can_render_before_writing_its_result_and_cannot_write_into_source(self):
        task,graph=self.sample();task['input']['responseKind']='review_interpretation'
        self.assertEqual(native_overlay.candidate(task['input'],None),graph)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError,'separate_scratch'):
                native_overlay.render(task,graph,directory,Path(directory)/'overlays')

    def test_duplicate_source_images_share_the_actual_attachment_number(self):
        packet={'anchors':[{'id':ref,'kind':'image','imageSha256':sha} for ref,sha in
            [('a','same'),('b','same'),('c','different')]],'targets':['a','b','c']}
        visible=interpretation.prompt_packet(packet,False)
        self.assertEqual(visible['imageAttachments'],[
            {'anchorId':'a','attachment':1},{'anchorId':'b','attachment':1},{'anchorId':'c','attachment':2}])


if __name__=='__main__':unittest.main()

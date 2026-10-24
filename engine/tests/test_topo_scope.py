"""A single topo must not turn its read-only catalogue into repair work."""
import copy
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from PIL import Image

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs, interpretation as engine, knowledge as k, image_sources, native_validate
from rockingest_engine.db import connect


class TopoScopeTests(TestCase):
    def test_original_attachment_dimensions_normalize_pixels_in_the_correct_frame(self):
        stream=BytesIO();Image.new('RGB',(2956,2209)).save(stream,format='PNG')
        packet={'targets':['photo'],'anchors':[{'id':'photo','kind':'image','imageSha256':'resized',
            'originalImageSha256':'original-test','width':2400,'height':1794}]}
        before=copy.deepcopy(packet);image_sources.original_size.cache_clear()
        with patch.object(blobs,'read',return_value=stream.getvalue()):
            corrected=image_sources.coordinate_frames(packet)
        self.assertEqual(packet,before)
        self.assertEqual((corrected['anchors'][0]['originalWidth'],corrected['anchors'][0]['originalHeight']),(2956,2209))
        projected=engine.prompt_packet(corrected,False)['anchors'][0]
        self.assertEqual((projected['width'],projected['height']),(2956,2209))
        from rockingest_engine.image_variants import semantic_anchor
        self.assertEqual(semantic_anchor(corrected['anchors'][0]),semantic_anchor(packet['anchors'][0]))
        geometry={'type':'polyline','points':[{'x':1478,'y':1104.5},{'x':2956,'y':2209}]}
        self.assertEqual(k.canonical_geometry(geometry,(2956,2209))['points'],[{'x':.5,'y':.5},{'x':1.,'y':1.}])
        normalized={'type':'polyline','points':[{'x':.3,'y':.8},{'x':.5,'y':.2}]}
        self.assertEqual(k.canonical_geometry(normalized,(2956,2209)),normalized)
        graph=k.empty_graph();graph['features']=[{'id':'line','anchorId':'photo','kind':'route_line','label':'1',
            'subjectIds':[],'relatedFeatures':[],'meaning':'Printed trace.','geometry':geometry}]
        self.assertEqual(k.bind_coverage(graph,corrected)['features'][0]['geometry']['points'],[{'x':.5,'y':.5},{'x':1.,'y':1.}])

    def test_context_only_draft_is_rejected_before_hundreds_of_repairs(self):
        packet,graph=fixtures.sample()
        for entity in graph['entities']:entity.update(definitionEvidence=entity['evidence'],existingSourceSubjectId=None)
        for claim in graph['claims']:claim.update(spatial=None,existingObservationId=None)
        packet['targets']=['photo'];packet['anchors'].append({'id':'photo','kind':'image','pageId':'page'})
        payload={'validationContract':native_validate.CONTRACT,'responseKind':'understand','source':packet}
        issues=native_validate.validate(payload,graph,k.GRAPH_OUTPUT_SCHEMA)
        self.assertEqual([f['code'] for f in issues],['off_target_draft'])
        self.assertTrue(k.off_target(graph,packet))
        graph['coverage'].append({'anchorId':'photo','classification':'non_factual','claimIds':[],
                                  'featureIds':[],'reason':'Decorative image, independently review this classification.'})
        self.assertFalse(k.off_target(graph,packet))

    def test_prompt_marks_target_and_read_only_context_without_losing_source_text(self):
        packet,graph=fixtures.sample();packet['anchors'].append({'id':'context','kind':'text','text':'Complete supporting row.'})
        projected=engine.prompt_packet(packet,True)
        self.assertEqual([a['extractionRole'] for a in projected['anchors']],['target','read_only_context'])
        self.assertEqual(projected['anchors'][1]['text'],'Complete supporting row.')


class TopoScopePersistenceTests(TestCase):
    setUpClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work

    def test_context_extraction_retains_response_but_plans_target_recovery(self):
        identifier,work,packet,graph=self.fixture()
        for collection in graph.values():
            for item in collection:
                if 'evidence' in item:item['evidence']=['context']
                if 'anchorId' in item:item['anchorId']='context'
        result=self.execute(work,graph)
        self.assertTrue(result['offTargetDraft']);self.assertEqual(self.next_work(identifier)['kind'],'diagnose_interpretation')
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertFalse(any(engine.graph_for(db,row).values()))
            self.assertEqual(len(engine.findings(db,identifier)),1)
            self.assertIn('read-only context',engine.findings(db,identifier)[0]['reason'])
        self.assertTrue(blobs.read(result['rawResponseBlob']))

"""Text values and image identity context have different grounding obligations."""
import copy
import unittest

from rockingest_engine import knowledge as k,spatial
from test_interpretation_v2 import sample


class ContextImageEvidenceTests(unittest.TestCase):
    def fixture(self):
        packet,graph=sample()
        packet['anchors'].append({'id':'context-photo','kind':'image','pageId':'context-page'})
        graph['claims'][0]['evidence'].append('context-photo')
        return packet,graph

    def codes(self,packet,graph):
        return {f['code'] for f in k.validate(graph,packet)}

    def location(self,packet,graph):
        text='behind Boulder C'
        packet['anchors'][0]['text']+=' Location: '+text+'.'
        graph['claims'][0].update(field='location',value=text,targetId='c',
            spatial={**{key:None for key in spatial.RAW_PROPERTIES},'basis':'relative_description',
                     'role':'subject_position','relativeLocation':text})

    def test_text_location_can_cite_context_identity_without_creating_context_geometry(self):
        packet,graph=self.fixture();self.location(packet,graph)
        before=copy.deepcopy((packet,graph))
        self.assertEqual(k.validate(graph,packet),[])
        self.assertEqual((packet,graph),before)
        self.assertFalse(graph['features'])

    def test_context_photo_does_not_bypass_literal_grade_validation(self):
        packet,graph=self.fixture()
        self.assertEqual(k.validate(graph,packet),[])
        graph['claims'][0]['value']='8a'
        self.assertIn('value_not_in_evidence',self.codes(packet,graph))

    def test_context_photo_metadata_cannot_supply_missing_literal_values(self):
        packet,graph=self.fixture();packet['anchors'][1]['text']='Photograph 8a at 38.000, -9.000'
        graph['claims'][0]['value']='8a'
        self.assertIn('value_not_in_evidence',self.codes(packet,graph))
        self.location(packet,graph)
        graph['claims'][0]['spatial']['coordinateText']='38.000, -9.000'
        self.assertIn('unsupported_location_metadata',self.codes(packet,graph))

    def test_context_photo_does_not_authorize_invented_geographic_metadata(self):
        packet,graph=self.fixture();self.location(packet,graph)
        graph['claims'][0]['spatial']['coordinateText']='38.000, -9.000'
        self.assertIn('unsupported_location_metadata',self.codes(packet,graph))

    def test_context_only_attributes_and_context_features_still_fail(self):
        packet,graph=self.fixture();graph['claims'][0]['evidence']=['context-photo']
        self.assertIn('context_only_attribute',self.codes(packet,graph))
        feature={'id':'entry','anchorId':'context-photo','kind':'annotation','label':'3',
            'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.2,'y':.2}]},
            'subjectIds':['3'],'relatedFeatures':[],'meaning':'Context entry.'}
        graph['features'].append(feature);graph['claims'][0]['featureId']='entry'
        self.assertIn('invalid_image_anchor',self.codes(packet,graph))

    def test_primary_image_attributes_still_require_precise_features(self):
        packet,graph=self.fixture();packet['targets'].append('context-photo')
        self.assertIn('unlocated_visual_attribute',self.codes(packet,graph))

    def test_primary_feature_keeps_image_values_visual_even_with_an_additional_text_citation(self):
        packet,graph=self.fixture();packet['targets'].append('primary-photo')
        packet['anchors'].append({'id':'primary-photo','kind':'image','pageId':'primary-page'})
        graph['features'].append({'id':'entry','anchorId':'primary-photo','kind':'annotation','label':'3',
            'geometry':{'type':'box','points':[{'x':.1,'y':.1},{'x':.2,'y':.2}]},
            'subjectIds':['3'],'relatedFeatures':[],'meaning':'The target printed entry.'})
        graph['claims'][0].update(value='8a',featureId='entry')
        graph['coverage'].append({'anchorId':'primary-photo','classification':'represented',
            'claimIds':[],'featureIds':['entry'],'reason':'Printed entry represented.'})
        codes=self.codes(packet,graph)
        self.assertNotIn('value_not_in_evidence',codes)
        self.assertNotIn('unlocated_visual_attribute',codes)

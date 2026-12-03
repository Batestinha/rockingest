import copy
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from solid_web_lines import dense_path
from website_graded_joins import confluence, recover_graded_joins
from website_photo_sources import visual_fields
from website_printed_grades import registered_grades


SHAPE = np.array([500,450])
GREEN = (5,156,62)
ORIGINAL = 'a'*64
FOOT = (145,330)
WRONG = (119,265)
NEIGHBOUR = (302,385)
JOIN = (255,207)
RING = (249,133)
OTHER_RING = (91,128)


def observations(*, competing=False, missing_grade=False):
    rgb = np.full((SHAPE[1],SHAPE[0],3),143,np.uint8)
    # The independent lower arm and the rejected first fork are both visible.
    for points in ([FOOT,(144,296),(180,274),(213,245),(235,232),JOIN,(249,165),RING],
                   [(144,296),WRONG,(109,199),OTHER_RING],
                   [NEIGHBOUR,(291,333),(280,280),(265,241),JOIN]):
        cv2.polylines(rgb,[np.array(points,np.int32)],False,GREEN,4)
    for x,y in (RING,OTHER_RING,(328,112)):
        cv2.circle(rgb,(x,y),8,GREEN,3)
        cv2.circle(rgb,(x,y),6,(247,247,247),-1)
        cv2.line(rgb,(x-4,y+4),(x+3,y-3),GREEN,2)
    # This compact opaque bolt interrupts the chosen ink just before the ring.
    cv2.line(rgb,(244,165),(253,165),(255,2,2),2)
    cv2.line(rgb,(249,160),(249,170),(255,2,2),2)
    discs = []
    for index,(x,y) in enumerate((FOOT,WRONG,NEIGHBOUR),1):
        cv2.circle(rgb,(x,y),10,GREEN,-1)
        label = str(index)
        discs.append({'label':label,'colour':'green','x':x/SHAPE[0],'y':y/SHAPE[1],
                      'radiusPixels':10,'ocr':label,'glyph':label,'ocrConfidence':90,'glyphScore':.85})
    def word(s,x,y):
        return {'text':s,'recognized':True,'box':(np.array([x-9,y-5,x+9,y+5])/np.tile(SHAPE,2)).tolist()}
    printing = [word('V+',270,289)]
    if not missing_grade:
        printing.append(word('6c+',207,238))
    if competing:
        # A second station path can claim the same grade when the wrong arm
        # has no separate number at its lower contact.
        printing.append(word('6c+',100,202))
        discs.pop(1)
    old_line = {'label':'4','colour':'green','points':[[.7,.6],[.7,.5]],'recipe':'accepted-original'}
    plate = {'gallery':{'caption':'1\tBranch\t6c+\n2\tLeft\t6b, 6a\n3\tBackbone\tV+, 6a'},
             'reading':{'panorama':{'pigments':{'green':list(GREEN)}},'marks':discs,'printing':printing,
                        'lines':[old_line],'originalSha256':ORIGINAL,'pixels':SHAPE.tolist(),'title':'Fixture'}}
    return rgb,plate


def roster(*, omit=None):
    entries=[]
    for number,name,grade in (('1','Branch','6c+'),('2','Left','6b, 6a'),('3','Backbone','V+, 6a')):
        if number==omit:
            continue
        source = [{'fields':{'Grade':grade,'Type':'Multipitch'},'citation':{'language':lang}} for lang in ('pt','en')]
        refs = [{'slot':1,'label':number,'name':name,'grade':grade,'quote':f'{number} {name} {grade}',
                 'citation':{'language':lang,'sourceUrl':lang}} for lang in ('pt','en')]
        entries.append({'label':number,'name':name,'table':source,'legends':refs})
    return entries


class GradedJoinTests(unittest.TestCase):
    def test_selects_the_separate_graded_arm_and_stages_only_its_ascent(self):
        rgb,plate=observations()
        original=copy.deepcopy(plate['reading']['lines'])
        entries=roster()
        recover_graded_joins(entries,{1:plate},lambda slot:rgb)
        self.assertEqual(plate['reading']['lines'][:1],original)
        [line]=plate['reading']['lines'][1:]
        measure=line['ascendingJoin']
        self.assertEqual((measure['number'],measure['grade']['grade'],measure['neighbour']['number']),('1','6c+','3'))
        self.assertNotIn('pitchSegments',line)
        for key,expected in (('start',FOOT),('junction',JOIN),('finish',RING)):
            self.assertLess(np.linalg.norm(np.array(measure[key])*SHAPE-expected),11)
        path=dense_path(np.array(line['points'])*SHAPE)
        for excluded in (WRONG,OTHER_RING,(280,280),NEIGHBOUR):
            self.assertGreater(np.linalg.norm(path-excluded,axis=1).min(),15)
        photo={'id':'photo','version_id':'edition','number':2,'sha256':ORIGINAL,'image_blob':ORIGINAL}
        ref=entries[0]['legends'][0]
        marks=[m for m in plate['reading']['marks'] if m['label']=='1']
        citation,fields=visual_fields(photo,plate,ref,marks,rgb)
        self.assertIn('topo_line',fields)
        self.assertEqual(registered_grades(b'',plate)['1'],measure['grade'])
        self.assertEqual(citation['locator']['gradedAscendingJoin'],measure)
        _,changed=visual_fields(photo,plate,{**ref,'grade':'7a'},marks,rgb)
        self.assertNotIn('topo_line',changed)
        self.assertIn('rock_photo',changed)

    def test_no_geometry_with_competing_finishes_missing_grade_or_missing_source_roster(self):
        cases=[(dict(competing=True),roster()),(dict(missing_grade=True),roster()),({},roster(omit='1')),({},roster(omit='3'))]
        for flags,entries in cases:
            with self.subTest(flags=flags,labels=[v['label'] for v in entries]):
                rgb,plate=observations(**flags)
                old=copy.deepcopy(plate['reading']['lines'])
                recover_graded_joins(entries,{1:plate},lambda slot:rgb)
                self.assertEqual(plate['reading']['lines'],old)

    def test_a_single_language_cannot_authorize_the_join(self):
        rgb,plate=observations()
        entries=roster()
        entries[0]['legends'].pop()
        load=Mock(return_value=rgb)
        recover_graded_joins(entries,{1:plate},load)
        load.assert_not_called()

    def test_downward_continuation_and_nearby_parallel_arcs_do_not_prove_a_join(self):
        upper=np.array([[20,155],[30,145],[50,125],[60,115],[61,117],[62,123],[64,131]])
        lower=np.array([[92,172],[85,157],[70,135],[60,115],[61,117],[62,123],[64,131]])
        self.assertIsNone(confluence(upper,lower,1,1,6))
        upper=np.array([[20,155],[30,145],[50,125],[60,115],[60,107],[60,98],[60,90],[60,80]])
        lower=np.array([[92,172],[85,157],[70,135],[62,115],[62,107],[62,98],[62,90],[60,80]])
        self.assertIsNone(confluence(upper,lower,1,1,6))

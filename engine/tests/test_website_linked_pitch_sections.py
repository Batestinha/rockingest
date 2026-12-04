from copy import deepcopy
from hashlib import sha256
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from website_entry_inventory import record_traces
from website_linked_pitch_traces import recover_linked_pitch_sections, visible_sections


def panorama(number, x, *, fork=False):
    width,height = 560,800
    rgb = np.full((height,width,3),(146,121,91),np.uint8)
    pigment = (22,145,59)
    cv2.line(rgb,(x,148),(x,703),pigment,7)
    stations = [(x,y) for y in (148,460,703)]
    if fork:
        # A second credible continuation leaves the upper numeral itself.
        cv2.line(rgb,(x,305),(x+91,158),pigment,7)
        stations.append((x+91,158))
    for cx,cy in stations:
        cv2.circle(rgb,(cx,cy),12,pigment,-1)
        cv2.circle(rgb,(cx,cy),7,(253,253,253),-1)
    marks = []
    for y in (615,305):
        cv2.circle(rgb,(x,y),21,pigment,-1)
        cv2.putText(rgb,number,(x-16,y+7),cv2.FONT_HERSHEY_SIMPLEX,.62,(253,253,253),2)
        marks.append({'x':x/width,'y':y/height,'radiusPixels':21,'label':number,'colour':'green',
                      'glyph':number,'glyphScore':.92,'ocr':number,'ocrConfidence':97})
    printing = []
    for y,grade in ((249,'V'),(567,'6c')):
        cv2.putText(rgb,grade,(x+6,y),cv2.FONT_HERSHEY_SIMPLEX,.72,(253,253,253),2)
        box = (np.array([x+6,y-20,x+34,y+3])/[width,height,width,height]).tolist()
        printing.append({'text':grade,'box':box,'recognized':True})
    reading = {'pixels':[width,height],'panorama':{'pigments':{'green':list(pigment)}},
               'printing':printing,'marks':marks,'lines':[],'sourceHolds':[],
               'originalSha256':sha256(rgb.tobytes()).hexdigest()}
    return rgb,reading


def publisher_row(number, slots=(1,3)):
    name,place = 'The low ridge','East ravine'
    languages = [{'language':language,'sourceUrl':f'https://publisher.test/{language}/ridge',
                  'sourceSha256':sha256(language.encode()).hexdigest()} for language in ('en','pt')]
    grade = '6c, Proj. (8c?)'
    table = [{'fields':{'Grade':grade,'Type':'Multipitch'},'citation':language} for language in languages]
    return {'label':number,'name':name,'place':place,'table':table,
            'legends':[{'slot':slot,'label':number,'name':name,'grade':grade,'citation':language}
                       for slot in slots for language in languages],
            'linkedPitchReadings':[{'routeIdentity':{'number':number,'name':name,'place':place},
                'heading':{'page':2,'text':name},'document':{'sha256':'a'*64},
                'pitches':[{'ordinal':1,'grade':'6c','lines':[{'page':2,'text':'6c'}],
                    'relationships':[{'kind':'shared_start','sourcePosition':'start','targetPosition':'start',
                                      'targets':[{'number':'22','name':'The Gully'}]}]},
                    {'ordinal':2,'grade':'8c?','lines':[{'page':2,'text':'8c?'}],'relationships':[]}]}]}


class LinkedPitchSectionTests(unittest.TestCase):
    def test_orders_optical_sections_and_records_partial_requirements_without_delivering(self):
        number = '17'
        entry = publisher_row(number)
        assets = {slot:panorama(number,x) for slot,x in ((1,185),(3,250))}
        plates = {slot:{'reading':reading,'original':{'original':reading['originalSha256']}}
                  for slot,(_,reading) in assets.items()}
        load = lambda slot:assets[slot][0]
        self.assertEqual(recover_linked_pitch_sections([entry],plates,load),{1,3})
        self.assertEqual(recover_linked_pitch_sections([entry],plates,load),{1,3})
        row = {'name':entry['name'],'place':entry['place'],'number':number,'linkedPitchReadings':entry['linkedPitchReadings'],
               'appearances':[{'slot':slot,'number':number,'source':next(r['citation'] for r in entry['legends'] if r['slot']==slot)}
                              for slot in plates]}
        with patch('website_entry_inventory.source_appearances.trace',return_value='held') as trace:
            record_traces(None,'edition',[row],plates,{},{
                (entry['place'],number,entry['name']):'source-subject'})
        self.assertEqual(trace.call_count,2)
        for view,call in zip(row['appearances'],trace.call_args_list,strict=True):
            self.assertEqual((view['trace'],view['extent'],view['visibility']),('blocked','partial','visible'))
            observation = view['linkedPitchSectionObservation']
            self.assertEqual(observation['linkedItinerary']['publishedRelationships'][0]['kind'],'shared_start')
            self.assertEqual([part['photographedGrade']['grade'] for part in observation['sections']],['6c','V'])
            self.assertEqual([part['appearsInLinkedPitchGrades'] for part in observation['sections']],[True,False])
            self.assertEqual(observation['originalSha256'],view['originalSha256'])
            self.assertIsNone(call.args[4])
            self.assertFalse(plates[view['slot']]['reading']['lines'])

    def test_competing_upper_station_does_not_bind_a_grade_to_a_guessed_arm(self):
        rgb,reading = panorama('14',190,fork=True)
        measured = visible_sections(rgb,reading,reading['marks'],reading['marks'])
        self.assertEqual([item['photographedGrade']['grade'] for item in measured['sections']],['6c'])
        self.assertIn(2,[item['numeralOrdinalFromFoot'] for item in measured['unresolvedNumerals']])

    def test_a_held_other_original_leaves_only_the_common_ordinal_corroborated(self):
        number = '17'
        entry = publisher_row(number)
        photos = {1:panorama(number,185),3:panorama(number,250,fork=True)}
        plates = {slot:{'reading':reading,'original':{'original':reading['originalSha256']}}
                  for slot,(_,reading) in photos.items()}
        load = lambda slot:photos[slot][0]
        self.assertEqual(recover_linked_pitch_sections([entry],plates,load),{1,3})
        first, = plates[1]['reading']['sourceHolds']
        second, = plates[3]['reading']['sourceHolds']
        sections = first['linkedPitchSectionObservation']['sections']
        self.assertEqual([bool(i['corroboratingOriginals']) for i in sections],[True,False])
        self.assertEqual(len(second['linkedPitchSectionObservation']['sections']),1)
        for plate in plates.values():
            plate['reading']['lines'].append({'label':number,'points':[[.1,.8],[.2,.1]]})
        self.assertFalse(recover_linked_pitch_sections([entry],plates,
            lambda _:self.fail('An already read line should keep its existing geometry')))

    def test_identical_bytes_and_foreign_chapter_cannot_corroborate_a_view(self):
        number = '17'
        entry = publisher_row(number)
        rgb,reading = panorama(number,190)
        plates = {slot:{'reading':deepcopy(reading),'original':{'original':reading['originalSha256']}} for slot in (1,3)}
        self.assertFalse(recover_linked_pitch_sections([entry],plates,lambda _:rgb))
        forged = deepcopy(entry)
        forged['linkedPitchReadings'][0]['routeIdentity']['place'] = 'West ravine'
        self.assertFalse(recover_linked_pitch_sections([forged],plates,
            lambda _:self.fail('A foreign chapter opened an original')))
        crossed = deepcopy(entry)
        crossed['legends'][0]['citation'] = {'language':'en','sourceUrl':'https://foreign.test/elsewhere','sourceSha256':'f'*64}
        self.assertFalse(recover_linked_pitch_sections([crossed],plates,
            lambda _:self.fail('A crossed caption opened an original')))


if __name__=='__main__':
    unittest.main()

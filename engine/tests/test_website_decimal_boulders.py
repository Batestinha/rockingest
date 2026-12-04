from copy import deepcopy
from hashlib import sha256
import json
from os import environ
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from website_decimal_boulders import HOLD, observe, recover_decimal_branches
from website_entry_inventory import inventory_rows, record_traces
from website_photo_sources import matched_views, visual_fields
from website_repeated_boulders import recover_repeated_boulders


class DecimalBranchTransferTests(unittest.TestCase):
    def test_partial_decimals_are_scoped_by_photographed_grade_and_both_limbs(self):
        cv2.setNumThreads(1)
        ink=(18,45,213)
        for shift in (0,35):
            with self.subTest(shift=shift):
                width,height=550,460
                rgb=np.full((height,width,3),80,np.uint8)
                coord=lambda x,y:(x+shift,y)
                arms=[[(119,311),(140,239),(210,224),(282,224),(360,226),(422,290),(435,353)],
                      [(140,239),(128,150),(165,94)],[(360,226),(395,126),(375,96)]]
                for arm in arms:
                    cv2.polylines(rgb,[np.asarray([coord(x,y) for x,y in arm])],False,ink,6)
                marks=[]
                for label,point in [('14.4',(282,224)),('19',(210,224)),('33',(435,353))]:
                    x,y=coord(*point)
                    cv2.circle(rgb,(x,y),13,ink,-1)
                    cv2.putText(rgb,label,(x-10,y+3),cv2.FONT_HERSHEY_DUPLEX,.28,(250,250,250),1)
                    marks.append({'label':label,'colour':'blue','x':x/width,'y':y/height,'radiusPixels':13,
                                  'ocr':label,'glyph':label,'ocrConfidence':98,'glyphScore':.95})
                def word(label, box):
                    x,y,X,Y=box
                    return {'recognized':True,'text':label,'box':[(x+shift)/width,y/height,(X+shift)/width,Y/height]}
                cv2.putText(rgb,'7B+',(240+shift,218),cv2.FONT_HERSHEY_DUPLEX,.41,(250,250,250),1)
                grade=word('7B+',[240,204,271,218])
                reader={'marks':marks,'printing':[grade,word('7B+',[396,142,426,161])],
                        'originalSha256':'a'*64,'pixels':[width,height]}
                roster={label:{'sourceRowId':'route-'+label,'grade':g} for label,g in [('14.4','7B+'),('19','7A'),('33','6A')]}
                proof,issues=observe(rgb,reader,{'14.4':marks[0]},roster)
                self.assertEqual(issues,{})
                self.assertEqual(proof['14.4']['photographedGrade']['box'],grade['box'])
                self.assertEqual([contact['number'] for contact in proof['14.4']['contacts']],['19'])
                self.assertEqual([len(edge['alternatives']) for edge in proof['14.4']['boundaries']],[2,2])
                changed=deepcopy(reader)
                changed['printing'][0]['text']='7B'
                proof,issues=observe(rgb,changed,{'14.4':marks[0]},roster)
                self.assertEqual((proof,issues),({}, {'14.4':'own_photographed_grade_unverified'}))


@unittest.skipUnless(environ.get('ROCKINGEST_DECIMAL_BOULDER_SOURCE'),'requires the retained originals and catalogue')
class OriginalDecimalBranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)
        source=Path(environ['ROCKINGEST_DECIMAL_BOULDER_SOURCE'])
        cls.readings=json.loads((source/'rock-audit/sector-rows.json').read_bytes())
        meta=json.loads((source/'rock-audit/base-readings.json').read_bytes())
        cls.rgb,cls.plates={},{}
        for slot in (9,10,11):
            raw=source/f'rock-audit/{slot}.jpg'
            d=json.loads((source/f'moedinhas-left-face-reference/candidate-reading-{slot}.json').read_bytes())
            sha=sha256(raw.read_bytes()).hexdigest()
            if sha!=d['originalSha256']:
                raise ValueError(f'Original binding changed for {slot}')
            cls.plates[slot]={'reading':d,'gallery':meta[str(slot)],'original':{'original':sha,'image':sha}}
            with Image.open(raw) as image:
                cls.rgb[slot]=np.asarray(image.convert('RGB'))

    def test_both_original_intervals_and_competing_ends_stay_held_in_normal_inventory(self):
        entries=self.readings['tableClimbs']
        plates=deepcopy(self.plates)
        self.assertEqual(recover_decimal_branches(entries,plates,self.rgb.__getitem__),[9,10])
        baseline=deepcopy(self.plates)
        recover_repeated_boulders(entries,baseline,self.rgb.__getitem__)
        recover_repeated_boulders(entries,plates,self.rgb.__getitem__)
        for slot in (9,10,11):
            new,prior=plates[slot]['reading'],baseline[slot]['reading']
            self.assertEqual(new['lines'],prior['lines'])
            self.assertEqual([h for h in new['sourceHolds'] if h.get('label') in ('2.1','3.2')],
                             [h for h in prior['sourceHolds'] if h.get('label') in ('2.1','3.2')])
        once=deepcopy(plates)
        recover_decimal_branches(entries,plates,self.rgb.__getitem__)
        self.assertEqual(once,plates)
        primary=plates[9]['gallery']['sourceUrl']
        row=next(row for row in entries if row['place']=='Moedinhas' and row['label']=='3.1')
        table=inventory_rows({'tableClimbs':[row],'legendOnlyReadings':[]},primary)
        views=matched_views(row,plates,primary,{'pt','en'})
        self.assertEqual([slot for slot,_,_ in views],[9,10])
        expected={9:((.244,.484),(.476,.613)),10:((.171,.527),(.298,.539))}
        for slot,ref,marks in views:
            reading=plates[slot]['reading']
            source=reading['originalSha256']
            photo={'id':str(slot),'version_id':'edition','number':slot+10,'sha256':source,'image_blob':source}
            _,values=visual_fields(photo,plates[slot],ref,marks,self.rgb[slot])
            self.assertNotIn('topo_line',values)
            hold,=[h for h in reading['sourceHolds'] if h['code'].startswith(HOLD)]
            self.assertEqual(hold['code'],HOLD+'endpoints_ambiguous')
            proof=hold['decimalBoulderObservation']
            self.assertEqual((proof['number'],proof['photographedGrade']['grade']),('3.1','8A+'))
            self.assertEqual(proof['photographedGrade']['box'],max((w['box'] for w in reading['printing']
                                                                 if w['text']=='8A+'),key=lambda b:b[1]))
            self.assertEqual([(v['number'],v['role']) for v in proof['contacts']],[('2','upper')])
            self.assertEqual([p['slot'] for p in proof['absentViews']],[11])
            np.testing.assert_allclose([proof['points'][0],proof['points'][-1]],expected[slot],atol=.009)
            self.assertEqual([v['reason'] for v in proof['boundaries']],['junction','junction'])
            self.assertEqual([len(v['alternatives']) for v in proof['boundaries']],[2,3 if slot==9 else 2])
            self.assertIn('5',{mark['label'] for v in proof['boundaries'][0]['alternatives'] for mark in v['numerals']})
            self.assertIn('3',{mark['label'] for v in proof['boundaries'][1]['alternatives'] for mark in v['numerals']})
            right_terminals={t['numerals'][-1]['label'] for v in proof['boundaries'][1]['alternatives']
                             for t in v['connectedTerminals'] if t['numerals']}
            self.assertTrue({'1','2','3','4'}<=right_terminals)
        with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as trace, \
                patch('website_entry_inventory.source_appearances.absent',return_value='absence') as absent:
            record_traces(None,'edition',table,plates,{}, {('Moedinhas','3.1','Tornado'):'climb'})
        self.assertEqual([v['trace'] for v in table[0]['appearances']],['blocked','blocked','absent'])
        self.assertEqual([v.get('extent') for v in table[0]['appearances']],['partial','partial',None])
        self.assertEqual(trace.call_count,2)
        self.assertEqual(absent.call_count,1)
        self.assertTrue(all(call.args[4] is None and call.args[3]['decimalBoulderObservation'] for call in trace.call_args_list))

    def test_wrong_edition_missing_other_view_and_erased_mark_cannot_pair(self):
        entries=self.readings['tableClimbs']
        for case in ('no third photo','erase numeral','foreign grade citation','wrong original'):
            with self.subTest(case=case):
                plates=deepcopy(self.plates)
                frames=dict(self.rgb)
                if case=='no third photo':
                    del plates[11]
                if case=='erase numeral':
                    rgb=frames[10]=frames[10].copy()
                    mark=next(m for m in plates[10]['reading']['marks'] if m['label']=='3.1')
                    h,w=rgb.shape[:2]
                    x,y,r=round(w*mark['x']),round(h*mark['y']),round(1.25*mark['radiusPixels'])
                    cv2.circle(rgb,(x,y),r,(94,70,42),-1)
                if case=='foreign grade citation':
                    grades=plates[10]['reading']['printing']
                    own=max((v for v in grades if v['text']=='8A+'),key=lambda v:v['box'][1])
                    grades.remove(own)
                if case=='wrong original':
                    plates[10]['original']['original']='e'*64
                recover_decimal_branches(entries,plates,frames.__getitem__)
                hold,=[v for v in plates[9]['reading']['sourceHolds'] if v['code'].startswith(HOLD)]
                self.assertEqual(hold['code'],HOLD+'independent_branch_coverage_unverified')
                self.assertNotIn('otherOriginals',hold['decimalBoulderObservation'])

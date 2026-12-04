"""Generated historical photo and key controls for targeted visual questions."""
from io import BytesIO
from unittest import TestCase

from PIL import Image, ImageDraw

from rockingest_engine import guide_historical_questions as history, guide_proposal_broker as broker
from rockingest_guide_observer import historical_protocol, proposal_protocol as protocol

import test_guide_proposal_broker as fixtures


class Scope(TestCase):
    def test_exact_row_and_wider_unknown_heading_scopes_are_distinct(self):
        # The two photos share neither a number placement nor a reported heading.
        base={'pixels':[400,300],'legendBox':[145,25,240,275],'panels':[
            {'panelId':'left','panelBox':[0,0,145,300]},
            {'panelId':'right','panelBox':[240,0,400,300]}],
            'printedLegendRow':{'number':'12','box':[147,56,238,77],'text':'Bad OCR text'}}
        scoped,_=history.scopes([(*history.observation(base),None)],captioned=['24'])
        report={(number,field):value for number,field,value in scoped}
        row=report[('12','legendRowForNumber')]
        self.assertEqual(row['candidateAreas'],[[147/400,56/300,238/400,77/300]])
        self.assertEqual(row['numbering'],'printed')
        broad=report[('24','panelHeadingForNumber')]
        self.assertEqual(broad['basis'],'numbered_caption_bound_to_photo')
        self.assertIn([0,0,145/400,1],broad['candidateAreas'])
        self.assertIn([240/400,0,1,1],broad['candidateAreas'])
        self.assertNotIn('Bad OCR',str(report))
        self.assertEqual(set(history.FIELDS),historical_protocol.FIELDS)
        self.assertEqual(history.KIND,historical_protocol.KIND)
        self.assertEqual(history.MAX_AREAS,historical_protocol.MAX_AREAS)
        narrow={'pixels':[400,300],'panelId':'right','panelBox':[240,0,400,300],
                'legendBox':[240,10,395,35],'locatedNumbers':['7']}
        scoped,_=history.scopes([(*history.observation(base),None),(*history.observation(narrow),None)])
        known=next(s for n,f,s in scoped if n=='7' and f=='legendRowForNumber')
        self.assertEqual(known['candidateAreas'],[[240/400,10/300,395/400,35/300]])

    def test_bounded_questions_for_a_catalogue_row_never_expose_its_heading(self):
        small={'pixels':[360,180],'panelId':'center','panelBox':[30,20,330,160],
               'heading':{'text':'Protected panel name'}}
        result,limited=history.scopes([(*history.observation(small,catalogue='8'),'8')],
                                      captioned=[str(n) for n in range(1,100)])
        self.assertTrue(limited)
        self.assertEqual(len(result),history.MAX_QUESTIONS*2)
        query=next(s for label,f,s in result if label=='8' and f=='panelHeadingForNumber')
        self.assertEqual(query['basis'],'catalogue_entry_bound_to_photo')
        self.assertEqual(query['numbering'],'catalogue_or_caption')
        self.assertNotIn('Protected panel name',str(result))


    def test_too_many_known_areas_are_held_instead_of_authorizing_the_whole_original(self):
        observations=[]
        for i in range(history.MAX_AREAS+1):
            box=[i*15,0,i*15+14,60]
            pane={'pixels':[240,100],'panelId':str(i),'panelBox':box,'legendBox':box,'locatedNumbers':['7']}
            observations.append((*history.observation(pane),None))
        result,limited=history.scopes(observations)
        self.assertTrue(limited)
        self.assertEqual(result,[])


class VisualHTTP(TestCase):
    def setUp(self):
        fixtures.ProposalBroker.setUp(self)
        self.original='4'*64
        self.question={**fixtures.REF,'evidenceId':'9'*64}
        self.case={**fixtures.SCOPE,'field':'legendRowForNumber','slot':2,'number':'12','name':'A guessed route',
                   'sourceLocation':{'captureItemKey':fixtures.REF['itemKey'],'accountingKey':'8'*64,
                                     'originalSha256':self.original}}
        self.scope_item={'kind':history.KIND,'field':self.case['field'],'slot':2,'number':'12','accountingKey':'8'*64,
                         'originalSha256':self.original,'basis':'held_printed_row','numbering':'printed',
                         'candidateAreas':[[.45,.3,.8,.42]]}
        self.frame_kind='source-preview'
        self.answer={'decision':'propose','value':'12. Clear Stone','reason':'Read one row in the photograph.',
                     'citations':[{'evidenceId':fixtures.REF['evidenceId'],'quote':None,'box':[.5,.32,.72,.4]}]}
        self.picture=self.generated()

    @staticmethod
    def generated():
        with Image.new('RGB',(360,200),'white') as image, BytesIO() as raw:
            draw=ImageDraw.Draw(image)
            draw.rectangle((8,5,148,185),fill='gray')
            draw.text((177,68),'12. Clear Stone',fill='black')
            image.save(raw,format='PNG')
            return raw.getvalue()

    def evidence(self,source,edition,inventory,item,evidence,snapshot,capability):
        if evidence==fixtures.REF['evidenceId']:
            class ImageHeaders(fixtures.Headers):
                def get_content_type(self):
                    return 'image/png'
            return self.picture,ImageHeaders({'X-Evidence-Source-Sha256':self.original,
                'X-Evidence-Edition-Sha256':fixtures.SOURCE_SHA,'X-Evidence-Representation':self.frame_kind})
        return protocol.canonical(self.scope_item),fixtures.Headers({'X-Evidence-Source-Sha256':self.original,
            'X-Evidence-Edition-Sha256':fixtures.SOURCE_SHA,'X-Evidence-Representation':history.KIND})

    def native(self,route,prompt,schema,images,config,identifier):
        if schema==broker.CANARY_SCHEMA:
            return fixtures.ProposalBroker.native(self,route,prompt,schema,images,config,identifier)
        request=broker.strict_json(prompt.splitlines()[-1])
        self.assertEqual(request['subject']['number'],'12')
        self.assertEqual(request['visualQuestion']['number'],'12')
        self.assertNotIn('Clear Stone',prompt)
        self.assertNotIn('A guessed route',prompt)
        self.assertNotIn('fixture.',prompt)
        self.assertEqual(len(images),1)
        self.calls.append('visual')
        return protocol.canonical(self.answer).decode(),{}

    def post(self,case=None):
        return fixtures.ProposalBroker.post(self,{'contract':protocol.CONTRACT,'case':case or self.case,
                                                   'evidence':[fixtures.REF,self.question]}).json()

    def test_known_number_is_visible_but_the_transcription_stays_provisional(self):
        result=self.post()
        self.assertEqual(result['status'],'partial_requires_independent_review')
        self.assertTrue(result['checks']['linePending'])
        self.assertTrue(result['checks']['physicalParentPending'])
        self.assertEqual(result['checks']['visualQuestion']['basis'],'held_printed_row')
        self.assertEqual(result['checks']['citations'][0]['subject'],'number_query_only')
        context=protocol.prompt_context({**self.case,'field':'printedKey'},[])
        self.assertNotIn('number',context['subject'])

    def test_wrong_question_number_and_crop_cannot_reach_the_provider(self):
        wrong=self.post({**self.case,'number':'13'})
        self.assertEqual(wrong['status'],'numbered_visual_original_or_scope_unavailable')
        self.frame_kind='source-crop'
        self.assertEqual(self.post()['status'],'numbered_visual_original_or_scope_unavailable')
        self.assertEqual(self.calls,[])

    def test_borrowing_a_box_from_another_panel_is_rejected(self):
        self.answer['citations'][0]['box']=[0,.03,.35,.3]
        failed=self.post()
        self.assertEqual(failed['status'],'failed_deterministic_check')
        self.assertEqual(failed['checks']['citations'][0]['check'],'box_outside_scoped_historical_area')

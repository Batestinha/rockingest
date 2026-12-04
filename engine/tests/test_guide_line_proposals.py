"""Generate independent image inputs for private line wire and HTTP tests."""
from io import BytesIO
from unittest import TestCase

from PIL import Image, ImageDraw

from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import line_protocol, proposal_protocol as protocol
import test_guide_proposal_broker as fixtures

REF, SCOPE, SOURCE_SHA = fixtures.REF, fixtures.SCOPE, fixtures.SOURCE_SHA

GALLERY = {'kind':'gallery','caption':'2 Another climb 7a\n4 Painted Ridge 6c','title':'Example outcrop',
           'slot':3,'slug':'stone-photo','locator':{'language':'en'}}
FRAME = {'itemKey':REF['itemKey'],'evidenceId':'f'*64,'snapshot':REF['snapshot'],'capability':'fixture.'+'3'*64}
ORIGINAL = 'a'*64
SUBJECT = {**SCOPE,'field':line_protocol.FIELD,'slot':3,'sourceLocation':{
    'originalSha256':ORIGINAL,'captureItemKey':REF['itemKey'],'accountingKey':'e'*64,'line':2}}
PATH = [[.2,.9],[.35,.55],[.8,.2]]


class ImageHeaders(fixtures.Headers):
    def get_content_type(self):
        return 'image/png'


class LineWire(TestCase):
    # Reuse the commissioned account, authentication, and actual broker HTTP fixture.
    def setUp(self):
        fixtures.ProposalBroker.setUp(self)
        self.trace_extent='full'
        self.trace_points=PATH
        self.foreign=False
        self.alter_after_call=False
        self.frame_kind='source-preview'
        self.frame_slot=3
        self.line_subject=SUBJECT
        self.path_number='4'
        self.generated_geometry=None
        self.expected_photo=self.image(PATH)
        self.line_canary_wrong_order=False

    @staticmethod
    def image(points):
        with Image.new('RGB',(140,100),'gray') as original, BytesIO() as raw:
            ImageDraw.Draw(original).line([(round(x*139),round(y*99)) for x,y in points],fill='green',width=3)
            original.save(raw,format='PNG')
            return raw.getvalue()

    def evidence(self,source,edition,inventory,item,evidence,snapshot,capability):
        if evidence==FRAME['evidenceId']:
            changed=self.alter_after_call and 'line' in self.calls
            raw=self.image([[.2,.9],[.35,.50],[.8,.2]]) if changed else self.expected_photo
            return raw, ImageHeaders({'X-Evidence-Source-Sha256':ORIGINAL,'X-Evidence-Edition-Sha256':SOURCE_SHA,
                                      'X-Evidence-Representation':self.frame_kind,'X-Evidence-Slot':str(self.frame_slot)})
        if self.line_subject and evidence==REF['evidenceId']:
            return protocol.canonical(GALLERY),fixtures.Headers({'X-Evidence-Source-Sha256':SOURCE_SHA,
                'X-Evidence-Edition-Sha256':SOURCE_SHA,'X-Evidence-Representation':'capture-block'})
        return fixtures.ProposalBroker.evidence(self,source,edition,inventory,item,evidence,snapshot,capability)

    def native(self,route,prompt,schema,images,config,identifier):
        if schema!=line_protocol.SCHEMA:
            return fixtures.ProposalBroker.native(self,route,prompt,schema,images,config,identifier)
        data=broker.strict_json(prompt.splitlines()[-1])
        self.assertNotIn('fixture.',prompt)
        if 'Line schema canary.' in prompt:
            self.calls.append('line_canary')
            self.assertNotIn('112345',prompt)
            # Locate the three blue center disks in the generated image.
            with Image.open(BytesIO(images[0][1])) as image:
                columns=[]
                for x in range(image.width):
                    hits=[y for y in range(image.height) if image.getpixel((x,y))==(0,0,255)]
                    if hits:
                        columns.append((x,hits))
                first,hits=columns[0]
                last,end=columns[-1]
                upper=min(y for x,group in columns if 103<x<158 for y in group)
                bend=[x for x,group in columns if 103<x<158 and upper in group]
                points=[[(first+6)/image.width,sum(hits)/len(hits)/image.height],
                        [sum(bend)/len(bend)/image.width,(upper+6)/image.height],
                        [(last-6)/image.width,sum(end)/len(end)/image.height]]
            if self.line_canary_wrong_order:
                points.reverse()
            return protocol.canonical({**data,'extent':'full','points':points,'number':'112345','reason':'Synthetic ink.'}).decode(),{}
        self.calls.append('line')
        bound=data['lineEvidence']
        self.assertEqual(len(images),1)
        self.assertEqual(len(data['evidence'][0]['parts']),1)
        self.assertNotIn('Another climb',prompt)
        self.assertNotIn('Moon',prompt)
        self.generated_geometry=bound
        return protocol.canonical({'extent':self.trace_extent,'points':self.trace_points,'reason':'Read one marked path.',
            'number':self.path_number,'frameEvidenceId':'1'*64 if self.foreign else bound['frame']['evidenceId'],
            'numberEvidenceId':bound['numberEvidence']['evidenceId']}).decode(),{}

    def post(self,value=None):
        value=value or {'contract':protocol.CONTRACT,'case':self.line_subject,'evidence':[REF,FRAME]}
        return fixtures.ProposalBroker.post(self,value)

    def test_exact_native_line_round_trip_and_replay_stays_pending(self):
        initial=self.post().json()
        self.assertEqual(initial['status'],'full_line_proposed_pending_verification')
        self.assertTrue(initial['checks']['linePending'])
        self.assertEqual(initial['output']['points'],PATH)
        self.assertEqual(initial['output']['number'],'4')
        self.assertEqual(initial['checks']['lineEvidence']['frame']['coordinates'],'normalized-top-left')
        self.assertEqual(initial['checks']['lineEvidence']['frame']['originalSha256'],ORIGINAL)
        self.assertEqual(initial['checks']['lineEvidence']['frame']['width'],140)
        self.assertEqual(initial['checks']['lineEvidence']['numberEvidence']['part'],'captionLine:2')
        self.assertEqual(self.post().json(),initial)
        self.assertEqual(self.calls,['line_canary','line'])

    def test_partial_and_no_defensible_line_have_distinct_terminal_observations(self):
        self.trace_extent='visible_partial'
        result=self.post().json()
        self.assertEqual(result['status'],'partial_line_proposed_pending_verification')
        self.assertTrue(result['checks']['linePending'])
        self.trace_extent='no_defensible_line'
        self.trace_points=[]
        absence=self.post({'contract':protocol.CONTRACT,'case':{**SUBJECT,'targetKey':'9'*64},'evidence':[REF,FRAME]}).json()
        self.assertEqual(absence['status'],'no_defensible_line_proposed')
        self.assertEqual(absence['output']['points'],[])
        self.assertTrue(absence['checks']['linePending'])
        self.assertEqual(self.calls,['line_canary','line','line'])

    def test_bad_framing_caption_and_race_do_not_export_geometry(self):
        self.frame_kind='source-crop'
        missing=self.post().json()
        self.assertEqual(missing['status'],'line_full_frame_or_caption_evidence_unavailable')
        self.frame_kind='source-preview'
        self.frame_slot=4
        wrong_slot=self.post().json()
        self.assertEqual(wrong_slot['status'],'line_full_frame_or_caption_evidence_unavailable')
        self.frame_slot=3
        key={'contract':protocol.CONTRACT,'case':{**SUBJECT,'sourceLocation':{**SUBJECT['sourceLocation'],'line':1}},
             'evidence':[REF,FRAME]}
        self.assertEqual(self.post(key).json()['status'],'line_full_frame_or_caption_evidence_unavailable')
        self.assertEqual(self.calls,[])
        self.alter_after_call=True
        raced=self.post().json()
        self.assertEqual(raced['status'],'evidence_changed_before_audit')
        self.assertIsNone(raced['output'])

    def test_substituted_frame_id_cannot_be_a_line(self):
        self.foreign=True
        result=self.post().json()
        self.assertEqual(result['status'],'line_evidence_identity_mismatch')
        self.assertIsNone(result['output'])

    def test_line_canary_is_separate_and_requires_order_for_the_chosen_model(self):
        self.line_canary_wrong_order=True
        result=self.post().json()
        self.assertEqual(result['routeFailures'][0]['reason'],'proposal_line_canary_failed')
        self.assertEqual(self.calls,['line_canary'])
        route=broker.commissioned(self.config,broker.time())[0]
        self.assertNotEqual(broker.profile_route(route,False)['route'],broker.profile_route(route,True)['route'])
        self.assertNotEqual(broker.profile_route(route,True)['route'],
                            broker.profile_route({**route,'model':'changed-model'},True)['route'])

    def test_line_schema_rejects_bad_sequences_and_cannot_use_box_as_a_path(self):
        base={'extent':'full','points':PATH,'reason':'Drawn stroke','number':'4',
              'frameEvidenceId':FRAME['evidenceId'],'numberEvidenceId':REF['evidenceId']}
        for variant in ({'points':[]},{'points':[[0,0],[0,0]]},{'points':[[.5,.4],[1.5,.7]]},
                        {'points':[[0,0],[0,1]]*33},{'points':[[0,0],[True,1]]},
                        {'extent':'no_defensible_line'},{'points':[0,0,1,1]},{'box':[0,0,1,1]}):
            with self.subTest(variant=variant),self.assertRaises(ValueError):
                line_protocol.parse({**base,**variant})

    def test_commissioned_model_and_provider_have_distinct_saved_canaries(self):
        route=broker.commissioned(self.config,broker.time())[0]
        with broker.closing(broker.db_state(self.config)) as state:
            text=broker.canary(state,self.config,'text-check',route)
            line=broker.canary(state,self.config,'line-check',route,line=True)
            self.assertEqual(broker.canary(state,self.config,'line-replay',route,line=True),line)
            candidate={**route,'model':'another'}
            changed=broker.canary(state,self.config,'line-new-model',candidate,line=True)
            self.assertEqual(len({text,line,changed}),3)
            self.assertNotEqual(broker.profile_route(route,True)['route'],
                                broker.profile_route({**route,'provider':'anthropic'},True)['route'])
        self.assertEqual(self.calls,['canary','line_canary','line_canary'])

    def test_membership_caption_without_the_reopened_whole_frame_never_calls_native(self):
        self.frame_kind='source-crop'
        for refs in ([REF],[REF,FRAME]):
            result=self.post({'contract':protocol.CONTRACT,'case':{
                **SUBJECT,'field':'photoMembership','sourceLocation':{'captureItemKey':REF['itemKey'],'accountingKey':'e'*64,'line':2}},
                'evidence':refs}).json()
            self.assertEqual(result['status'],'visual_membership_original_unavailable')
            self.assertIsNone(result['provider'])
        self.assertEqual(self.calls,[])

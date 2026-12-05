"""Synthetic reader proofs, an actual SQLite native journal, and a scoped owner transport."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from rockingest_engine import climb_assembly, guide_proposal_broker, reader_cliff_offer, reader_delivery
from rockingest_engine import reader_delivery_capabilities as caps


def ident(n):
    return f'aaaaaaaa-aaaa-4aaa-8aaa-{n:012x}'


VERSION = {'id':ident(1),'source_id':ident(2),'sha256':'a'*64,'media_type':'application/zip'}
SUBJECT,CLIFF,ROOT,PLACE = [ident(n) for n in range(3,7)]
SECTION = 'https://guide.example/quiet-wall'


def fact(n,subject,name,value,**extra):
    return {'revision_id':ident(n),'payload':{'operation':'upsert','sourceVersionId':VERSION['id'],
            'sourceSubjectId':subject,'field':name,'value':value,
            'citation':{'sourceDocumentId':VERSION['id'],'evidenceSha256':'b'*64},**extra}}


def candidate():
    root = {'id':ROOT,'evidenceIds':[ident(9),ident(10)],'fields':{'kind':'ROUTE','printedLabel':'14','parentId':CLIFF,
        'media':[],'spatial':{'precision':'UNKNOWN','point':None},
        'climb':{'rockId':CLIFF,'ownership':'ROCK','drawings':[],'omissions':[]}}}
    cliff = {'id':CLIFF,'evidenceIds':[ident(11)],'fields':{'kind':'CLIFF','name':'Quiet Wall','parentId':PLACE,
             'sources':[{'sourceId':VERSION['source_id'],'subjectId':PLACE}],'spatial':{'precision':'UNKNOWN','point':None}}}
    return {'id':ROOT,'subjectId':SUBJECT,'records':[root,cliff],'errors':[],'missing':[]}


class Projection:
    def __init__(self):
        self.views = [dict(slot=i,number='14',extent='partial',trace='blocked',visibility='visible',
             originalSha256=letter*64,traceRequirementId=ident(50+i),source={'block':i},issues=[{'code':'ambiguous_junction'}],
             galleryFrame={'pageId':ident(90+i),'page':i,'sourceUrl':SECTION+'/original.jpeg','stagedFrameSha256':'0'*64})
                      for i,letter in enumerate(('c','d'),2)]
        self.views.append({'slot':4,'number':'14','trace':'absent','visibility':'absent'})
        self.projected = {'c'*64:'e'*64,'d'*64:'f'*64}
        self.drift = False

    def execute(self,statement,params):
        if 'FROM versions v' in statement:
            return SimpleNamespace(fetchone=lambda:{'entries':[{'subjectId':SUBJECT,'number':'14','name':'Quiet Route','appearances':self.views}]})
        if 'FROM climb_requirements' in statement:
            view, = [v for v in self.views if v.get('traceRequirementId')==params[1]]
            record = {'input':{**view,'subjectId':SUBJECT if not self.drift else ident(42),'geometrySha256':None},
                      'state':'blocked','receipt':None}
            return SimpleNamespace(fetchone=lambda:record)
        raise AssertionError(statement)

    def registered_frame(self,version,section,view):
        from rockingest_engine.climb_assets import asset_id
        origin = view['originalSha256']
        frame = self.projected[origin]
        return {'pageId':ident(90+view['slot']),'page':view['slot'],'sourceUrl':SECTION+'/original.jpeg',
                'originalPhotoSha256':origin,'projectedPhotoSha256':frame,
                'catalogAssetId':asset_id(frame),'catalogReceiptSha256':'1'*64}



class ReaderDelivery(unittest.TestCase):
    def setUp(self):
        # These tests cover Rules 8 marking and sealing. Byte lineage and its
        # own registration/staging go through the ordinary assets in the gallery tests.
        self.enterContext(patch('rockingest_engine.website_catalog_frames.registered_frame',
                            side_effect=lambda db,version,section,view:db.registered_frame(version,section,view)))

    def test_scoped_completion_keeps_verified_sibling_drawings_and_omissions(self):
        db = Projection()
        sample = candidate()
        fields = sample['records'][0]['fields']
        fields['media'] = [{'kind':'PHOTO','assetId':ident(22),'sha256':'1'*64,
                            'preparation':{'originalSha256':'e'*64}}]
        drawn = {'photoId':ident(22),'photoSha256':'1'*64,'points':[[0.1,0.2],[0.2,0.3]]}
        fields['climb']['drawings'] = [drawn]
        fields['climb']['omissions'] = [{'element':'grade'}]
        rows = [fact(9,SUBJECT,'source_label','14')]
        pending = reader_delivery.missing_line(db,VERSION,sample,rows,SECTION)
        reader_delivery.bind_line(sample,pending)
        self.assertEqual(len(fields['climb']['processing']),1)
        self.assertEqual(fields['climb']['processing'][0]['source'],{
            'sourceDocumentId':VERSION['id'],'sourceSha256':VERSION['sha256'],'evidenceIds':[ident(9)],
            'originalPhotoSha256':'d'*64,'projectedPhotoSha256':'f'*64})
        self.assertEqual(fields['climb']['drawings'],[drawn])
        self.assertEqual(fields['climb']['omissions'],[{'element':'grade'}])
        self.assertEqual(reader_delivery.assembly_fields(sample),{'rulesVersion':8})
        db.drift = True
        self.assertIsNone(reader_delivery.missing_line(db,VERSION,sample,rows,SECTION))

    def test_multiple_partial_appearances_do_not_clear_other_pending_work(self):
        db = Projection()
        sample = candidate()
        sample['errors'] = ['pending_work:line','pending_work:location']
        pending = reader_delivery.missing_line(db,VERSION,sample,[fact(9,SUBJECT,'source_label','14')],SECTION)
        self.assertEqual(len(pending['readings']),2)
        reader_delivery.bind_line(sample,pending)
        self.assertEqual(sample['errors'],['pending_work:line','pending_work:location'])
        sample['errors'] = ['pending_work:line']
        reader_delivery.bind_line(sample,pending)
        self.assertEqual(len({entry['key'] for entry in sample['records'][0]['fields']['climb']['processing']}),2)
        self.assertEqual(sample['readerDelivery']['lineBlockers'],['pending_work:line'])

    def test_repeated_presence_can_admit_missing_line_not_missing_photo(self):
        from PIL import Image
        from rockingest_engine import blobs
        db = Projection()
        path = Path(self.enterContext(TemporaryDirectory()))/'crop.png'
        Image.new('RGB',(32,32),'green').save(path)
        digest=sha256(path.read_bytes()).hexdigest()
        for v in db.views[:2]:
            marker={'label':'14','x':.2,'y':.3}
            crop={'sha256':digest,'sourceOriginalSha256':v['originalSha256'],'pixels':[32,32]}
            proof={'recipe':'repeated-caption-number-attached-ink-v1','originalSha256':v['originalSha256'],
                   'number':'14','caption':'14 Quiet Route 5b','captionSource':v['source'],
                   'verifiedMarkers':[marker,{'label':'14','x':.3,'y':.5}],
                   'attachments':[{'marker':marker,'crop':crop}]}
            v.pop('extent')
            v['quote']=proof['caption']
            v['pendingLinePresence']=proof
            v['issues']=[{'code':'disconnected_numbered_markers'},
                         {'code':'captioned_repeated_number_ink_present_full_trace_unverified','label':'14','crop':crop}]
        sample=candidate();sample['missing']=['line'];sample['errors']=['pending_work:line']
        facts=[fact(9,SUBJECT,'source_label','14')]
        with patch.object(blobs,'path',return_value=path):
            binding=reader_delivery.missing_line(db,VERSION,sample,facts,SECTION)
            self.assertEqual(len(binding['readings']),2)
            reader_delivery.bind_line(sample,binding)
            self.assertEqual(len(sample['records'][0]['fields']['climb']['processing']),2)
            self.assertEqual(sample['records'][0]['fields']['climb']['drawings'],[])
            self.assertEqual(sample['records'][0]['fields']['media'],[])
            self.assertNotIn('photograph',sample['missing'])
            photo=deepcopy(sample);photo['missing']=['line','photograph']
            self.assertIsNone(reader_delivery.missing_line(db,VERSION,photo,facts,SECTION))
            self.assertIsNone(reader_delivery.missing_line(db,VERSION,sample,[fact(9,SUBJECT,'source_label','15')],SECTION))
            db.views[-1].update(trace='verified',visibility='visible')
            self.assertIsNone(reader_delivery.missing_line(db,VERSION,sample,facts,SECTION))
            db.views[-1].update(trace='absent',visibility='absent')
            path.write_bytes(b'changed')
            self.assertIsNone(reader_delivery.missing_line(db,VERSION,sample,facts,SECTION))

    @unittest.skipUnless(os.environ.get('ROCKINGEST_SCOPED_PENDING_LINE_PAIR_EVIDENCE'),
                         'requires the independently exported mixed-view photo identities')
    def test_scoped_seal_rejects_rebinding_real_publisher_and_catalog_identities(self):
        from rockingest_engine.climb_assets import asset_id
        data = json.loads(Path(os.environ['ROCKINGEST_SCOPED_PENDING_LINE_PAIR_EVIDENCE']).read_bytes())['rawScope']
        accepted,pending = (data[key] for key in ('qualifiedOriginal','pendingOriginal'))
        db = Projection()
        db.projected = {accepted['raw']:accepted['projected'],pending['raw']:pending['projected']}
        db.views[0].update(slot=accepted['slot'],originalSha256=accepted['raw'])
        db.views[1].update(slot=pending['slot'],originalSha256=pending['raw'])
        db.views[2]['slot'] = 999
        sample = candidate()
        fields = sample['records'][0]['fields']
        fields['media'] = [{'kind':'PHOTO','assetId':accepted['cleanId'],'sha256':accepted['cleanSha256'],
                            'preparation':{'originalSha256':accepted['projected']}}]
        fields['climb']['drawings'] = [{'photoId':accepted['cleanId'],'photoSha256':accepted['cleanSha256']}]
        version = {**VERSION,'sha256':data['sourceSha256']}
        observed = reader_delivery.missing_line(db,version,sample,[fact(9,SUBJECT,'source_label','14')],SECTION)
        reader_delivery.bind_line(sample,observed)
        payload = {'climbId':ROOT,'records':deepcopy(sample['records']),'sourceDocumentId':version['id'],
                   'sourceSha256':version['sha256']}
        delivery = {'id':ident(103),'assembly_id':ident(104),'payload_sha256':'5'*64,'payload':payload}
        sealed = climb_assembly.seal(delivery,{'candidate':sample,'dependency_sha256':'6'*64})
        proof, = sealed['pendingPhotoBindings']
        self.assertEqual((proof['originalPhotoSha256'],proof['projectedPhotoSha256'],proof['catalogAssetId']),
                         (pending['raw'],pending['projected'],asset_id(pending['projected'])))
        line = payload['records'][0]['fields']['climb']['processing'][0]['source']
        for field,value in (('originalPhotoSha256',accepted['raw']),('projectedPhotoSha256','7'*64)):
            with self.subTest(field=field), patch.dict(line,{field:value}):
                with self.assertRaises(climb_assembly.EvidenceChanged):
                    climb_assembly.seal(delivery,{'candidate':sample,'dependency_sha256':'6'*64})

    def test_bound_mark_references_the_existing_located_cliff_without_new_coordinates(self):
        sample = candidate()
        relation = fact(10,SUBJECT,'subject_relation',{'relation':'parent','targetSourceSubjectId':PLACE},uncertain=True)
        named = fact(11,PLACE,'name','Quiet Wall')
        spatial = {'precision':'PRECISE','point':{'type':'Point','coordinates':[12.0,45.0]},'evidenceIds':[ident(70)]}
        owner_cliff = {'id':CLIFF,'revision':9,'kind':'CLIFF','name':'Quiet Wall','parentId':PLACE,
                       'spatial':spatial,'sources':[{'sourceId':VERSION['source_id'],'subjectId':PLACE}]}
        owner = {'records':[{'record':owner_cliff}],'aliases':[[f'climbing_ingest:{VERSION["source_id"]}:{PLACE}',CLIFF]]}
        binding = reader_delivery.marked_cliff(VERSION,sample,[relation,named],owner)
        reader_delivery.record_cliff_mark(sample,binding)
        root,cliff = sample['records']
        self.assertEqual(root['unverified'],[{'field':'climb','key':'rockId','reason':'DOUBTFUL','evidenceIds':[ident(10)]}])
        self.assertEqual(cliff['referenceRevision'],9)
        self.assertEqual(cliff['fields']['spatial'],spatial)
        self.assertEqual(cliff['evidenceIds'],[])
        self.assertIsNone(root['fields']['spatial']['point'])
        self.assertEqual(sample['humanReview'],'REQUIRED')
        self.assertEqual(reader_delivery.assembly_fields(sample),{'rulesVersion':8,'publication':'MARKED_PENDING'})
        owner['aliases'] = []
        self.assertIsNone(reader_delivery.marked_cliff(VERSION,sample,[relation,named],owner))

    def test_scoped_line_may_accompany_exact_mark_but_not_unrelated_review(self):
        rows = [fact(9,SUBJECT,'source_label','14'),
                fact(10,SUBJECT,'subject_relation',{'relation':'parent','targetSourceSubjectId':PLACE},uncertain=True),
                fact(11,PLACE,'name','Quiet Wall')]
        db = Projection()
        standalone = candidate()
        standalone['errors'] = ['pending_work:line']
        line = reader_delivery.missing_line(db,VERSION,standalone,rows,SECTION)
        reader_delivery.bind_line(standalone,line)
        combined = deepcopy(standalone)
        mark = reader_delivery.marked_cliff(VERSION,combined,rows,{'records':[],'aliases':[]})
        reader_delivery.record_cliff_mark(combined,mark)
        reader_delivery.keep_only_authorized_combination(combined)
        self.assertEqual(caps.flags_of({'assembly':reader_delivery.assembly_fields(combined),'climbId':ROOT,
                                       'records':combined['records']}),caps.FLAGS)
        self.assertEqual(combined['errors'],[])
        standalone['humanReview'] = 'REQUIRED'
        reader_delivery.keep_only_authorized_combination(standalone)
        self.assertEqual(standalone['errors'],['pending_work:line'])
        self.assertNotIn('processing',standalone['records'][0]['fields']['climb'])

    def test_fresh_authenticated_capability_precedes_new_post_old_payload_needs_none(self):
        events = []
        allowed = True

        def responder(request):
            events.append((request.method,request.url.path,request.headers['authorization']))
            if request.method=='GET':
                return httpx.Response(200,json={'contract':caps.CONTRACT,'rulesVersion':8,'pendingSourceLines':allowed,
                                               'markedCliffPlacement':False,'markedPublicReview':False})
            return httpx.Response(200,json={'test':'accepted'})

        root = candidate()['records'][0]
        old = {'assembly':{'rulesVersion':6},'climbId':ROOT,'records':[root]}
        new = deepcopy(old)
        new['assembly']['rulesVersion'] = 8
        new['records'][0]['fields']['climb']['processing'] = [{'element':'line','status':'PENDING'}]
        with (httpx.Client(transport=httpx.MockTransport(responder)) as client,
              patch.object(caps,'enabled',return_value=True),patch.object(caps,'installed_rules',return_value=8)):
            for body in (old,new):
                climb_assembly.send_contribution(client,'https://owner.example',{'authorization':'Bearer scoped'},body,'f'*64)
            allowed = False
            with self.assertRaisesRegex(ValueError,caps.NOT_READY):
                climb_assembly.send_contribution(client,'https://owner.example',{'authorization':'Bearer scoped'},new,'f'*64)
        self.assertEqual([row[0] for row in events],['POST','GET','POST','GET'])

    def test_broker_cannot_sign_unsigned_sent_body_or_replace_a_current_paid_result(self):
        now = int(time())
        provider = {'attemptId':ident(90),'canaryId':ident(91),'provider':'openai','model':'controlled','route':'native',
                    'access':'subscription','startedAt':now,'nativeResponseSha256':'2'*64}
        receipt = {'key':'a'*64,'inputSha256':'b'*64,'provider':provider,'status':'website_assessment_observed',
                   'physicalStrategy':reader_cliff_offer.STRATEGY,'checks':{'photographedSurfaceReading':'rock_surface_along_trace',
                   'questionKey':'c'*64,'sourceProof':{'sourceSubjectId':ident(92),'panel':{'heading':{'text':'Split face'},
                   'originalSha256':'d'*64,'trace':{'state':'confined_to_panel','requirementId':ident(93)}}}}}
        case = {'field':'websitePhysicalRock','kind':'held','sourceId':VERSION['source_id'],'editionId':VERSION['id'],
                'editionSha256':VERSION['sha256'],'inventoryId':ident(99),'section':SECTION}
        with TemporaryDirectory() as directory:
            key = Path(directory)/'key'
            key.write_text('f'*64)
            state = Path(directory)/'broker.sqlite'
            with (patch.dict('os.environ',{'GUIDE_MARKED_BROKER_SIGNING_KEY_FILE':str(key),caps.OPT_IN:'1'}),
                  closing(guide_proposal_broker.db_state({'state':str(state)})) as db):
                self.assertIsNone(reader_cliff_offer.broker_attestation(db,case,receipt))
                db.execute('INSERT INTO jobs(key,started,input_sha,status,receipt) VALUES(?,?,?,?,?)',
                           (receipt['key'],now,receipt['inputSha256'],receipt['status'],json.dumps(receipt)))
                db.execute('INSERT INTO calls(id,job,route,started,kind,reserved,receipt) VALUES(?,?,?,?,?,?,?)',
                           (provider['attemptId'],receipt['key'],provider['route'],now,'proposal',1,
                            json.dumps({key:value for key,value in provider.items() if key!='canaryId'})))
                signed = reader_cliff_offer.broker_attestation(db,case,receipt)
                self.assertIsNotNone(signed)
                offer = reader_cliff_offer.checked_envelope(signed,bytes.fromhex('f'*64))[0]
                self.assertEqual(offer['receipt'],receipt)
                self.assertEqual((offer['claim']['cliffName'],offer['claim']['traceRequirementId']),('Split face',ident(93)))
                replaced = {**receipt,'output':{'reading':'different'}}
                self.assertIsNone(reader_cliff_offer.broker_attestation(db,case,replaced))
                with self.assertRaisesRegex(ValueError,'signature_invalid'):
                    reader_cliff_offer.checked_envelope({**signed,'offer':{**signed['offer'],'section':SECTION+'/other'}},
                                                        bytes.fromhex('f'*64))

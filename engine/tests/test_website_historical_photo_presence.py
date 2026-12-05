"""Historical print-number membership, normal source fact staging and pending seal."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID
import json,os
from PIL import Image,ImageDraw
from rockingest_engine import blobs,reader_delivery as delivery,website_historical_photo_presence as historical
from rockingest_engine.source_appearance_media import account,bound_root,annotate
from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.db import digest
from foreground_website_rows import stage_historical_photo_presence

def uid(n):return str(UUID(int=n))
VERSION={'id':uid(1),'source_id':uid(2),'sha256':'a'*64,'media_type':'application/zip'}
SECTION='https://publisher.test/sectores/face'
SUBJECT=uid(3);ROOT=uid(4);PAGE=uid(5);ASSET=uid(6)
def png(im):
    with BytesIO() as out:im.save(out,'PNG');return out.getvalue()
def make_source():
    image=Image.new('RGB',(200,300),'lightgrey');draw=ImageDraw.Draw(image)
    draw.rectangle((90,120,105,135),fill='red');draw.text((95,125),'9',fill='white');draw.text((25,270),'9 - Limestone',fill='black')
    raw=png(image);original=blobs.put(raw)
    source={'sourceOriginalSha256':original,'sourceSha256':'b'*64,'sourceUrl':SECTION,'domPath':'body>main>img',
            'printedNumber':'9','legendBox':[.1,.85,.6,.95],'language':'pt'}
    text='9 - Limestone - ?'
    key={'name':'Limestone','label':'9','sourceOriginalSha256':original,'transcriptions':[text,text+' '],'box':source['legendBox'],'grade':'?'}
    crops=[]
    for kind,b in [('printed_key',[20,255,120,285]),('numbered_stroke',[80,115,120,150])]:
        crops.append({'kind':kind,'sourceOriginalSha256':original,'sourcePixelBox':b,'sha256':blobs.put(png(image.crop(tuple(b))))})
    view={'slot':3,'number':'9','originalSha256':original,'visibility':'visible','trace':'blocked','traceRequirementId':uid(8),
          'source':source,'quote':text,'embeddedKey':key,'issues':[{'label':'9','code':'insufficient_repeated_numerals','originalSha256':original,
             'legendBox':key['box'],'numberedAnchors':[[.49,.43]],'sourceCrops':crops,'crop':crops[1]}]}
    row={'name':'Limestone','number':'15','place':'Face','subjectId':SUBJECT,'climbId':ROOT,'rock':{'sourceSubjectId':uid(9)},'appearances':[view]}
    pt={'slot':3,'label':'9','embeddedKey':key,'citation':source,'quote':text}
    en={**pt,'citation':{**source,'sourceUrl':SECTION+'/en','language':'en','sourceSha256':'c'*64}}
    entry={'legends':[pt,en],'table':[{'citation':{'sourceUrl':SECTION}},{'citation':{'sourceUrl':SECTION+'/en'}}]}
    plate={'original':{'original':original},'reading':{'originalSha256':original,'title':'old face',
            'embeddedKey':{'rows':[key]},'marks':[{'scanNumeral':True,'label':'9','x':.49,'y':.43}]}}
    page={'sha256':original,'image_blob':'d'*64,'url':'https://publisher.test/media/old.png','id':PAGE,'version_id':VERSION['id'],'number':11}
    frame={'pageId':PAGE,'page':11,'sourceUrl':page['url'],'originalPhotoSha256':original,'projectedPhotoSha256':'e'*64,'catalogAssetId':ASSET,
           'catalogReceiptSha256':'f'*64}
    return row,entry,plate,page,frame
def fact(n,field,value,cite):
    # Ordinary foreground_verified_text.persist seals all augmented locator
    # components, not just semantics.citation's initial digest.
    cite=deepcopy(cite)
    if field!='source_label':cite['evidenceSha256']=digest({k:v for k,v in cite.items() if k!='evidenceSha256'})
    return {'revision_id':uid(n),'evidence_sha256':cite['evidenceSha256'],'payload':{'operation':'upsert','sourceVersionId':VERSION['id'],'sourceSubjectId':SUBJECT,'field':field,
          'value':value,'citation':cite,'uncertain':False}}

class Historical(TestCase):
    def setUp(self):
        tmp=self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,ENGINE_EVIDENCE_DIR=tmp))
        self.row,self.entry,self.plate,self.page,self.frame=make_source()
        self.view=self.row['appearances'][0]
    def stage(self):
        counts=Counter();calls=[]
        with patch('foreground_website_rows.fields_for',side_effect=lambda *args,**kwargs:calls.append((args,kwargs))):
            stage_historical_photo_presence(None,VERSION,SECTION,[self.row],{SUBJECT:self.entry},
                 {SUBJECT:{'key':'route'}},{3:self.plate},lambda plate:None,lambda *a:(self.page,'unit'),counts)
        return calls
    def test_ordinary_photo_only_stage_and_distinct_number_pending(self):
        calls=self.stage();self.assertEqual(len(calls),1)
        args,kw=calls[0];cite=args[5];values=args[6]
        self.assertEqual(set(values),{'rock_photo'});self.assertEqual(values['rock_photo']['label'],'9')
        self.assertEqual(self.row['number'],'15')
        proof=self.view['historicalPhotoPresence'];self.assertTrue(historical.reopen(proof))
        self.view['galleryFrame']={'pageId':PAGE,'page':11,'sourceUrl':self.page['url'],'stagedFrameSha256':'d'*64}
        self.assertEqual(delivery.pending_gallery_views(self.row),[self.view])
        root={'id':ROOT,'fields':{'kind':'ROUTE','name':'Limestone','printedLabel':None,'media':[{'kind':'PHOTO','assetId':ASSET,'sha256':'e'*64,
               'imageView':{'role':'ORIGINAL'}}],'climb':{'rockId':uid(9),'ownership':'ROCK','omissions':[],'drawings':[]}},'evidenceIds':[uid(10),uid(11),uid(12)]}
        rows=[fact(10,'source_label','15',{'sourceDocumentId':VERSION['id'],'evidenceSha256':'1'*64}),
              fact(11,'rock_photo',values['rock_photo'],cite),
              fact(12,'source_listing',{'#':'9','Sub Sector':'Face','Route Name':'Limestone','Grade':'?'},cite)]
        req={'input':{**{k:self.view[k] for k in ('originalSha256','slot','number','source','issues')},
             'subjectId':SUBJECT,'geometrySha256':None},'state':'blocked','receipt':None}
        class DB:
            def execute(_,sql,params):return _
            def fetchone(_):return req
            def fetchall(_):return rows[1:]
        c={'records':[root],'subjectId':SUBJECT,'missing':['line'],'errors':['pending_work:line']}
        with patch.object(delivery,'current_inventory',return_value=self.row),patch('rockingest_engine.website_catalog_frames.registered_frame',return_value=self.frame):
            redacted=deepcopy(rows)
            for r in redacted:
                r['payload']['citation']['sourceText']='';r['payload']['citation']['locator']={}
            binding=delivery.missing_line(DB(),VERSION,c,redacted,SECTION)
            self.assertEqual(len(binding['readings']),1)
            r=binding['readings'][0];self.assertEqual(r['view']['number'],'9')
            self.assertEqual(r['statement']['source']['evidenceIds'],root['evidenceIds'])
            self.assertEqual(r['statement']['source']['originalPhotoSha256'],self.view['originalSha256'])
            for bad in ('wrong_photo','wrong_listing','wrong_number','wrong_occurrence','stale_source'):
                other=deepcopy(rows)
                if bad=='wrong_photo':other[1]['payload']['value']['imageSha256']='0'*64
                if bad=='wrong_listing':other[2]['payload']['value']['#']='15'
                if bad=='wrong_number':other[0]['payload']['value']='9'
                if bad=='wrong_occurrence':other[1]['payload']['citation']['locator']['gallerySlot']=4
                if bad=='stale_source':other[1]['payload']['sourceVersionId']=uid(7)
                self.assertIsNone(delivery.missing_line(DB(),VERSION,c,other,SECTION),bad)
            root['fields']['media']=[]
            self.assertIsNone(delivery.missing_line(DB(),VERSION,c,rows,SECTION))
    def test_native_source_bad_crop_and_duplicate_alias_held(self):
        p=historical.occurrence(self.row,self.view);self.assertTrue(historical.reopen(p))
        blobs.path(p['sourceCrops'][1]['sha256']).write_bytes(b'invalid')
        self.assertEqual(self.stage(),[])
        self.assertEqual(self.view['pendingPhotoProjectionHold']['code'],'historical_photo_source_crop_unverified')
        self.entry['legends'].append(deepcopy(self.entry['legends'][0]))
        self.assertEqual(self.stage(),[])
        self.assertEqual(self.view['pendingPhotoProjectionHold']['code'],'historical_photo_identity_unverified')
        other=deepcopy(self.row);other['name']='Another route'
        self.assertIsNone(historical.occurrence(other,other['appearances'][0]))
    def test_account_receipt_not_public_and_wrong_preparation_refused(self):
        delivered={'revision':1};root={'media':[{'kind':'PHOTO','assetId':ASSET,'sha256':'e'*64,'imageView':{'role':'ORIGINAL'}}]}
        result=account(self.view,root,source=VERSION['source_id'],edition=VERSION['id'],delivery=delivered,frame=self.frame)
        self.assertEqual(result['state'],'receipted');self.assertEqual(result['code'],'source_appearance_public_photo_unverified')
        self.assertEqual(account(self.view,{'media':[]},source=VERSION['source_id'],edition=VERSION['id'],delivery=delivered,frame=self.frame)['code'],
                         'source_appearance_photo_not_in_current_receipt')
        self.assertEqual(account(self.view,root,source=VERSION['source_id'],edition=VERSION['id'],delivery=delivered)['state'],'held')
        self.assertEqual(account(self.view,root,source=VERSION['source_id'],edition=VERSION['id'],delivery=None,frame=self.frame)['state'],'held')

class Accounting(TestCase):
    def test_candidate_and_received_scopes_are_separate_and_duplicate_aliases_hold(self):
        source=VERSION['source_id'];edition=VERSION
        view={'slot':1,'originalSha256':'a'*64,'number':'9','visibility':'visible','trace':'blocked',
              'cleanPhoto':{'assetId':uid(20),'verificationId':uid(21)}}
        claim={'sourceId':source,'sourceDocumentId':edition['id'],'verificationId':uid(21),
               'sourcePages':[99],'originalSha256':'b'*64,'outputSha256':'c'*64,'outcome':'CLEANED'}
        root={'media':[{'kind':'PHOTO','assetId':uid(20),'sha256':'c'*64,'preparation':claim},
                       {'kind':'PHOTO','assetId':uid(19),'sha256':'b'*64,'imageView':{'role':'ORIGINAL'}}]}
        row={'subjectId':SUBJECT,'section':SECTION,'climbId':ROOT,'appearances':[view]}
        candidate={'id':ROOT,'records':[{'id':ROOT,'fields':root}]}
        d={'revision':1,'payload_sha256':'d'*64,'revision_id':uid(22),'operation':'UPSERT'}
        class Store:
            def execute(self,sql,args):
                if 'FROM climb_outbox' in sql:self.result=[{'climb_id':ROOT,'revision':1,'payload_sha256':'d'*64,
                    'receipt_id':uid(22),'source':source,'edition':edition['id'],'original':edition['sha256'],
                    'root_id':ROOT,'root_record_id':ROOT,'root_count':1,'reference_record':False,'media':root['media']}]
                elif 'climb_topo_verify' in sql:self.result=[{'id':uid(21),'asset_id':uid(20),'preparation':claim}]
                elif 'foreground_photo_check' in sql:self.result=[{'number':99,'sha256':'a'*64}]
                else:raise AssertionError(sql)
                return self
            def fetchall(self):return self.result
        db=Store()
        annotate(db,source,edition,[row],{},candidates={SUBJECT:candidate},section=SECTION)
        self.assertEqual(view['assemblyPhoto']['state'],'candidate_bound');self.assertNotIn('photoPublication',view)
        annotate(db,source,edition,[row],{ROOT:d})
        self.assertEqual(view['photoPublication']['state'],'receipted')
        row['appearances'].append({**deepcopy(view),'slot':2})
        annotate(db,source,edition,[row],{ROOT:d})
        self.assertEqual({v['photoPublication']['code'] for v in row['appearances']},{'source_appearance_repeated_frame_scope_unverified'})

class CurrentRetained(TestCase):
    def test_actual_five_current_wires_and_all_102_appearance_roster(self):
        core=os.getenv('WEBSITE_HISTORICAL_CURRENT_CORE');wires=os.getenv('WEBSITE_HISTORICAL_CURRENT_WIRES')
        if not core or not wires:self.skipTest('genuine current owner/source fixtures optional')
        data=Path(core).read_bytes();self.assertEqual(sha256(data).hexdigest(),'44783f90565473e2c13d9a0bb589fb651dc8819de6e6358a79a791a191486311')
        frozen=json.loads(data); rows=frozen['inventory']['entries'];self.assertEqual((len(rows),sum(len(r['appearances']) for r in rows)),(102,210))
        all_historical=[(r['subjectId'],v['slot'],v['number']) for r in rows for v in r['appearances'] if historical.occurrence(r,v)]
        self.assertEqual(len(all_historical),6)
        sealed=json.loads(Path(wires).read_bytes())['acceptedFive'];self.assertEqual(len(sealed),5)
        facts_path=Path(core).parents[1]/'reader-first-2.15.1-W-combined-reader-v4'/'parent-actual-source-facts.json'
        facts_raw=facts_path.read_bytes()
        self.assertEqual(sha256(facts_raw).hexdigest(),'94097937c69a4ccef6724b35b757c4d94f21d1c3fa702f146c676448edbaaa56')
        facts=json.loads(facts_raw)
        frames={f['input']['originalPhotoSha256']:f for f in facts['frameUnits']}
        assets={a['asset_id']:a for a in facts['frameAssets']}
        indexed={r['climbId']:r for r in rows if r.get('climbId')}
        counts=Counter()
        for item in sealed:
            p=item['payload'];d={'revision':item['revision'],'payload_sha256':item['payload_sha256'],'operation':'UPSERT'}
            root=bound_root(p,d,frozen['sourceId'],frozen['editionId'],frozen['originalSha256'],p['climbId'])
            self.assertIsNotNone(root)
            row=indexed[p['climbId']];processing=root['climb']['processing']
            for v in row['appearances']:
                matching=[w for w in processing if w.get('source',{}).get('originalPhotoSha256')==v.get('originalSha256')]
                if matching:
                    self.assertEqual(len(matching),1)
                    ref=matching[0]['source'];original=[m for m in root['media'] if m.get('sha256')==ref['projectedPhotoSha256']]
                    self.assertEqual(len(original),1)
                    frame=frames[v['originalSha256']];f=frame['receipt'];asset=assets[f['assetId']];grant=asset['receipt']
                    self.assertEqual(grant['receiptSha256'],wire_digest({k:v for k,v in grant.items() if k!='receiptSha256'}))
                    self.assertEqual((asset['sha256'],f['sha256'],grant['sha256']),(ref['projectedPhotoSha256'],)*3)
                    self.assertEqual(account(v,root,source=frozen['sourceId'],edition=frozen['editionId'],delivery=d,
                        frame={'catalogAssetId':f['assetId'],'projectedPhotoSha256':f['sha256']})['state'],'receipted')
                    counts['sealedModernOriginal']+=1
                elif v.get('embeddedKey'):
                    self.assertFalse(any(m.get('assetId')==v.get('cleanPhoto',{}).get('assetId') for m in root['media']))
                    self.assertNotEqual(v['number'],row['number']);counts['historicalUnmapped']+=1
                else:counts['unmeasured']+=1
        self.assertEqual(counts['sealedModernOriginal'],10);self.assertEqual(counts['historicalUnmapped'],1)
        print(json.dumps({'sourceRows':102,'sourceAppearances':210,'fiveOwnerEnvelopes':5,'scope':dict(counts),'eligibleHistoricalSourceObservations':6}))

    def test_actual_slot43_native_crops_and_historical_parent(self):
        core=os.getenv('WEBSITE_HISTORICAL_CURRENT_CORE');wires=os.getenv('WEBSITE_HISTORICAL_CURRENT_WIRES')
        witness=os.getenv('WEBSITE_HISTORICAL_NATIVE_WITNESS');archive=os.getenv('WEBSITE_HISTORICAL_NATIVE_ARCHIVE')
        if not all((core,wires,witness,archive)):self.skipTest('actual historical native proof optional')
        from zipfile import ZipFile
        raw=Path(witness).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),'1438eb5f046f443c89be4233a7ccfc11622cc32b4c2a0aee5e6bdd1720b3584d')
        w=json.loads(raw);c=json.loads(Path(core).read_bytes());rows=c['inventory']['entries']
        row=next(r for r in rows if r['subjectId']=='43c400f0-fc79-5627-95e2-e9668fe0c8bd')
        v=next(v for v in row['appearances'] if v['slot']==43)
        proof=historical.occurrence(row,v);self.assertIsNotNone(proof)
        with TemporaryDirectory() as tmp,ZipFile(archive) as z:
            original=Path(tmp)/proof['originalSha256'];original.write_bytes(z.read('sha256/'+proof['originalSha256']))
            with patch.object(blobs,'path',side_effect=lambda digest:original if digest==original.name else Path(witness).with_name('slot43-'+digest+'.png')):
                self.assertTrue(historical.reopen(proof))
        self.assertEqual((row['number'],v['number']),('15','9'))
        self.assertEqual(w['trace'][0]['input']['issues'],v['issues'])
        self.assertEqual(w['trace'][0]['id'],v['traceRequirementId'])
        self.assertEqual(w['frames'],[]) # real pending frame work; not a verified publication
        listing=[a for a in w['approved'] if a['payload']['sourceSubjectId']==row['subjectId'] and
                 a['payload']['field']=='source_listing' and a['payload']['citation']['locator'].get('gallerySlot')==43]
        self.assertEqual(len(listing),1)
        cite=listing[0]['payload']['citation']
        self.assertEqual(cite['evidenceSha256'],digest({k:v for k,v in cite.items() if k!='evidenceSha256'}))
        self.assertFalse(any(a['payload']['sourceSubjectId']==row['subjectId'] and a['payload']['field']=='rock_photo' and
                             a['payload']['citation']['locator'].get('gallerySlot')==43 for a in w['approved']))
        clean=w['cleanup'][0]['receipt']['preparation']
        self.assertEqual(clean['verificationId'],v['cleanPhoto']['verificationId'])
        self.assertEqual(clean['sourcePages'],[703])
        for asset in w['assets']:
            receipt=asset['receipt'];self.assertEqual(receipt['receiptSha256'],wire_digest({k:v for k,v in receipt.items() if k!='receiptSha256'}))
            self.assertEqual(asset['sha256'],receipt['sha256'])
        peers=[r for r in rows if any(historical.occurrence(r,v) and v['slot']==43 for v in r['appearances'])]
        self.assertEqual(len(peers),6)
        self.assertEqual({r['rock']['recordId'] for r in peers},{'fc889d12-2e29-5055-aac7-7dc254ff83b4'})

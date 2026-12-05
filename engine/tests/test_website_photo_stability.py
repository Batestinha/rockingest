import copy
import io
import os
import unittest
from unittest.mock import patch

from PIL import Image

import foreground_website_rows as website
from foreground_media import proof_unit
from rockingest_engine import blobs, climb_assembly, climb_assets, climb_preparation, climb_topos
from rockingest_engine.db import connect, migrate, uid
from test_climb_pdf_resume import record_state


class WebsitePhotoStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('ENGINE_DATABASE_URL') != 'postgres://postgres@127.0.0.1/rockingest_test':
            raise unittest.SkipTest('Requires the isolated producer database')
        migrate()

    def image(self, color):
        output = io.BytesIO()
        Image.new('RGB',(16,16),color).save(output,'PNG')
        return blobs.put(output.getvalue())

    def new_source(self):
        source,edition,subject,climb = (uid() for _ in range(4))
        original,cleaned = self.image((59,128,64)),self.image((61,128,64))
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'web','Invented website')",
                       (source,source))
            db.execute("""INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed)
                          VALUES(%s,%s,1,%s,%s,'text/html',true)""",(edition,source,original,original))
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(subject,source))
            version = db.execute('SELECT * FROM versions WHERE id=%s',(edition,)).fetchone()
            asset = climb_assets.remember(db,edition,{'imageSha256':original,'width':16,'height':16},original)
        return version,subject,climb,asset,original,cleaned

    def prepared(self, fixture, key, *, neighbour=False, moved=False, pixels=None, recipe='cleanup-fixture-v1'):
        version,subject,_,asset,original,cleaned = fixture
        lines = [{'subjectId':subject,'label':'1','points':[[0.2,0.75],[0.2,0.2]]}]
        if moved:
            lines[0]['points'][0][0] = 0.3
        if neighbour:
            lines.append({'subjectId':uid(),'label':'2','points':[[0.8,0.7],[0.8,0.2]]})
        cleaned = pixels or cleaned
        data = {'assetId':asset,'originalSha256':original,'imageBlob':original,'sourcePages':[1],
                'subjectIds':[line['subjectId'] for line in lines],'lines':lines}
        result = {'imageBlob':cleaned,'imageSha256':cleaned,'width':16,'height':16,'lines':lines,'attempted':True,
                  'pixelCleanupRecipe':recipe,'lineTracingRecipe':'lines-fixture-v1','maskOutcome':'INK_REMOVED'}
        verdict = {'outcome':'CLEANED','linesRegistered':True,'rockPhotograph':True,'remainingInk':[],
                   'reason':'Known synthetic case'}
        with connect() as db:
            cleanup = proof_unit(db,str(version['id']),'climb_topo_cleanup',key,data,result)
            check = {**data,'cleanupId':cleanup,'result':result}
            identifier = proof_unit(db,str(version['id']),'climb_topo_verify',key,check)
            receipt = climb_topos.commit(db,{'id':identifier,'version_id':version['id'],'input':check},
                                         verdict,dispatch=False)
        return {'assetId':receipt['assetId'],'sha256':cleaned,'kind':'PHOTO','imageView':{
                    'id':asset,'role':'CLEANED','originalSha256':original,'crop':[0,0,1,1]},
                'preparation':receipt['preparation']}

    def receive_prior(self, fixture, photo):
        version,_subject,climb,*_ = fixture
        source = str(version['source_id'])
        record = {'id':climb,'fields':{'name':'Invented route','kind':'PROBLEM','climb':{'omissions':[]},
                                      'parentId':None,'media':[photo]},'aliases':[],'evidenceIds':[],
                  'replaces':[],'publicationDate':None}
        owner = {'sourceId':source,'heads':[],'records':[]}
        prior = self.assemble(fixture,record,owner)
        self.assertNotIn('deliveryUnchanged',prior)
        with connect() as db:
            row, = db.execute('SELECT * FROM climb_outbox WHERE version_id=%s',(version['id'],)).fetchall()
            payload = row['payload']
            receipt = {key:payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')}
            receipt.update(schemaVersion=1,contract='rocksuite.climb-receipt.v1',id=uid(),
                           payloadSha256=row['payload_sha256'],complete=True,
                           receivedAt='2026-11-17T00:00:00Z',through='1')
            with patch.object(climb_assembly,'compiler'):
                climb_assembly.accepted(db,row,receipt)
        owner['heads'] = [{'climb_id':climb,'revision_id':payload['revisionId'],'revision':1,'operation':'UPSERT',
                           'context_ids':[]}]
        owner['records'] = [record_state(source,item) for item in payload['records']]
        return record,owner

    def assemble(self, fixture, record, owner):
        version,subject,climb,*_ = fixture
        reading = {'id':climb,'subjectId':subject,'records':[copy.deepcopy(record)],'errors':[],'missing':[],
                   'dependencies':[],'dependencySha256':'b'*64,'retireLegacyContext':[]}

        def compiler(operation, data):
            if operation == 'assemble':
                return [reading]
            self.assertEqual(operation,'validateGraph')
            return data['payload']

        # Replace fixture compilation and unrelated access preparation. The
        # ordinary website persistence, proof and owner receipt paths run.
        with patch.object(climb_assembly,'compiler',side_effect=compiler),patch.object(climb_preparation,'prepare'):
            candidates,_ = website.assemble(version,owner,[],[],[],[],[])
        result, = candidates
        self.assertEqual(result['errors'],[])
        return result

    def test_expanded_neighbour_proof_preserves_accepted_climb_and_replays(self):
        fixture = self.new_source()
        base = self.prepared(fixture,'before')
        record,owner = self.receive_prior(fixture,base)
        fresh = self.prepared(fixture,'after',neighbour=True)
        record['fields']['media'] = [fresh]
        for _ in range(2):
            result = self.assemble(fixture,record,owner)
            self.assertEqual(result['deliveryUnchanged']['revision'],1)
            retain, = result['retainedPhotoPreparations']
            self.assertEqual(retain,{'assetId':base['assetId'],'from':fresh['preparation']['verificationId'],
                                     'verificationId':base['preparation']['verificationId']})
            self.assertEqual(result['records'][0]['fields']['media'],[fresh])
        revision = owner['heads'][0]['revision_id']
        unrelated = uid()
        entry = {'subjectId':fixture[1],'appearances':[
            {'cleanPhoto':{'assetId':retain['assetId'],'verificationId':retain['from']}},
            {'cleanPhoto':{'assetId':retain['assetId'],'verificationId':unrelated}}]}
        before = copy.deepcopy(entry)
        website.record_retained_photo_preparations(entry,result,uid())
        self.assertEqual(entry,before)
        website.record_retained_photo_preparations(entry,result,revision)
        self.assertEqual([view['cleanPhoto']['verificationId'] for view in entry['appearances']],
                         [retain['verificationId'],unrelated])
        with connect() as db:
            versions = db.execute('SELECT revision FROM climb_outbox WHERE version_id=%s',(fixture[0]['id'],)).fetchall()
            self.assertEqual(versions,[{'revision':1}])
            self.assertEqual(db.execute('SELECT revision FROM climb_record_revisions WHERE source_id=%s',
                                        (fixture[0]['source_id'],)).fetchall(),[{'revision':1}])

    def test_changed_drawing_pixels_policy_provenance_and_climb_content_send_current_proof(self):
        cases = {'line':{'moved':True},'pixels':{'pixels':self.image((63,128,64))},
                 'policy':{'recipe':'cleanup-fixture-v2'},'name':{},'crop':{},'citation':{},
                 'owner_drift':{},'missing_native':{}}
        for cause,arguments in cases.items():
            with self.subTest(cause=cause):
                fixture = self.new_source()
                base = self.prepared(fixture,'before')
                record,owner = self.receive_prior(fixture,base)
                fresh = self.prepared(fixture,'after',neighbour=True,**arguments)
                record['fields']['media'] = [fresh]
                if cause == 'name':
                    record['fields']['name'] = 'Corrected name'
                if cause == 'crop':
                    fresh['imageView']['crop'] = [0,0,0.9,1]
                if cause == 'citation':
                    record['evidenceIds'] = [uid()]
                if cause == 'owner_drift':
                    owner['records'][0]['contributions'][0]['fields']['name'] = 'New owner contribution'
                if cause == 'missing_native':
                    with connect() as db:
                        db.execute('UPDATE units SET completed_at=NULL WHERE id=%s',
                                   (base['preparation']['verificationId'],))
                result = self.assemble(fixture,record,owner)
                self.assertNotIn('deliveryUnchanged',result)
                with connect() as db:
                    row, = db.execute('SELECT payload FROM climb_outbox WHERE version_id=%s AND revision=2',
                                      (fixture[0]['id'],)).fetchall()
                self.assertEqual(row['payload']['records'][0]['fields']['media'],[fresh])

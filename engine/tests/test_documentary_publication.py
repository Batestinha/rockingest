from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from rockingest_engine import climb_assembly, documentary_publication, source_appearances, source_readers
from rockingest_engine.db import digest


SOURCE,VERSION = (str(UUID(int=n)) for n in (1,2))
SECTION = 'https://publisher.test/guide'
EDITION = 'e'*64
CLIMB = 'climb-one'
SUBJECT = str(UUID(int=3))


def image(slot):
    return {'slot':slot,'assetId':str(UUID(int=100+slot)),'assetSha256':digest(['projection',slot]),
            'originalSha256':digest(['source bytes',slot]),'sourceUrl':f'https://publisher.test/photo{slot}.png',
            'attribution':f'Climber on the route in frame {slot}. Photo by the publisher.'}


def media(photo,subject=SUBJECT):
    fact = statement(subject,photo)
    cite = documentary_publication.documentary_reference(fact,fact['citation'],SOURCE)
    return {'id':photo['assetId'],'assetId':photo['assetId'],'sha256':photo['assetSha256'],
            'attribution':photo['attribution'],'kind':'PHOTO','provider':'CATALOG','status':'READY',
            'byteSize':1024,'mimeType':'image/jpeg','documentaryPhoto':cite}


def statement(subject, photo):
    return {'sourceVersionId':VERSION,'sourceSubjectId':subject,'field':'source_documentary_photo','operation':'upsert',
            'uncertain':False,'revisionId':str(UUID(int=500+photo['slot'])),
            'value':{k:photo[k] for k in ('assetId','assetSha256','attribution')},
            'citation':{'sourceDocumentId':VERSION,'pageId':str(UUID(int=600+photo['slot'])),
                        'sourceText':photo['attribution'],'evidenceSha256':digest(photo),
                        'locator':{'documentaryPhoto':{k:photo[k] for k in
                        ('originalSha256','assetSha256','sourceUrl','slot')}}}}


class Fixture:
    def __init__(self,test):
        self.version = {'id':VERSION,'source_id':SOURCE,'sha256':EDITION,'media_type':'application/zip'}
        self.photos = [image(slot) for slot in range(10,14)]
        # A previous stage can have called these received. Only new observations count.
        self.entry = {'climbId':CLIMB,'subjectId':SUBJECT,'place':'North ledge','number':'4',
            'appearances':[{'number':'4','traceRequirementId':'trace','cleanPhoto':{'verificationId':'cleanup'}}],
            'documentaryPhotos':[dict(photo,status='received') for photo in self.photos]}
        self.entries = [self.entry]
        self.holds = []
        self.owner = {'sourceId':SOURCE,'heads':[], 'imports':[], 'records':[]}
        self.observed = None
        self.deliveries = {}
        self.seals = {}
        self.woken = []
        self.notifies = 0
        self.jobs = {}
        self.install(test)

    def install(self,test):
        conn = test.enterContext(patch.object(source_readers,'connect'))
        conn.return_value.__enter__.return_value = self
        test.enterContext(patch.object(source_readers.operation_modes,'current',return_value='automatic'))
        test.enterContext(patch.object(climb_assembly,'snapshot',side_effect=lambda _:self.owner))
        test.enterContext(patch('rockingest_engine.progress.mark_many'))
        test.enterContext(patch('rockingest_engine.source_imports.enabled',return_value=True))

    @staticmethod
    def record(cid,subject,photos):
        return {'id':cid,'kind':'ROUTE','stage':'DEVELOPMENT_ADVANCED','visibility':'PUBLIC','revision':1,
                'sources':[{'sourceId':SOURCE,'subjectId':subject}],'climb':{'drawings':[{'photoId':'background','photoSha256':'clean'}]},
                'media':[{'id':'topo','sha256':'png','versionId':'render','publication':{'photoSha256':'clean',
                   'routes':[{'climbId':cid,'labelDrawn':True}],'expectedClimbIds':[cid]}},*photos]}

    def select_head(self,n,media_now,*,sealed_photos=None,ack=True,cid=CLIMB,subject=SUBJECT):
        revision_id = str(UUID(int=200+n))
        head = {'climb_id':cid,'revision_id':revision_id,'revision':str(n),'operation':'UPSERT'}
        self.owner['heads'] = [h for h in self.owner['heads'] if h['climb_id']!=cid]+[head]
        self.owner['imports'] = [i for i in self.owner['imports'] if i['id']!=cid]+[{'id':cid,'complete':True}]
        record = self.record(cid,subject,media_now)
        self.owner['records'] = [s for s in self.owner['records'] if s['record']['id']!=cid]+[{'record':record}]
        if ack:
            self.deliveries[cid] = {'climb_id':cid,'payload_sha256':digest([cid,n]),'revision':n,
                                    'operation':'UPSERT','revision_id':revision_id}
            sealed = self.photos if sealed_photos is None else sealed_photos
            sealed_record = self.record(cid,subject,[media(photo,subject) for photo in sealed])
            self.seals[cid] = [{'climb_id':cid,'fact':statement(subject,photo),'record':sealed_record} for photo in sealed]
        return record

    def execute(self,sql,params=()):
        if 'FROM versions v JOIN sources s' in sql:
            rows = [self.version]
        elif 'SELECT id,sha256 FROM versions' in sql:
            rows = [self.version]
        elif 'FROM source_import_sections s JOIN units' in sql and not sql.startswith('UPDATE'):
            rows = [{'input':{'section':SECTION,'entries':deepcopy(self.entries),'unresolved':[],
                              'documentaryMediaHolds':self.holds},'updated_at':'stable'}]
        elif 'DISTINCT ON (climb_id)' in sql:
            rows = list(self.deliveries.values())
        elif "kind='source_appearance_publication'" in sql:
            rows = [{'resource_key':e['appearances'][0]['traceRequirementId'],
                     'input':{'preparation':'cleanup','payloadSha256':self.deliveries[e['climbId']]['payload_sha256']},
                     'receipt':{'publishedRevisionId':'render','publishedSha256':'png'}}
                    for e in self.entries if e['climbId'] in self.deliveries]
        elif 'SELECT publication_observation FROM' in sql:
            rows = [{'publication_observation':self.observed}] if self.observed else []
        elif 'SELECT inventory,source_record_revisions,publication_observation' in sql:
            rows = [{'inventory':self.owner['imports'],'source_record_revisions':{},'publication_observation':self.observed}
                    ] if self.observed else []
        elif 'INSERT INTO climb_reconciliation' in sql:
            before = self.observed
            self.observed = json.loads(json.dumps(params[3].obj))
            return SimpleNamespace(rowcount=int(before!=self.observed))
        elif 'JOIN source_fact_revisions p' in sql:
            self.test_sealed_scope(sql,params)
            rows = [row for item in params[0].obj for row in self.seals.get(item['climb'],())]
        elif sql.startswith('UPDATE source_import_runs'):
            self.woken.append(params[2])
            changed = 0
            for entry in self.entries:
                cid = entry['climbId']
                if (cid in params[2] and cid!=params[1] and any(p.get('assetId') for p in entry.get('documentaryPhotos',())) and
                        self.jobs.get(cid) in ('blocked','completed','running')):
                    self.jobs[cid] = 'ready'
                    changed += 1
            return SimpleNamespace(rowcount=changed)
        elif sql.startswith('SELECT pg_notify'):
            self.notifies += 1
            rows = []
        elif 'FROM source_import_runs' in sql:
            rows = []
        else:
            raise AssertionError(sql)
        class Result(list):
            def fetchone(self):return next(iter(self),None)
            def fetchall(self):return self
        return Result(rows)

    def test_sealed_scope(self,sql,params):
        assert params[1:]==(SOURCE,VERSION,VERSION,EDITION,'source_documentary_photo',VERSION)
        assert "root.data->'evidenceIds'" in sql and "o.payload->>'sourceSha256'" in sql
        for item in params[0].obj:
            ack = self.deliveries[item['climb']]
            assert (item['head'],item['revision'],item['sha'])==(ack['revision_id'],ack['revision'],ack['payload_sha256'])

    def publication(self, job=None):
        return source_readers.run({'id':job,'version_id':VERSION,'input':{'step':'publication:'+SECTION,'section':SECTION,'sha256':EDITION}})

    def report(self):
        return source_appearances.report(self,SOURCE,VERSION,section=SECTION)


class DocumentaryPublicationTests(unittest.TestCase):
    def test_verified_numbered_line_counts_while_four_photos_are_missing_then_complete(self):
        f = Fixture(self)
        for seen in (0,3,4):
            f.select_head(seen,[media(p) for p in f.photos[:seen]],sealed_photos=f.photos[:seen])
            outcome,counts = f.publication()
            self.assertEqual(counts['allViewsChecked'],1)
            self.assertEqual(counts['documentaryMedia']['received'],seen)
            self.assertEqual(outcome,'completed' if seen==4 else 'blocked')
            self.assertEqual(counts.get('reason'),None if seen==4 else 'documentary_receiver_media_pending')
        self.assertEqual(f.publication(),f.publication())
        self.assertEqual([p['status'] for p in f.report()['entries'][0]['documentaryPhotos']],['received']*4)

    def test_later_head_removal_wrong_caption_drawn_photo_and_missing_ack_revoke_credit(self):
        f = Fixture(self)
        good = [media(p) for p in f.photos]
        f.select_head(1,good)
        self.assertEqual(f.publication()[0],'completed')
        f.select_head(2,good[:3])
        self.assertEqual(f.publication()[1]['documentaryMedia']['received'],3)
        result = f.report()['entries'][0]
        self.assertEqual(result['documentaryPhotos'][3]['statusReason'],'documentary_current_receiver_photo_missing')
        # Same head and receipt, but the live attribution was changed.
        record = f.select_head(2,deepcopy(good))
        record['media'][1]['attribution'] = 'another credit'
        record['climb']['drawings'].append({'photoId':f.photos[1]['assetId'],'photoSha256':'another'})
        self.assertEqual(f.publication()[1]['documentaryMedia']['received'],2)
        f.select_head(3,good,ack=False)
        self.assertEqual(f.publication()[1]['documentaryMedia']['received'],0)
        self.assertEqual(f.report()['entries'][0]['documentaryPhotos'][0]['statusReason'],
                         'documentary_current_receipt_unconfirmed')

    def test_untyped_or_rebound_live_photos_cannot_complete(self):
        f = Fixture(self)
        record = f.select_head(1,[media(p) for p in f.photos])
        del record['media'][1]['documentaryPhoto']
        record['media'][2]['documentaryPhoto']['evidenceId'] = str(UUID(int=801))
        self.assertEqual(f.publication()[1]['documentaryMedia']['received'],2)

    def test_publisher_original_and_claim_are_bound_to_the_acknowledged_projection(self):
        f = Fixture(self)
        f.select_head(1,[media(p) for p in f.photos],sealed_photos=f.photos[:2])
        f.seals[CLIMB][1]['fact']['citation']['locator']['documentaryPhoto']['originalSha256'] = 'f'*64
        counts = f.publication()[1]
        self.assertEqual(counts['documentaryMedia']['received'],1)
        photos = f.report()['entries'][0]['documentaryPhotos']
        self.assertEqual(photos[1]['statusReason'],'documentary_current_receipt_lacks_source_photo')
        self.assertEqual(photos[2]['statusReason'],'documentary_current_receipt_lacks_source_photo')

    def test_absence_of_obligations_and_an_explicit_unmapped_caption_are_distinct(self):
        f = Fixture(self)
        f.entry.pop('documentaryPhotos')
        f.select_head(1,[],sealed_photos=[])
        self.assertEqual(f.publication()[0],'completed')
        self.assertNotIn('documentaryMedia',f.report())
        hold = {'slot':29,'code':'documentary_caption_not_matched','placements':[{'caption':'Photo on Salt Corner.'}]}
        f.holds = [hold]
        outcome,counts = f.publication()
        self.assertEqual((outcome,counts['reason'],counts['retryOn']),
                         ('blocked','documentary_source_media_unresolved','source_or_reader_change'))
        self.assertEqual(counts['documentaryMedia']['sourceUnresolved'],1)
        self.assertEqual(f.report()['sections'][0]['documentaryMediaHolds'],[hold])

    def test_independent_rows_do_not_borrow_photos_or_lose_their_numbered_checks(self):
        f = Fixture(self)
        cid,subject = 'another-climb',str(UUID(int=373))
        other = dict(f.entry,climbId=cid,subjectId=subject)
        other['appearances'] = [dict(f.entry['appearances'][0],traceRequirementId='other-trace')]
        f.entries.append(other)
        f.select_head(1,[media(p) for p in f.photos])
        f.select_head(2,[media(p) for p in f.photos],cid=cid,subject=SUBJECT)
        state,counts = f.publication()
        self.assertEqual((state,counts['allViewsChecked'],counts['documentaryMedia']['received']),('blocked',2,4))
        self.assertTrue(all(p['statusReason']=='documentary_receiver_subject_mismatch' for p in
                            f.report()['entries'][1]['documentaryPhotos']))
        f.select_head(3,[media(p,subject) for p in f.photos],cid=cid,subject=subject)
        self.assertEqual(f.publication()[0],'completed')

    def test_observed_media_changes_wake_once_and_unrelated_changes_leave_job_idle(self):
        f = Fixture(self)
        record = f.select_head(1,[media(p) for p in f.photos])
        f.publication()
        f.jobs[CLIMB] = 'completed'
        f.woken.clear()
        f.select_head(2,[],cid='another-climb',sealed_photos=[])
        climb_assembly.reconcile_inventory(f,f.version,f.owner)
        self.assertEqual(f.jobs[CLIMB],'completed')
        self.assertEqual(f.notifies,0)
        record['media'].pop()
        climb_assembly.reconcile_inventory(f,f.version,f.owner)
        self.assertEqual(f.jobs[CLIMB],'ready')
        self.assertEqual(f.notifies,1)
        self.assertEqual(f.woken[-1],[CLIMB])
        climb_assembly.reconcile_inventory(f,f.version,f.owner)
        self.assertEqual(f.notifies,1)

    def test_running_publication_does_not_wake_itself_but_sees_external_changes(self):
        f = Fixture(self)
        record = f.select_head(1,[media(p) for p in f.photos])
        f.jobs[CLIMB] = 'running'
        self.assertEqual(f.publication(job=CLIMB)[0],'completed')
        self.assertEqual((f.jobs[CLIMB],f.notifies),('running',0))
        record['media'].pop()
        climb_assembly.reconcile_inventory(f,f.version,f.owner)
        self.assertEqual((f.jobs[CLIMB],f.notifies),('ready',1))


if __name__=='__main__':
    unittest.main()

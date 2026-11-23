"""Exercise the source ledger, real PostgreSQL migration, evidence freshness and trial admissions."""
from datetime import datetime, timedelta, timezone
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest

from psycopg.types.json import Jsonb

from rockingest_engine import inventory_recovery, model_learning, model_policy, model_trials, source_campaign
from rockingest_engine import source_observations as observed
from rockingest_engine import source_supervision as supervision
from rockingest_engine.db import connect, digest, migrate, uid


def choice(name):
    return {'provider':'openai','accessType':'subscription','model':name,'reasoningSettings':{},'accountPreferences':[]}


class IndependentCases(unittest.TestCase):
    def test_only_paired_blind_groups_can_open_a_trial(self):
        options=model_policy.policy({})
        a,b=choice('first'),choice('second')
        order,pool=model_trials.ranked_keys([a,b],[])
        held=[digest(i) for i in range(300) if model_trials.blind(digest(i))][:15]
        evidence=[]
        for n,case in enumerate(held):
            for k,passed in zip(order,[False,True]):
                evidence.append({'id':digest([case,k]),'case_key':case,'source_key':'book'+str(n%3),
                    'configuration_key':k,'kind':'independent_review','passed':passed,
                    'observed_at':datetime.now(timezone.utc),'details':{'grouped':True}})
        self.assertEqual(model_trials.candidate(order,pool,evidence,options)['pairs'],15)
        self.assertIsNone(model_trials.candidate(order,pool,evidence[1::2],options))
        self.assertIsNone(model_trials.candidate(order,pool,[{**r,'source_key':'one'} for r in evidence],options))
        self.assertIsNone(model_trials.candidate(order,pool,[{**r,'details':{}} for r in evidence],options))
        self.assertIsNone(model_trials.candidate(order,pool,[{**r,'kind':'execution'} for r in evidence],options))
        self.assertEqual(model_trials.case_key('book1','photo'),model_trials.case_key('book2','photo'))
        self.assertFalse(inventory_recovery.quoted('Dune 7A','Dune 7B'))
        self.assertTrue(inventory_recovery.quoted('# 4 Name Dune Grade 7A+/7B','#: 4 | Name: Dune | Grade: 7A+/7B'))
        self.assertFalse(inventory_recovery.quoted('Name Dune Grade 7A','Name Dune Grade 7A+'))
        self.assertFalse(inventory_recovery.quoted('Name Dune Grade 7A+','Name Dune Grade 7A+/7B'))

    def test_translation_requires_the_printed_quote_in_both_editions_of_the_article(self):
        citation={'evidence':[{'pageNumber':19,'quote':'Route Name: Legoland | Grade: 6b+'}]}
        row={'root':uid(),'id':'anchor','text':'#: 1 | Route Name: Legoland | Grade: 6b+ | Quality: 2',
             'translation':{'original':uid(),'selected':uid(),'text':'Route Name: Legoland | Grade: 6b+'}}
        self.assertEqual(len(inventory_recovery.cited_anchors(citation,{19:[row]})),1)
        different={**row,'translation':{**row['translation'],'text':'Route Name: Legoland | Grade: 6b'}}
        self.assertFalse(inventory_recovery.cited_anchors(citation,{19:[different]}))
        self.assertFalse(inventory_recovery.cited_anchors(citation,{19:[{**row,'text':'Route Name: Legoland | Grade: 6c'}]}))

    def test_translated_safety_mention_can_request_review_but_cannot_bind_a_climb(self):
        entry={'name':'Voo do Mandarim','evidence':[{'pageNumber':25,'quote':'The first two pitches were not rebolted'}]}
        row={'root':uid(),'id':'note','text':'Atenção ao equipamento no Voo do Mandarim','coverage':True,
             'translation':{'original':uid(),'selected':uid(),'text':'The first two pitches were not rebolted'}}
        self.assertFalse(inventory_recovery.cited_anchors(entry,{25:[row]}))
        self.assertEqual(len(inventory_recovery.translated_mentions(entry,{25:[row]})),1)
        trace={'citationMatch':'name_in_reciprocal_article','nativeSubjects':[uid()]}
        self.assertIsNone(inventory_recovery.binding_proof(None,uid(),uid(),{},entry,trace))

    def test_tiled_sibling_quote_needs_visible_anchor_and_native_review(self):
        text='1. Karma da serra, V7, CS.\n'+'source text '*25
        def page(number,spans,content=text):
            return {'id':uid(),'number':number,'text':content,
                    'image_blob':'fixture-image',
                    'geometry':{'layers':[{'text':content,'spans':[{'start':0,'end':10}]*spans}]}}
        poster,crop,hidden,other=page(1,20),page(2,5),page(3,8),page(4,4)
        root,anchor=uid(),'visible-text'
        class Rows(list):
            def fetchall(self):return self
            def fetchone(self):return self[0] if self else None
        class Fixture:
            def __init__(self,pages):self.pages=pages;self.calls=0
            def execute(self,sql,args):
                self.calls+=1
                if 'FROM pages' in sql:return Rows(self.pages)
                if 'WITH siblings' in sql:return Rows([{'number':3,'root':root,'id':anchor,
                    'content_sha256':digest('visible'),'text':text,'revision_id':uid(),
                    'state':'complete','technical_blocker':None,'settled_reason':None,
                    'settled_revision_id':None,'coverage':True}])
                return Rows()
        fixture=Fixture([poster,crop,hidden,other])
        index=inventory_recovery.visible_tiled_siblings(fixture,uid(),{3})
        entry={'id':'c1','name':'Karma da serra','kind':'PROBLEM','label':'1','rockId':uid(),
               'evidence':[{'pageNumber':3,'quote':'1. Karma da serra, V7, CS.'}]}
        self.assertFalse(inventory_recovery.cited_anchors(entry,index))
        trace=inventory_recovery.trace_entry(fixture,entry,index)
        self.assertEqual((trace['citationMatch'],trace['state']),
                         ('visible_tiled_sibling','native_coverage_review'))
        self.assertIsNone(inventory_recovery.binding_proof(None,uid(),uid(),{},entry,trace))
        self.assertEqual(fixture.calls,4)  # bounded pages, anchors, facts, ongoing work
        self.assertFalse(inventory_recovery.visible_tiled_siblings(Fixture([crop,hidden]),uid(),{3}))
        different=page(2,5,text.replace('Karma','Outro'))
        self.assertFalse(inventory_recovery.visible_tiled_siblings(Fixture([poster,different,hidden]),uid(),{3}))
        self.assertFalse(inventory_recovery.visible_tiled_siblings(Fixture([poster,crop,{**hidden,'image_blob':None},other]),uid(),{3}))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL')=='postgres://postgres@127.0.0.1/rockingest_test',
                     'isolated producer PostgreSQL is required')
class SupervisionDatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate()

    def setUp(self):
        self.session=connect()
        self.db=self.session.__enter__()
        self.addCleanup(self.rollback)
        self.version,self.source,self.record,self.sector,self.work=uid(),uid(),uid(),uid(),uid()
        self.sha=digest(self.version)
        self.db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'web','Cabo fixture')",(self.source,self.source))
        self.db.execute("INSERT INTO versions(id,source_id,number,sha256,capture_closed) VALUES(%s,%s,1,%s,true)",
                        (self.version,self.source,self.sha))
        self.db.execute("INSERT INTO climb_reconciliation(source_id,inventory,source_record_revisions,checked_at) VALUES(%s,%s,%s,now())",
                        (self.source,Jsonb([{'id':self.record,'complete':False}]),Jsonb({self.record:2})))
        self.time=datetime.now(timezone.utc)-timedelta(minutes=1)

    def rollback(self):
        self.session.__exit__(ValueError,ValueError('test rollback'),None)

    def projection(self,revision):
        apps={app:{'through':25,'buildSha256':digest(app),'ready':True,'observedAt':self.time.isoformat(),
             'records':[{'id':self.record,'available':revision is not None,'revision':revision}]} for app in observed.APPS}
        return {'contract':'rocksuite.projection-observation.v1','sourceSha256':self.sha,'versionId':self.version,
                'ids':[self.record],'applications':apps}

    def test_projection_reports_absence_and_invalidates_visual_review_on_build_or_revision(self):
        self.assertEqual(observed.projection(self.db,self.version,self.projection(None))['observationsWritten'],2)
        visual={'key':'image:photo','kind':'image','originals':[digest('photo')],'bindings':{'expectedLines':['1','2']},'publication':None}
        self.db.execute('INSERT INTO source_visual_expectations VALUES(%s,%s,%s,2,%s)',
                        (self.version,self.record,visual['key'],Jsonb(visual)))
        review=lambda: observed.current_reviews(self.db,self.version,[self.record])[self.record][0]
        self.assertIsNone(review()['basisSha256'])
        self.time+=timedelta(seconds=1)
        p=self.projection(2)
        self.assertEqual(observed.projection(self.db,self.version,p)['observationsWritten'],2)
        self.assertEqual(observed.projection(self.db,self.version,p)['observationsWritten'],0)
        basis=review()['basisSha256']
        self.assertTrue(basis)
        self.assertEqual(review()['status'],'pending')
        self.db.execute("""INSERT INTO source_visual_reviews(version_id,record_id,visual_key,basis_sha256,evidence_sha256,verdict,evidence)
            VALUES(%s,%s,%s,%s,%s,'passed','{}')""",(self.version,self.record,visual['key'],basis,digest('fixture receipt')))
        self.assertEqual(review()['status'],'passed')
        self.time+=timedelta(seconds=1)
        changed=self.projection(2)
        changed['applications']['rockdev']['buildSha256']=digest('changed')
        observed.projection(self.db,self.version,changed)
        self.assertNotEqual(review()['basisSha256'],basis)
        self.assertEqual(review()['status'],'pending')
        self.assertEqual(observed.projection(self.db,self.version,p)['observationsWritten'],0)
        with self.assertRaisesRegex(ValueError,'scope_mismatch'):
            observed.projection(self.db,self.version,{**p,'applications':{**p['applications'],
                    'rockdev':{**p['applications']['rockdev'],'records':[]}}})
        # Another guide's publication cannot acquire consumer observations.
        with self.assertRaisesRegex(ValueError,'outside_observed_source'):
            observed.projection(self.db,self.version,{**p,'ids':[uid()]})

    def test_version_bound_campaign_is_idempotent_and_does_not_change_source_policy(self):
        before=self.db.execute('SELECT auto_publish,climb_workflow FROM sources WHERE id=%s',(self.source,)).fetchone()
        preview=source_campaign.campaign(self.db,self.version,True)
        with self.assertRaisesRegex(ValueError,'preview_changed'):
            source_campaign.campaign(self.db,self.version,True,digest('stale'))
        for _ in range(2):
            source_campaign.campaign(self.db,self.version,True,preview['sha256'])
        self.assertTrue(model_learning.active_campaign(self.db,self.version))
        self.assertFalse(model_learning.active_campaign(self.db,uid()))
        self.assertEqual(before,self.db.execute('SELECT auto_publish,climb_workflow FROM sources WHERE id=%s',(self.source,)).fetchone())
        self.db.execute('UPDATE versions SET current=false WHERE id=%s',(self.version,))
        self.assertFalse(model_learning.active_campaign(self.db,self.version))

    def test_admission_replay_daily_allowance_and_immediate_rollback(self):
        a,b=choice('incumbent'),choice('challenger')
        task='topo_extraction'
        trial=uid()
        low,high=model_policy.key(a),model_policy.key(b)
        self.db.execute("""INSERT INTO model_routing_trials(id,task,incumbent,challenger,evidence_sha256,baseline_lower,state)
          VALUES(%s,%s,%s,%s,%s,.25,'canary')""",(trial,task,low,high,digest('native evidence')))
        request={'task':task,'work_id':self.work,'attempt':0,'_adaptive':{'first':high,'challenger':high,
                   'revision':9,'group':digest(self.work),'trial':{'id':trial}}}
        prior=model_trials.allowance(self.db)
        for _ in range(2):
            model_learning.admitted(self.db,request,b)
        self.assertEqual(model_trials.allowance(self.db),prior+1)
        self.assertEqual(model_learning.trace(self.db,self.work,0,task,{} )['mode'],'canary')
        case=model_trials.next_canary(self.db,task,digest(self.work),[low,high])
        self.assertIsNone(case)
        attempt=uid()
        self.db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
            reasoning_settings,prompt_sha256,state,created_at) VALUES(%s,%s,0,%s,%s,'openai','challenger',1,'{}',%s,'failed',clock_timestamp())""",
            (attempt,self.work,task,uid(),digest(self.work)))
        model_trials.integrity_failure(self.db,attempt,'provider_output_invalid_json')
        self.assertEqual(self.db.execute('SELECT state FROM model_routing_trials WHERE id=%s',(trial,)).fetchone()['state'],'reverted')
        self.assertIsNone(model_trials.next_canary(self.db,task,digest('another case'),[low,high]))

    def test_quality_first_uses_only_a_promoted_model_on_an_enabled_edition(self):
        task='topo_verification'
        incumbent,challenger=choice('incumbent'),choice('challenger')
        config={'routing':{'tasks':{task:{'primary':incumbent}}}}
        preview=source_campaign.campaign(self.db,self.version,True)
        source_campaign.campaign(self.db,self.version,True,preview['sha256'])
        self.db.execute("""INSERT INTO model_routing_plans(task,revision,configuration_sha256,evidence_sha256,ordering,statistics)
            VALUES(%s,1,%s,%s,%s,'{}')""",(task,digest('config'),digest('tests'),Jsonb([challenger,incumbent])))
        def decorate(**extra):
            request={'work_id':self.work,'unit_id':self.work,'version_id':self.version,'task':task,
                     'needs_vision':True,'quality_first':True,'route_offset':1,'attempt':1,**extra}
            model_learning.decorate(self.db,config,[request])
            return request
        with patch.object(model_policy,'candidate_pool',return_value=[incumbent,challenger]):
            self.assertNotIn('_adaptive_choices',decorate())
            self.db.execute("""INSERT INTO model_routing_trials(id,task,incumbent,challenger,evidence_sha256,baseline_lower,state)
                VALUES(%s,%s,%s,%s,%s,.2,'promoted')""",(uid(),task,model_policy.key(incumbent),model_policy.key(challenger),digest('trial')))
            selected=decorate()
            self.assertEqual(selected['_adaptive_choices'],[challenger,incumbent])
            self.assertIsNone(selected['_adaptive']['challenger'])
            self.assertNotIn('_adaptive_choices',decorate(pinned={'choice':incumbent}))
            self.assertNotIn('_adaptive_choices',decorate(health_probe={'connectionId':uid()}))
            self.assertNotIn('_adaptive_choices',decorate(version_id=uid()))

    def test_native_canary_needs_ten_graded_cases_then_reverts_after_integrity_failure(self):
        a,b=choice('incumbent'),choice('challenger')
        low,high=model_policy.key(a),model_policy.key(b)
        task='candidate_review'
        trial=uid()
        self.db.execute("""INSERT INTO model_routing_trials(id,task,incumbent,challenger,evidence_sha256,baseline_lower,state)
            VALUES(%s,%s,%s,%s,%s,.2,'canary')""",(trial,task,low,high,digest(trial)))
        for n in range(10):
            work,identifier=uid(),uid()
            case=digest([trial,n])
            request={'task':task,'work_id':work,'attempt':0,'_adaptive':{'first':high,'challenger':high,
                     'revision':1,'group':case,'trial':{'id':trial}}}
            model_learning.admitted(self.db,request,b)
            self.db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                reasoning_settings,prompt_sha256,state,created_at) VALUES(%s,%s,0,%s,%s,'openai','challenger',1,'{}',%s,'succeeded',clock_timestamp())""",
                (identifier,work,task,uid(),digest(work)))
            item={'id':identifier,'task':task,'choice':b,'case_group':case,'prompt_sha256':digest(work),
                  'created_at':self.time,'source_key':self.source}
            model_learning.retain(self.db,model_learning.observation(item,'independent_review',True,'fixture:'+work))
            if n==8:
                order,changes=model_trials.update(self.db,task,[a,b],[low,high],[],model_policy.policy({}))
                self.assertEqual((order,changes),([low,high],[]))
        order,changes=model_trials.update(self.db,task,[a,b],[low,high],[],model_policy.policy({}))
        self.assertEqual(order,[high,low])
        self.assertEqual(changes[0]['cases'],10)
        model_trials.integrity_failure(self.db,identifier,'fixture_independent_rejection')
        order,changes=model_trials.update(self.db,task,[a,b],order,[],model_policy.policy({}))
        self.assertEqual(order,[low,high])
        self.assertEqual(changes[0]['reason'],'integrity_rollback')

    def test_interrupted_projection_batch_replays_until_both_readers_report(self):
        from rockingest_engine import climb_assembly
        record={'id':self.record,'revision':2,'visibility':'PUBLIC','stage':'ESTABLISHED'}
        owner={'aliases':[],'records':[{'record':record}],
               'heads':[{'climb_id':self.record,'context_ids':[],'operation':'UPSERT'}]}
        result=[{'id':self.record,'revision':2,'visuals':[]}]
        builds={app:digest(app) for app in observed.APPS}
        with patch.object(climb_assembly,'snapshot',return_value=owner),patch.object(climb_assembly,'compiler',return_value=result) as compiler:
            first=observed.visual_page(self.db,self.version,resume=True,builds=builds)
            replay=observed.visual_page(self.db,self.version,resume=True,builds=builds)
            self.assertEqual(first['ids'],replay['ids'])
            self.assertEqual(compiler.call_count,1)
            stale=self.projection(2)
            stale['applications']['rockdev']['buildSha256']=digest('stale')
            with self.assertRaisesRegex(ValueError,'reader_build_changed'):
                observed.projection(self.db,self.version,stale)
            observed.projection(self.db,self.version,self.projection(2))
            self.assertTrue(observed.visual_page(self.db,self.version,resume=True,builds=builds)['complete'])
            replacement=observed.visual_page(self.db,self.version,resume=True,builds={**builds,'rockdb':digest('new build')})
            self.assertEqual(replacement['ids'],[self.record])
            self.assertEqual(compiler.call_count,2)

    def test_browser_evidence_requires_two_matching_images_and_fresh_builds(self):
        import hashlib
        from PIL import Image
        visual={'key':'image:original','kind':'image','originals':[digest('original')],'bindings':{'line':'7'},
                'publication':{'version':2}}
        self.db.execute('INSERT INTO source_visual_expectations VALUES(%s,%s,%s,2,%s)',
                        (self.version,self.record,visual['key'],Jsonb(visual)))
        observed.projection(self.db,self.version,self.projection(2))
        current=observed.current_reviews(self.db,self.version,[self.record])[self.record][0]
        report={'contract':'rocksuite.browser-visual-review.v1','sourceSha256':self.sha,'versionId':self.version,
                'recordId':self.record,'visualKey':visual['key'],'basisSha256':current['basisSha256'],'applications':{}}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for n,app in enumerate(observed.APPS):
                image=root/(app+'.png')
                Image.new('RGB',(8,8),(0,n*200,20)).save(image)
                checksum=hashlib.sha256(image.read_bytes()).hexdigest()
                image.rename(root/(checksum+'.png'))
                report['applications'][app]={'buildSha256':digest(app),'recordId':self.record,'revision':2,'visualKey':visual['key'],
                    'screenshotSha256':checksum,'verdict':'discrepancy' if n else 'passed','finding':'fixture line comparison'}
            self.assertEqual(observed.record_review(self.db,self.version,report,root)['verdict'],'discrepancy')
            self.assertEqual(observed.current_reviews(self.db,self.version,[self.record])[self.record][0]['status'],'discrepancy')
            image=root/(checksum+'.png')
            image.write_bytes(image.read_bytes()+b'changed')
            with self.assertRaisesRegex(ValueError,'browser_capture_changed'):
                observed.record_review(self.db,self.version,report,root)

    def test_verified_sector_keeps_unmatched_entries_and_open_technical_work(self):
        from rockingest_engine import climb_inventory,climb_work
        self.db.execute("UPDATE sources SET climb_workflow=%s,climb_inventory_policy=%s WHERE id=%s",
                        (climb_work.POLICY,climb_inventory.POLICY,self.source))
        ids=[uid(),uid()]
        for n,work in enumerate(ids):
            self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,'climb_inventory_read',%s,'{}')",
                            (work,self.version,str(n)))
        structure=Jsonb({'nodes':{self.sector:{'name':'Ursa'}}})
        self.db.execute("""INSERT INTO guide_outlines(version_id,policy,input_sha256,read_unit_id,verify_unit_id,outline,outline_sha256,structure)
            VALUES(%s,'guide-outline-v1',%s,%s,%s,'{}',%s,%s)""",(self.version,self.sha,*ids,self.sha,structure))
        entry={'id':'row-1','name':'Voo','kind':'ROUTE','label':None,'evidence':[{'quote':'A source note','pageNumber':25}]}
        inventory={'climbs':[entry],'readings':[]}
        self.db.execute("""INSERT INTO climb_inventories(version_id,sector_subject_id,policy,input_sha256,read_unit_id,verify_unit_id,
            inventory,inventory_sha256,structure) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'{}')""",
            (self.version,self.sector,climb_inventory.POLICY,self.sha,*ids,Jsonb(inventory),digest(inventory)))
        preview=source_campaign.campaign(self.db,self.version,True,purpose='supervision')
        source_campaign.campaign(self.db,self.version,True,preview['sha256'],purpose='supervision')
        inventory_recovery.maintain(self.db)
        ledger=supervision.guide_ledger(self.db,self.source,self.version)
        self.assertEqual((ledger['sectors'][0]['name'],ledger['unmatchedEntries']),('Ursa',1))
        current=ledger['entries'][0]
        self.assertEqual(current['recovery']['state'],'original_not_located')
        self.assertEqual(current['evidence'][0]['quote'],'A source note')
        self.assertIsNone(current['canonicalId'])
        self.assertIsNone(current['complete'])
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_work WHERE version_id=%s',(self.version,)).fetchone())

    def test_tiled_crop_page_mismatch_requests_native_review_without_binding(self):
        from rockingest_engine import climb_inventory,climb_work
        self.db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT DO NOTHING")
        self.db.execute('UPDATE sources SET climb_workflow=%s,climb_inventory_policy=%s WHERE id=%s',
                        (climb_work.POLICY,climb_inventory.POLICY,self.source))
        text='1. Karma da serra, V7, CS.\n'+'source text '*25
        pages=[]
        for number,spans in ((1,20),(2,5),(3,8),(4,4)):
            page_id,unit_id=uid(),uid()
            self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,'page',%s,'{}','{}')",
                            (unit_id,self.version,str(number)))
            geometry={'layers':[{'text':text,'spans':[{'start':0,'end':10}]*spans}]}
            self.db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,geometry,image_blob)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (page_id,self.version,unit_id,number,'tile',text,'fixture',digest(number),Jsonb(geometry),'fixture-image'))
            pages.append(page_id)
        root,revision,review=uid(),uid(),uid()
        self.db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','complete')",(self.version,))
        self.db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
            VALUES(%s,%s,'pdf:2','fixture',%s,2,'complete')''',(root,self.version,Jsonb([pages[1]])))
        self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,'review_interpretation','fixture','{}','{}')",
                        (review,self.version))
        self.db.execute("INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation) VALUES(%s,%s,%s,'{}','{}')",
                        (revision,root,review))
        self.db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s',(revision,root))
        anchor='visible-crop-quote'
        self.db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
            VALUES(%s,%s,%s,%s,'text',%s)''',
            (anchor,root,pages[1],digest(text),Jsonb({'text':text,'pageNumber':2})))
        self.db.execute('''INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
            VALUES(%s,%s,%s,%s,%s,'accepted','{}')''',
            (root,'coverage:'+anchor,digest(anchor),revision,review))
        read,verify=uid(),uid()
        for kind,unit in (('climb_inventory_read',read),('climb_inventory_verify',verify)):
            self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,%s,%s,'{}','{}')",
                            (unit,self.version,kind,kind))
        entry={'id':'c1','name':'Karma da serra','kind':'PROBLEM','label':'1',
               'evidence':[{'pageNumber':3,'quote':'1. Karma da serra, V7, CS.'}]}
        inventory={'climbs':[entry],'readings':[]}
        self.db.execute('''INSERT INTO climb_inventories(version_id,sector_subject_id,policy,input_sha256,read_unit_id,verify_unit_id,
            inventory,inventory_sha256,structure) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'{}')''',
            (self.version,self.sector,climb_inventory.POLICY,self.sha,read,verify,Jsonb(inventory),digest(inventory)))
        result=inventory_recovery.run(self.db,self.version,self.sector)
        self.assertEqual((result['entries'][0]['state'],result['entries'][0]['citationMatch']),
                         ('native_coverage_review','visible_tiled_sibling'))
        self.assertEqual(result['entries'][0]['anchorId'],anchor)
        self.assertNotIn('binding',result['entries'][0])
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_work WHERE version_id=%s',(self.version,)).fetchone())
        with patch('rockingest_engine.interpretation.request_claim_recheck',return_value=uid()) as native:
            inventory_recovery.apply_plan(self.db,{'source_id':self.source},result)
        self.assertEqual(result['entries'][0]['state'],'native_review_requested')
        self.assertEqual(native.call_args.args[1],root)
        self.assertEqual(native.call_args.args[2],['coverage:'+anchor])
        self.assertEqual((native.call_args.kwargs['technical'],native.call_args.kwargs['include_evidence']),
                         (True,True))
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_work WHERE version_id=%s',(self.version,)).fetchone())

    def test_sector_closure_requires_the_seal_head_and_both_readers_for_its_context(self):
        from rockingest_engine import climb_assembly,source_sector_status
        receipt={'id':uid(),'digest':digest(self.work),'revision':3,'revisionId':uid(),'contract':'rocksuite.source-contribution.v2'}
        entry={'id':'printed-1','canonicalId':self.record,'requirements':[],'blockers':[],'workState':'imported',
               'complete':True,'receipt':receipt}
        ledger={'sectors':[{'id':self.sector,'entries':1}],'entries':[entry],'unresolvedReadings':0}
        records=[{'record':{'id':k,'visibility':'PUBLIC','stage':'DEVELOPMENT_ADVANCED'}} for k in (self.record,self.sector)]
        head={'climb_id':self.record,'operation':'UPSERT','context_ids':[self.sector],'revision':'3','revision_id':receipt['revisionId']}
        owner={'heads':[head],'aliases':[],'records':records}
        manifest=[{'id':v['record']['id'],'revision':2,'visuals':[]} for v in records]
        with patch.object(source_sector_status,'guide_ledger',return_value=ledger),patch.object(climb_assembly,'snapshot',return_value=owner),patch.object(climb_assembly,'compiler',return_value=manifest):
            observed.projection(self.db,self.version,self.projection(2))
            check=lambda:source_sector_status.report(self.db,self.version,self.sector)
            self.assertEqual(check()['exceptions']['readerRevisionMismatch'],[self.sector])
            self.db.execute('INSERT INTO source_scope_records VALUES(%s,%s,2)',(self.version,self.sector))
            context=self.projection(2)
            context['ids']=[self.sector]
            for app in context['applications'].values():app['records'][0]['id']=self.sector
            observed.projection(self.db,self.version,context)
            self.assertEqual(check()['disposition'],'closed')
            self.assertEqual(check()['evidenceSha256'],check()['evidenceSha256'])
            manifest[1]['visuals']=[{'key':'map:page','kind':'map','originals':[digest('page')],'bindings':{},'publication':None}]
            self.assertIn('visualReviewRequired',check()['exceptions'])
            head['revision_id']=uid()
            self.assertIn('ownerHeadChanged',check()['exceptions'])
            receipt['contract']='rocksuite.climb-delivery.v1'
            self.assertIn('awaitingV2Receipt',check()['exceptions'])

    def test_ledger_unknown_and_empty_source(self):
        self.assertEqual(supervision.guide_ledger(self.db,self.source,self.version)['entries'],[])
        with self.assertRaisesRegex(LookupError,'sector_inventory_not_found'):
            supervision.guide_ledger(self.db,self.source,self.version,self.sector)
        with self.assertRaisesRegex(ValueError,'invalid_ledger_page'):
            supervision.guide_ledger(self.db,self.source,limit=101)

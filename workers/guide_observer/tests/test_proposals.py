"""Local proposal selection, persistence and withheld-score export."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from rockingest_guide_observer import __main__ as observer, historical_native, marked_delivery, pdf_recheck, proposals, website_assessment
from rockingest_guide_observer import proposal_protocol as protocol
from test_observer import SOURCE, EDITION, A, B, ORIGINAL, HOLD1, catalog, entry, page, sectors


def signed(i,kind,**extra):
    return {'id':protocol.digest(i),'kind':kind,'capability':f'body.{("a"*64)}',**extra}


def capture_row(key,number,*,place='Spur',name='Moon'):
    return {'key':protocol.digest(key),'kind':'tableRow','number':number,'place':place,'name':name,
            'status':'captured','evidence':[signed(f'table-{key}','capture-block')]}


def coverage(items,section='A',inventory=A):
    return {'sourceId':SOURCE,'editionId':EDITION,'section':section,'inventoryId':inventory,
            'originalSha256':ORIGINAL,'snapshot':'f'*64,'items':items,'nextOffset':None,'total':len(items)}


class CaptureCases(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory(prefix='guide-proposal-state-')))
        self.path = directory/'observer.sqlite'
        self.db = proposals.proposal_db(self.path)
        self.addCleanup(lambda:self.db.close())
        with self.db:
            observer.discover_editions(self.db,catalog(),0)
            actor = self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(self.db,actor,sectors(('A',A),('B',B)))
            proposals.install_pending_scans(self.db)

    def store(self,section,reading,now=100):
        row = self.db.execute('SELECT * FROM sections WHERE section=?',(section,)).fetchone()
        with self.db:
            observer.section_updates(self.db,row,reading,now)
            self.db.execute('UPDATE sections SET last_complete=? WHERE section=?',(now,section))

    def capture(self,section,reading):
        row = self.db.execute('SELECT * FROM capture_scans WHERE section=?',(section,)).fetchone()
        with self.db:
            proposals.store_capture_page(self.db,row,reading,110,30)

    def test_unattempted_budget_wait_is_durable_and_resumes_exact_job(self):
        self.store('A',page('A',A,[entry(HOLD1,'grade_unresolved')]))
        self.capture('A',coverage([capture_row('a','7')]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)

        calls = []
        class Broker:
            def propose(the,case,refs):
                key = protocol.proposal_key(case,refs)
                calls.append(key)
                if len(calls)==1:
                    return {'key':key,'status':'proposal_deferred','reason':'proposal_provider_attempt_budget',
                            'nextEligibleAt':86400,'provider':None,'attempts':[]}
                return {'key':key,'status':'failed_deterministic_check','provider':{'attemptId':'real-fixture-attempt'}}

        broker=Broker()
        self.assertEqual(proposals.run_one(self.db,broker,120,30),'proposal_deferred')
        target=self.db.execute('SELECT * FROM proposal_targets WHERE key=?',(HOLD1,)).fetchone()
        first_seen=target['first_seen']
        self.assertEqual((target['runs'],target['last_attempt'],target['next_at'],target['result_key']),(0,None,86400,None))
        held=self.db.execute('SELECT last_attempt FROM holds WHERE key=?',(HOLD1,)).fetchone()
        self.assertIsNone(held['last_attempt'])
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        changes=self.db.total_changes
        self.assertIsNone(proposals.run_one(self.db,broker,86399,30))
        self.assertEqual(self.db.total_changes,changes)
        self.assertEqual(proposals.run_one(self.db,broker,86400,30),'failed_deterministic_check')
        self.assertIsNone(proposals.run_one(self.db,broker,90000,30))
        target=self.db.execute('SELECT * FROM proposal_targets WHERE key=?',(HOLD1,)).fetchone()
        self.assertEqual((target['first_seen'],target['runs'],target['result_key']),(first_seen,1,calls[0]))
        self.assertEqual(calls,[calls[0],calls[0]])
        self.assertEqual([r['status'] for r in proposals.export(self.db,0,10)['records']],
                         ['proposal_deferred','failed_deterministic_check'])

    def test_legacy_budget_reopens_once_but_other_terminal_cases_stay_terminal(self):
        status='provider_unavailable'
        case={'sourceId':SOURCE,'editionId':EDITION,'section':'A','kind':'held','targetKey':HOLD1}
        legacy={'status':status,'provider':None,'attempts':[],
                'routeFailures':[{'reason':'proposal_provider_attempt_budget'}]}
        controls=[('1'*64,case,legacy),
                  ('2'*64,{**case,'targetKey':'3'*64},{**legacy,'attempts':[{'attemptId':'unknown'}]}),
                  ('4'*64,{**case,'targetKey':'5'*64},{**legacy,'routeFailures':[{'reason':'unavailable'}]})]
        with self.db:
            for key,subject,record in controls:
                target=subject['targetKey']
                proposals.target(self.db,subject,100)
                self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',(key,target,120,observer.packed(record)))
                self.db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=?,runs=1 WHERE key=?',
                                (key,status,target))
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        def result(target):
            return tuple(self.db.execute('SELECT first_seen,runs,result_key,evidence_state FROM proposal_targets WHERE key=?',
                                         (target,)).fetchone())
        self.assertEqual(result(HOLD1),(100,0,None,'proposal_deferred'))
        self.assertEqual(result('3'*64),(100,1,'2'*64,status))
        self.assertEqual(result('5'*64),(100,1,'4'*64,status))
        self.assertEqual(self.db.execute('SELECT count(*) FROM proposal_results').fetchone()[0],3)
        with self.db:
            self.db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                            ('1'*64,status,HOLD1))
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        self.assertEqual(result(HOLD1),(100,0,'1'*64,status))

    def test_selects_held_appearance_and_unparked_random_controls_with_scoped_evidence(self):
        hold = entry(HOLD1,'physical_rock_unresolved')
        hold['name']='Moon'
        held_view = {'key':'a'*64,'slot':1,'number':'7','originalSha256':'b'*64,'holds':[]}
        hold.update(appearances=[held_view],evidence=[signed('native-original','source-preview',slot=1,appearanceKey=held_view['key'],
                                                           originalSha256=held_view['originalSha256'])])
        received = {**entry('2'*64),'name':'Sun','number':'8','holds':[],
                    'ownerReceipt':{'revision':1,'payloadSha256':'e'*64},'allViewsChecked':True}
        self.store('A',page('A',A,[hold,received]))
        variant = signed('conflicting-original','source-variant-preview',originalSha256='7'*64)
        gallery = {'kind':'gallery','key':'c'*64,'slot':1,'caption':'7 - Moon','status':'captured','originalStatus':'bound',
                   'evidence':[signed('gallery','capture-block'),signed('preview','source-preview',
                                                                      originalSha256=held_view['originalSha256']),variant]}
        prose = {'kind':'sectionText','key':'6'*64,'role':'text','text':'Routes start midway up one wall.','status':'captured',
                 'evidence':[signed('prose','capture-block')]}
        second = {'kind':'gallery','key':'d'*64,'slot':3,'caption':'old caption','status':'captured',
                  'originalStatus':'capture_original_not_retained','evidence':[signed('metadata','capture-block')]}
        self.capture('A',coverage([capture_row('a','7'),capture_row('b','8',name='Sun'),capture_row('skip','9',name='Skipped'),
                                    gallery,second,prose]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        cases = [json.loads(row[0]) for row in self.db.execute('SELECT case_json FROM proposal_targets')]
        self.assertEqual({(case['kind'],case['number'],case['field']) for case in cases},
                         {('held','7','physicalRock'),('sample','8','grade'),('sample','9','sourceCoverage')})
        selected = proposals.fair_target(self.db,120)
        case = json.loads(selected['case_json'])
        refs, reason = proposals.selection(self.db,selected,case)
        self.assertIsNone(reason)
        self.assertIn(gallery['key'],{ref['itemKey'] for ref in refs})
        self.assertIn(prose['key'],{ref['itemKey'] for ref in refs})
        self.assertNotIn(second['key'],{ref['itemKey'] for ref in refs})
        self.assertNotIn(variant['id'],{ref['evidenceId'] for ref in refs})
        self.assertEqual(sum(ref['evidenceId'] in {signed('preview','source-preview')['id'],
                                                   signed('native-original','source-preview')['id']} for ref in refs),1)

        class Broker:
            def propose(the,selected,refs):
                key=protocol.proposal_key(selected,refs)
                return {'key':key,'status':'partial_requires_independent_review','provider':{'attemptId':'fixed','canaryId':'tested'},
                        'checks':{'linePending':True},'output':{'decision':'partial'}}
        proposals.run_one(self.db,Broker(),120,30)
        self.db.close()
        self.db = proposals.proposal_db(self.path)
        with self.db:
            proposals.choose_targets(self.db,130,'stable',1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM proposal_targets').fetchone()[0],3)
        results = proposals.export(self.db,0,10)
        self.assertEqual(len(results['records']),1)
        self.assertEqual(results['records'][0]['case']['number'],'7')
        self.assertTrue(results['records'][0]['checks']['linePending'])
        self.assertNotIn('capability',json.dumps(results))
        self.assertTrue(any(v['original_status']=='capture_original_not_retained' for v in results['captureCoverage']))
        self.assertEqual(proposals.export(self.db,results['nextAfter'],10)['records'],[])

    def test_website_physical_hold_reconsiders_blanket_wait_and_admits_an_ordinary_nonpanel_view(self):
        sites = ('https://historical.example/sector/a','https://independent.example/area/b')
        subject = str(UUID(int=20))
        with self.db:
            actor = self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(self.db,actor,sectors((sites[0],A),(sites[1],B)))
            proposals.install_pending_scans(self.db)

        def seed(section,inventory,hold_key,*,replacement=False,verified=True):
            held = entry(hold_key,'physical_rock_unresolved')
            crop = signed([section,'crop'],'source-crop',originalSha256='7'*64,sha256='6'*64)
            owned = signed([section,'entry-photo'],'source-preview',slot=1,originalSha256='7'*64,
                           appearanceKey='9'*64)
            additional = [signed([section,'entry-photo',raw],'source-preview',slot=2,originalSha256=raw,
                                 appearanceKey=protocol.digest([section,'appearance',raw])) for raw in ('7'*64,'4'*64)]
            origin = {'sourceUrl':section,'sourceSha256':'5'*64,'domPath':'table > tbody > tr','block':'reader-block'}
            held.update(name='Moon',sourceSubjectId=subject,source=origin,evidence=[crop,owned,*additional])
            held['holds'][0]['locator'] = origin
            self.store(section,page(section,inventory,[held]))
            linked = capture_row([section,'native row'],'7')
            linked.update(locator={**origin,'block':'capture-block'},reviewRow={'status':'bound','sourceSubjectId':subject})
            provenance = {'archiveSha256':ORIGINAL,'sourceUrl':section+'/media/full.png','kind':'frozenArchive'}
            original = signed([section,'archived-original'],'source-preview',slot=1,originalSha256='7'*64,
                              galleryProvenance=provenance,representation={'frame':'full-original'})
            gallery = {'kind':'gallery','key':protocol.digest([section,'gallery']),'slot':1,
                       'originalSha256':'7'*64,'originalStatus':'bound','originalProvenance':provenance,
                       'evidence':[original,signed([section,'gallery-caption'],'capture-block')],
                       'accounting':[{'key':protocol.digest([section,'trace']),'field':'appearance','slot':1,
                                      'status':'read' if verified else 'parked',
                                      'reason':'current_source_trace_recorded' if verified else 'appearance_trace_not_verified',
                                      'printedLabel':'7','subject':{'name':'Moon','number':'7','place':'Spur'},
                                      'readingIds':[str(UUID(int=21))]}]}
            packets = []
            if replacement:
                packets.append({'kind':website_assessment.KIND,'key':protocol.digest([section,'replacement']),
                                'questionKey':protocol.digest([section,'comparison']),'field':'websitePhysicalRock',
                                'targeted':True,'sourceSubjectId':subject,'name':'Moon','place':'Spur','number':'7',
                                'evidence':[signed([section,'scope'],'website-assessment-manifest')]})
            return linked,gallery,original,crop,packets

        old_row,old_gallery,_,_,scoped = seed(sites[0],A,HOLD1,replacement=True)
        other_row,other_gallery,archived,crop,_ = seed(sites[1],B,'2'*64,verified=False)
        self.capture(sites[0],coverage([old_row,old_gallery,*scoped],sites[0],A))
        self.capture(sites[1],coverage([other_row,other_gallery],sites[1],B))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)

        def target_read(key):
            row = self.db.execute("""SELECT p.*,s.inventory AS active_inventory,c.complete_snapshot,h.seen_snapshot AS hold_snapshot
                FROM proposal_targets p JOIN sections s USING(source,edition,section)
                JOIN capture_scans c USING(source,edition,section) JOIN holds h ON h.key=p.key WHERE p.key=?""",(key,)).fetchone()
            return row,json.loads(row['case_json'])

        first,case = target_read(HOLD1)
        self.assertEqual(proposals.selection(self.db,first,case),([], 'physical_rock_current_scoped_replacement'))
        proposals.unavailable(self.db,first,'physical_rock_current_scoped_replacement')
        second,case = target_read('2'*64)
        self.assertEqual(proposals.selection(self.db,second,case),([], 'physical_rock_numbered_trace_unverified'))

        def numbered_caption(slot):
            common = {'status':'read','slot':slot,'line':1,'subject':{'name':'Moon','number':'7','place':'Spur'}}
            return [{**common,'field':'photoCaption','reason':'exact_current_caption_line'},
                    {**common,'field':'photoMembership','reason':'numbered_caption_reading_present','printedLabel':'7'}]
        captioned = {**other_gallery,'accounting':numbered_caption(1)}
        provenance = {**captioned['originalProvenance'],'sourceUrl':sites[1]+'/media/other.png'}
        duplicate = {**captioned,'key':'a'*64,'slot':2,'originalProvenance':provenance,'accounting':numbered_caption(2),
                     'evidence':[signed('duplicate','source-preview',slot=2,originalSha256='7'*64,
                                        galleryProvenance=provenance,representation={'frame':'full-original'}),
                                 signed('other-caption','capture-block')]}
        scan = coverage([other_row,captioned,duplicate],sites[1],B)
        scan['snapshot'] = '7'*64
        self.capture(sites[1],scan)
        second,case = target_read('2'*64)
        self.assertEqual(proposals.selection(self.db,second,case),([], 'physical_rock_second_publisher_view_unavailable'))

        alternate = {**duplicate,'originalSha256':'4'*64,
                     'evidence':[{**duplicate['evidence'][0],'id':'4'*64,'originalSha256':'4'*64},duplicate['evidence'][1]]}
        scan = coverage([other_row,captioned,alternate],sites[1],B)
        scan['snapshot'] = '6'*64
        self.capture(sites[1],scan)
        second,case = target_read('2'*64)
        corroborated,reason = proposals.selection(self.db,second,case)
        self.assertIsNone(reason)
        self.assertEqual(len(corroborated),5)

        other_gallery['accounting'][0].update(status='read',reason='current_source_trace_recorded')
        unrelated = {**scoped[0],'sourceSubjectId':str(UUID(int=30))}
        new_scan = coverage([other_row,other_gallery,unrelated],sites[1],B)
        new_scan['snapshot'] = '8'*64
        self.capture(sites[1],new_scan)
        second,case = target_read('2'*64)
        refs,reason = proposals.selection(self.db,second,case)
        self.assertIsNone(reason)
        self.assertIn(archived['id'],{ref['evidenceId'] for ref in refs})
        self.assertIn(other_row['key'],{ref['itemKey'] for ref in refs})
        self.assertNotIn(crop['id'],{ref['evidenceId'] for ref in refs})

        # A previous-version wait for this very same inventory/capture must be reconsidered once.
        proposals.unavailable(self.db,second,'physical_rock_requires_exact_numbered_scope')
        calls = []

        class Broker:
            def propose(the,selected,evidence):
                calls.append((selected['section'],selected['field']))
                if selected['field']=='physicalRock':
                    self.assertEqual(selected['section'],sites[1])
                    self.assertEqual(evidence,refs)
                return {'key':protocol.proposal_key(selected,evidence),'status':'partial_requires_independent_review',
                        'provider':None,'checks':{'physicalParentPending':True}}

        for tick in range(121,124):
            proposals.run_one(self.db,Broker(),tick,30)
        self.assertCountEqual(calls,[(sites[1],'physicalRock'),(sites[0],'websitePhysicalRock')])
        held = self.db.execute("SELECT first_seen,state FROM holds WHERE key=?",('2'*64,)).fetchone()
        self.assertEqual(tuple(held),(100,'open'))
        self.assertEqual(target_read('2'*64)[0]['first_seen'],120)
        self.assertIn(sites[1],{r['case']['section'] for r in proposals.export(self.db,0,10)['records']})

    def test_missing_coverage_backs_off_one_section_without_model_call(self):
        hold_a=entry(HOLD1,'name_unresolved')
        hold_b={**entry('2'*64,'grade_unresolved'),'name':'Moon'}
        self.store('A',page('A',A,[hold_a]))
        self.store('B',page('B',B,[hold_b]))
        self.capture('B',coverage([capture_row('b','7')],'B',B))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)
        called=[]
        class Broker:
            def propose(the,case,refs):
                called.append(case['section'])
                return {'key':protocol.proposal_key(case,refs),'status':'abstained','provider':None}
        for tick in (120,121,122):
            proposals.run_one(self.db,Broker(),tick,30)
        self.assertEqual(called,['B'])
        item=self.db.execute("SELECT evidence_state,last_attempt FROM proposal_targets WHERE section='A'").fetchone()
        self.assertEqual(tuple(item),('awaiting_independent_capture_inventory',None))

    def test_scoped_website_questions_use_budget_and_only_their_own_signed_packet(self):
        def packet(key,field,held):
            return {'kind':website_assessment.KIND,'key':protocol.digest(key),'field':field,'targeted':held,
                    'questionKey':protocol.digest(['assessment',key]),'place':'Spur','name':'Moon','number':'4',
                    **({'slot':2,'panelId':'f'*64} if field=='websitePhysicalRock' else {}),
                    'evidence':[signed([key,role],role) for role in (
                        website_assessment.TEXT,website_assessment.MAP,website_assessment.IMAGE,website_assessment.MANIFEST)]}
        items=[packet('map held','websiteGuideMapImage',True),packet('place held','websiteLocation',True),
               packet('physical held','websitePhysicalRock',True),packet('grade conflict','websiteGradeConflict',True),
               packet('related surface','websiteRelatedSurfaceIdentity',True),packet('known map','websiteGuideMapImage',False),packet('known place','websiteLocation',False)]
        self.store('A',page('A',A,[]))
        self.capture('A',coverage([*items,capture_row('unrelated','6')]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        cases=[json.loads(row[0]) for row in self.db.execute('SELECT case_json FROM proposal_targets')]
        self.assertEqual({case['field'] for case in cases if case['kind']=='held'},{'websiteLocation','websiteGuideMapImage','websitePhysicalRock','websiteGradeConflict','websiteRelatedSurfaceIdentity'})
        self.assertEqual(sum(case['kind']=='sample' and case['field'] in website_assessment.FIELDS for case in cases),1)
        # The three-source selector must filter fields and exact source
        # edition before LIMIT, including the new singleton website field.
        route='9'*64
        from rockingest_guide_observer import qualification_scope
        window={'contract':qualification_scope.MULTI,'scopes':[
            {'sourceId':SOURCE,'editionId':EDITION,'editionSha256':ORIGINAL,
             'fields':['websiteRelatedSurfaceIdentity'],'routes':[route]},
            {'sourceId':str(UUID(int=501)),'editionId':str(UUID(int=502)),'editionSha256':'8'*64,
             'fields':['websiteGradeConflict'],'routes':[]},
            {'sourceId':str(UUID(int=503)),'editionId':str(UUID(int=504)),'editionSha256':'7'*64,
             'fields':['websitePhysicalRock'],'routes':[route]}]}
        selected=proposals.fair_target(self.db,120,scope_window=window)
        self.assertEqual(json.loads(selected['case_json'])['field'],'websiteRelatedSurfaceIdentity')
        window['scopes'][0]['routes']=[]
        self.assertIsNone(proposals.fair_target(self.db,120,scope_window=window))
        physical = next(case for case in cases if case['field']=='websitePhysicalRock')
        self.assertEqual((physical['slot'],physical['panelId']),(2,'f'*64))
        row=proposals.fair_target(self.db,120)
        case=json.loads(row['case_json'])
        refs,error=proposals.selection(self.db,row,case)
        self.assertIsNone(error)
        self.assertEqual({ref['itemKey'] for ref in refs},{case['sourceLocation']['captureItemKey']})
        self.assertEqual(len(refs),4)
        self.db.execute('DELETE FROM observed_evidence WHERE id=?',(refs[0]['evidenceId'],))
        self.assertEqual(proposals.selection(self.db,row,case),([], 'website_assessment_scope_unavailable'))

    def test_ordinary_anonymous_face_keeps_exact_manual_identity_and_original_hold_age(self):
        from rockingest_guide_observer import anonymous_face
        first,second=map(lambda n:str(UUID(int=n)),(43,44))
        a={**entry(HOLD1,'physical_rock_unresolved'),'sourceSubjectId':first}
        b={**entry('2'*64,'physical_rock_unresolved'),'sourceSubjectId':second}
        self.store('A',page('A',A,[a,b]),now=51)
        key=protocol.digest('exact face study')
        item={'kind':website_assessment.KIND,'key':key,'field':anonymous_face.FIELD,
              'targeted':True,'questionKey':protocol.digest('exact question'),'place':'Spur',
              'name':'Moon','number':'4','slot':2,'sourceSubjectId':first,
              'sharedReviewScope':{'key':protocol.digest('source roster'),'subjectIds':[first,second]},
              'evidence':[signed(['face packet',r],r) for r in
                          (website_assessment.TEXT,website_assessment.IMAGE,website_assessment.MANIFEST)]}
        self.capture('A',coverage([item]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)
        members=list(self.db.execute('SELECT subject_id,representative,hold_key,first_seen FROM anonymous_face_members ORDER BY subject_id'))
        self.assertEqual([tuple(r) for r in members],[(first,1,HOLD1,51),(second,0,'2'*64,51)])
        row=self.db.execute('SELECT key,first_seen,case_json FROM proposal_targets WHERE key=?',(key,)).fetchone()
        self.assertEqual((row['key'],row['first_seen']),(key,51))
        case=json.loads(row['case_json'])
        refs,reason=proposals.selection(self.db,self.db.execute('SELECT * FROM proposal_targets WHERE key=?',(key,)).fetchone(),case)
        self.assertIsNone(reason)
        manual={**case,'holdCode':'physical_rock_unresolved'}
        self.assertEqual(protocol.proposal_key(case,refs),protocol.proposal_key(manual,refs))
        self.assertEqual(proposals.transport_deferral(observer.FeedError(503,'proposal_anonymous_face_strategy_uncommissioned'),120,30),1020)
        with self.db:
            proposals.choose_targets(self.db,150,'stable',0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM anonymous_face_members').fetchone()[0],2)
        self.assertEqual([tuple(r) for r in self.db.execute('SELECT state,first_seen FROM holds ORDER BY key')],
                         [('open',51),('open',51)])

    def test_retained_anonymous_face_optical_review_keeps_legacy_and_hold_age(self):
        from rockingest_guide_observer import anonymous_face, anonymous_face_optical as optical
        first,second=map(lambda n:str(UUID(int=n)),(43,44))
        self.store('A',page('A',A,[{**entry(HOLD1,'physical_rock_unresolved'),'sourceSubjectId':first},
                                  {**entry('2'*64,'physical_rock_unresolved'),'sourceSubjectId':second}]),now=51)
        key=protocol.digest('retained face study')
        item={'kind':website_assessment.KIND,'key':key,'field':anonymous_face.FIELD,'targeted':True,
              'questionKey':protocol.digest('retained question'),'place':'Spur','name':'Moon','number':'4','slot':2,
              'sourceSubjectId':first,'sharedReviewScope':{'key':protocol.digest('source roster'),'subjectIds':[first,second]},
              'evidence':[signed(['retained face packet',r],r) for r in
                          (website_assessment.TEXT,website_assessment.IMAGE,website_assessment.MANIFEST)]}
        self.capture('A',coverage([item]))
        with self.db:proposals.choose_targets(self.db,120,'stable',0)
        p=self.db.execute('SELECT * FROM proposal_targets WHERE key=?',(key,)).fetchone()
        case=json.loads(p['case_json']);refs,reason=proposals.selection(self.db,p,case)
        self.assertIsNone(reason)
        attempt=str(UUID(int=333))
        original={'key':protocol.proposal_key(case,refs),'status':'website_assessment_observed',
                  'anonymousFaceStrategy':anonymous_face.STRATEGY,'provider':{'attemptId':attempt},
                  'checks':{'ownerDisposition':'refused','ownerRefusal':anonymous_face.REASON,
                            'opticalValidation':'not_performed','scopeSha256':item['questionKey']},
                  'output':{'decision':'propose','views':[]},'evidence':[{'evidenceId':r['evidenceId'],
                    'readSha256':'1'*64,'sourceSha256':'2'*64} for r in refs]}
        with self.db:
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',(original['key'],key,119,observer.packed({**original,'case':case})))
            self.db.execute("UPDATE proposal_targets SET result_key=?,runs=1,last_attempt=119,evidence_state=? WHERE key=?",
                            (original['key'],original['status'],key))
        calls=[]
        class Broker:
            def propose(the,selected,selected_refs,recheck_of=None):
                self.assertEqual((selected,selected_refs,recheck_of),(case,refs,attempt));calls.append(recheck_of)
                return {**original,'anonymousFaceOpticalRecheck':{
                    'policy':optical.POLICY,'jobKey':original['key'],'nativeAttemptId':attempt,
                    'priorReceiptSha256':protocol.digest(original),'outputSha256':protocol.digest(original['output']),
                    'evidenceIdentitySha256':protocol.digest([[r['evidenceId'],r['readSha256'],r['sourceSha256']]
                                                             for r in original['evidence']]),
                    'review':optical.unavailable('test_only_optical_unavailable')}}
        self.assertEqual(proposals.run_one(self.db,Broker(),120,30),'anonymous_face_retained_optical_rechecked')
        self.db.close();self.db=proposals.proposal_db(self.path)
        # No second replay, no ordinary fresh proposal on receipt restart.
        self.assertIsNone(proposals.anonymous_face_recheck_one(self.db,Broker(),1000,30))
        self.assertEqual(calls,[attempt])
        result=self.db.execute('SELECT first_seen,last_attempt,runs FROM proposal_targets WHERE key=?',(key,)).fetchone()
        self.assertEqual(tuple(result),(51,119,1))
        self.assertEqual([tuple(r) for r in self.db.execute('SELECT state,first_seen FROM holds ORDER BY key')],[('open',51),('open',51)])
        events=proposals.export(self.db,0,10)['records']
        self.assertEqual(events[0],{**original,'case':case})
        self.assertIn('anonymousFaceOpticalRecheck',events[1])
        self.assertEqual(proposals.export(self.db,0,10)['sourceRechecks'][0]['state'],'complete')

    def test_grade_conflict_uncommissioned_wait_does_not_consume_ordinary_work_or_lose_hold(self):
        code='printed_panel_grade_discrepancy'
        # The raw hold by itself is not a table-only proposal.
        self.assertEqual(proposals.field_from(code),'websiteGradeConflict')
        raw_hold=entry(HOLD1,code)
        self.store('A',page('A',A,[raw_hold]))
        item={'kind':website_assessment.KIND,'key':protocol.digest('grade packet'),'field':'websiteGradeConflict',
              'targeted':True,'questionKey':protocol.digest('question'),'place':'Spur','name':'Moon','number':'4',
              'slot':2,'evidence':[signed(['grade packet',r],r) for r in (website_assessment.TEXT,website_assessment.IMAGE,website_assessment.MANIFEST)]}
        self.capture('A',coverage([item]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)
        calls=[]
        class Broker:
            def propose(the,case,refs):
                calls.append(case['field'])
                if len(calls)==1:
                    raise observer.FeedError(503,'proposal_grade_conflict_strategy_uncommissioned')
                return {'key':protocol.proposal_key(case,refs),'status':'website_assessment_observed',
                        'provider':None,'checks':{'ownerDisposition':'refused'}}
        for tick in range(120,125):
            proposals.run_one(self.db,Broker(),tick,30)
        self.assertEqual(calls,['websiteGradeConflict'])
        row=self.db.execute("SELECT first_seen,runs,next_at FROM proposal_targets WHERE json_extract(case_json,'$.sourceLocation.captureItemKey') IS NOT NULL").fetchone()
        self.assertEqual(tuple(row)[:2],(120,0))
        proposals.run_one(self.db,Broker(),row['next_at'],30)
        self.assertEqual(calls,['websiteGradeConflict','websiteGradeConflict'])
        self.assertEqual(self.db.execute('SELECT state,first_seen FROM holds WHERE key=?',(HOLD1,)).fetchone()['state'],'open')

    def test_website_rejection_and_changed_source_do_not_close_or_starve_other_holds(self):
        requested = {
            'websitePhysicalRock':'website_assessment_invalid_reading',
            'websiteLocation':'evidence_changed_before_audit',
            'websiteGuideMapImage':'website_assessment_observed'}
        first = {**entry(HOLD1,'physical_rock_unresolved'),'evidence':[]}
        second = {**entry('2'*64,'pending_work:location'),'evidence':[]}
        self.store('A',page('A',A,[first,second]),now=91)
        holds = [tuple(row) for row in self.db.execute('SELECT key,first_seen,state FROM holds ORDER BY key')]
        evidence = []
        for field in requested:
            evidence.append({'kind':website_assessment.KIND,'key':protocol.digest(field),'field':field,
                             'targeted':True,'questionKey':protocol.digest([field,'question']),'place':'Spur',
                             'name':'Moon','number':'4','evidence':[signed(field,website_assessment.MANIFEST)]})
        self.capture('A',coverage(evidence))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)

        calls = []

        class Broker:
            def propose(the,selected,refs):
                field = selected['field']
                calls.append(field)
                self.assertEqual(len(refs),1)
                self.assertEqual(refs[0]['itemKey'],selected['sourceLocation']['captureItemKey'])
                status = requested[field]
                checks = {'ownerDisposition':'refused','retryable':False}
                if field=='websitePhysicalRock':
                    checks['rejection'] = {'reason':'evidence_id_outside_scope','attemptId':str(UUID(int=20))}
                return {'key':protocol.proposal_key(selected,refs),'status':status,'provider':None,
                        'output':None if field!='websiteGuideMapImage' else {'observations':[]},'checks':checks}

        for now in range(120,128):
            proposals.run_one(self.db,Broker(),now,30)
        self.assertCountEqual(calls,requested.keys())
        records={r['case']['field']:r for r in proposals.export(self.db,0,10)['records']}
        self.assertEqual({field:record['status'] for field,record in records.items()},requested)
        self.assertEqual(records['websitePhysicalRock']['checks']['rejection']['reason'],'evidence_id_outside_scope')
        self.assertNotIn('rejection',records['websiteLocation']['checks'])
        self.assertIsNotNone(records['websiteGuideMapImage']['output'])
        self.assertEqual([tuple(row) for row in self.db.execute('SELECT key,first_seen,state FROM holds ORDER BY key')],holds)
        self.assertTrue(all(age==91 and state=='open' for _,age,state in holds))

    def test_commissioned_physical_strategy_reopens_one_legacy_attempt_and_keeps_hold_age(self):
        from rockingest_guide_observer import physical_rock

        held = {**entry(HOLD1,'physical_rock_unresolved'),'evidence':[]}
        self.store('A',page('A',A,[held]),now=91)
        item = {'kind':website_assessment.KIND,'key':'a'*64,'field':physical_rock.FIELD,'targeted':True,
                'questionKey':'b'*64,'place':'Spur','name':'Moon','number':'4','slot':2,'panelId':'4'*64,
                'evidence':[signed('sealed-sheet','website-assessment-image'),signed('seal','website-assessment-manifest')]}
        self.capture('A',coverage([item]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)
        row = self.db.execute("""SELECT p.* FROM proposal_targets p WHERE json_extract(p.case_json,'$.field')=?""",
                              (physical_rock.FIELD,)).fetchone()
        case=json.loads(row['case_json'])
        refs,reason=proposals.selection(self.db,row,case)
        self.assertIsNone(reason)
        attempt = str(UUID(int=20))
        old_key=protocol.proposal_key(case,refs,legacy_physical=True)
        old={'key':old_key,'status':'website_assessment_invalid_reading','provider':{
            'attemptId':attempt,'nativeResponseSha256':'1'*64},'inputSha256':'2'*64}
        with self.db:
            self.db.execute('INSERT INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                            (old_key,row['key'],112,observer.packed({**old,'case':case})))
            self.db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                            (old_key,old['status'],row['key']))
        paid=[]
        commissioned=False
        requests=[]

        class Broker:
            def propose(the,selected,evidence,physical_upgrade_of=None):
                requests.append(physical_upgrade_of)
                self.assertEqual((selected,evidence,physical_upgrade_of),(case,refs,attempt))
                if not commissioned:
                    raise observer.FeedError(503,'proposal_physical_strategy_uncommissioned')
                paid.append(attempt)
                return {'key':protocol.proposal_key(case,refs),'status':'website_assessment_observed','provider':None,
                        'physicalStrategy':physical_rock.STRATEGY,'physicalUpgrade':{
                            'previousJobKey':old_key,'previousAttemptId':attempt,'previousReceiptSha256':protocol.digest(old)}}

        self.assertEqual(proposals.run_one(self.db,Broker(),120,30),'visual_source_evidence_not_retained')
        self.assertEqual(requests,[attempt])
        self.assertEqual(paid,[])
        self.assertIsNone(proposals.run_one(self.db,Broker(),121,30))
        commissioned=True
        self.assertEqual(proposals.run_one(self.db,Broker(),180,30),'website_assessment_observed')
        self.assertIsNone(proposals.run_one(self.db,Broker(),410,30))
        self.assertEqual(requests,[attempt,attempt])
        self.assertEqual(paid,[attempt])
        self.assertEqual(tuple(self.db.execute('SELECT first_seen,state FROM holds WHERE key=?',(HOLD1,)).fetchone()),(91,'open'))
        self.assertEqual([r['status'] for r in proposals.export(self.db,0,10)['records']],
                         ['website_assessment_invalid_reading','website_assessment_observed'])

    def test_blinds_the_requested_answer_keeps_literal_source_and_box_is_partial(self):
        case={'field':'name','place':'Spur','name':'Inferred wrong name','number':'4'}
        selected=[{'evidenceId':'f'*64,'kind':'tableRow','parts':[
            {'key':'column:3','label':'Route Name','text':'True name'}]}]
        self.assertNotIn('Inferred wrong name',json.dumps(protocol.prompt_context(case,selected)))
        self.assertIn('True name',json.dumps(protocol.prompt_context(case,selected)))
        visual = {'evidenceId':'f'*64,'itemKey':'e'*64,'kind':'image','parts':[],'attributes':{},'readSha256':'a'*64,
                  'sourceSha256':'b'*64,'representation':'source-preview','readFrame':{'width':1280,'height':949}}
        physical = {**case,'field':'physicalRock'}
        self.assertNotIn('Spur',json.dumps(protocol.prompt_context(physical,[visual])))
        response = protocol.check(physical,{'decision':'propose','value':'Claim','reason':'Photo box',
              'citations':[{'evidenceId':'f'*64,'quote':None,'box':[.1,.2,.3,.4]}]},[visual])
        self.assertEqual(response['status'],'partial_requires_independent_review')
        self.assertTrue(response['linePending'])

    def test_selects_independent_fields_and_genuine_visual_questions_with_exact_placements(self):
        self.store('A',page('A',A,[]))
        row=capture_row('source-a','7')
        row['accounting']=[{'key':protocol.digest(field),'field':field,'status':'read','column':column,
                            'label':label,'reason':'exact_current_cell_reading'}
                           for column,(field,label) in enumerate(
                               (('name','Route Name'),('grade','Grade'),('type','Type'),('style','Style')),2)]
        photo={'kind':'gallery','key':'c'*64,'slot':2,'evidence':[signed('gallery','capture-block'),
                        signed('preview','source-preview',originalSha256='b'*64)]}
        photo['accounting']=[
            {'key':protocol.digest(field),'field':field,'status':state,'slot':2,
             'reason':'read_or_open','printedLabel':'8' if field=='printedKey' else None,
             **({'box':[43,100,95,115],'panelId':'left'} if field in ('printedKey','panel') else {})}
            for field,state in (('printedKey','parked'),('attachment','read'),('panel','parked'),
                                ('photoCaption','coverage_hold'))]
        pdf={'kind':'pdfPage','key':'d'*64,'locator':{'page':6},'evidence':[signed('pdf','page-text'),signed('pic','page-image')],
             'accounting':[{'key':'e'*64,'field':'pageLiteral','status':'read','reason':'literal_read',
                            'line':14,'byteSpan':[90,97]}]}
        foreign=capture_row('other-exact-display','7')
        self.capture('A',coverage([row,photo,pdf,foreign]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        targets = {json.loads(r['case_json'])['field']:r for r in self.db.execute('SELECT * FROM proposal_targets')}
        self.assertTrue({'printedKey','panel','photoCaption'}<=set(targets))
        self.assertEqual(sum(r['kind']=='sample' for r in targets.values()),1)
        planner=proposals.export(self.db,0,20)['proposalAdmission']
        self.assertEqual({r['case']['field'] for r in planner['placements']},
                         {'name','grade','type','style','printedKey','attachment','panel','photoCaption','pageLiteral'})
        self.assertEqual(planner['byState']['sample_not_selected'],5)
        for field,target in targets.items():
            case=json.loads(target['case_json'])
            key = row['key'] if field in ('name','grade','type','style') else pdf['key'] if field=='pageLiteral' else photo['key']
            refs,reason=proposals.selection(self.db,target,case)
            self.assertIsNone(reason)
            self.assertEqual({r['itemKey'] for r in refs},{key})
            protocol.request({'contract':protocol.CONTRACT,'case':case,'evidence':refs})
        key=json.loads(targets['printedKey']['case_json'])
        self.assertEqual((key['number'],key['slot'],key['sourceLocation']['box']),('8',2,[43,100,95,115]))
        context=protocol.prompt_context(key,[])
        self.assertNotIn('number',context['subject'])
        self.assertNotIn('printedLabel',context['sourceLocation'])
        self.assertNotIn('captureItemKey',context['sourceLocation'])
        self.assertEqual(len(proposals.export(self.db,0,10)['captureAccounting']),9)

    def test_incomplete_capture_refresh_leaves_observed_accounting_in_place(self):
        self.store('A',page('A',A,[]))
        first=capture_row('a','1')
        second=capture_row('b','2')
        self.capture('A',coverage([first,second]))
        changed={**first,'status':'rechecked'}
        page_one={**coverage([changed]),'snapshot':'1'*64,'nextOffset':1,'total':2}
        self.capture('A',page_one)
        def completed():
            scan=self.db.execute('SELECT * FROM capture_scans WHERE section=?',('A',)).fetchone()
            return {r['key']:r['status'] for r in proposals.capture_rows(self.db,scan,('tableRow',))}
        self.assertEqual(completed(),{first['key']:'captured',second['key']:'captured'})
        self.db.close()
        self.db = proposals.proposal_db(self.path)
        self.capture('A',{**coverage([second]),'snapshot':'1'*64,'total':2})
        self.assertEqual(completed(),{first['key']:'rechecked',second['key']:'captured'})

    def test_pdf_literal_requires_exact_signed_capture_item_line_and_own_byte_span(self):
        raw='Atenção\r\n  Rota livre\nOther'.encode()
        cell={'captureItemKey':'e'*64,'line':2,'byteSpan':[len('Atenção\r\n'.encode()),len('Atenção\r\n  Rota livre'.encode())]}
        parts=protocol.pdf_literal_part(raw,cell)
        self.assertEqual(parts[0]['text'],'Rota livre')
        self.assertFalse(protocol.pdf_literal_part(raw,{**cell,'line':1}))
        case={'field':'pageLiteral','sourceLocation':cell}
        read = {'kind':'pdfText','parts':parts,'attributes':{},'evidenceId':'f'*64,'itemKey':'e'*64,'readSha256':'a'*64,
                'sourceSha256':'b'*64,'representation':'page-text'}
        response={'decision':'propose','value':'Rota livre','reason':'Literal page text.',
                  'citations':[{'evidenceId':'f'*64,'quote':'Rota livre','box':None}]}
        proof = protocol.check(case,response,[read])
        self.assertEqual(proof['status'],'literal_supported')
        self.assertEqual(proof['citations'][0]['byteSpan'],[cell['byteSpan'][0]+2,cell['byteSpan'][1]])
        self.assertEqual(protocol.check(case,response,[{**read,'itemKey':'9'*64}])['status'],'failed_deterministic_check')

    def test_normal_cli_export_opens_the_saved_snapshot_read_only(self):
        before=self.path.stat().st_mtime_ns
        result=subprocess.run([sys.executable,'-B','-m','rockingest_guide_observer.proposals','--state',str(self.path),
                               '--export','--limit','5'],text=True,capture_output=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['records'],[])
        self.assertEqual(self.path.stat().st_mtime_ns,before)

    def test_invalid_structured_attempt_is_exported_and_retried_across_restart(self):
        from uuid import UUID
        self.store('A',page('A',A,[entry(HOLD1,'grade_unresolved')]))
        self.capture('A',coverage([capture_row('a','7')]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',0)
        attempts=[]
        predecessor=str(UUID(int=81))
        class Broker:
            def propose(the,case,refs,retry_of=None):
                key=protocol.proposal_key(case,refs)
                attempts.append(retry_of)
                if retry_of is None:
                    return {'key':key,'status':'provider_structured_output_invalid','checks':{'retryable':True,
                            'validationReason':'proposal_citation_needs_exactly_one_location'},
                            'provider':{'attemptId':predecessor}}
                return {'key':key,'status':'literal_supported','checks':{},'provider':{'attemptId':str(UUID(int=82))}}
        proposals.run_one(self.db,Broker(),120,30)
        self.assertIsNone(self.db.execute('SELECT result_key FROM proposal_targets').fetchone()[0])
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        proposals.run_one(self.db,Broker(),181,30)
        proposals.run_one(self.db,Broker(),242,30)
        self.assertEqual(attempts,[None,predecessor])
        self.assertEqual([r['status'] for r in proposals.export(self.db,0,10)['records']],
                         ['provider_structured_output_invalid','literal_supported'])

    def test_typed_caption_and_documentary_targets_are_independently_addressable_in_cli_export(self):
        self.store('A',page('A',A,[]))
        # Two caption numbers use the same picture and distinct literal rows.
        first={'kind':'gallery','key':'a'*64,'slot':2,'caption':'1 One\n2 Two','locator':{'language':'pt'},
               'originalSha256':'f'*64,
               'evidence':[signed('numbered','capture-block'),signed('marked','source-preview',slot=2,originalSha256='f'*64)],
               'accounting':[{'key':protocol.digest([field,number]),'field':field,'status':'coverage_hold',
                              'reason':'source_reading_unchecked','subject':{'number':str(number)},'line':number,'slot':2}
                             for field in ('captionName','photoMembership') for number in (1,2)]}
        photo={'kind':'gallery','key':'b'*64,'slot':3,'caption':'Ana climbing Far Ridge.',
               'evidence':[signed('documentary','capture-block')],
               'accounting':[{'key':'c'*64,'status':'coverage_hold','field':'documentaryAttribution',
                              'reason':'not_attributed','slot':3}]}
        named=capture_row('supported','9',place='Crag',name='Far Ridge')
        foreign=capture_row('foreign','9',place='Crag',name='Elsewhere')
        self.capture('A',coverage([first,photo,named,foreign]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        cases=[json.loads(r['case_json']) for r in self.db.execute('SELECT case_json FROM proposal_targets')]
        self.assertEqual(len(cases),5)
        class Broker:
            def propose(the,case,refs):
                keys={r['itemKey'] for r in refs}
                if case['field']=='documentaryAttribution':
                    self.assertEqual(keys,{photo['key'],named['key']})
                else:
                    self.assertEqual(keys,{first['key']})
                return {'key':protocol.proposal_key(case,refs),'status':'partial_requires_independent_review','provider':None}
        for tick in range(120,126):
            proposals.run_one(self.db,Broker(),tick,30)
        exported=subprocess.run([sys.executable,'-B','-m','rockingest_guide_observer.proposals','--state',str(self.path),
                                 '--export'],text=True,capture_output=True,timeout=5,check=True)
        results=json.loads(exported.stdout)['records']
        self.assertEqual(len(results),5)
        self.assertEqual({(r['case']['field'],r['case']['number']) for r in results},
                         {('captionName','1'),('captionName','2'),('photoMembership','1'),('photoMembership','2'),
                          ('documentaryAttribution',None)})

    def test_ordinary_line_case_exports_ordered_geometry_and_its_exact_frame(self):
        self.store('A',page('A',A,[]))
        key,source='a'*64,'b'*64
        display=signed('display','source-preview',slot=3,originalSha256=source)
        caption=signed('caption','capture-block')
        first={'kind':'gallery','key':key,'slot':3,'originalSha256':source,
               'evidence':[display,caption,signed('crop','source-crop',originalSha256=source)],
               'accounting':[{'key':'c'*64,'field':'routeLine','status':'coverage_hold','reason':'path_requires_independent_read',
                              'subject':{'number':'4'},'line':2,'slot':3}]}
        unrelated={'kind':'gallery','key':'d'*64,'slot':3,'originalSha256':'e'*64,'evidence':[signed('foreign','source-preview')]}
        self.capture('A',coverage([first,unrelated]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        class Broker:
            def propose(the,case,refs):
                self.assertEqual(case['field'],'routeLine')
                self.assertEqual(case['number'],'4')
                self.assertEqual(case['sourceLocation']['originalSha256'],source)
                self.assertEqual({r['evidenceId'] for r in refs},{display['id'],caption['id']})
                protocol.request({'contract':protocol.CONTRACT,'case':case,'evidence':refs})
                return {'key':protocol.proposal_key(case,refs),'status':'partial_line_proposed_pending_verification',
                        'output':{'extent':'visible_partial','points':[[.1,.2],[.4,.8]]},
                        'checks':{'linePending':True,'lineEvidence':{'frame':{'originalSha256':source}}}}
        proposals.run_one(self.db,Broker(),120,30)
        raw=subprocess.run([sys.executable,'-B','-m','rockingest_guide_observer.proposals','--state',str(self.path),
                             '--export'],text=True,capture_output=True,timeout=5,check=True)
        proof=json.loads(raw.stdout)['records'][0]
        self.assertEqual(proof['checks']['lineEvidence']['frame']['originalSha256'],source)
        self.assertEqual(proof['output']['points'],[[.1,.2],[.4,.8]])
        self.assertEqual(proof['output']['extent'],'visible_partial')
        self.assertTrue(proof['checks']['linePending'])
        self.assertNotIn('capability',raw.stdout)

    def test_numbered_visual_target_selects_its_own_scope_without_sending_the_caption(self):
        self.store('A',page('A',A,[]))
        key,source='a'*64,'b'*64
        display=signed('full-historical','source-preview',slot=3,originalSha256=source)
        correct=signed('numbered-8','numbered-visual-scope',slot=3,originalSha256=source,accountingKey='c'*64)
        other=signed('numbered-9','numbered-visual-scope',slot=3,originalSha256=source,accountingKey='d'*64)
        sheet={'kind':'gallery','key':key,'slot':3,'originalSha256':source,'evidence':[display,correct,other,signed('caption','capture-block')],
               'accounting':[{'key':'c'*64,'field':'panelHeadingForNumber','status':'parked','reason':'historical_visual_question',
                              'subject':{'number':'8'},'slot':3}]}
        self.capture('A',coverage([sheet]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        row=proposals.fair_target(self.db,120)
        case=json.loads(row['case_json'])
        self.assertEqual((case['number'],case['field']),('8','panelHeadingForNumber'))
        refs,reason=proposals.selection(self.db,row,case)
        self.assertIsNone(reason)
        self.assertEqual({r['evidenceId'] for r in refs},{display['id'],correct['id']})
        protocol.request({'contract':protocol.CONTRACT,'case':case,'evidence':refs})

    def test_normal_runner_upgrades_one_compatible_historical_result_and_keeps_old_attempt(self):
        self.store('A',page('A',A,[]))
        key,source='a'*64,'b'*64
        display=signed('full-historical','source-preview',slot=3,originalSha256=source)
        correct=signed('numbered-8','numbered-visual-scope',slot=3,originalSha256=source,accountingKey='c'*64)
        sheet={'kind':'gallery','key':key,'slot':3,'originalSha256':source,'evidence':[display,correct],
               'accounting':[{'key':'c'*64,'field':'panelHeadingForNumber','status':'parked','reason':'historical_visual_question',
                              'subject':{'number':'8'},'slot':3}]}
        self.capture('A',coverage([sheet]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        row=proposals.fair_target(self.db,120)
        case=json.loads(row['case_json'])
        refs,reason=proposals.selection(self.db,row,case)
        self.assertIsNone(reason)
        legacy=protocol.proposal_key(case,refs,legacy_historical=True)
        attempt=str(UUID(int=92))
        prior={'key':legacy,'status':'provider_structured_output_invalid','output':None,
               'checks':{'validationReason':historical_native.LEGACY_ERROR,'retryable':True},
               'provider':{'attemptId':attempt,'nativeResponseSha256':'2'*64}}
        legacy_record=observer.packed({**prior,'case':case})
        with self.db:
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',(legacy,row['key'],121,legacy_record))
            self.db.execute("""UPDATE proposal_targets SET result_key=?,evidence_state='provider_structured_output_invalid',
                               runs=1,last_attempt=121 WHERE key=?""",(legacy,row['key']))
        calls=[]
        latest=protocol.proposal_key(case,refs)
        class TestBroker:
            def propose(the,selected,selected_refs,*,retry_of):
                self.assertEqual((selected,selected_refs,retry_of),(case,refs,attempt))
                calls.append(retry_of)
                if len(calls)==1:
                    raise observer.FeedError(503,'proposal_historical_canary_unavailable')
                if len(calls)==2:
                    raise SystemExit(137)
                return {'key':latest,'status':'partial_requires_independent_review',
                        'historicalStrategy':historical_native.CONTRACT,'checks':{'linePending':True},
                        'historicalUpgrade':{'previousJobKey':legacy,'previousAttemptId':attempt,
                                             'previousReceiptSha256':protocol.digest(prior)}}
        adapter=TestBroker()
        self.assertEqual(proposals.run_one(self.db,adapter,121,30),'proposal_historical_canary_unavailable')
        self.assertEqual(self.db.execute('SELECT result_key FROM proposal_targets').fetchone()[0],legacy)
        self.assertIsNone(proposals.run_one(self.db,adapter,160,30))
        with self.assertRaises(SystemExit):
            proposals.run_one(self.db,adapter,181,30)
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        self.assertIsNone(proposals.run_one(self.db,adapter,300,30))
        self.assertEqual(proposals.run_one(self.db,adapter,301,30),'partial_requires_independent_review')
        self.assertIsNone(proposals.run_one(self.db,adapter,700,30))
        self.assertEqual(calls,[attempt]*3)
        data=proposals.export(self.db,0,20)
        self.assertEqual(data['records'][0],json.loads(legacy_record))
        self.assertEqual(data['records'][1]['historicalUpgrade']['previousAttemptId'],attempt)
        self.assertEqual(data['sourceRechecks'][0]['state'],'upgraded')
        state=self.db.execute('SELECT result_key,first_seen,runs FROM proposal_targets').fetchone()
        self.assertEqual(tuple(state),(latest,120,1))

    def gallery_question(self,key,language,*,slot=7,caption='8 Cedar 6a',original='a'*64,field='captionName',
                         status='read',number='8',line=1):
        preview=signed('preview-'+key,'source-preview',originalSha256=original,slot=slot,
                       representation={'frame':'full-original','maximumEdge':1280})
        return {'key':protocol.digest(key),'kind':'gallery','originalSha256':original,'slot':slot,'caption':caption,
                'status':'captured','locator':{'language':language},'slug':'source-gallery','binding':['publisher'],
                'accounting':[{'key':protocol.digest(['source',key,field,number,line]),'field':field,'status':status,
                               'reason':'source_current_control','subject':{'number':number},'line':line,'slot':slot}],
                'evidence':[signed('caption-'+key,'capture-block'),*([preview] if original else [])]}

    def test_section_sample_budget_and_exact_bilingual_placement_counts(self):
        self.store('A',page('A',A,[]))
        items=[self.gallery_question(f'gallery-{slot}-{lang}',lang,slot=slot)
               for slot in range(1,21) for lang in ('pt','en')]
        self.capture('A',coverage(items))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',4)
        offered=proposals.export(self.db,0,100)['proposalAdmission']
        self.assertEqual(offered['eligibleModelJobs'],4)
        self.assertEqual(offered['identicalObservationReferences'],20)
        self.assertEqual(offered['byState']['sample_not_selected'],16)
        self.assertEqual(len(offered['placements']),40)
        self.assertEqual(self.db.execute("SELECT count(*) FROM proposal_targets WHERE kind='sample'").fetchone()[0],4)
        changed=self.db.total_changes
        with self.db:
            proposals.choose_targets(self.db,190,'stable',4)
        self.assertEqual(self.db.total_changes,changed)

    def test_refills_held_questions_across_unchanged_scans_and_restart(self):
        self.store('A',page('A',A,[]))
        samples=[self.gallery_question(f'sample-{i}','pt',slot=i+1) for i in range(3)]
        holds=[self.gallery_question(f'held-{i}','pt',field='grade',slot=i+10,status='coverage_hold')
               for i in range(9)]
        missing=self.gallery_question('original-missing','en',original=None,field='photoMembership',
                                      status='coverage_hold')
        self.capture('A',coverage([*samples,*holds,missing]))
        lost=holds[0]['key']
        with self.db:
            self.db.execute('DELETE FROM observed_evidence WHERE item_key=?',(lost,))
            proposals.choose_targets(self.db,120,'stable',2)
        calls=[]
        retrying=holds[1]['key']
        class Broker:
            def propose(the,case,refs):
                item=case['sourceLocation']['captureItemKey']
                calls.append(item)
                if item==retrying and calls.count(item)==1:
                    raise observer.FeedError(503,'busy')
                return {'key':protocol.proposal_key(case,refs),'status':'abstained','provider':{'attemptId':'real'}}
        broker=Broker()
        for tick in range(120,400,2):
            if tick==124:
                self.db.close()
                self.db=proposals.proposal_db(self.path)
            with self.db:
                proposals.choose_targets(self.db,tick,'stable',2)
            proposals.run_one(self.db,broker,tick,30)
        self.assertEqual(set(calls)&{item['key'] for item in holds},
                         {item['key'] for item in holds}-{lost})
        self.assertEqual(calls.count(retrying),2)
        self.assertEqual(len(set(calls)&{item['key'] for item in samples}),2)
        report=proposals.export(self.db,0,50)['proposalAdmission']
        self.assertEqual(report['byState'],{'completed':10,'held_without_evidence':2,'sample_not_selected':1})
        self.assertEqual({row['firstSeen'] for row in report['placements']},{120})
        reasons={row['case']['sourceLocation']['captureItemKey']:row for row in report['placements']}
        self.assertEqual(reasons[lost]['currentEvidenceState'],'source_context_unavailable')
        self.assertEqual(reasons[missing['key']]['reason'],'visual_membership_original_not_retained')
        changes=self.db.total_changes
        with self.db:
            proposals.choose_targets(self.db,401,'stable',2)
        self.assertIsNone(proposals.fair_target(self.db,401))
        self.assertEqual(self.db.total_changes,changes)

    def test_scoped_delivery_outbox_retries_same_offer_without_exporting_credential(self):
        self.store('A',page('A',A,[]))
        question={'kind':'pdfPage','key':protocol.digest('markable-page'),'locator':{'page':4},
                  'status':'captured','evidence':[signed('markable-native-text','page-text')],
                  'accounting':[{'key':protocol.digest('markable-paragraph'),'status':'coverage_hold',
                                 'reason':'native_pdf_entry_reading_unchecked','subject':{'place':'P','number':'4'},
                                 'field':'pdfDescription','entryLine':2,'line':3,'endLine':4,'byteSpan':[40,92]}]}
        self.capture('A',coverage([question]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',1)
        class Broker:
            def propose(the,case,refs):
                key=protocol.proposal_key(case,refs)
                attempt='model-attempt'
                offer={**{k:case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field')},
                       'native':{'attemptId':attempt},'jobKey':key,'contract':marked_delivery.CONTRACT}
                return {'key':key,'status':'literal_supported','provider':{'attemptId':attempt},
                        'markedOffer':{'offer':offer,'signature':'d'*64}}
        proposals.run_one(self.db,Broker(),120,30,retain_marked=True)
        self.assertNotIn('d'*64,json.dumps(proposals.export(self.db,0,20)))
        calls=[]
        class Submitter:
            def submit(the,key,body):
                calls.append((key,body))
                if len(calls)==1:
                    raise observer.FeedError(503,'guide_marked_delivery_unavailable')
                return {'offerKey':key,'jobId':str(UUID(int=19)),'state':'queued'}
        client=Submitter()
        marked_delivery.step(self.db,client,121)
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        for now in (122,150,182,300):
            marked_delivery.step(self.db,client,now)
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0],calls[1])
        self.assertEqual(proposals.export(self.db,0,20)['markedDeliveryStates'],[{'count':1,'state':'queued'}])

    def test_scoped_delivery_replays_queued_work_after_restart_and_keeps_owner_receipt(self):
        question={'sourceId':SOURCE,'editionId':EDITION,'editionSha256':ORIGINAL,'inventoryId':A,
                  'section':'A','field':'pdfDescription','targetKey':protocol.digest('marked-target')}
        reading={'key':'a'*64,'provider':{'attemptId':'model-attempt'}}
        signed_offer={'offer':{**{k:v for k,v in question.items() if k!='targetKey'},'contract':marked_delivery.CONTRACT,
                      'jobKey':reading['key'],'native':{'attemptId':'model-attempt'}},'signature':'7'*64}
        with self.db:
            marked_delivery.retain(self.db,signed_offer,question,reading,120)
        calls=[]
        job=str(UUID(int=19))
        receipt={'deliveryId':str(UUID(int=20)),'revisionId':str(UUID(int=21)),
                 'factRevisionId':str(UUID(int=22)),'payloadSha256':'8'*64}
        class Producer:
            def submit(the,key,body):
                calls.append((key,body))
                if len(calls)==1:
                    return {'offerKey':key,'state':'queued','jobId':job}
                if len(calls)==2:
                    # The producer committed to the owner, but this observer
                    # died before it could retain the replay response.
                    raise SystemExit(137)
                if len(calls)==3:
                    return {'offerKey':key,'state':'queued','jobId':job,'jobState':'completed',
                            'jobReason':'guide_marked_owner_acknowledged','receipt':receipt,
                            'ownerPublication':{'state':'pending_human_review','effectiveDescription':'empty',
                                                'currentOwnerRevisionId':receipt['revisionId'],
                                                'pendingRequestId':str(UUID(int=23))}}
                return {'offerKey':key,'state':'queued','jobId':job,'jobState':'completed','receipt':receipt,
                        'ownerPublication':{'state':'replaced','effectiveDescription':'offer_value',
                                            'currentOwnerRevisionId':str(UUID(int=24))},
                        'readerReconciliation':{'state':'agreed','readerRevisionId':str(UUID(int=25))}}
        producer=Producer()
        marked_delivery.step(self.db,producer,120)
        marked_delivery.step(self.db,producer,121)
        self.assertEqual(len(calls),1)
        with self.assertRaises(SystemExit):
            marked_delivery.step(self.db,producer,1000)
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        marked_delivery.step(self.db,producer,1001)
        self.assertEqual(len(calls),2)
        marked_delivery.step(self.db,producer,4000)
        [pending]=proposals.export(self.db,0,20)['markedDelivery']['offers']
        self.assertEqual((pending['state'],pending['ownerPublication']['effectiveDescription']),
                         ('pending_human_review','empty'))
        self.assertEqual(pending['receipt'],receipt)
        self.assertTrue(pending['ownerAcknowledged'])
        marked_delivery.step(self.db,producer,5000)
        marked_delivery.step(self.db,producer,6000)
        self.assertEqual(calls,[calls[0]]*4)
        exported=proposals.export(self.db,0,20)
        [result]=exported['markedDelivery']['offers']
        self.assertEqual((result['state'],result['firstSeen'],result['receipt']),('replaced',120,receipt))
        self.assertEqual(result['readerReconciliation']['state'],'agreed')
        self.assertNotIn(signed_offer['signature'],json.dumps(exported))

    def test_scoped_delivery_reports_blocked_work_and_uses_original_hold_age(self):
        question={'sourceId':SOURCE,'editionId':EDITION,'editionSha256':ORIGINAL,'inventoryId':A,
                  'section':'A','field':'pdfDescription','targetKey':protocol.digest('preexisting-held-target'),'kind':'held'}
        reading={'key':'a'*64,'provider':{'attemptId':'model-attempt'}}
        signed_offer={'offer':{**{k:v for k,v in question.items() if k!='targetKey'},'contract':marked_delivery.CONTRACT,
                      'jobKey':reading['key'],'native':{'attemptId':'model-attempt'}},'signature':'7'*64}
        with self.db:
            proposals.target(self.db,question,90)
            marked_delivery.retain(self.db,signed_offer,question,reading,120)
        calls=[]
        job=str(UUID(int=19))
        value={'state':'queued','jobId':job,'jobState':'blocked','jobReason':'guide_marked_ordinary_assembly_held',
               'ordinaryErrors':['pending_work:line','native_photo_preparation_unverified','https://publisher.test/private'],
               'receipt':{}}
        class Producer:
            def submit(the,key,body):
                calls.append((key,body))
                if len(calls)==1:
                    return {'offerKey':key,'state':'queued','jobId':job,'jobState':'ready'}
                if len(calls)==2:
                    raise observer.FeedError(503,'guide_marked_delivery_unavailable')
                return {'offerKey':key,**value,'privateMaterial':signed_offer}
        producer=Producer()
        marked_delivery.step(self.db,producer,120)
        marked_delivery.step(self.db,producer,180)
        [during]=marked_delivery.export(self.db,200,20,0)['markedDelivery']['offers']
        self.assertEqual((during['state'],during['jobState'],during['lastError']['httpStatus']),('retrying','ready',503))
        marked_delivery.step(self.db,producer,200)
        marked_delivery.step(self.db,producer,300)
        before=self.db.total_changes
        marked_delivery.step(self.db,producer,30_000)
        self.assertEqual(self.db.total_changes,before)
        self.assertEqual(calls,[calls[0]]*3)
        [reported]=marked_delivery.export(self.db,400,20,0)['markedDelivery']['offers']
        self.assertEqual((reported['state'],reported['firstSeen'],reported['holdAgeSeconds']),('blocked',90,310))
        self.assertEqual(reported['ordinaryErrors'],value['ordinaryErrors'][:2])
        self.assertNotIn('receipt',reported)
        snapshot=observer.report(self.db,400,3600)['markedDeliveryAlarm']
        self.assertEqual(snapshot['overdueCount'],0)
        snapshot=observer.report(self.db,4000,3600)['markedDeliveryAlarm']
        self.assertEqual(snapshot['overdueCount'],1)
        self.assertEqual(snapshot['offers'][0]['ordinaryErrors'],reported['ordinaryErrors'])
        self.assertNotIn('publisher.test',json.dumps(snapshot))
        self.assertNotIn(signed_offer['signature'],json.dumps(snapshot))

    def test_legacy_queued_offer_is_reopened_while_preserving_its_hold_identity(self):
        key='1'*64
        target='2'*64
        job=str(UUID(int=25))
        with self.db:
            proposals.target(self.db,{'sourceId':SOURCE,'editionId':EDITION,'section':'A','kind':'held','targetKey':target},45)
            self.db.execute('INSERT INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                            ('3'*64,target,60,'{}'))
            body=observer.packed({'offer':{'jobKey':'3'*64},'signature':'4'*64})
            saved=observer.packed({'offerKey':key,'state':'queued','jobId':job})
            self.db.execute('INSERT INTO marked_offers VALUES(?,?,?,?,?)',(key,body,60,1,saved))
        self.db.close()
        with patch.object(proposals.time,'time',return_value=200_000):
            self.db=proposals.proposal_db(self.path)
        class Producer:
            def submit(the,remote_key,remote_body):
                self.assertEqual((remote_key,remote_body),(key,body))
                return {'offerKey':key,'state':'queued','jobId':job,'jobState':'completed',
                        'jobReason':'guide_marked_owner_already_has_value','receipt':{}}
        marked_delivery.step(self.db,Producer(),200_000)
        [row]=marked_delivery.export(self.db,200_000,20,0)['markedDelivery']['offers']
        self.assertEqual((row['state'],row['firstSeen'],row['offerRetainedAt']),('unchanged',45,60))
        self.assertEqual(self.db.execute('SELECT receipt FROM marked_offers WHERE key=?',(key,)).fetchone()[0],saved)
        self.assertNotIn('receipt',row)

    def test_persisted_empty_assembly_hold_reconciles_exact_offer_and_pending_review(self):
        key='1'*64
        job=str(UUID(int=19))
        target='2'*64
        body=observer.packed({'offer':{'jobKey':'3'*64},'signature':'4'*64})
        blocked={'offerKey':key,'state':'queued','jobId':job,'jobState':'blocked',
                 'jobReason':'guide_marked_ordinary_assembly_held','ordinaryErrors':[]}
        receipt={'deliveryId':str(UUID(int=20)),'revisionId':str(UUID(int=21)),
                 'factRevisionId':str(UUID(int=22)),'receiptId':str(UUID(int=23)),'payloadSha256':'8'*64}
        with self.db:
            proposals.target(self.db,{'sourceId':SOURCE,'editionId':EDITION,'section':'A','kind':'held','targetKey':target},45)
            self.db.execute('INSERT INTO marked_offers VALUES(?,?,?,?,?)',(key,body,60,2,None))
            marked_delivery.start(self.db,key,target,60,blocked,2)
            self.db.execute('UPDATE marked_delivery_checks SET checked_at=110 WHERE key=?',(key,))
        self.db.close()
        start=200_000
        with patch.object(proposals.time,'time',return_value=start):
            self.db=proposals.proposal_db(self.path)
        calls=[]
        class Producer:
            def submit(the,remote_key,remote_body):
                calls.append((remote_key,remote_body))
                if len(calls)==1:
                    raise SystemExit(137)
                if len(calls)==2:
                    return {**blocked,'jobState':'completed','jobReason':'guide_marked_owner_acknowledged','receipt':receipt,
                            'readerReconciliation':{'state':'pending'},
                            'ownerPublication':{'state':'pending_human_review','effectiveDescription':'empty',
                                                'currentOwnerRevisionId':receipt['revisionId'],
                                                'pendingRequestId':str(UUID(int=24))}}
                return {**blocked,'jobState':'completed','jobReason':'guide_marked_owner_acknowledged','receipt':receipt,
                        'readerReconciliation':{'state':'agreed','readerRevisionId':str(UUID(int=25))},
                        'ownerPublication':{'state':'replaced','effectiveDescription':'offer_value',
                                            'currentOwnerRevisionId':str(UUID(int=26))}}
        producer=Producer()
        with self.assertRaises(SystemExit):
            marked_delivery.step(self.db,producer,start)
        self.db.close()
        with patch.object(proposals.time,'time',return_value=start+1):
            self.db=proposals.proposal_db(self.path)
        marked_delivery.step(self.db,producer,start+1)
        self.assertEqual(len(calls),1)
        marked_delivery.step(self.db,producer,start+60)
        [held]=marked_delivery.export(self.db,start+60,20,0)['markedDelivery']['offers']
        self.assertEqual((held['state'],held['ownerPublication']['effectiveDescription'],held['receipt']),
                         ('pending_human_review','empty',receipt))
        self.assertEqual(held['audiencePublication'],'not_observed')
        self.assertEqual((held['firstSeen'],held['offerRetainedAt'],held['checks']),(45,60,4))
        history=held['receiptRecovery']
        self.assertEqual((history['state'],history['previousChecks'],history['previousCheckedAt']),
                         ('receipt_observed',2,110))
        marked_delivery.step(self.db,producer,start+179)
        self.assertEqual(len(calls),2)
        marked_delivery.step(self.db,producer,start+180)
        [effective]=marked_delivery.export(self.db,start+180,20,0)['markedDelivery']['offers']
        self.assertEqual((effective['state'],effective['ownerPublication']['effectiveDescription'],
                          effective['readerReconciliation']['state']),('replaced','offer_value','agreed'))
        self.assertEqual(effective['receipt'],receipt)
        self.assertEqual(effective['receiptRecovery'],history)
        self.assertEqual(effective['audiencePublication'],'not_observed')
        self.assertEqual(effective['firstSeen'],45)
        self.assertIsNone(effective['nextCheckAt'])
        self.assertEqual(calls,[(key,body)]*3)

    def test_empty_assembly_hold_gets_one_bounded_recovery_and_other_blocks_stay_terminal(self):
        key='1'*64
        job=str(UUID(int=19))
        blocked={'state':'queued','jobId':job,'jobState':'blocked',
                 'jobReason':'guide_marked_ordinary_assembly_held','ordinaryErrors':[]}
        with self.db:
            self.db.execute('INSERT INTO marked_offers VALUES(?,?,?,?,?)',(key,'{}',60,0,None))
            marked_delivery.start(self.db,key,None,60,None)
            for other,change in (('2'*64,{'ordinaryErrors':['pending_work:line']}),
                                 ('3'*64,{'additionalOrdinaryErrors':1}),
                                 ('4'*64,{'retryBudgetExhausted':True}),
                                 ('5'*64,{'jobReason':'guide_marked_owner_value_conflict'})):
                self.db.execute('INSERT INTO marked_offers VALUES(?,?,?,?,?)',(other,'{}',60,1,None))
                marked_delivery.start(self.db,other,None,60,{'offerKey':other,**blocked,**change},1)
        calls=[]
        class Producer:
            def submit(the,remote_key,body):
                self.assertEqual(remote_key,key)
                calls.append(remote_key)
                if len(calls)==2:
                    raise observer.FeedError(503,'guide_marked_delivery_unavailable')
                return {'offerKey':key,**blocked}
        producer=Producer()
        marked_delivery.resume_legacy(self.db,60)
        marked_delivery.step(self.db,producer,60)
        for now in (119,120,121,180,300,540,960,90_000):
            marked_delivery.step(self.db,producer,now)
        self.assertEqual(len(calls),1+marked_delivery.RECEIPT_RECOVERY_CHECKS)
        self.db.close()
        with patch.object(proposals.time,'time',return_value=200_000):
            self.db=proposals.proposal_db(self.path)
        before=self.db.total_changes
        marked_delivery.step(self.db,producer,200_000)
        self.assertEqual(self.db.total_changes,before)
        offers=marked_delivery.export(self.db,200_000,20,0)['markedDelivery']['offers']
        recovered=next(row for row in offers if row['offerKey']==key)
        self.assertEqual((recovered['state'],recovered['receiptRecovery']['state'],recovered['nextCheckAt']),
                         ('blocked','exhausted',None))
        self.assertEqual(recovered['lastError']['reason'],'guide_marked_receipt_recovery_exhausted')
        self.assertTrue(all('receiptRecovery' not in row for row in offers if row is not recovered))

    def test_missing_owner_proof_and_accepted_job_rebinding_stay_unconfirmed(self):
        key='1'*64
        job=str(UUID(int=31))
        previous={'offerKey':key,'state':'queued','jobId':job}
        complete={**previous,'jobState':'completed','jobReason':'guide_marked_owner_acknowledged'}
        self.assertEqual(marked_delivery.interpret(key,complete,previous)['state'],'status_unconfirmed')
        with self.assertRaisesRegex(observer.FeedError,'guide_marked_producer_receipt_invalid'):
            marked_delivery.interpret(key,{**complete,'receipt':{'payloadSha256':'5'*64}},previous)
        with self.assertRaisesRegex(observer.FeedError,'guide_marked_producer_receipt_invalid'):
            marked_delivery.interpret(key,{**complete,'jobId':str(UUID(int=32))},previous)
        with self.db:
            self.db.execute('INSERT INTO marked_offers(key,body,next_at) VALUES(?,?,?)',(key,'{}',120))
            marked_delivery.start(self.db,key,None,120,previous)
        marker=type('UnusedProducer',(),{'submit':lambda *_:self.fail('past deadline network call')})()
        marked_delivery.step(self.db,marker,120+marked_delivery.STATUS_WINDOW)
        [row]=marked_delivery.export(self.db,200_000,20,0)['markedDelivery']['offers']
        self.assertEqual((row['state'],row['jobId']),('status_unconfirmed',job))
        self.assertEqual(row['lastError']['reason'],'guide_marked_status_budget_exhausted')

    def test_receipt_alone_never_confirms_publication_and_malformed_replay_cannot_replace_it(self):
        key='1'*64
        job=str(UUID(int=31))
        receipt={'deliveryId':str(UUID(int=32)),'revisionId':str(UUID(int=33)),
                 'factRevisionId':str(UUID(int=34)),'receiptId':str(UUID(int=35)),'payloadSha256':'8'*64}
        payload={'offerKey':key,'state':'queued','jobId':job,'jobState':'completed','receipt':receipt}
        result=marked_delivery.interpret(key,payload,{})
        self.assertEqual((result['state'],result['ownerPublication']['effectiveDescription']),
                         ('owner_acknowledged','unconfirmed'))
        with self.assertRaisesRegex(observer.FeedError,'guide_marked_producer_receipt_invalid'):
            marked_delivery.interpret(key,{**payload,'ownerPublication':{'state':'displayed_marked',
                                                                         'effectiveDescription':'empty'}},result)
        with self.assertRaisesRegex(observer.FeedError,'guide_marked_producer_receipt_invalid'):
            marked_delivery.interpret(key,{**payload,'receipt':{**receipt,'payloadSha256':'7'*64}},result)

    def test_dedup_never_crosses_translations_originals_slot_or_number_row_scope(self):
        self.store('A',page('A',A,[]))
        data=[self.gallery_question('base','pt',status='coverage_hold'),
              self.gallery_question('twin','en',status='parked'),
              self.gallery_question('translated','en',caption='8 Red Cedar 6a',status='parked'),
              self.gallery_question('other-original','en',original='b'*64,status='parked'),
              self.gallery_question('other-slot','en',slot=9,status='parked'),
              self.gallery_question('other-question','en',field='photoMembership',status='parked'),
              self.gallery_question('other-row','en',caption='8 Cedar 6a\n9 Oak 6b',line=2,number='9',status='parked')]
        self.capture('A',coverage(data))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',4)
        offered=proposals.export(self.db,0,100)['proposalAdmission']
        self.assertEqual(offered['identicalObservationReferences'],1)
        self.assertEqual(offered['eligibleModelJobs'],6)
        self.assertEqual(len(offered['placements']),7)
        # One repeated language in a matching group is not conflated arbitrarily.
        dupe=self.gallery_question('repeated-english-placement','en',status='parked')
        self.capture('A',{**coverage([*data,dupe]),'snapshot':'2'*64})
        with self.db:
            proposals.choose_targets(self.db,140,'stable',4)
        offered=proposals.export(self.db,0,100)['proposalAdmission']
        self.assertEqual(offered['identicalObservationReferences'],0)
        self.assertEqual(offered['eligibleModelJobs'],8)

    def test_missing_original_and_placeholder_remain_visible_without_native_calls(self):
        self.store('A',page('A',A,[]))
        rows=[self.gallery_question('visual','en',original=None,field='photoMembership',status='coverage_hold'),
              self.gallery_question('placeholder','en',caption='8\t?\t?',original=None,status='coverage_hold'),
              self.gallery_question('caption','en',original=None,status='coverage_hold'),
              self.gallery_question('repeated','en',caption='8 Cedar 6a\n8 Blue Cedar 7c',status='coverage_hold')]
        self.capture('A',coverage(rows))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',4)
        proposed=[]
        class Broker:
            def propose(the,case,refs):
                proposed.append(case['sourceLocation']['captureItemKey'])
                return {'key':protocol.proposal_key(case,refs),'status':'abstained','provider':None}
        for tick in range(120,125):
            proposals.run_one(self.db,Broker(),tick,30)
        self.assertEqual(proposed,[rows[2]['key']])
        exported=proposals.export(self.db,0,20)['proposalAdmission']
        self.assertEqual(exported['heldWithoutEvidence'],3)
        self.assertTrue({'visual_membership_original_not_retained','numbered_caption_row_ambiguous',
                         'caption_name_printed_placeholder'}<={p['reason'] for p in exported['placements']})
        self.assertEqual(len({p['firstSeen'] for p in exported['placements']}),1)

    def test_prior_receipt_reconstruction_on_restart_preserves_both_ages_and_native_history(self):
        self.store('A',page('A',A,[]))
        first=self.gallery_question('first','pt')
        second=self.gallery_question('second','en')
        self.capture('A',coverage([first]))
        with self.db:
            proposals.choose_targets(self.db,120,'previous seed',4)
        called=[]
        class Broker:
            def propose(the,case,refs):
                called.append(case['sourceLocation']['captureItemKey'])
                return {'key':protocol.proposal_key(case,refs),'status':'literal_supported','provider':{'attemptId':'fixed'},
                        'evidence':[{'itemKey':ref['itemKey'],'evidenceId':ref['evidenceId'],'readSha256':'a'*64,
                                     'sourceSha256':'a'*64,'representation':next(x['kind'] for x in first['evidence']
                                                                               if x['id']==ref['evidenceId'])}
                                    for ref in refs]}
        proposals.run_one(self.db,Broker(),120,30)
        previous=self.db.execute('SELECT * FROM proposal_results').fetchone()
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        self.capture('A',{**coverage([first,second]),'snapshot':'d'*64})
        with self.db:
            proposals.choose_targets(self.db,160,'current seed',4)
        proposals.run_one(self.db,Broker(),160,30)
        self.assertEqual(called,[first['key']])
        self.assertEqual(dict(self.db.execute('SELECT * FROM proposal_results').fetchone()),dict(previous))
        state=proposals.export(self.db,0,20)['proposalAdmission']
        placements=sorted(state['placements'],key=lambda p:p['firstSeen'])
        self.assertEqual([p['firstSeen'] for p in placements],[120,160])
        self.assertEqual({p['referenceResultKey'] for p in placements},{previous['key']})

    def test_staged_preview_that_cannot_reopen_never_calls_native_then_resumes(self):
        self.store('A',page('A',A,[]))
        item=self.gallery_question('resume','pt',field='photoMembership',status='parked')
        self.capture('A',coverage([item]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',4)
        posted=[]
        class Broker:
            missing=True
            def propose(the,case,refs):
                key=protocol.proposal_key(case,refs)
                if the.missing:
                    return {'key':key,'status':'visual_membership_original_unavailable','provider':None}
                posted.append(case['field'])
                return {'key':key,'status':'abstained','provider':None}
        broker=Broker()
        proposals.run_one(self.db,broker,120,30)
        self.assertEqual(posted,[])
        self.assertEqual(self.db.execute('SELECT runs FROM proposal_targets').fetchone()[0],0)
        self.assertEqual(proposals.export(self.db,0,20)['proposalAdmission']['heldWithoutEvidence'],1)
        broker.missing=False
        proposals.run_one(self.db,broker,181,30)
        self.assertEqual(posted,['photoMembership'])

    def test_unchanged_capture_poll_does_not_write_sqlite(self):
        self.store('A',page('A',A,[]))
        row=self.gallery_question('warm','en')
        capture=coverage([row])
        self.capture('A',capture)
        with self.db:
            self.db.execute("UPDATE sections SET status='retired' WHERE section='B'")
        class Feed:
            requests=0
            def page(the,*_):
                the.requests+=1
                return capture
        feed,warm=Feed(),{}
        changes=self.db.total_changes
        proposals.scan_step(self.db,feed,140,30,warm)
        proposals.scan_step(self.db,feed,141,30,warm)
        proposals.scan_step(self.db,feed,170,30,warm)
        self.assertEqual(feed.requests,2)
        self.assertEqual(self.db.total_changes,changes)

    def test_upgrade_fences_legacy_pending_outside_the_budget_without_deleting_them(self):
        self.store('A',page('A',A,[]))
        items=[self.gallery_question(str(i),'en',slot=i+1) for i in range(10)]
        self.capture('A',coverage(items))
        with self.db:
            for i,item in enumerate(items):
                reading=item['accounting'][0]
                key=protocol.digest(['capture-reading-case-v1',SOURCE,EDITION,'A',reading['key'],'sample','stable'])
                old=proposals.candidate({'editionSha256':ORIGINAL,'number':'8','source':{'slot':i+1}},
                        SOURCE,EDITION,'A',kind='sample',field='captionName',key=key,inventory=A)
                old['sourceLocation']={'captureItemKey':item['key'],'accountingKey':reading['key'],'line':1,'language':'en'}
                proposals.target(self.db,old,50+i)
        self.assertIsNone(proposals.fair_target(self.db,115))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',2)
        interests=proposals.export(self.db,0,20)['proposalAdmission']
        self.assertEqual(interests['eligibleModelJobs'],2)
        self.assertEqual(interests['byState']['sample_not_selected'],8)
        self.assertEqual(self.db.execute("SELECT count(*) FROM proposal_targets").fetchone()[0],10)
        self.assertEqual(sorted(p['firstSeen'] for p in interests['placements']),list(range(50,60)))

    def test_old_empty_wrapped_caption_receipt_can_reopen_without_losing_history(self):
        self.store('A',page('A',A,[]))
        item=self.gallery_question('old-wrap','en',caption='8 Cedar (41 m)\n12/08/1999\t\n6b+, 6c',status='parked')
        self.capture('A',coverage([item]))
        with self.db:
            proposals.choose_targets(self.db,120,'stable',4)
        class Broker:
            old=True
            def propose(the,case,refs):
                key=protocol.proposal_key(case,refs)
                if the.old:
                    return {'key':key,'status':'evidence_unavailable','provider':None,
                            'skippedEvidence':[{'evidenceId':refs[0]['evidenceId'],'reason':'proposal_evidence_representation_empty'}]}
                return {'key':key,'status':'literal_supported','provider':{'attemptId':'new'}}
        broker=Broker()
        proposals.run_one(self.db,broker,120,30)
        previous=self.db.execute('SELECT * FROM proposal_results').fetchone()
        broker.old=False
        # Simulate the planner's first scan after upgrading a pre-policy state.
        with self.db:
            self.db.execute('DELETE FROM proposal_admission_plans')
            proposals.choose_targets(self.db,200,'stable',4)
        proposals.run_one(self.db,broker,200,30)
        results=self.db.execute('SELECT * FROM proposal_results ORDER BY rowid').fetchall()
        self.assertEqual(len(results),2)
        self.assertEqual(dict(results[0]),dict(previous))
        self.assertEqual(json.loads(results[1]['record'])['status'],'literal_supported')

    def pdf_description(self,label,*,with_evidence=True,status='coverage_hold'):
        accounting={'key':protocol.digest(['desc',label]),'field':'pdfDescription','status':status,
                    'reason':'native_pdf_entry_reading_unchecked','byteSpan':[153,218],
                    'entryLine':6,'line':7,'endLine':8,'subject':{'place':label,'number':'1','name':None}}
        return {'key':protocol.digest(['pdf',label]),'kind':'pdfPage','locator':{'page':3},'accounting':[accounting],
                'evidence':[signed([label,'text'],'page-text'),signed([label,'image'],'page-image')]
                if with_evidence else []}

    def set_pdf_capture(self,inventory,snapshot,items,now,section='A'):
        actor=self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
        with self.db:
            observer.discover_sections(self.db,actor,sectors((section,inventory),('B',B)))
            proposals.install_pending_scans(self.db)
        self.store(section,page(section,inventory,[]),now)
        self.capture(section,{**coverage(items,section=section,inventory=inventory),'snapshot':snapshot})
        with self.db:
            proposals.choose_targets(self.db,now,'fixed',4)

    def test_retained_unpaid_pdf_hold_reopens_on_current_capture_before_an_unrelated_sample(self):
        held=self.pdf_description('Spur')
        sample=self.pdf_description('Neighbor',status='read')
        newer=str(UUID(int=81))
        self.set_pdf_capture(A,'a'*64,[held,sample],120)
        selected=proposals.fair_target(self.db,120)
        case=json.loads(selected['case_json'])
        refs,_=proposals.selection(self.db,selected,case)
        self.assertEqual((case['kind'],case['field']),('held','pdfDescription'))
        old_key=protocol.proposal_key(case,refs)
        saved={'case':case,'key':old_key,'status':'evidence_unavailable','provider':None,
               'skippedEvidence':[{'evidenceId':ref['evidenceId'],'reason':'inventory_superseded'} for ref in refs]}
        # Exact pre-upgrade observer storage. Its last current plan had marked the unpaid row completed.
        with self.db:
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',(old_key,case['targetKey'],120,observer.packed(saved)))
            self.db.execute("""UPDATE proposal_targets SET result_key=?,evidence_state='evidence_unavailable',runs=1,
                last_attempt=120,next_at=180 WHERE key=?""",(old_key,case['targetKey']))
            self.db.execute("UPDATE proposal_admission SET state='completed' WHERE target_key=?",(case['targetKey'],))
        self.set_pdf_capture(A,'a'*64,[held,sample],200)
        self.assertNotEqual(proposals.fair_target(self.db,200)['key'],case['targetKey'])
        self.set_pdf_capture(newer,'b'*64,[held,sample],210)
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        calls=[]
        class Broker:
            def propose(the,selected,refs):
                calls.append((selected,refs))
                return {'key':protocol.proposal_key(selected,refs),'status':'literal_supported',
                        'provider':{'attemptId':'new-native-attempt'}}
        proposals.run_one(self.db,Broker(),210,30)
        self.assertEqual(len(calls),1)
        [selected,refs]=calls[0]
        self.assertEqual(selected,{**case,'inventoryId':newer})
        self.assertEqual({ref['snapshot'] for ref in refs},{'b'*64})
        self.assertEqual(protocol.proposal_key(selected,refs),old_key)
        exported=proposals.export(self.db,0,20)
        self.assertEqual(exported['records'][0],saved)
        self.assertEqual(exported['records'][1]['status'],'literal_supported')
        [placement]=[r for r in exported['proposalAdmission']['placements'] if r['case']['targetKey']==case['targetKey']]
        self.assertEqual((placement['firstSeen'],placement['case']['inventoryId']),(120,newer))
        self.set_pdf_capture(str(UUID(int=82)),'c'*64,[held,sample],300)
        self.assertNotEqual(proposals.fair_target(self.db,300)['key'],case['targetKey'])

    def test_unpaid_pdf_read_retries_only_on_changed_exact_evidence_and_exhausts(self):
        good=self.pdf_description('Spur')
        permanent=self.pdf_description('Ledge')
        absent=self.pdf_description('Notch')
        self.set_pdf_capture(A,'a'*64,[good,permanent,absent],120)
        calls=[]
        class Broker:
            def propose(the,case,refs):
                calls.append((case['place'],case['inventoryId'],refs[0]['snapshot']))
                reason='inventory_superseded' if case['place']!='Ledge' else 'guide_observer_evidence_forbidden'
                return {'key':protocol.proposal_key(case,refs),'provider':None,'status':'evidence_unavailable',
                        'skippedEvidence':[{'evidenceId':ref['evidenceId'],'reason':reason} for ref in refs]}
        broker=Broker()
        for i in range(3):
            proposals.run_one(self.db,broker,120+i,30)
        self.assertEqual(len(calls),3)
        self.set_pdf_capture(A,'a'*64,[good,permanent,absent],200)
        proposals.run_one(self.db,broker,200,30)
        self.assertEqual(len(calls),3)
        no_new_evidence=self.pdf_description('Notch',with_evidence=False)
        self.set_pdf_capture(A,'b'*64,[good,permanent,no_new_evidence],250)
        proposals.run_one(self.db,broker,250,30)
        self.assertEqual(calls[-1],('Spur',A,'b'*64))
        newer=str(UUID(int=81))
        self.set_pdf_capture(newer,'c'*64,[good,permanent,no_new_evidence],400)
        proposals.run_one(self.db,broker,400,30)
        self.assertEqual(calls[-1],('Spur',newer,'c'*64))
        self.set_pdf_capture(str(UUID(int=82)),'d'*64,[good,permanent,no_new_evidence],500)
        proposals.run_one(self.db,broker,500,30)
        self.assertEqual(len(calls),5)
        results=proposals.export(self.db,0,20)
        self.assertEqual(len(results['records']),5)
        counts=results['proposalAdmission']['byState']
        self.assertEqual(counts,{'held_without_evidence':3})
        reasons={entry['case']['place']:entry['reason'] for entry in results['proposalAdmission']['placements']}
        self.assertEqual(reasons,{'Spur':'inventory_superseded','Ledge':'guide_observer_evidence_forbidden',
                                  'Notch':'native_pdf_page_text_not_retained'})
        writes=self.db.total_changes
        with self.db:
            proposals.choose_targets(self.db,550,'fixed',4)
        proposals.run_one(self.db,broker,550,30)
        self.assertEqual(self.db.total_changes,writes)

    def retained_paragraph(self):
        item=self.pdf_description('Spur')
        self.set_pdf_capture(A,'a'*64,[item],120,'numbered PDF')
        row=proposals.fair_target(self.db,120)
        case=json.loads(row['case_json'])
        refs,_=proposals.selection(self.db,row,case)
        key=protocol.proposal_key(case,refs)
        text=refs[0]['evidenceId']
        quote='Follow the ridge \r\nfrom the narrow saddle.'
        output={'value':'Follow the ridge\nfrom the narrow saddle.','reason':'The numbered description.',
                'decision':'propose','citations':[{'evidenceId':text,'quote':quote,'box':None}]}
        failed={'key':key,'status':'failed_deterministic_check','output':output,
                'checks':{'status':'failed_deterministic_check','conflictingValues':[],
                          'citations':[{'check':'field_binding_mismatch','representation':'page-text',
                                        'evidenceId':text,'quote':quote}]},
                'evidence':[{'evidenceId':text,'itemKey':item['key'],'readSha256':'d'*64,
                             'sourceSha256':'d'*64,'representation':'page-text'}],
                'provider':{'attemptId':str(UUID(int=81)),'canaryId':str(UUID(int=82)),'costBasis':'subscription_no_api_charge'}}
        with self.db:
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',
                            (key,row['key'],121,observer.packed({**failed,'case':case})))
            self.db.execute("""UPDATE proposal_targets SET result_key=?,evidence_state='failed_deterministic_check',
                              runs=1,last_attempt=121,next_at=181 WHERE key=?""",(key,row['key']))
            self.db.execute("UPDATE proposal_admission SET state='completed' WHERE target_key=?",(row['key'],))
        return item,case,failed,quote

    def test_retained_pdf_field_recheck_survives_restart_and_keeps_native_attempt(self):
        item,case,failed,quote=self.retained_paragraph()
        newer=str(UUID(int=83))
        self.set_pdf_capture(newer,'b'*64,[item],200,'numbered PDF')
        current={**case,'inventoryId':newer}
        signed_offer={'offer':{**{k:current[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field')},
                               'contract':marked_delivery.CONTRACT,'jobKey':failed['key'],
                               'native':{'attemptId':failed['provider']['attemptId']}},'signature':'7'*64}
        derivative={'policy':pdf_recheck.POLICY,'originalReceiptSha256':protocol.digest(failed),
                    'nativeAttemptId':failed['provider']['attemptId'],
                    'output':{**failed['output'],'value':quote},'checks':{'status':'literal_supported'}}
        calls=[]
        class Broker:
            def propose(the,selected,refs,*,recheck_of):
                self.assertEqual(selected,current)
                self.assertEqual(recheck_of,failed['provider']['attemptId'])
                self.assertEqual(protocol.proposal_key(selected,refs),failed['key'])
                calls.append(recheck_of)
                if len(calls)==1:
                    raise SystemExit(137)
                return {**failed,'sourceDerivation':derivative,'markedOffer':signed_offer}
        broker=Broker()
        with self.assertRaises(SystemExit):
            proposals.run_one(self.db,broker,200,30,retain_marked=True)
        self.db.close()
        self.db=proposals.proposal_db(self.path)
        proposals.run_one(self.db,broker,201,30,retain_marked=True)
        self.assertEqual(len(calls),1)
        proposals.run_one(self.db,broker,260,30,retain_marked=True)
        proposals.run_one(self.db,broker,500,30,retain_marked=True)
        self.assertEqual(len(calls),2)
        exported=proposals.export(self.db,0,20)
        self.assertEqual(exported['records'],[{**failed,'case':case},
                                             {**failed,'case':current,'sourceDerivation':derivative}])
        self.assertEqual(exported['sourceRechecks'][0]['state'],'derived')
        target=self.db.execute('SELECT first_seen,runs,evidence_state FROM proposal_targets').fetchone()
        self.assertEqual(tuple(target),(120,1,'source_literal_derived'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM marked_offers').fetchone()[0],1)
        self.assertNotIn(signed_offer['signature'],json.dumps(exported))
        item['accounting'][0]['status']='read'
        self.set_pdf_capture(str(UUID(int=85)),'c'*64,[item],600,'numbered PDF')
        self.assertIsNone(proposals.fair_target(self.db,600))
        self.assertEqual(proposals.export(self.db,0,20)['proposalAdmission']['referencesWithPriorNativeResult'],1)

    def test_retained_pdf_field_with_changed_ref_never_submits_inference(self):
        item,case,failed,_=self.retained_paragraph()
        item['evidence'][0]=signed('changed-text','page-text')
        self.set_pdf_capture(str(UUID(int=83)),'b'*64,[item],200,'numbered PDF')
        class Broker:
            def propose(the,*args,**kwargs):
                self.fail('Changed evidence must not reach the broker.')
        proposals.run_one(self.db,Broker(),200,30)
        observed=proposals.export(self.db,0,20)
        self.assertEqual(observed['records'],[{**failed,'case':case}])
        [failed_check]=observed['sourceRechecks']
        self.assertEqual((failed_check['attempts'],failed_check['state'],failed_check['reason']),
                         (0,'held','proposal_retained_evidence_changed'))

    def test_retained_pdf_recheck_honors_bounded_backoff_without_increasing_native_budget(self):
        _,case,failed,_=self.retained_paragraph()
        calls=[]
        class Busy:
            def propose(the,selected,refs,*,recheck_of):
                self.assertEqual(selected,case)
                self.assertEqual(recheck_of,failed['provider']['attemptId'])
                calls.append(recheck_of)
                raise observer.FeedError(503,'proposal_broker_unavailable')
        for now in (200,201,260,261,380,381,5000):
            proposals.run_one(self.db,Busy(),now,30)
        self.assertEqual(len(calls),pdf_recheck.MAX_RECHECKS)
        snapshot=proposals.export(self.db,0,20)
        self.assertEqual(snapshot['records'],[{**failed,'case':case}])
        [unavailable]=snapshot['sourceRechecks']
        self.assertEqual((unavailable['attempts'],unavailable['state'],unavailable['nextAt']),
                         (pdf_recheck.MAX_RECHECKS,'held',None))
        self.assertEqual(self.db.execute('SELECT runs FROM proposal_targets').fetchone()[0],1)

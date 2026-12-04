"""Local proposal selection, persistence and withheld-score export."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rockingest_guide_observer import __main__ as observer, proposals, proposal_protocol as protocol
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

    def test_selects_held_appearance_and_unparked_random_controls_with_scoped_evidence(self):
        hold = entry(HOLD1,'physical_rock_unresolved')
        hold['name']='Moon'
        held_view = {'key':'a'*64,'slot':1,'number':'7','originalSha256':'b'*64,'holds':[]}
        hold.update(appearances=[held_view],evidence=[signed('native-original','source-preview',slot=1,appearanceKey=held_view['key'],
                                                           originalSha256=held_view['originalSha256'])])
        received = {**entry('2'*64),'name':'Sun','number':'8','holds':[],
                    'ownerReceipt':{'revision':1,'payloadSha256':'e'*64},'allViewsChecked':True}
        self.store('A',page('A',A,[hold,received]))
        gallery = {'kind':'gallery','key':'c'*64,'slot':1,'caption':'7 - Moon','status':'captured','originalStatus':'bound',
                   'evidence':[signed('gallery','capture-block'),signed('preview','source-preview',
                                                                      originalSha256=held_view['originalSha256'])]}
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
        self.assertEqual(set(targets),{'name','grade','type','style','printedKey','attachment','panel','photoCaption','pageLiteral'})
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
               'evidence':[signed('numbered','capture-block'),signed('marked','source-preview',slot=2)],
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

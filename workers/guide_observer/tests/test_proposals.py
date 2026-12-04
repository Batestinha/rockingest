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

    def test_normal_cli_export_opens_the_saved_snapshot_read_only(self):
        before=self.path.stat().st_mtime_ns
        result=subprocess.run([sys.executable,'-B','-m','rockingest_guide_observer.proposals','--state',str(self.path),
                               '--export','--limit','5'],text=True,capture_output=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['records'],[])
        self.assertEqual(self.path.stat().st_mtime_ns,before)

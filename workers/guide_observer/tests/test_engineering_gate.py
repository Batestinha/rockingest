"""Exercise the isolated CLI with tiny Git objects and retained-ledger shaped data."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT=Path(__file__).resolve().parents[1]/'engineering_gate.py'
SPEC=importlib.util.spec_from_file_location('engineering_gate',SCRIPT)
gate=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)
SOURCE='site-a'
EDITION='edition-a'
ORIGINAL='e'*64
SECTION='Example sector'
IMAGE='a'*64
GEOMETRY='b'*64
PAYLOAD='c'*64
VERIFIED=['Cliff','1',None]
TARGET=['Cliff','2',None]
OTHER=['Boulder','3',None]
VIEW=[1,None,None]
CODE='pending_work:line'


class Fixture(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory(prefix='reader-engineering-gate-')))
        self.repo=root/'repo'
        self.repo.mkdir()
        self.trusted=root/'evidence'
        self.trusted.mkdir()
        self.git('init','-q')
        (self.repo/'scripts/qualification').mkdir(parents=True)
        self.reader=self.repo/'scripts/qualification/website_printed_grades.py'
        self.reader.write_text('threshold = 5\n')
        self.other=self.repo/'reference.json'
        self.other.write_text('{}')
        self.baseline=self.commit()
        self.reader.write_text('threshold = 6\n')
        self.candidate=self.commit()
        self.reference=self.artifact('frozen-reference.json',{'publisher':'independent reference'})
        self.evidence=self.artifact('check-receipt.json',{'check':'tested original bytes'})
        self.declared={'scope':'scope-a','row':TARGET,'view':VIEW,'code':CODE}
        self.request={'contract':gate.CONTRACT,'baseline':self.baseline,'candidate':self.candidate,'formats':['website'],
                      'affectedSectors':['scope-a'],'targets':[self.declared]}
        self.scope={'id':'scope-a','sourceId':SOURCE,'editionId':EDITION,'originalSha256':ORIGINAL,
                    'section':SECTION,'format':'website'}
        self.trust={'contract':gate.CONTRACT,'checkerId':'isolated-verifier','runnerId':'recording-peer',
                    'reference':self.reference,'sectors':[self.scope]}
        self.scope['inventory']=self.artifact('inventory.json',{'bind':{
            'scope':self.scope['id'],'editionId':EDITION,'originalSha256':ORIGINAL},
            'climbs':[{'row':key,'previouslyVerified':key==VERIFIED,'views':[
                {'view':VIEW,'originalSha256':IMAGE,'measured':key!=OTHER}]} for key in (VERIFIED,TARGET,OTHER)]})
        self.records=[{'record':{'id':'climb-one','name':'Known','parentId':'rock-one','kind':'ROUTE'}},
                      {'record':{'id':'rock-one','name':'Physical rock','kind':'CLIFF'}}]
        self.owner={'sourceId':SOURCE,'records':self.records,'heads':[{'climb_id':'climb-one',
                    'revision':1,'revision_id':'rev-one','operation':'UPSERT','context_ids':['rock-one']}]}
        self.receipts=[{'climbId':'climb-one','revision':1,'payloadSha256':PAYLOAD,'idempotencyKey':'delivery-one',
                        'receipt':{'id':'receipt-one','climbId':'climb-one','revision':1,'revisionId':'rev-one',
                                   'payloadSha256':PAYLOAD,'idempotencyKey':'delivery-one','operation':'UPSERT'}}]
        self.omission_checks={}
        self.ledgers={}
        for side in ('baseline','candidate'):
            rows=[]
            for key in (VERIFIED,TARGET,OTHER):
                traced=key==VERIFIED or (key==TARGET and side=='candidate')
                view={'slot':1,'originalSha256':IMAGE,'source':{'row':key},'visibility':'visible',
                      'trace':'verified' if traced else 'blocked','traceRequirementId':'trace-'+key[1],
                      'issues':[{'code':CODE,'slot':1}] if key==TARGET and side=='baseline' else [],
                      'cleanPhoto':{'assetId':'asset-one','verificationId':'preparation-one'} if key==VERIFIED else None,
                      'publicationCheck':{'preparation':'preparation-one','payloadSha256':PAYLOAD,'originalSha256':IMAGE,
                                          'publishedSha256':'d'*64,'recordingSha256':'f'*64,'publishedRevisionId':'png-one'}
                                         if key==VERIFIED else None}
                rows.append({'section':SECTION,'place':key[0],'number':key[1],'name':'Printed climb '+key[1],
                             'climbId':'climb-one' if key==VERIFIED else None,'appearances':[view],
                             'ownerReceipt':{'revision':1,'payloadSha256':PAYLOAD} if key==VERIFIED else None,
                             'allViewsChecked':key==VERIFIED})
            self.ledgers[side]={'versionId':EDITION,'sections':[{'section':SECTION,'unresolved':[]}],
                                'entries':rows,'totalEntries':len(rows)}

    def git(self,*args):
        return subprocess.check_output(['/usr/bin/git','-C',str(self.repo),'-c','user.name=Gate','-c',
                                        'user.email=gate@invalid.test',*args],stderr=subprocess.DEVNULL).decode().strip()

    def commit(self):
        self.git('add','--all')
        self.git('commit','-qm','Reader fixture')
        return self.git('rev-parse','HEAD')

    def artifact(self,name,data):
        raw=gate.canonical(data)
        (self.trusted/name).write_bytes(raw)
        return {'path':name,'sha256':sha256(raw).hexdigest()}

    def stage(self,*,target_proof=True,drop_check=None):
        for side,ledger in self.ledgers.items():
            assets={key:self.artifact(f'{side}-{key}.json',value) for key,value in
                    (('ledger',ledger),('owner',self.owner),('receipts',self.receipts))}
            commit=self.request[side]
            bind={'scope':self.scope['id'],'sourceId':SOURCE,'editionId':EDITION,'originalSha256':ORIGINAL,
                  'section':SECTION,'checkerId':self.trust['checkerId'],'runnerId':self.trust['runnerId'],
                  'referenceSha256':self.reference['sha256'],'commit':commit,'tree':self.git('rev-parse',commit+'^{tree}'),
                  **{k+'Sha256':spec['sha256'] for k,spec in assets.items()}}
            checks={'bind':bind,'climbs':[{'row':VERIFIED,'status':'pass',
                   'aspects':{field:'pass' for field in sorted(gate.ASPECTS)},
                   'recordSha256':gate.digest(self.records[0]['record']),
                   'contextSha256':gate.digest({'rock-one':self.records[1]['record']}),
                   'receiptPayloadSha256':PAYLOAD}],'views':[]}
            for row in ledger['entries']:
                for view in row['appearances']:
                    if drop_check==(side,row['number']):
                        continue
                    checks['views'].append({'row':[row['place'],row['number'],None],'view':VIEW,
                        'status':('unmeasured' if row['number']=='3' else 'pass' if view['trace']=='verified' else 'blocked'),
                        'originalSha256':IMAGE,'trace':view['trace'],'traceRequirementId':view['traceRequirementId'],
                        'visibility':view['visibility'],'absenceSha256':None,
                        'geometrySha256':GEOMETRY if view['trace']=='verified' else None})
            if target_proof and side=='candidate':
                versions={}
                for phase in ('baseline','candidate'):
                    row=self.ledgers[phase]['entries'][1]
                    view=row['appearances'][0]
                    proof={'traceRequirementId':view['traceRequirementId'],'trace':view['trace'],'visibility':view['visibility'],
                           'originalSha256':IMAGE,'geometrySha256':GEOMETRY if phase=='candidate' else None,'absenceSha256':None}
                    content,_=gate.view_projection(view,proof)
                    holds=[[[TARGET,VIEW,CODE,gate.digest({'slot':1})],1]] if phase=='baseline' else []
                    versions[phase]=gate.digest([content,holds])
                checks['targets']=[{**self.declared,'status':'pass','beforeSha256':versions['baseline'],
                                     'afterSha256':versions['candidate'],'evidence':self.evidence}]
            if side in self.omission_checks:
                checks['omissions']=self.omission_checks[side]
            self.scope[side]={**assets,'checks':self.artifact(f'{side}-checks.json',checks)}

    def sibling_scope(self):
        section='Second wall'
        other={**self.scope,'id':'scope-b','section':section}
        other['inventory']=self.artifact('second-inventory.json',{'bind':{
            'scope':other['id'],'editionId':EDITION,'originalSha256':ORIGINAL},
            'climbs':[{'row':['Second rock','4',None],'previouslyVerified':False,'views':[]}]})
        for side in ('baseline','candidate'):
            data=self.scope[side]
            checks=json.loads((self.trusted/data['checks']['path']).read_bytes())
            checks={'bind':{**checks['bind'],'scope':other['id'],'section':section}}
            other[side]={**data,'checks':self.artifact(f'{side}-second-checks.json',checks)}
        self.trust['sectors']=[self.scope,other]

    def run_gate(self,expected):
        trust=self.artifact('trust.json',self.trust)
        self.artifact('request.json',self.request)
        completed=subprocess.run([sys.executable,'-I','-B',str(SCRIPT),'--git-dir',str(self.repo/'.git'),
            '--request',str(self.trusted/'request.json'),'--trust',str(self.trusted/'trust.json'),
            '--trust-sha256',trust['sha256']],capture_output=True,check=False)
        self.assertEqual(completed.returncode,expected,completed.stdout.decode()+completed.stderr.decode())
        return json.loads(completed.stdout)

    def test_exact_target_clearance_and_preserved_verified_owner_pass(self):
        self.stage()
        result=self.run_gate(0)
        self.assertEqual(result['decision'],'passed')
        [scope]=result['comparison']
        self.assertEqual((scope['previouslyVerifiedClimbs'],scope['comparedViews'],scope['clearedHolds']),(1,3,1))
        self.assertEqual(result['git']['files'][0]['path'],'scripts/qualification/website_printed_grades.py')

    def test_empty_missing_false_complete_and_new_hold_have_no_pass(self):
        self.stage(target_proof=False)
        self.assertIn('independent_target_check_missing_or_unbound',{m['code'] for m in self.run_gate(2)['missingEvidence']})
        self.ledgers['candidate']['entries'][1]['allViewsChecked']=True
        self.ledgers['candidate']['entries'][2]['appearanceHolds']=[{'code':'unexpected_ink_hold','slot':1}]
        self.stage()
        codes={m['code'] for m in self.run_gate(1)['failures']}
        self.assertTrue({'new_hold','claimed_complete_view_lacks_current_publication'}<=codes)
        self.request['candidate']=self.baseline
        self.stage()
        self.assertIn('empty_reader_diff',{m['code'] for m in self.run_gate(1)['failures']})

    def test_unmeasured_changes_require_exact_external_inspection(self):
        alternate=self.ledgers['candidate']['entries'][2]['appearances'][0]
        alternate['trace']='verified'
        self.stage()
        result=self.run_gate(2)
        [scope]=result['comparison']
        [change]=scope['unmeasured']['newlyAsserted']
        self.assertEqual(change['row'],OTHER)
        self.trust['viewReviews']=self.artifact('external-view-reviews.json',{'reviews':[
            {**change,'scope':'scope-a','status':'pass','evidence':self.evidence}]})
        self.run_gate(0)
        self.ledgers['candidate']['entries'][2]['appearances']=[]
        self.stage()
        [scope]=self.run_gate(2)['comparison']
        self.assertEqual(scope['unmeasured']['dropped'][0]['row'],OTHER)
        self.assertEqual(scope['unmeasured']['unavailable'][0]['sides'],['candidate'])

    def test_caption_key_crop_and_number_are_independent_view_changes(self):
        for side,values in (
            ('baseline',{'quote':'14 · Printed first name · 6c','number':'14',
                         'legend':{'raw':'First line'},'crop':[10,20,90,95]}),
            ('candidate',{'quote':'15 · Printed second name · 6b','number':'15',
                          'legend':{'raw':'Second line'},'crop':[11,20,90,95]}),
        ):
            self.ledgers[side]['entries'][2]['appearances'][0].update(values)
        self.stage()
        [scope]=self.run_gate(2)['comparison']
        [delta]=scope['unmeasured']['changed']
        self.assertEqual(delta['changedMetadata'],['crop','legend','number','quote'])
        observed=next(v for v in scope['views'] if v['row']==OTHER)
        self.assertEqual(observed['before']['originalSha256'],observed['after']['originalSha256'])
        self.assertEqual(observed['before']['trace'],observed['after']['trace'])
        self.assertNotEqual(observed['before']['rawViewSha256'],observed['after']['rawViewSha256'])
        self.trust['viewReviews']=self.artifact('caption-review.json',{'reviews':[
            {**delta,'scope':'scope-a','status':'pass','evidence':self.evidence}]})
        self.run_gate(0)
        self.ledgers['candidate']['entries'][2]['appearances'][0]['crop'][0]=12
        self.stage()
        self.assertIn('unmeasured_view_change_uninspected',{i['code'] for i in self.run_gate(2)['missingEvidence']})

    def test_new_missing_photograph_is_a_hold_even_without_pending_work(self):
        entry=self.ledgers['candidate']['entries'][2]
        entry['missing']=['photograph']
        entry['sourceNameOmission']={'label':entry['number']}  # An unrelated publisher observation.
        self.stage()
        [failure]=self.run_gate(1)['failures']
        self.assertEqual((failure['row'],failure['holdCode'],failure['count']),(OTHER,'pending_work:photograph',1))
        entry['pendingWork']=[{'element':'photograph'}]
        self.stage()
        self.assertEqual(self.run_gate(1)['comparison'][0]['newHolds'],1)

    def test_missing_can_be_source_confirmed_by_exact_current_omission(self):
        claim={'element':'photograph','sourceDocumentId':EDITION,'sourceSha256':ORIGINAL,
               'assessmentId':'approved-assessment','evidenceSha256':'d'*64,'reason':'The complete PDF is text only'}
        self.records.append({'record':{'id':'climb-three','name':'Text only','kind':'PROBLEM',
                                        'climb':{'omissions':[claim]}}})
        self.owner['heads'].append({'climb_id':'climb-three','revision':1,'revision_id':'rev-three',
                                    'operation':'UPSERT','context_ids':[]})
        self.receipts.append({'climbId':'climb-three','revision':1,'payloadSha256':'e'*64,'idempotencyKey':'delivery-three',
                              'receipt':{'id':'receipt-three','climbId':'climb-three','revision':1,'revisionId':'rev-three',
                                         'payloadSha256':'e'*64,'idempotencyKey':'delivery-three','operation':'UPSERT'}})
        for ledger in self.ledgers.values():
            ledger['entries'][2].update(subjectId='cited-row-three',climbId='climb-three',appearances=[],
                                         ownerReceipt={'revision':1,'payloadSha256':'e'*64})
        inventory=json.loads((self.trusted/'inventory.json').read_bytes())
        inventory['climbs'][2]['views']=[]
        self.scope['inventory']=self.artifact('inventory.json',inventory)
        candidate=self.ledgers['candidate']['entries'][2]
        candidate.update(missing=['photograph'],sourceOmissions=[claim])
        proof={'row':OTHER,'element':'photograph','subjectId':'cited-row-three','ownerOmissionSha256':gate.digest(claim),
               'receiptPayloadSha256':'e'*64,'status':'pass','evidence':self.evidence}
        self.omission_checks['candidate']=[proof]
        self.stage()
        self.assertEqual(self.run_gate(0)['comparison'][0]['newHolds'],0)
        for field in ('receiptPayloadSha256','subjectId','ownerOmissionSha256'):
            with self.subTest(field=field):
                self.omission_checks['candidate']=[{**proof,field:'other'}]
                self.stage()
                self.assertIn('independent_source_omission_missing_or_unbound',
                              {i['code'] for i in self.run_gate(1)['missingEvidence']})
        self.omission_checks['candidate']=[proof]
        candidate['pendingWork']=[{'element':'photograph'}]
        self.stage()
        self.assertIn('source_omission_conflicts_with_current_evidence',{i['code'] for i in self.run_gate(1)['failures']})
        candidate['missing']=[]
        candidate['pendingWork']=[]
        self.omission_checks.clear()
        self.stage()
        self.assertIn('independent_source_omission_missing_or_unbound',
                      {i['code'] for i in self.run_gate(2)['missingEvidence']})

    def test_scalar_without_a_matching_edition_item_is_inconclusive(self):
        self.ledgers['baseline']['unresolvedSourceReadings']=0
        self.ledgers['candidate']['unresolvedSourceReadings']=1
        self.stage()
        result=self.run_gate(2)
        self.assertIn('edition_unresolved_readings_count_unbound',{m['code'] for m in result['missingEvidence']})
        [source]=result['sourceAccounting']
        [candidate]=source['candidate']
        self.assertEqual(candidate['accounting']['enumeratedUnresolvedSourceReadings'],0)

    def test_full_multisection_edition_accounting_detects_sibling_drift(self):
        for ledger in self.ledgers.values():
            ledger['sections'].append({'section':'Second wall','unresolved':[{'code':'reader_hold','page':4}]})
            ledger['unresolvedSourceReadings']=1
            ledger['entries'].append({'section':'Second wall','place':'Second rock','number':'4',
                                      'name':'Independent second wall route','appearances':[]})
            ledger['totalEntries']=len(ledger['entries'])
        self.stage()
        self.sibling_scope()
        result=self.run_gate(0)
        [source]=result['sourceAccounting']
        self.assertEqual(source['baseline'][0]['scopes'],['scope-a','scope-b'])
        self.assertEqual(source['changedSections'],[])
        self.ledgers['candidate']['sections'][1]['unresolved'].append({'code':'reader_hold','page':5})
        self.ledgers['candidate']['unresolvedSourceReadings']=2
        self.stage()
        self.sibling_scope()
        rejected=self.run_gate(1)
        self.assertIn(('new_hold','scope-b'),{(m['code'],m.get('scope')) for m in rejected['failures']})
        self.assertEqual(rejected['sourceAccounting'][0]['changedSections'],['Second wall'])
        self.trust['sectors']=[self.scope]
        result=self.run_gate(2)
        self.assertIn('edition_section_census_unbound',{m['code'] for m in result['missingEvidence']})
        self.assertEqual(result['sourceAccounting'][0]['changedSections'],['Second wall'])
        self.ledgers['candidate']['sections'][1]['unresolved'].pop()
        self.ledgers['candidate']['unresolvedSourceReadings']=1
        self.stage()
        self.sibling_scope()
        candidate=self.trust['sectors'][1]['candidate']
        projection=deepcopy(self.ledgers['candidate'])
        projection['overviewPlacements']=1
        candidate['ledger']=self.artifact('alternative-ledger.json',projection)
        checks=json.loads((self.trusted/candidate['checks']['path']).read_bytes())
        checks['bind']['ledgerSha256']=candidate['ledger']['sha256']
        candidate['checks']=self.artifact('alternative-checks.json',checks)
        self.assertIn('edition_accounting_disagrees_across_sector_runs',
                      {m['code'] for m in self.run_gate(2)['missingEvidence']})

    def test_missing_trace_and_tampered_proof_are_detected(self):
        self.stage(drop_check=('candidate','3'))
        result=self.run_gate(2)
        self.assertEqual(result['comparison'][0]['unmeasured']['unavailable'][0]['sides'],['candidate'])
        (self.trusted/'candidate-checks.json').write_text('{}')
        self.assertEqual(self.run_gate(1)['failures'][0]['code'],'artifact_digest_mismatch')

    def test_missing_independent_run_checks_still_reports_raw_appearance_delta(self):
        self.stage()
        del self.scope['candidate']['checks']
        result=self.run_gate(2)
        self.assertIn('runner_scope_artifact_missing',{issue['code'] for issue in result['missingEvidence']})
        self.assertTrue(result['comparison'][0]['views'])

    def test_rejects_protected_paths_symlinks_and_embedded_gold(self):
        original=self.candidate
        self.other.write_text('candidate altered reference')
        self.request['candidate']=self.commit()
        self.assertEqual(self.run_gate(1)['failures'][0]['code'],'path_outside_reader_allowlist')
        self.git('reset','--hard',original)
        self.reader.unlink()
        self.reader.symlink_to('../../reference.json')
        self.request['candidate']=self.commit()
        self.assertEqual(self.run_gate(1)['failures'][0]['code'],'reader_file_add_remove_rename_or_mode_change')
        self.git('reset','--hard',original)
        self.reader.write_text('source = "scripts/qualification/gold/answers.json"\n')
        self.request['candidate']=self.commit()
        self.assertEqual(self.run_gate(1)['failures'][0]['code'],'protected_reference_or_embedded_literal')


@unittest.skipUnless(os.environ.get('ROCKINGEST_GATE_RETAINED_DIR'),'requires the retained independent Espinhaço outputs')
class RetainedLedger(unittest.TestCase):
    def test_existing_receipts_and_progress_are_not_a_substitute_for_current_runner_checks(self):
        directory=Path(os.environ['ROCKINGEST_GATE_RETAINED_DIR']).resolve()
        files=gate.Artifacts(directory)
        paths={'ledger':'final-ledger.json','owner':'final-owner.json','receipts':'final-receipts.json'}
        bundle={key:{'path':name,'sha256':sha256((directory/name).read_bytes()).hexdigest()} for key,name in paths.items()}
        owner=files.read(bundle['owner'])
        ledger=files.read(bundle['ledger'])
        [section]=ledger['sections']
        scope={'id':'espinhaco','sourceId':owner['sourceId'],'editionId':ledger['versionId'],
               'section':section['section'],'originalSha256':'9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b'}
        # A retained real owner/readback pair, deliberately without the newer
        # independent check bundle. Do not claim a new paired runner result.
        report=gate.Comparison()
        observed=gate.load_run(files,bundle,scope,{'commit':'86fd41887e8669d35f42e1ffae1d176b8db00753'},
                               {'checkerId':'retained-negative-audit','runnerId':'prior-owner-readback',
                                'reference':{'sha256':'0'*64}},report,'candidate')
        self.assertEqual(len(observed['rows']),102)
        accounting=observed['sectionAccounting']
        self.assertEqual(len(accounting['unresolved']),ledger['unresolvedSourceReadings'])
        photographic_holds={row for row,_,code,_ in observed['holds'] if code=='pending_work:photograph' and row}
        self.assertTrue({gate.ledger_row(r) for r in ledger['entries'] if 'photograph' in r.get('missing',[])}
                        <=photographic_holds)
        self.assertGreater(sum(item['owner'] is not None for item in observed['rows'].values()),0)
        self.assertIn({'code':'runner_scope_artifact_missing','scope':'espinhaco','side':'candidate','artifact':'checks'},
                      report.missing)
        self.assertTrue(observed['unavailable'])
        self.assertFalse(observed['verified'])

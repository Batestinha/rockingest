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
            self.scope[side]={**assets,'checks':self.artifact(f'{side}-checks.json',checks)}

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
        self.assertGreater(sum(item['owner'] is not None for item in observed['rows'].values()),0)
        self.assertIn({'code':'runner_scope_artifact_missing','scope':'espinhaco','side':'candidate','artifact':'checks'},
                      report.missing)
        self.assertTrue(observed['unavailable'])
        self.assertFalse(observed['verified'])

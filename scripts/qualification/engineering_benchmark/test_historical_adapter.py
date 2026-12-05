"""Deferred-anchor and local-result accounting controls, no native dispatch."""
import argparse
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import replay

class Refused(Exception):pass
class SyntheticConsumer:
    WorkBlocked=Refused
    class StaticGateBlocked(Refused):pass
    @staticmethod
    def confirmed_reply(reply,request,*,policy_routes,repo=None):
        if repo is None:raise Refused('reader_edit_path_unavailable')
        raise Refused('local_reopened_anchor_refused')

class AdapterControls(unittest.TestCase):
    def test_stock_confirmation_receives_exact_private_repo(self):
        repo=object();seen=[]
        class Consumer:
            @staticmethod
            def confirmed_reply(reply,request,*,policy_routes,repo=None):
                seen.append(repo);return {'decision':'candidate'}
        answer=replay.confirm_native_reply(Consumer,{}, {'accessProfile':'reader-source-mapping-v1'},[],repo)
        self.assertIs(seen[0],repo);self.assertEqual(answer['decision'],'candidate')
    def run_synthetic(self,transport=False):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);key='1'*64;req={'key':key,'accessProfile':'reader-source-mapping-v1'}
            replay.save(root/'request.json',req);replay.save(root/'plan.json',{'requestKey':key})
            approval=root/'approval.json';replay.save(approval,{'requestKey':key,'planSha256':replay.sha(replay.safe_file(root/'plan.json')),
                'expiresAt':time.time()+100,'maxNativeAttempts':2})
            options=argparse.Namespace(client=root,approval=approval,approval_sha=replay.sha(replay.safe_file(approval)),timeout=10)
            class Broker:
                def propose(self,request):
                    if transport:raise OSError('transport')
                    return {'status':'candidate','reason':None,'output':{'synthetic':True}}
            with patch.object(replay,'prepare_request',return_value=(req,{'routes':[]},None,SyntheticConsumer,object(),Broker(),{'firstSeen':0})):
                with self.assertRaises((OSError,Refused)):
                    replay.native(options)
            if transport:
                self.assertTrue((root/'native-uncertain.json').exists())
                self.assertFalse((root/'native-local-failure.json').exists())
            else:
                self.assertFalse((root/'native-uncertain.json').exists())
                local=replay.json_read(root/'native-local-failure.json')
                self.assertEqual(local['status'],'local_reply_validation_refused')
                self.assertEqual(local['reason'],'local_reopened_anchor_refused')
                self.assertFalse(local['retryAuthorized'])
                self.assertEqual(local['resultSha256'],replay.sha(replay.safe_file(root/'native-reply.json')))
    def test_retained_reply_local_error_is_not_transport_uncertainty(self):self.run_synthetic()
    def test_actual_transport_error_remains_uncertain(self):self.run_synthetic(True)
    def test_actual_retained_historical_deferred_candidate_if_available(self):
        stage=os.environ.get('ROCKINGEST_HISTORICAL_DEFERRED_STAGE')
        runtime=os.environ.get('ROCKINGEST_HISTORICAL_DEFERRED_RUNTIME')
        report=os.environ.get('ROCKINGEST_HISTORICAL_DEFERRED_REPLY')
        if not(stage and runtime and report):self.skipTest('exact historical source and stored reply not installed')
        stage,rt,report=map(Path,(stage,runtime,report))
        request_path=Path(os.environ.get('ROCKINGEST_HISTORICAL_DEFERRED_REQUEST',
            str(report.parent/'historical-sheet-v3-sealed-confirmation/request.json')))
        self.assertTrue(request_path.is_file(),'original historical request required; do not reconstruct it under current policy')
        self.assertEqual(replay.sha(replay.safe_file(request_path)),
            '5ea4971012ebbd44b7906f086c26d0522a84e8d265b49b7a1ac177f21e0a13ef')
        self.assertEqual(replay.sha(replay.safe_file(report)),
            'f22bc3ca6ed80891abc5c5742bf9d8ee86f1dfdd441718320111530c7d73731b')
        # The sealed V3 request must be checked by its own immutable client,
        # not regenerated under the installed V4/V5 context-selection rules.
        program = r"""
from pathlib import Path
import hashlib, json, sys
from rockingest_guide_observer import engineering_consumer as c,engineering_native_protocol as wire
rt,stage,request_path,report=map(Path,sys.argv[1:])
meta=json.loads((rt/'runtime.json').read_text())
for module in (c,wire):
    path=Path(module.__file__).resolve()
    relative=path.relative_to((rt/'runtime').resolve()).as_posix()
    assert hashlib.sha256(path.read_bytes()).hexdigest()==meta['files'][relative]
gate=wire.gate_module(str(rt/'runtime/workers/guide_observer/engineering_gate.py'),meta['gateSha256'])
request=wire.parse_request(gate,json.loads(request_path.read_bytes()))
actual=json.loads(report.read_bytes())
observation=json.loads((stage/'client/observation.json').read_bytes())
assert request['responseContract']=='reader-source-mapping-edits-v3'
assert request['baseline']==observation['baseline']
assert request['primaryWorkId']==observation['hold']['workId']
repo=c.CandidateRepo(stage/'client/baseline.git',request['baseline'],gate,stage/'client',access_profile=request['accessProfile'])
assert actual['path'] in {r['path'] for r in request['editableIndex']}
assert actual['path'] not in {r['path'] for r in request['readers']}
try:
    c.exact_replacements(request,actual['output'])
except c.WorkBlocked as error:
    assert 'reader_edit_path_unavailable' in str(error)
else:
    raise AssertionError('unopened deferred anchor unexpectedly accepted')
replacements=c.exact_replacements(request,actual['output'],repo=repo)
assert list(replacements)==[actual['path']]
assert len(replacements[actual['path']])==26909
"""
        env={**os.environ,'PYTHONPATH':str(rt/'runtime/workers/guide_observer/src')}
        subprocess.run([sys.executable,'-c',program,str(rt),str(stage),str(request_path),str(report)],
            env=env,check=True,timeout=60)

if __name__=='__main__':unittest.main()

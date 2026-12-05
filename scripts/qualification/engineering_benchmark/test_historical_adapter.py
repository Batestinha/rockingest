"""Deferred-anchor and local-result accounting controls, no native dispatch."""
import argparse
import os
from pathlib import Path
import tempfile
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
        from rockingest_guide_observer import engineering_consumer as c,engineering_native_protocol as wire
        stage,rt,report=map(Path,(stage,runtime,report))
        raw=replay.safe_file(report);self.assertEqual(replay.sha(raw),'f22bc3ca6ed80891abc5c5742bf9d8ee86f1dfdd441718320111530c7d73731b')
        actual=replay.json_read(report);meta=replay.json_read(rt/'runtime.json')
        a=argparse.Namespace(client=stage/'client',gate=rt/'runtime/workers/guide_observer/engineering_gate.py',
            gate_sha=meta['gateSha256'],access_profile=wire.EXTENDED_PROFILE,context_mode=None,broker_origin='http://127.0.0.1:1',
            broker_token=stage/'feed-token',policy_sha='2'*64,timeout=20)
        with patch.object(c.Broker,'routes',return_value={'routeCount':1,'routeEpoch':'1'*64,'routes':[]}):
            request,_,_,_,repo,_,_=replay.prepare_request(a)
        self.assertIn(actual['path'],{r['path'] for r in request['editableIndex']})
        self.assertNotIn(actual['path'],{r['path'] for r in request['readers']})
        with self.assertRaisesRegex(c.WorkBlocked,'reader_edit_path_unavailable'):c.exact_replacements(request,actual['output'])
        replacements=c.exact_replacements(request,actual['output'],repo=repo)
        self.assertEqual(list(replacements),[actual['path']])
        self.assertEqual(len(replacements[actual['path']]),26909)
if __name__=='__main__':unittest.main()

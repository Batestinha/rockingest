import concurrent.futures
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import model_bench as bench


class ModelBenchTests(unittest.TestCase):
    def test_native_reasoning_settings_are_exact(self):
        self.assertEqual(bench.parse_arm('openai:gpt-6.1-sol:high')['reasoning'],{'reasoning.effort':'high'})
        self.assertEqual(bench.parse_arm('anthropic:claude-opus-5-5:high')['reasoning'],{'effort':'high'})
        self.assertEqual(bench.parse_arm('xai:grok-4.7:high')['reasoning'],{'reasoning_effort':'high'})

    def test_auth_failure_disables_arm_without_repeating_paid_calls(self):
        arms=['openai:gpt-6.1-sol:high','xai:grok-4.7:high']
        accounts=[{'id':str(index),'provider':bench.parse_arm(arm)['provider']} for index,arm in enumerate(arms)]
        seen=[]
        def submit(fn,arm,connection,item,repeat):
            seen.append(arm['provider']);future=concurrent.futures.Future()
            failed=arm['provider']=='openai'
            future.set_result({'arm':arm['arm'],'item':item['item'],'repeat':repeat,'seconds':1,
                'state':'failed' if failed else 'succeeded','error':'agent_auth_revoked' if failed else None,
                'retryable':failed})
            return future
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'items.jsonl').write_text('\n'.join(json.dumps({'item':f'reconcile:{i}'}) for i in range(2)))
            with patch.object(bench,'OUT',root),patch.object(bench,'connections',return_value=accounts),\
                 patch.object(bench,'access_checked',return_value=True),patch.object(bench.time,'sleep') as sleep,\
                 patch.object(bench.concurrent.futures,'ProcessPoolExecutor') as executor,patch('sys.stdout',io.StringIO()):
                executor.return_value.submit.side_effect=submit
                bench.run(SimpleNamespace(arms=arms,only=None,sample=1,repeats=1,seed=1,limit=None))
            self.assertEqual(seen.count('openai'),1)
            self.assertEqual(seen.count('xai'),2)
            sleep.assert_not_called()

    def test_host_deferral_resumes_the_same_frozen_item(self):
        arm='openai:gpt-6.1-sol:high';attempts=[]
        def submit(fn,choice,connection,item,repeat):
            deferred=not attempts;attempts.append(item['item']);future=concurrent.futures.Future()
            future.set_result({'arm':arm,'item':item['item'],'repeat':repeat,'seconds':0,
                'state':'deferred' if deferred else 'succeeded',
                'error':'host_admission_deferred' if deferred else None,'retryable':False})
            return future
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'items.jsonl').write_text(json.dumps({'item':'reconcile:fixture'}))
            with patch.object(bench,'OUT',root),patch.object(bench,'connections',return_value=[{'id':'0','provider':'openai'}]),\
                 patch.object(bench,'access_checked',return_value=True),\
                 patch.object(bench.concurrent.futures,'ProcessPoolExecutor') as executor,patch('sys.stdout',io.StringIO()):
                executor.return_value.submit.side_effect=submit
                args=SimpleNamespace(arms=[arm],only=None,sample=1,repeats=1,seed=1,limit=None)
                with self.assertRaises(SystemExit) as stopped:bench.run(args)
                self.assertEqual(stopped.exception.code,75)
                bench.run(args)
            self.assertEqual(attempts,['reconcile:fixture','reconcile:fixture'])

    def test_completed_child_receipt_survives_parent_interruption(self):
        arm='openai:gpt-6.1-sol:high'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'items.jsonl').write_text(json.dumps({'item':'reconcile:fixture'}))
            bench.write_json(root/'receipts'/'completed.json',{'call':'completed','arm':arm,
                'item':'reconcile:fixture','repeat':0,'state':'succeeded','usage':{'input_tokens':20,'output_tokens':2}})
            with patch.object(bench,'OUT',root),patch.object(bench,'connections',return_value=[{'id':'0','provider':'openai'}]),\
                 patch.object(bench,'access_checked',return_value=True),\
                 patch.object(bench.concurrent.futures,'ProcessPoolExecutor') as executor:
                bench.run(SimpleNamespace(arms=[arm],only=None,sample=1,repeats=1,seed=1,limit=None))
            executor.return_value.submit.assert_not_called()
            record=json.loads((root/'calls.jsonl').read_text())
            self.assertTrue(record['recoveredReceipt'])
            self.assertEqual(record['usage']['input_tokens'],20)


if __name__=='__main__':unittest.main()

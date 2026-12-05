"""Compiler transport scope, rotation, failure/timeout and actual optional bundle parity."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rockingest_engine import assembly_session as transport

FIXTURE=r'''
import json,os,struct,sys,time
if sys.argv[1]=='legacy':
    sys.stdin.buffer.read(); sys.exit(0)
if sys.argv[1]=='badhandshake':
    sys.stdout.buffer.write(b'wrong');sys.stdout.buffer.flush();sys.stdin.buffer.read();sys.exit(0)
out=sys.stdout.buffer;inp=sys.stdin.buffer
out.write(b'RKAS1');out.flush()
while h:=inp.read(4):
    size=struct.unpack('!I',h)[0]; raw=inp.read(size); value=json.loads(raw)
    if value.get('fault')=='error':
        print('explicit fixture rejection',file=sys.stderr);sys.exit(5)
    if value.get('fault')=='stall':
        time.sleep(10)
    if value.get('fault')=='badframe':
        out.write(struct.pack('!I',0));out.flush();sys.exit(0)
    result=json.dumps({'pid':os.getpid(),'echo':value}).encode()
    out.write(struct.pack('!I',len(result))+result);out.flush()
'''


class CompilerSessionTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory(prefix='rockingest-compiler-session-test-');self.addCleanup(tmp.cleanup)
        self.script=Path(tmp.name)/'fixture.py';self.script.write_text(FIXTURE)
        self.command=[sys.executable,str(self.script),'normal']
    def request(self,value):
        raw=json.dumps(value).encode()
        response=transport.run('validateGraph',self.command,raw,2)
        return json.loads(response) if response is not None else None

    def test_context_reuses_only_bounded_children_but_every_input_is_fresh(self):
        self.assertIsNone(self.request({'a':1}))
        with patch.object(transport,'MAX_REQUESTS',2):
            with transport.session():
                first=self.request({'snapshot':'new'})
                self.assertEqual(first['echo'],{'snapshot':'new'})
                with transport.session():
                    second=self.request({'snapshot':'other'})
                    self.assertEqual(second['echo'],{'snapshot':'other'})
                    self.assertEqual(first['pid'],second['pid'])
                third=self.request({'snapshot':'new'})
                self.assertNotEqual(first['pid'],third['pid'])
                self.assertEqual(third['echo'],first['echo'])
                child=transport._current.get().child.process
                # Routing operations always use the ordinary cold path.
                self.assertIsNone(transport.run('checkParking',self.command,b'{}',2))
                self.assertIsNotNone(child.poll())
                fourth=self.request({'snapshot':'new'})
                self.assertNotEqual(third['pid'],fourth['pid'])
                remaining=transport._current.get().child.process
            self.assertIsNotNone(remaining.poll())
        self.assertIsNone(self.request({'a':1}))

    def test_exact_bytes_caps_and_age_rotate_without_replay(self):
        with patch.object(transport,'MAX_BYTES',24),transport.session():
            a=self.request({'x':'1234567890'})
            b=self.request({'x':'abcdefghij'})
            self.assertNotEqual(a['pid'],b['pid'])
            scope=transport._current.get()
            scope.child.started-=transport.MAX_AGE+1
            old=scope.child.process
            c=self.request({'x':'1234567890'})
            self.assertIsNotNone(old.poll());self.assertNotEqual(c['pid'],b['pid'])

    def test_rejected_frame_and_timeout_close_child_no_silent_retry(self):
        with transport.session():
            self.request({'x':1}); first=transport._current.get().child.process
            with self.assertRaises(transport.SessionFailed) as caught:
                self.request({'fault':'error'})
            self.assertEqual(caught.exception.returncode,5)
            self.assertIn(b'explicit fixture rejection',caught.exception.stderr)
            self.assertIsNotNone(first.poll());self.assertIsNone(transport._current.get().child)
            self.request({'fresh':1})
            first=transport._current.get().child.process
            with self.assertRaisesRegex(ValueError,'frame_bound'):
                self.request({'fault':'badframe'})
            self.assertIsNotNone(first.poll());self.assertIsNone(transport._current.get().child)
            self.request({'fresh':2})
            first=transport._current.get().child.process
            with self.assertRaises(subprocess.TimeoutExpired):
                transport.run('validateGraph',self.command,b'{"fault":"stall"}',.10)
            self.assertIsNotNone(first.poll());self.assertIsNone(transport._current.get().child)

    def test_legacy_or_wrong_handshake_may_fall_back_only_before_any_input(self):
        for mode in ('legacy','badhandshake'):
            with self.subTest(mode=mode),patch.object(transport,'HANDSHAKE_SECONDS',.12),transport.session():
                command=[*self.command[:-1],mode]
                self.assertIsNone(transport.run('validateGraph',command,b'{"fault":"stall"}',2))
                scope=transport._current.get()
                self.assertIsNone(scope.child);self.assertTrue(scope.disabled)
                self.assertIsNone(transport.run('validateGraph',self.command,b'{}',2))


@unittest.skipUnless(os.environ.get('ROCKINGEST_ASSEMBLER_TEST_BUNDLE'),'build real bundle separately')
class BundleTests(unittest.TestCase):
    def test_actual_bundle_cold_warm_errors_and_full_snapshot_validation(self):
        from rockingest_engine import climb_assembly as assembly
        bundle=Path(os.environ['ROCKINGEST_ASSEMBLER_TEST_BUNDLE'])
        # No factual source assertions; complete empty owner/reader inventory
        # exercises exact parse, source binding and changed source rejection.
        source='4b291a18-1120-4843-a66d-388b5962e33a'
        empty={'sourceId':source,'aliases':[],'boundaryRecords':[],'records':[],'heads':[],'imports':[]}
        request={'sourceId':source,'rows':[],'snapshot':empty,'settledSubjectIds':[],'pendingMediaSubjects':[],'photos':[]}
        invalid={**request,'snapshot':{**empty,'sourceId':'0f932594-2f94-4b09-9361-9714b3677207'}}
        next_good={**request,'snapshot':{**empty,'aliases':[['another-source','unknown']]}}
        with patch.object(assembly,'BUNDLE',bundle):
            expected=assembly.compiler('assemble',request)
            self.assertEqual(expected,[])
            with self.assertRaises(assembly.CompilerFailure) as cold:
                assembly.compiler('assemble',invalid)
            with assembly.compiler_session():
                self.assertEqual(assembly.compiler('assemble',request),expected)
                with self.assertRaises(assembly.CompilerFailure) as warm:
                    assembly.compiler('assemble',invalid)
                self.assertEqual(str(warm.exception),str(cold.exception))
                self.assertIn('assembly_source_binding',warm.exception.detail)
                self.assertEqual(assembly.compiler('assemble',next_good),[])

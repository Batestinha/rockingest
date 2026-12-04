"""Probe the exact pinned Codex CLI without provider credentials or a turn."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from climbing_ingest_worker.codex_environment import codex_review_exec_args
from rockingest_engine.subscription_client import codex_startup_failure, tool_free_codex_args


class Startup(unittest.TestCase):
    def test_fixed_codes_never_return_private_diagnostics(self):
        changed = 'Error loading config.toml: unknown configuration field `features.incremental_tools` in -c/--config override'
        self.assertEqual(codex_startup_failure('',changed),'agent_native_cli_configuration_invalid')
        self.assertEqual(codex_startup_failure('','Failed to read output schema file /private/schema: file not found'),
                         'agent_output_schema_invalid')
        self.assertEqual(codex_startup_failure('','bwrap: local filesystem unavailable'),'agent_native_cli_sandbox_unavailable')
        nested = 'Error: thread/start: failed to load AGENTS.md instructions for environment local: fs sandbox helper failed: bwrap: custom private path'
        self.assertEqual(codex_startup_failure('',nested),'agent_native_cli_sandbox_unavailable')
        self.assertIsNone(codex_startup_failure('{"type":"turn.started"}',changed))
        self.assertIsNone(codex_startup_failure('','subscription is currently unavailable'))

    @unittest.skipUnless(os.environ.get('GUIDE_PINNED_CODEX'),'requires local pinned binary')
    def test_pinned_cli_accepts_the_supported_override_set_before_schema_read(self):
        binary = Path(os.environ['GUIDE_PINNED_CODEX']).resolve()
        self.assertIn('0.159.3',subprocess.run([binary,'--version'],check=True,capture_output=True,text=True,timeout=4).stdout)
        with TemporaryDirectory(prefix='guide-native-parser-') as name:
            path = Path(name)
            home = path/'stage/runtime/user/codex'
            home.mkdir(parents=True)
            env = {'HOME':str(home.parent),'CODEX_HOME':str(home),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8',
                   'HTTPS_PROXY':'http://127.0.0.1:1','HTTP_PROXY':'http://127.0.0.1:1'}
            base = codex_review_exec_args([str(binary)],cwd=path,output_path=path/'no-output',codex_home=home,
                model='invalid-local-model',reasoning_effort='high',output_schema=path/'never-written-schema.json',
                canonical_auth_path=path/'no-credentials/auth.json')
            supported = tool_free_codex_args(base)
            old = [*supported[:-1],'-c','features.incremental_tools=false',supported[-1]]
            for args,expected in [(old,'agent_native_cli_configuration_invalid'),(supported,'agent_output_schema_invalid')]:
                with self.subTest(expected=expected):
                    result = subprocess.run(args,input='local parser only\n',text=True,capture_output=True,env=env,timeout=5)
                    self.assertNotEqual(result.returncode,0)
                    self.assertEqual(codex_startup_failure(result.stdout,result.stderr),expected)
            self.assertFalse((path/'no-output').exists())

    @unittest.skipUnless(os.environ.get('GUIDE_PINNED_CODEX'),'requires local pinned binary')
    def test_pinned_cli_starts_without_workspace_instruction_or_sandbox_helper(self):
        binary = Path(os.environ['GUIDE_PINNED_CODEX']).resolve()
        with TemporaryDirectory(prefix='guide-native-instructions-') as name:
            path = Path(name)
            home = path/'stage/runtime/user/codex'
            home.mkdir(parents=True)
            (path/'AGENTS.md').write_text('Local instruction sentinel.\n')
            schema = path/'schema.json'
            schema.write_text(json.dumps({'type':'object','additionalProperties':False,
                                        'properties':{'answer':{'type':'string'}},'required':['answer']}))
            # Deliberately omit bwrap from PATH and all credentials. Even a
            # transport using default endpoints is confined to a dead proxy.
            env = {'HOME':str(home.parent),'CODEX_HOME':str(home),'PATH':str(path),'LANG':'C.UTF-8',
                   'HTTPS_PROXY':'http://127.0.0.1:1','HTTP_PROXY':'http://127.0.0.1:1',
                   'https_proxy':'http://127.0.0.1:1','http_proxy':'http://127.0.0.1:1'}
            base = codex_review_exec_args([str(binary)],cwd=path,output_path=path/'no-output',codex_home=home,
                model='gpt-6.1-sol',output_schema=schema,canonical_auth_path=path/'no-credentials/auth.json')
            supported = tool_free_codex_args(base)
            old = [*supported[:-3],supported[-1]]
            result = subprocess.run(old,input='local only\n',text=True,capture_output=True,env=env,timeout=4)
            self.assertEqual(codex_startup_failure(result.stdout,result.stderr),'agent_native_cli_sandbox_unavailable')
            try:
                result = subprocess.run(supported,input='local only\n',text=True,capture_output=True,env=env,timeout=3)
                stdout = result.stdout
            except subprocess.TimeoutExpired as bounded:
                stdout = (bounded.stdout or b'').decode()
            self.assertIn('"type":"thread.started"',stdout)
            self.assertIn('"type":"turn.started"',stdout)

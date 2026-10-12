"""Run inside the isolated QA image; never against live promotion storage."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

spec = importlib.util.spec_from_file_location("promoter", Path(__file__).with_name("promote-parser.py"))
promoter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(promoter)


class PromotionBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Isolated QA")
        self.git("config", "user.email", "qa@example.invalid")
        self.write(promoter.SOURCE_PREFIX + "parser_version.py", 'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v7"\n')
        self.write(promoter.SOURCE_PREFIX + "parsers.py", "import re\ndef parse(text):\n    return text.strip()\n")
        self.base = self.commit()

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return promoter.git(self.repo, *args)

    def write(self, path, text):
        destination = self.repo / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Isolated fixture")
        return self.git("rev-parse", "HEAD")

    def candidate(self):
        self.write(promoter.SOURCE_PREFIX + "parser_version.py", 'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v8"\n')
        commit = self.commit()
        return {"baseCommit": self.base, "candidateCommit": commit, "candidateTree": self.git("rev-parse", "HEAD^{tree}")}

    def test_deployment_uses_guarded_scoped_builds_and_cleans_after_failure(self):
        state=self.root/'state';state.mkdir(mode=0o700)
        guard=self.root/'guard';guard.touch()
        calls=[]
        def command(*args,**kwargs):
            calls.append(args)
            if args[0]==str(guard):raise RuntimeError('injected_deployment_failure')
            return ''
        checkpoint={'commit':'a'*40,'images':{'ingestion':'sha256:'+'a'*64,'automation':'sha256:'+'b'*64}}
        with patch.object(promoter,'STATE',state),patch.object(promoter,'BUILD_GUARD',guard),\
             patch.object(promoter,'run',side_effect=command):
            with self.assertRaisesRegex(RuntimeError,'injected_deployment_failure'):
                promoter.deploy_candidate(self.repo,str(uuid4()),checkpoint)
        create,deploy,remove=calls
        self.assertEqual(create[:4],('docker','buildx','create','--name'))
        self.assertEqual(remove,('docker','buildx','rm',create[4]))
        self.assertIn('--expected-growth-gib',deploy)
        self.assertIn('ingestion='+checkpoint['images']['ingestion'],deploy)
        self.assertIn('automation='+checkpoint['images']['automation'],deploy)
        self.assertEqual(deploy[deploy.index('--builder')+1],create[4])
        self.assertEqual(deploy[deploy.index('--expected-current')+1],checkpoint['commit'])
        self.assertFalse(Path(deploy[deploy.index('--scratch-root')+1]).exists())
        receipt=json.loads(next(state.glob('*.json')).read_text())
        self.assertTrue(receipt['builderRemoved'])
        self.assertTrue(receipt['scratchRemoved'])

    def test_valid_bounded_parser_change(self):
        self.write(promoter.SOURCE_PREFIX + "parsers.py", "import re\ndef parse(text):\n    return text.rstrip()\n")
        request = self.candidate()
        self.assertEqual(set(promoter.validate_tree(self.repo, request)),
                         {promoter.SOURCE_PREFIX + "parser_version.py", promoter.SOURCE_PREFIX + "parsers.py"})

    def test_application_and_permission_changes_are_rejected(self):
        self.write("apps/api/src/server.ts", "// outside parser authority\n")
        with self.assertRaisesRegex(RuntimeError, "promotion_changed_path"):
            promoter.validate_tree(self.repo, self.candidate())

    def test_new_imports_are_rejected(self):
        self.write(promoter.SOURCE_PREFIX + "parsers.py", "import re\nimport os\n")
        with self.assertRaisesRegex(RuntimeError, "promotion_new_import"):
            promoter.validate_tree(self.repo, self.candidate())

    def test_dynamic_execution_is_rejected(self):
        self.write(promoter.SOURCE_PREFIX + "parsers.py", "import re\ndef parse(text):\n    return eval(text)\n")
        with self.assertRaisesRegex(RuntimeError, "promotion_dynamic_execution"):
            promoter.validate_tree(self.repo, self.candidate())

    def test_symlink_cannot_replace_parser(self):
        path = self.repo / (promoter.SOURCE_PREFIX + "parsers.py")
        path.unlink()
        path.symlink_to("parser_version.py")
        with self.assertRaisesRegex(RuntimeError, "promotion_file_type"):
            promoter.validate_tree(self.repo, self.candidate())

    def test_version_must_advance_exactly_once(self):
        request = self.candidate()
        self.write(promoter.SOURCE_PREFIX + "parser_version.py", 'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v10"\n')
        self.git("add", ".")
        self.git("commit", "--amend", "-qm", "Invalid version")
        request.update(candidateCommit=self.git("rev-parse", "HEAD"), candidateTree=self.git("rev-parse", "HEAD^{tree}"))
        with self.assertRaisesRegex(RuntimeError, "promotion_parser_version"):
            promoter.validate_tree(self.repo, request)

    def test_controller_bound_bundle_and_protected_fixture(self):
        directory = self.root / "request"
        (directory / "fixtures").mkdir(parents=True)
        bundle = b"opaque git bundle bound by controller SHA"
        fixture = json.dumps({"schemaVersion":"captured-route-fixture.v1",
            "sourceDocumentId":str(uuid4()),"sourcePageId":str(uuid4())}).encode()
        request = {"schemaVersion": "rockingest.parser-promotion.v1", "runId": str(uuid4()),
                   "baseCommit": self.base, "candidateCommit": "a" * 40, "candidateTree": "b" * 40,
                   "bundleSha256": hashlib.sha256(bundle).hexdigest(), "bundleBytes": len(bundle),
                   "fixtures": [{"name": "fixture-1.json", "bytes": len(fixture), "sha256": hashlib.sha256(fixture).hexdigest()}]}
        row = {"id": request["runId"], "commit_sha": request["candidateCommit"], "candidate_tree": request["candidateTree"],
               "promotion_bundle_sha256": request["bundleSha256"]}
        for path, data in ((directory / "request.json", json.dumps(request).encode()),
                           (directory / "candidate.bundle", bundle), (directory / "fixtures/fixture-1.json", fixture)):
            path.write_bytes(data)
            path.chmod(0o400)
        self.assertEqual(promoter.validate_request(directory, row, self.base), request)
        with self.assertRaisesRegex(RuntimeError, "promotion_stale_base"):
            promoter.validate_request(directory, row, "c" * 40)
        (directory / "candidate.bundle").chmod(0o600)
        (directory / "candidate.bundle").write_bytes(b"different bundle")
        (directory / "candidate.bundle").chmod(0o400)
        with self.assertRaisesRegex(RuntimeError, "promotion_bundle_hash"):
            promoter.validate_request(directory, row, self.base)

    def test_component_binding_cannot_omit_source_work_or_edition(self):
        directory = self.root / "request"
        (directory / "fixtures").mkdir(parents=True)
        bundle = b"opaque controller-bound fixture bundle"
        fixture = {"schemaVersion":"extraction-component-fixture.v1",
            "sourceDocumentId":str(uuid4()),"sourcePageId":str(uuid4())}
        request = {"schemaVersion":"rockingest.parser-promotion.v1","runId":str(uuid4()),
            "baseCommit":self.base,"candidateCommit":"a"*40,"candidateTree":"b"*40,
            "bundleSha256":hashlib.sha256(bundle).hexdigest(),"bundleBytes":len(bundle),"fixtures":[]}
        row = {"id":request["runId"],"commit_sha":request["candidateCommit"],
            "candidate_tree":request["candidateTree"],"promotion_bundle_sha256":request["bundleSha256"]}
        for fields in ({}, {"sourceWorkId":str(uuid4())},
                       {"sourceWorkId":str(uuid4()),"editionAssertionId":str(uuid4())}):
            value=json.dumps({**fixture,**fields}).encode()
            request["fixtures"]=[{"name":"fixture-1.json","bytes":len(value),"sha256":hashlib.sha256(value).hexdigest()}]
            for path,data in ((directory/"request.json",json.dumps(request).encode()),
                              (directory/"candidate.bundle",bundle),(directory/"fixtures/fixture-1.json",value)):
                if path.exists():path.chmod(0o600)
                path.write_bytes(data);path.chmod(0o400)
            if "editionAssertionId" in fields:
                self.assertEqual(promoter.validate_request(directory,row,self.base),request)
            else:
                with self.assertRaisesRegex(RuntimeError,"promotion_fixture_source_context"):
                    promoter.validate_request(directory,row,self.base)

    def test_private_receipt_is_replaced_atomically(self):
        path = self.root / "receipt.json"
        promoter.save_receipt(path, {"commit": self.base, "state": "verified"})
        promoter.save_receipt(path, {"commit": self.base, "state": "deployed"})
        self.assertEqual(json.loads(promoter.private_bytes(path, 65536))["state"], "deployed")
        path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "promotion_input_permissions"):
            promoter.private_bytes(path, 65536)

    def test_command_drains_both_streams_before_large_stdin(self):
        script = "import sys;sys.stderr.write('e'*100000);sys.stderr.flush();sys.stdout.write(str(len(sys.stdin.read())))"
        self.assertEqual(promoter.run(sys.executable, "-c", script, input="x" * 200000, timeout=5), "200000")

    def test_staged_source_crops_match_the_protected_inventory(self):
        crops = self.root / "crops"
        crops.mkdir()
        contents = b"bounded native crop bytes"
        digest = hashlib.sha256(contents).hexdigest()
        path = crops / (digest + ".png")
        path.write_bytes(contents)
        self.assertEqual(promoter.validate_staged_evidence(crops, {digest}), 1)
        with self.assertRaisesRegex(RuntimeError, "promotion_fixture_crop_inventory"):
            promoter.validate_staged_evidence(crops, {"f" * 64})
        path.write_bytes(b"changed source evidence")
        with self.assertRaisesRegex(RuntimeError, "promotion_fixture_crop_hash"):
            promoter.validate_staged_evidence(crops, {digest})

    def test_staged_source_crops_reject_links_and_unexpected_files(self):
        crops = self.root / "crops"
        crops.mkdir()
        digest = hashlib.sha256(b"evidence").hexdigest()
        original = self.root / "original"
        original.write_bytes(b"evidence")
        path = crops / (digest + ".png")
        path.symlink_to(original)
        with self.assertRaisesRegex(RuntimeError, "promotion_fixture_crop_path"):
            promoter.validate_staged_evidence(crops, {digest})
        path.unlink()
        (crops / "unbound.png").write_bytes(b"evidence")
        with self.assertRaisesRegex(RuntimeError, "promotion_fixture_crop_path"):
            promoter.validate_staged_evidence(crops, {digest})

    def test_command_output_and_time_are_bounded(self):
        with self.assertRaisesRegex(RuntimeError, "promotion_output_bound"):
            promoter.run(sys.executable, "-c", "import sys;sys.stderr.write('x'*5000000)", timeout=5)
        with self.assertRaisesRegex(RuntimeError, "promotion_command_timeout"):
            promoter.run(sys.executable, "-c", "import time;time.sleep(5)", timeout=0.1)

    def test_independent_check_failure_retains_bounded_stderr_without_changing_other_commands(self):
        command=[sys.executable,'-c',"import sys;sys.stderr.write('route assertion: expected 6a+');sys.exit(1)"]
        with self.assertRaises(promoter.VerificationFailure) as failure:
            promoter.run(*command,verification=True)
        self.assertEqual(str(failure.exception),'promotion_regression_failed')
        self.assertIn('expected 6a+',failure.exception.feedback)
        with self.assertRaisesRegex(RuntimeError,'promotion_command_failed') as other:
            promoter.run(*command)
        self.assertNotIsInstance(other.exception,promoter.VerificationFailure)
        self.assertEqual(len(promoter.VerificationFailure('x'*20000).feedback),16000)

    def test_verifier_infrastructure_failure_retries_without_resynthesizing_the_candidate(self):
        for code,detail in [(125,'exec unavailable'),(1,'Error response from daemon: service unavailable')]:
            with self.subTest(code=code,detail=detail), self.assertRaises(RuntimeError) as error:
                promoter.run(sys.executable,'-c',f'import sys;sys.stderr.write({detail!r});sys.exit({code})',verification=True)
            self.assertNotIsInstance(error.exception,promoter.VerificationFailure)

    def test_verification_output_and_execution_bounds_reject_the_candidate(self):
        for program in ["import sys;sys.stderr.write('x'*5000000)","import time;time.sleep(5)"]:
            with self.subTest(program=program), self.assertRaises(promoter.VerificationFailure):
                promoter.run(sys.executable,'-c',program,verification=True,timeout=.2)


class RollbackBindingTest(unittest.TestCase):
    def setUp(self):
        self.row={"id":str(uuid4()),"patch_run_id":str(uuid4()),"commit_sha":"b"*40,"promotion_bundle_sha256":"c"*64}
        self.receipt={"contract":"rockingest.parser-promotion.receipt.v1","actorKind":"machine","state":"deployed",
            "runId":self.row["patch_run_id"],"commit":self.row["commit_sha"],"baseCommit":"a"*40,
            "bundleSha256":self.row["promotion_bundle_sha256"],"priorRelease":{"commit":"a"*40,"tree":"d"*40,
                "images":{role:"sha256:"+"e"*64 for role in promoter.IMAGE_KEYS}}}

    def test_rollback_accepts_only_the_activated_candidate_or_exact_prior_resume(self):
        for active in ("b"*40,"a"*40):
            self.assertEqual(promoter.validate_rollback_binding(self.row,self.receipt,active),self.receipt["priorRelease"])
        with self.assertRaisesRegex(RuntimeError,"rollback_stale_release"):
            promoter.validate_rollback_binding(self.row,self.receipt,"f"*40)

    def test_rollback_cannot_use_another_candidate_receipt(self):
        for field,value in (("runId",str(uuid4())),("commit","f"*40),("bundleSha256","f"*64),("state","restoring")):
            with self.assertRaisesRegex(RuntimeError,"rollback_receipt_binding"):
                promoter.validate_rollback_binding(self.row,{**self.receipt,field:value},"b"*40)

    def test_rollback_requires_all_immutable_image_identities_and_original_source_tree(self):
        for checkpoint in ({}, {**self.receipt["priorRelease"],"commit":"f"*40},
            {**self.receipt["priorRelease"],"tree":"main"},
            {**self.receipt["priorRelease"],"images":{"api":"mutable:tag"}}):
            with self.assertRaisesRegex(RuntimeError,"rollback_checkpoint_binding"):
                promoter.validate_rollback_binding(self.row,{**self.receipt,"priorRelease":checkpoint},"b"*40)

    def test_rollback_drill_reuses_exact_images_and_retains_both_receipts(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary);current=root/'current';current.mkdir()
            state=root/'state';state.mkdir()
            (state/('rollback-'+self.row['id'])).mkdir()
            metadata=current/'.direct-source.json'
            metadata.write_text(json.dumps({'commit':'b'*40}))
            original=state/(self.row['patch_run_id']+'.receipt.json')
            promoter.save_receipt(original,self.receipt)
            before=original.read_bytes();commands=[];statements=[]
            def command(*args,**kwargs):
                commands.append(args)
                if args[:3]==('docker','image','inspect'):return args[3]
                self.assertIn('deploy',args)
                self.assertNotIn('--role',args)
                self.assertEqual(args[args.index('--expected-current')+1],json.loads(metadata.read_text())['commit'])
                self.assertEqual(args.count('--reuse'),len(promoter.IMAGE_KEYS))
                for role,image in self.receipt['priorRelease']['images'].items():
                    self.assertIn(role+'='+image,args)
                metadata.write_text(json.dumps({'commit':'a'*40}))
                return ''
            with patch.object(promoter,'STATE',state),patch.object(promoter,'CURRENT',current),\
                 patch.object(promoter,'git',return_value='d'*40),\
                 patch.object(promoter,'run',side_effect=command),patch.object(promoter,'sql',side_effect=statements.append):
                promoter.restore_parser_release(self.row)
                promoter.restore_parser_release(self.row)
            restored=json.loads((state/('rollback-'+self.row['id']+'.receipt.json')).read_text())
            self.assertEqual(restored['state'],'succeeded')
            self.assertEqual(restored['images'],self.receipt['priorRelease']['images'])
            self.assertEqual(original.read_bytes(),before)
            self.assertEqual(sum('deploy' in args for args in commands),2)
            self.assertIn("status='rolled_back'",statements[-1])


if __name__ == "__main__":
    unittest.main()

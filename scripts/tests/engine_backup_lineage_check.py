"""Actual bounded Restic integration, plus receipt fail-closed controls."""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("engine_backup_host", REPO / "ops/engine/backup-host.py")
HOST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOST)


class EngineBackupLineage(unittest.TestCase):
    def test_exact_receipt_binding_and_bad_metrics(self):
        with tempfile.TemporaryDirectory(prefix="engine-backup-receipt-") as temp:
            d = Path(temp)
            summary = {"message_type":"summary", "snapshot_id":"a"*64, "files_new":2, "files_changed":3,
                       "files_unmodified":4, "total_files_processed":9, "total_bytes_processed":100, "data_added":12}
            snapshot = {"hostname":HOST.SNAPSHOT_FAMILY, "tags":[HOST.SNAPSHOT_FAMILY],
                        "paths":list(HOST.SNAPSHOT_PATHS), "parent":"b"*64, "summary":dict(summary)}
            (d/"backup.jsonl").write_text(json.dumps({"message_type":"status"})+"\n"+json.dumps(summary)+"\n")
            (d/"snapshot.json").write_text(json.dumps(snapshot))
            (d/"parent-selection.json").write_text(json.dumps({"parentSnapshotId":"b"*64}))
            got = HOST.backup_lineage(d, HOST.backup_summary(d))
            self.assertEqual(got["parentSnapshotId"], "b"*64)
            self.assertEqual((got["filesNew"],got["filesChanged"],got["filesUnmodified"]),(2,3,4))
            for key,value in (("hostname","foreign"),("tags",["foreign"]),("paths",["/other"])):
                (d/"snapshot.json").write_text(json.dumps({**snapshot,key:value}))
                with self.assertRaisesRegex(ValueError,"scope_invalid"):HOST.backup_lineage(d,summary)
            (d/"snapshot.json").write_text(json.dumps({**snapshot,"parent":"a"*64}))
            with self.assertRaisesRegex(ValueError,"parent_readback_invalid"):HOST.backup_lineage(d,summary)
            (d/"snapshot.json").write_text(json.dumps({**snapshot,"summary":{**summary,"files_unmodified":5}}))
            with self.assertRaisesRegex(ValueError,"summary_invalid"):HOST.backup_lineage(d,summary)
            wrong={**summary,"total_files_processed":8}
            (d/"snapshot.json").write_text(json.dumps({**snapshot,"summary":wrong}))
            with self.assertRaisesRegex(ValueError,"counts_invalid"):HOST.backup_lineage(d,wrong)
            (d/"backup.jsonl").write_text(json.dumps(summary)+"\n"+json.dumps(summary)+"\n")
            with self.assertRaisesRegex(ValueError,"summary_invalid"):HOST.backup_summary(d)

    @unittest.skipUnless(shutil.which("restic") and shutil.which("jq"), "native restic/jq unavailable")
    def test_actual_native_old_host_bridge_foreign_scope_incremental_and_restore(self):
        with tempfile.TemporaryDirectory(prefix="engine-backup-native-") as temp:
            root=Path(temp); source=root/"evidence"; source.mkdir(); work=root/"work";work.mkdir()
            for i in range(7):
                (source/f"body-{i}").write_bytes(bytes([i])*2048+b"synthetic")
            dump=root/"synthetic.dump";dump.write_bytes(b"synthetic isolated PostgreSQL evidence fixture")
            foreign=root/"foreign";foreign.mkdir();(foreign/"body").write_text("must not become same parent")
            password=root/"password";password.write_text("isolated-local-test-passphrase");password.chmod(0o600)
            env={"PATH":os.environ["PATH"],"HOME":str(root),"LANG":"C.UTF-8","GOMAXPROCS":"1",
                 "RESTIC_REPOSITORY":str(root/"repository"),"RESTIC_PASSWORD_FILE":str(password)}
            def invoke(args):
                return subprocess.run(args,env=env,timeout=40,capture_output=True,check=True)
            def restic(*args):
                return invoke(["restic","--no-cache",*map(str,args)])
            def old(host, tag, paths):
                output=restic("backup","--json","--host",host,"--tag",tag,*paths).stdout
                summary=next(d for line in output.splitlines() if (d:=json.loads(line))["message_type"]=="summary")
                return summary,json.loads(restic("cat","snapshot",summary["snapshot_id"]).stdout)
            def production():
                invoke(["bash","-c",'source "$1"; shift; backup_engine_snapshot "$@"',"engine-backup",
                        str(REPO/"ops/engine/backup.sh"),str(work),*map(str,paths)])
                s=HOST.backup_summary(work)
                return s,HOST.backup_lineage(work,s,tuple(map(str,paths)))
            restic("init")
            paths=(source,dump)
            foreign_first,_=old("foreign-only-extra-tag",HOST.SNAPSHOT_FAMILY+",other",paths)
            first_snapshot,fresh=production()
            self.assertIsNone(fresh["parentSnapshotId"])
            self.assertEqual(fresh["filesNew"],8)
            old1,snap1=old("old-random-container-one",HOST.SNAPSHOT_FAMILY,paths)
            old2,snap2=old("old-random-container-two",HOST.SNAPSHOT_FAMILY,paths)
            self.assertNotIn("parent",snap1)
            self.assertNotIn("parent",snap2)
            self.assertEqual(old2["files_new"],8)
            foreign_tag,_=old("foreign-newer-host","unrelated-workflow",paths)
            foreign_extra_tag,_=old("foreign-extra-tag",HOST.SNAPSHOT_FAMILY+",unrelated-workflow",paths)
            foreign_path,_=old("foreign-different-paths",HOST.SNAPSHOT_FAMILY,(source,foreign))
            one,first=production()
            self.assertEqual(first["parentSnapshotId"],old2["snapshot_id"])
            self.assertNotIn(first["parentSnapshotId"],[foreign_tag["snapshot_id"],foreign_extra_tag["snapshot_id"],foreign_path["snapshot_id"]])
            self.assertEqual((first["filesNew"],first["filesChanged"],first["filesUnmodified"]),(0,0,8))
            # Distinguish one real changed file and one genuinely new file.
            (source/"body-0").write_bytes(b"updated source content from publisher")
            (source/"new-body").write_bytes(b"new frozen source")
            two,second=production()
            self.assertEqual(second["parentSnapshotId"],one["snapshot_id"])
            self.assertEqual((second["filesNew"],second["filesChanged"],second["filesUnmodified"]),(1,1,7))
            third_id,third=production()
            self.assertEqual(third["parentSnapshotId"],two["snapshot_id"])
            self.assertEqual((third["filesNew"],third["filesChanged"],third["filesUnmodified"]),(0,0,9))
            recovery=root/"restore"
            restic("restore",third_id["snapshot_id"],"--target",recovery)
            for original in [*source.iterdir(),dump]:
                restored=recovery/original.relative_to("/")
                self.assertEqual(restored.read_bytes(),original.read_bytes())
            # All old and unrelated snapshots remain available; no retention
            # or grouping rewrite took place.
            for keep in (foreign_first,first_snapshot,old1,old2,foreign_tag,foreign_extra_tag,foreign_path):
                self.assertTrue(restic("cat","snapshot",keep["snapshot_id"]).stdout)


if __name__=="__main__":
    unittest.main()

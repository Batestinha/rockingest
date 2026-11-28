import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('schema_deploy',Path(__file__).with_name('deploy.py'))
deploy=importlib.util.module_from_spec(spec);spec.loader.exec_module(deploy)


class EngineSchemaTest(unittest.TestCase):
    def setUp(self):
        self.directory=self.enterContext(tempfile.TemporaryDirectory());self.root=Path(self.directory)
        source=self.root/'engine/rockingest_engine';source.mkdir(parents=True)
        (source/'db.py').write_text('SCHEMA_VERSION = 74\n')
        self.backup=self.root/'backup.dump';self.backup.write_bytes(b'PGDMPfixture');self.backup.chmod(0o600)
        self.receipt=self.root/'receipt.json'
        self.value={'schemaVersion':'rockingest.engine-schema-qualification.v1','commit':'a'*40,'from':73,'to':74,
            'restoredSchema':74,'ledgerCountsPreserved':True,'imageId':'sha256:'+'b'*64,
            'backup':{'path':str(self.backup),'sha256':deploy.file_sha256(self.backup),'bytes':self.backup.stat().st_size}}
        self.enterContext(patch.object(deploy,'DATABASE_BACKUPS',self.root))
        self.installed=73
        self.enterContext(patch.object(deploy,'run',side_effect=self.command))

    def command(self,*args,**kwargs):
        if args[1]=='exec':return str(self.installed)
        return json.dumps({'Id':'sha256:'+'b'*64,'Config':{'Labels':{'org.opencontainers.image.revision':'a'*40}}})

    def check(self):
        self.receipt.write_text(json.dumps(self.value));self.receipt.chmod(0o600)
        return deploy.engine_schema_receipt(self.root,'a'*40,'candidate',self.receipt)

    def test_upgrade_requires_exact_backup_restore_and_can_resume_after_schema_commit(self):
        with self.assertRaisesRegex(RuntimeError,'--engine-schema-receipt'):
            deploy.engine_schema_receipt(self.root,'a'*40,'candidate',None)
        self.assertEqual(self.check(),self.value)
        self.installed=74
        self.assertEqual(self.check(),self.value)
        self.backup.write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError,'does not match'):self.check()

    def test_wrong_image_missing_restore_and_downgrade_fail_before_activation(self):
        for key,value in [('imageId','sha256:'+'c'*64),('restoredSchema',73),('ledgerCountsPreserved',False),('commit','d'*40)]:
            with self.subTest(key=key):
                original=self.value[key];self.value[key]=value
                with self.assertRaisesRegex(RuntimeError,'does not match'):self.check()
                self.value[key]=original
        self.installed=75
        with self.assertRaisesRegex(RuntimeError,'downgrade'):self.check()


if __name__=='__main__':unittest.main()

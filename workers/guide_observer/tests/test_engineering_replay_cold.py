"""Local controls for the independently operated physical replay; no Docker."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase,mock

import engineering_replay_cold as c
import engineering_replay_read as read
import engineering_replay_run as runner


def sh(raw):return hashlib.sha256(raw).hexdigest()


class Cold(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def item(self,path,body):
        if not isinstance(body,bytes):body=json.dumps(body,sort_keys=True,separators=(',',':')).encode()
        path.write_bytes(body);return {'path':str(path),'bytes':len(body),'sha256':sh(body)}
    def test_frozen_manifest_all_intersecting_shards(self):
        shards=[]
        files={}
        for name,bounds in [('near',[-10,38,-9,39]),('border',[-9,38,-8,39]),('foreign',[1,2,3,4])]:
            file=self.root/(name+'.json')
            obj={'releaseId':'release-1','shardId':name,'bounds':bounds}
            item=self.item(file,obj);files[name]=item
            shards.append({'shardId':name,'bounds':bounds,'sha256':item['sha256'],'byteSize':item['bytes'],
                           'path':'approach-network/release-1/'+name+'.json'})
        manifest={'contract':'topomare.rockdev.approach-network.v1','releaseId':'release-1','shards':shards}
        m=self.item(self.root/'manifest.json',manifest)
        spec={'manifest':m,'releaseId':'release-1','manifestSha256':m['sha256'],
              'sourceBounds':[[-9.5,38.3,-8.9,38.7]],'shards':{k:files[k] for k in ('near','border')}}
        result=c.geography(spec,self.root/'frozen')
        self.assertEqual(result['shards'],['border','near'])
        self.assertFalse((self.root/'frozen/approach-network/release-1/foreign.json').exists())
        spec['shards'].pop('border')
        with self.assertRaisesRegex(c.physical.PhysicalError,'incomplete_scoped_shards'):c.geography(spec,self.root/'bad')
    def test_exact_runtime_archive_no_git_or_reference(self):
        repo=self.root/'repo';repo.mkdir()
        subprocess.run(['git','-C',repo,'init','-q'],check=True)
        for name in ['engine/rockingest_engine/main.py','workers/ingestion/src/runner.py','workers/web_capture/src/worker.py',
                     'workers/guide_observer/src/observer.py','scripts/qualification/normal.py',
                     'scripts/qualification/gold/secret.py','scripts/qualification/baselines/secret.py',
                     'scripts/qualification/answers.json']:
            p=repo/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('test fixture\n')
        subprocess.run(['git','-C',repo,'add','.'],check=True)
        subprocess.run(['git','-C',repo,'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],check=True)
        commit=subprocess.check_output(['git','-C',repo,'rev-parse','HEAD']).decode().strip()
        tree=subprocess.check_output(['git','-C',repo,'rev-parse','HEAD^{tree}']).decode().strip()
        assembler=self.item(self.root/'assembler.mjs',b'/* test fixture only */')
        proof=self.item(self.root/'receipt.json',{'commit':commit,'tree':tree,'assemblerSha256':assembler['sha256']})
        dest=self.root/'runtime'
        runtime=c.emit_runtime(repo,commit,tree,assembler,proof,dest)
        self.assertTrue(c.verify_runtime(dest,runtime,commit,tree))
        self.assertFalse((dest/'.git').exists())
        self.assertFalse((dest/'scripts/qualification/gold').exists())
        self.assertFalse((dest/'scripts/qualification/answers.json').exists())
        (dest/'scripts/qualification/normal.py').chmod(0o644)
        (dest/'scripts/qualification/normal.py').write_text('changed')
        with self.assertRaisesRegex(c.physical.PhysicalError,'runtime_bytes_changed'):c.verify_runtime(dest,runtime,commit,tree)
    def test_observer_exact_current_inventory_no_capability_export(self):
        db=self.root/'observer.sqlite';con=sqlite3.connect(db)
        con.executescript('''CREATE TABLE observed_editions(source,edition,original_sha256);
          CREATE TABLE sections(source,edition,section,inventory,last_complete,item_count,status,error);
          CREATE TABLE holds(key,source,edition,section,state,first_seen,last_progress,observation);
          CREATE TABLE observed_evidence(capability);
          INSERT INTO observed_evidence VALUES('private-grant-not-for-report');
          INSERT INTO observed_editions VALUES('source','edition','digest');
          INSERT INTO sections VALUES('source','edition','a','inventory',100,10,'active',NULL);
          INSERT INTO holds VALUES('hold','source','edition','a','open',20,30,'{"hold":{"code":"observed_hold"}}');''')
        con.commit();con.close()
        active={'sourceId':'source','editionId':'edition','originalSha256':'digest'}
        out=runner.observer_summary(db,active,{'a':'inventory'},100)
        self.assertTrue(out['complete'])
        self.assertNotIn('private-grant',json.dumps(out))
        self.assertFalse(runner.observer_summary(db,active,{'a':'other'},100)['complete'])
        self.assertFalse(runner.observer_summary(db,active,{'a':'inventory'},101)['complete'])
    def test_all_pages_scope_and_real_settlement_guards(self):
        b={'versionId':'edition','totalEntries':2,'sections':[{'section':'a'}],
           'runs':[{'state':'blocked'}]}
        one={**b,'entries':[{'section':'a','subjectId':'one'}]};two={**b,'entries':[{'section':'a','subjectId':'two'}]}
        with mock.patch.object(read,'get',side_effect=[(one,{}),(two,{})]):
            ledger,pages=read.source_ledger(None,'source','edition',{'a'});self.assertEqual(len(ledger['entries']),2);self.assertEqual(len(pages),2)
        with mock.patch.object(read,'get',side_effect=[(one,{}),(one,{})]):
            with self.assertRaisesRegex(ValueError,'duplicate_entry'):read.source_ledger(None,'source','edition',{'a'})
        with mock.patch.object(read,'get',side_effect=[(one,{}),(two,{})]):
            with self.assertRaisesRegex(ValueError,'enrolled_sections'):read.source_ledger(None,'source','edition',{'a','other'})
    def test_actual_stock_template_and_credential_scope(self):
        # These two exact retained helper paths are optional on portable CI.
        campaign=Path('/home/sidecar/work/import-controls/baia-campaign.l8rXtA9w')
        a=campaign/'baia-current-cold-native-r5/stack-fresh-corrected.py'
        b=campaign/'baia-current-cold-v2/private_credentials.py'
        if not a.is_file() or not b.is_file():self.skipTest('actual retained stock fixture unavailable')
        stage=Path('/srv/topomare-hot/staging/rk-engineering-replay-local-test')
        source=c.stock_source(a,stage,'a'*64)
        compile(source,'stock-template','exec')
        self.assertIn("paused=true",source)
        self.assertIn("frozen-geography",source)
        self.assertNotIn("shutil.copyfile(ARCHIVE,pdf)",source)
        self.assertIn("CLIMBING_PLATFORM_ORIGIN=https://platform:8443",source)
        creds=c.stock_credentials(b,stage,'a'*64);compile(creds,'credential-template','exec')
        self.assertIn("ORIGINAL='aaaaaaaa",creds)

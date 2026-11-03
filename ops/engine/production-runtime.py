#!/usr/bin/env python3
"""Owner-authorized production qualification; host Git/Docker orchestration only.

The ordinary direct-release main policy is unchanged. This adapter admits the
one explicitly authorized engine baseline and independently verified parser
descendants. It shares the direct-release lock, source store and environment.
"""
import argparse
import datetime
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from uuid import uuid4

DATABASE='rockingest_engine_v1'
# The consumer allows 1500 s per runtime call; leave room for backup/restore.
DRAIN_SECONDS=1080
DB_CONTAINER='rockingest-database-1'
SERVICES=('engine','inference-a','inference-b')
COMPOSE_FILES=('ops/production/compose.yaml','/etc/topomare/rockingest/compose.security.yaml',
               'ops/production/compose.agent-sandbox.yaml','ops/production/compose.activity.yaml',
               'ops/production/compose.engine.yaml')
COUNT_SQL="""SELECT json_build_object('schema',(SELECT max(version) FROM engine_schema),
 'facts',(SELECT count(*) FROM facts),'decisions',(SELECT count(*) FROM decisions),
 'attempts',(SELECT count(*) FROM agent_attempts),'units',(SELECT count(*) FROM units),
 'parserJobs',(SELECT count(*) FROM parser_improvement_jobs),
 'parserReleases',(SELECT count(*) FROM parser_releases))"""


def run(args,*,data=None,timeout=180):
    result=subprocess.run(args,input=data,capture_output=True,timeout=timeout)
    if result.returncode:raise RuntimeError('production_runtime_command_failed')
    return result.stdout.decode().strip()


def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name('.'+path.name+'.'+uuid4().hex)
    try:
        with temporary.open('x') as stream:
            os.fchmod(stream.fileno(),0o600);json.dump(value,stream);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def private_json(path):
    path=Path(path)
    if path.is_symlink() or path.stat().st_uid!=0 or stat.S_IMODE(path.stat().st_mode)!=0o600:
        raise ValueError('production_runtime_configuration_permissions')
    return json.loads(path.read_text())


def validate(config,authorization,request):
    if config.get('mode')!='production-qualification' or authorization.get('scope')!='rockingest.production-qualification.v1' or authorization.get('enabled') is not True:
        raise ValueError('production_runtime_not_authorized')
    for key in ('stateDir','repository'):
        if config[key]!=authorization.get(key):raise ValueError('production_runtime_authorization_binding')
    if config.get('runtimeCommand')!=authorization.get('runtimeCommand'):
        raise ValueError('production_runtime_authorization_binding')
    if config.get('databaseUrlFile')!='/etc/topomare/rockingest/secrets/engine-database-url':
        raise ValueError('production_runtime_database_binding')
    root=Path(config['stateDir']).resolve(strict=True);destination=Path(request['stateDir']).resolve(strict=True)
    if destination==root or not destination.is_relative_to(root):raise ValueError('production_runtime_path_invalid')
    for key in ('commit','baseCommit'):
        if not re.fullmatch('[a-f0-9]{40}',request[key]):raise ValueError('production_runtime_commit_invalid')
    for key in ('image','baseImage'):
        if not re.fullmatch('sha256:[a-f0-9]{64}',request[key]):raise ValueError('production_runtime_image_invalid')
    if request['action'] not in ('preflight','checkpoint','stage','resume'):raise ValueError('production_runtime_action_invalid')
    return root,destination


class Runtime:
    def __init__(self,config,authorization,request,direct):
        self.root,self.destination=validate(config,authorization,request)
        self.config=config;self.authorization=authorization;self.request=request;self.direct=direct
        self.repository=Path(config['repository']);self.checkpoint_path=self.destination/'runtime-checkpoint.json'
        # A pause this runtime imposed outlives a failed activation. Another
        # job must not mistake it for an owner pause (2026-10-24: a draining
        # checkpoint's pause was inherited and production stayed paused).
        self.pause_owner=self.root/'runtime-pause.json'

    def sql(self,statement,database=DATABASE):
        return run(['docker','exec','-i',DB_CONTAINER,'psql','-XqAt','-U','climbing','-d',database,
                    '-v','ON_ERROR_STOP=1'],data=statement.encode())

    def quiet(self):
        if self.sql('SELECT paused FROM settings WHERE id=1')!='t':raise ValueError('production_runtime_pause_required')
        if int(self.sql("SELECT count(*) FROM agent_attempts WHERE state='running'")):
            raise ValueError('production_runtime_draining')

    def live_engine_image(self):
        env=self.direct.read_env()
        return run(['docker','image','inspect',env['ROCKINGEST_ENGINE_IMAGE'],'--format','{{.Id}}']).strip()

    def preflight(self):
        # A promotion is built from one engine image. It can land only on that
        # image, whatever web-only releases happened since. Refuse a stale one
        # before pausing anything (2026-11-03: a stale job held production
        # paused for 1h52 while it retried).
        if self.live_engine_image() not in (self.request['baseImage'],self.request['image']):
            raise ValueError('production_runtime_release_base_changed')
        return {'action':'preflight','ok':True}

    def release_own_pause(self):
        # Before the activation barrier nothing has changed, so a failed stage
        # must not keep production paused until a retry happens to succeed.
        if (self.destination/'runtime-activation-barrier.json').exists() or not self.checkpoint_path.exists():return
        saved=json.loads(self.checkpoint_path.read_text())
        if saved.get('wasPaused'):return
        self.sql('UPDATE settings SET paused=false WHERE id=1 AND revision='+str(int(saved['settingsRevision'])))
        self.pause_owner.unlink(missing_ok=True)

    def checkpoint(self):
        self.preflight()
        if self.checkpoint_path.exists():saved=json.loads(self.checkpoint_path.read_text())
        else:
            paused=self.sql('SELECT paused FROM settings WHERE id=1')=='t'
            if paused and self.pause_owner.exists():
                paused=json.loads(self.pause_owner.read_text())['wasPaused']
            saved={'action':'checkpoint','ok':False,'wasPaused':paused,
                   'settingsRevision':int(self.sql('SELECT revision FROM settings WHERE id=1')),
                   'commit':self.request['commit'],'baseImage':self.request['baseImage'],
                   'backupVerified':False,'restoreVerified':False}
            save(self.checkpoint_path,saved)
        if saved['commit']!=self.request['commit']:raise ValueError('production_runtime_checkpoint_changed')
        if not saved['wasPaused'] and not self.pause_owner.exists():
            save(self.pause_owner,{'wasPaused':False,'commit':saved['commit'],'jobId':self.request['jobId']})
        self.sql('UPDATE settings SET paused=true WHERE id=1')
        # Wait for the drain here. Failing at once left production paused with
        # nothing scheduled to retry while paused (2026-10-24, twice).
        deadline=time.monotonic()+DRAIN_SECONDS
        while True:
            try:
                self.quiet();break
            except ValueError as error:
                if str(error)!='production_runtime_draining':raise
                if time.monotonic()>=deadline:
                    if not saved['wasPaused']:
                        self.sql('UPDATE settings SET paused=false WHERE id=1 AND revision='+str(int(saved['settingsRevision'])))
                        self.pause_owner.unlink(missing_ok=True)
                    raise
                time.sleep(10)
        if saved['restoreVerified']:return saved
        try:
            return self.backup(saved)
        except Exception:
            # Hold no pause across a failed backup; a retry pauses and drains again.
            if not saved['wasPaused']:
                self.sql('UPDATE settings SET paused=false WHERE id=1 AND revision='+str(int(saved['settingsRevision'])))
                self.pause_owner.unlink(missing_ok=True)
            raise

    def backup(self,saved):
        """Dump, then prove a restore reproduces the counts the dump captured.

        Pausing stops native calls, not engine maintenance. Comparing a restore
        with live counts minutes later failed, and a retry reused that dump
        (2026-10-24). Counts taken just before and after the dump must agree.
        """
        dump=self.destination/'before-parser-release.dump'
        counts=saved.get('dumpCounts')
        if not dump.exists() or counts is None:
            for _ in range(3):
                before=json.loads(self.sql(COUNT_SQL))
                partial=dump.with_suffix('.dump.partial')
                with partial.open('wb') as stream:
                    os.fchmod(stream.fileno(),0o600)
                    subprocess.run(['docker','exec',DB_CONTAINER,'pg_dump','-U','climbing','-Fc',DATABASE],
                                   stdout=stream,stderr=subprocess.DEVNULL,check=True,timeout=600)
                    stream.flush();os.fsync(stream.fileno())
                if json.loads(self.sql(COUNT_SQL))==before:
                    os.replace(partial,dump);counts=before
                    saved['dumpCounts']=counts;save(self.checkpoint_path,saved);break
                partial.unlink(missing_ok=True)
            else:
                raise ValueError('production_runtime_backup_unstable')
        name='parser_restore_'+uuid4().hex
        resource={'name':name,'container':DB_CONTAINER,'created':False,'removed':False}
        ledger=self.destination/'restore-resource.json';save(ledger,resource)
        try:
            run(['docker','exec',DB_CONTAINER,'createdb','-U','climbing',name]);resource['created']=True;save(ledger,resource)
            with dump.open('rb') as stream:
                subprocess.run(['docker','exec','-i',DB_CONTAINER,'pg_restore','--exit-on-error','--no-owner','--no-acl',
                                '-U','climbing','-d',name],stdin=stream,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,check=True,timeout=600)
            actual=json.loads(self.sql(COUNT_SQL,name))
            if actual!=counts:
                dump.unlink(missing_ok=True);saved.pop('dumpCounts',None);save(self.checkpoint_path,saved)
                raise ValueError('production_runtime_restore_counts_changed')
            saved.update(ok=True,backupVerified=True,restoreVerified=True,counts=actual,backupPath=str(dump),
                         verifiedAt=datetime.datetime.now(datetime.timezone.utc).isoformat())
            save(self.checkpoint_path,saved);return saved
        finally:
            if resource['created']:
                run(['docker','exec',DB_CONTAINER,'dropdb','--if-exists','-U','climbing',name])
                resource['removed']=True;save(ledger,resource)

    def source(self):
        request=self.request;direct=self.direct
        if direct.git(self.repository,'status','--porcelain'):raise ValueError('production_runtime_repository_dirty')
        if request['commit']==self.authorization['initialCommit']:
            if request['image']!=self.authorization['initialImage']:raise ValueError('production_runtime_initial_image_changed')
        else:
            manifest=json.loads((self.destination/'request.json').read_text())
            if (manifest['candidateCommit'],manifest['baseCommit'])!=(request['commit'],request['baseCommit']):
                raise ValueError('production_runtime_promotion_binding')
            bundle=self.destination/'candidate.bundle'
            if direct.file_sha256(bundle)!=manifest['bundleSha256']:raise ValueError('production_runtime_bundle_changed')
            run(['git','-c','core.hooksPath=/dev/null','-C',str(self.repository),'fetch',str(bundle),
                 'refs/heads/local-promotion/'+request['jobId']])
            if direct.git(self.repository,'rev-parse','FETCH_HEAD')!=request['commit']:
                raise ValueError('production_runtime_candidate_changed')
            run(['git','-C',str(self.repository),'merge-base','--is-ancestor',request['baseCommit'],request['commit']])
            changed=direct.git(self.repository,'diff','--name-only',request['baseCommit'],request['commit']).splitlines()
            if not changed or any(not name.startswith('workers/ingestion/src/climbing_ingest_worker/') for name in changed):
                raise ValueError('production_runtime_patch_scope')
        run(['git','-c','core.hooksPath=/dev/null','-C',str(self.repository),'checkout','--detach',request['commit']])
        metadata=json.loads(run(['docker','image','inspect',request['image']]))[0]
        if metadata['Id']!=request['image'] or 'ROCKINGEST_ENGINE_REVISION='+request['commit'] not in metadata['Config']['Env']:
            raise ValueError('production_runtime_image_identity')
        tree=direct.git(self.repository,'rev-parse','HEAD^{tree}')
        # This selected-ref exception is bound to the owner's production
        # qualification authorization; the normal main-only CLI is unchanged.
        return direct.stage_source(self.repository,request['commit'],tree,source_ref='HEAD'),tree

    def compose(self,*args):
        direct=self.direct
        command=['docker','compose','--project-name','rockingest','--env-file',str(direct.RUNTIME_ENV),
                 '--env-file',str(direct.ENV_STORE)]
        for name in COMPOSE_FILES:
            command+=['--file',str(Path(name) if name.startswith('/') else direct.CURRENT/name)]
        return run([*command,*args],timeout=300)

    def stage(self):
        request=self.request;direct=self.direct;self.quiet()
        with direct.LOCK.open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for identifier in self.authorization.get('isolatedContainerIds',[]):
                result=subprocess.run(['docker','inspect',identifier],capture_output=True,text=True)
                if result.returncode==0 and json.loads(result.stdout)[0]['State']['Running']:
                    raise ValueError('production_runtime_isolation_not_stopped')
            self.preflight()
            env=direct.read_env()
            (source,bundle),tree=self.source()
            previous=self.destination/'previous-release.json'
            if not previous.exists():
                save(previous,{'source':str(direct.CURRENT.resolve()),'bundle':str(direct.BUNDLE_LINK.resolve()),
                               'commit':env['ROCKINGEST_RELEASE_COMMIT'],'image':env['ROCKINGEST_ENGINE_IMAGE']})
                direct.atomic_text(self.destination/'previous-release.env',direct.ENV_STORE.read_text())
            env.update(ROCKINGEST_ENGINE_IMAGE=request['image'],ROCKINGEST_RELEASE_COMMIT=request['commit'],ROCKINGEST_RELEASE_TREE=tree)
            # Compatible API/browser images may accompany only the authorized
            # initial baseline. Parser-only promotions preserve all other roles.
            if request['commit']==self.authorization['initialCommit']:
                for role in ('Api', 'Web'):
                    image=self.authorization.get('initial'+role+'Image')
                    if image:
                        direct.image_identity(image)
                        env['ROCKINGEST_'+role.upper()+'_IMAGE']=image
            save(self.destination/'runtime-activation-barrier.json',{'commit':request['commit'],'image':request['image'],
                'recovery':'Resume this exact paused activation. Reverting code requires restoring its database checkpoint.'})
            direct.atomic_text(direct.ENV_STORE,''.join(key+'='+value+'\n' for key,value in sorted(env.items())))
            direct.atomic_link(direct.CURRENT,source);direct.atomic_link(direct.BUNDLE_LINK,bundle)
            self.compose('config','-q')
            # Stop old inference before creating replacements. A separate
            # qualification runtime must already be stopped for the cutover.
            self.compose('stop','--timeout','1890','inference-a','inference-b')
            self.compose('up','-d','--no-build','--pull','never','--wait','--wait-timeout','120',
                         'database','engine','inference-a','inference-b','archive','api','web','gateway')
            containers=[]
            for role in SERVICES:
                name='rockingest-'+role+'-1';meta=json.loads(run(['docker','inspect',name]))[0]
                if meta['Image']!=request['image'] or not meta['State']['Running']:
                    raise ValueError('production_runtime_worker_image')
                containers.append({'name':name,'id':meta['Id'],'image':meta['Image']})
            result={'action':'stage','ok':True,'image':request['image'],'commit':request['commit'],'containers':containers}
            save(self.destination/'runtime-staged.json',result);return result

    def resume(self,saved):
        request=self.request
        current=self.sql("SELECT commit_sha||'|'||image_id FROM parser_releases WHERE retired_at IS NULL")
        if current!=request['commit']+'|'+request['image']:raise ValueError('production_runtime_release_not_active')
        if not saved['wasPaused']:
            self.sql('UPDATE settings SET paused=false WHERE id=1 AND revision='+str(int(saved['settingsRevision'])))
            self.pause_owner.unlink(missing_ok=True)
        return {'action':'resume','ok':True,'paused':self.sql('SELECT paused FROM settings WHERE id=1')=='t'}

    def execute(self):
        if self.request['action']=='preflight':return self.preflight()
        if self.request['action']=='checkpoint':return self.checkpoint()
        saved=json.loads(self.checkpoint_path.read_text())
        if saved.get('commit')!=self.request['commit'] or not saved.get('restoreVerified'):
            raise ValueError('production_runtime_checkpoint_required')
        if self.request['action']=='resume':return self.resume(saved)
        try:
            return self.stage()
        except Exception:
            self.release_own_pause()
            raise


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args()
    config=private_json(args.config);authorization=private_json(config['authorizationFile'])
    spec=importlib.util.spec_from_file_location('direct',Path(__file__).with_name('direct-release.py'))
    if not spec.origin or not Path(spec.origin).exists():
        spec=importlib.util.spec_from_file_location('direct',Path(__file__).parents[1]/'direct-release/deploy.py')
    direct=importlib.util.module_from_spec(spec);spec.loader.exec_module(direct)
    # Library staging functions normally print Git commands; keep stdout a
    # single protocol object and retain diagnostics in the service journal.
    import contextlib
    with contextlib.redirect_stdout(sys.stderr):
        result=Runtime(config,authorization,json.load(sys.stdin),direct).execute()
    print(json.dumps(result))


if __name__=='__main__':
    try:main()
    except Exception as error:
        code=str(error) if re.fullmatch('production_runtime_[a-z_]+',str(error)) else 'production_runtime_deferred'
        print(json.dumps({'ok':False,'errorCode':code}));sys.exit(1)

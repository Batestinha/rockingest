#!/usr/bin/env python3
"""Qualification-only runtime adapter for the independent parser consumer.

Host Python orchestrates the existing isolated PostgreSQL and Docker workers.
There is no production service, secret-reader, IAM or Catalog authority here.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import engine_fresh_run as runtime


def command(*args, data=None):
    p=subprocess.run(list(args),input=data,capture_output=True,check=True,timeout=180)
    return p.stdout.decode().strip()


def save(path,value):
    temporary=path.with_name('.'+path.name+'.'+uuid4().hex)
    with temporary.open('x') as f:
        os.fchmod(f.fileno(),0o600);json.dump(value,f);f.flush();os.fsync(f.fileno())
    os.replace(temporary,path)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--run',required=True)
    args=parser.parse_args();n=runtime.names(args.run);root=n['dir'];request=json.load(sys.stdin)
    # Existing isolated run ownership is explicit; no arbitrary host paths.
    ledger=json.loads((root/'resources.json').read_text())
    if ledger['root']!=str(root) or ledger['run']!=args.run:
        raise ValueError('parser_runtime_owner_mismatch')
    destination=Path(request['stateDir']).resolve(strict=True)
    if not destination.is_relative_to(root.resolve()) or destination==root:
        raise ValueError('parser_runtime_path_invalid')
    def sql(statement,database='rockingest_engine_v1'):
        return runtime.psql(args.run,statement,database)
    action=request['action'];checkpoint=destination/'runtime-checkpoint.json'
    if action=='checkpoint':
        saved=json.loads(checkpoint.read_text()) if checkpoint.exists() else None
        if not saved:
            saved={'action':action,'ok':False,'wasPaused':sql('SELECT paused FROM settings WHERE id=1')=='t',
                   'settingsRevision':int(sql('SELECT revision FROM settings WHERE id=1')),
                   'baseImage':request['baseImage'],'commit':request['commit'],'backupVerified':False,'restoreVerified':False}
            save(checkpoint,saved)
        sql('UPDATE settings SET paused=true WHERE id=1')
        if int(sql("SELECT count(*) FROM agent_attempts WHERE state='running'")):
            raise ValueError('parser_runtime_draining')
        if not saved['restoreVerified']:
            dump=destination/'before-parser-release.dump'
            if not dump.exists():
                partial=destination/'before-parser-release.dump.partial'
                with partial.open('wb') as stream:
                    os.fchmod(stream.fileno(),0o600)
                    subprocess.run(['docker','exec',n['db'],'pg_dump','-U','postgres','-Fc','rockingest_engine_v1'],
                                   stdout=stream,stderr=subprocess.DEVNULL,check=True,timeout=180)
                    stream.flush();os.fsync(stream.fileno())
                os.replace(partial,dump)
            check_name='parser_restore_'+uuid4().hex
            ledger.setdefault('databases',[]).append({'name':check_name,'container':n['db'],'removed':False})
            entry=ledger['databases'][-1];save(root/'resources.json',ledger)
            try:
                command('docker','exec',n['db'],'createdb','-U','postgres',check_name)
                with dump.open('rb') as stream:
                    subprocess.run(['docker','exec','-i',n['db'],'pg_restore','--no-owner','--no-acl','-U','postgres','-d',check_name],
                                   stdin=stream,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=180)
                query="SELECT json_build_object('schema',(SELECT max(version) FROM engine_schema),'facts',(SELECT count(*) FROM facts),'attempts',(SELECT count(*) FROM agent_attempts),'parserJobs',(SELECT count(*) FROM parser_improvement_jobs),'parserReleases',(SELECT count(*) FROM parser_releases))"
                # Captured backup and its restored database are checked while
                # processing is paused; independent non-native updates may still
                # append audit receipts, so audit row counts are not a fence.
                expected=json.loads(sql(query));actual=json.loads(sql(query,check_name))
                if actual!=expected:raise ValueError('parser_restore_counts_changed')
                saved.update(ok=True,backupVerified=True,restoreVerified=True,counts=actual,backupPath=str(dump))
                save(checkpoint,saved)
            finally:
                command('docker','exec',n['db'],'dropdb','--if-exists','-U','postgres',check_name)
                entry['removed']=True;save(root/'resources.json',ledger)
        print(json.dumps(saved));return
    saved=json.loads(checkpoint.read_text())
    if saved.get('commit')!=request['commit'] or not saved['restoreVerified']:
        raise ValueError('parser_runtime_checkpoint_required')
    if action=='stage':
        if sql('SELECT paused FROM settings WHERE id=1')!='t':raise ValueError('parser_runtime_pause_required')
        if int(sql("SELECT count(*) FROM agent_attempts WHERE state='running'")):raise ValueError('parser_runtime_draining')
        image=command('docker','image','inspect','--format','{{.Id}}',request['image'])
        if image!=request['image']:raise ValueError('parser_runtime_image_mismatch')
        # Exact names from this run only. Inspect ownership before removing any
        # earlier workers, and record replacements before allocation.
        for role in ('engine','inference-a','inference-b'):
            name=n['prefix']+'-'+role
            existing=subprocess.run(['docker','inspect',name],capture_output=True,text=True)
            if existing.returncode==0:
                meta=json.loads(existing.stdout)[0]
                owner=(meta['Config'].get('Labels') or {}).get('owner')
                if owner!=runtime.OWNER:raise ValueError('parser_runtime_worker_owner')
                if meta['Image']==image:continue
                command('docker','stop','--time','30',meta['Id']);command('docker','rm',meta['Id'])
                for entry in ledger['containers']:
                    if entry.get('id')==meta['Id']:entry['removed']=True
            ledger['containers'].append({'name':name,'role':role,'id':None,'native':role.startswith('inference'),
                                          'retain':'active qualification parser release'})
        save(root/'resources.json',ledger)
        # This helper starts exactly two shared inference workers. Settings
        # remain paused until the controller commits the exact parser release.
        with contextlib.redirect_stdout(sys.stderr):
            runtime.start(SimpleNamespace(run=args.run,image=image,engine_src=None))
        for entry in ledger['containers']:
            if entry.get('id') is None and entry['role'] in ('engine','inference-a','inference-b'):
                entry['id']=command('docker','inspect','--format','{{.Id}}',entry['name'])
        save(root/'resources.json',ledger)
        print(json.dumps({'action':action,'ok':True,'image':image}));return
    if action=='resume':
        current=sql("SELECT commit_sha||'|'||image_id FROM parser_releases WHERE retired_at IS NULL")
        if current!=request['commit']+'|'+request['image']:raise ValueError('parser_runtime_release_not_active')
        if not saved['wasPaused']:
            sql('UPDATE settings SET paused=false WHERE id=1 AND revision='+str(saved['settingsRevision']))
        print(json.dumps({'action':action,'ok':True,'paused':sql('SELECT paused FROM settings WHERE id=1')=='t'}));return
    raise ValueError('parser_runtime_operation_invalid')


if __name__=='__main__':
    try:main()
    except Exception:
        print(json.dumps({'ok':False,'errorCode':'parser_runtime_deferred'}));sys.exit(1)

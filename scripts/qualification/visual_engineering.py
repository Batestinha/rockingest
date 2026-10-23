#!/usr/bin/env python3
"""Host-only Git/Docker harness for isolated visual integration engineering."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

ROOT=Path('/srv/topomare-data/rockingest-redesign-20261019/runs/v3d-20261023')
STATE=ROOT/'visual-integration-20261023'
ENGINE='sha256:0f84a34f4b65599f995b83160dfbce3655e0e7c5a6412c010d6bea982a0b8b3b'
INGESTION='sha256:ad97555a78ebad87ad73510d2e68dbd5411a1eed9e19613f6afdf9095559cb8c'
OWNER='codex-rockingest-visual-integration-20261023'


def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['build','release','test','cleanup'])
    args=parser.parse_args()
    STATE.mkdir(mode=0o700,exist_ok=True)
    source=STATE/'source'
    spec=importlib.util.spec_from_file_location('parser_consumer',source/'ops/engine/parser-consumer.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    config={'stateDir':str(STATE/('tests-controller' if args.action=='test' else 'controller')),'repository':str(source),'controllerImage':ENGINE,
        'databaseNetwork':'rockingest-qual-v3d-20261023-db',
        'databaseUrl':'postgresql://postgres@rockingest-qual-v3d-20261023-postgres/rockingest_engine_v1',
        'evidenceDir':str(ROOT/'merged')}
    consumer=module.Consumer(config)
    if args.action=='release':
        request=json.load(sys.stdin);commit=request['commit']
        import re
        if not re.fullmatch('[a-f0-9]{40}',commit):raise ValueError('parser_commit_invalid')
        consumer.repo=ROOT/'v4c-repository'
        if consumer.git('status','--porcelain'):raise ValueError('parser_repository_dirty')
        if consumer.git('rev-parse',commit)!=commit:raise ValueError('parser_commit_missing')
        consumer.config['expectedGrowthGiB']=16
        image=json.loads((STATE/'runtime-image.json').read_text())['image']
        job={'jobId':'visual-'+commit,'baseCommit':commit,'baseImage':image,'promotion':{'candidateCommit':commit}}
        destination=STATE/'releases'/commit;destination.mkdir(parents=True,exist_ok=True)
        checkout=consumer.worktree(job)
        try:
            result=consumer.build(job,checkout,destination)
            print(json.dumps({'image':result,'commit':commit,'receipt':str(destination/'image.json')}))
        finally:
            shutil.rmtree(checkout)
            for item in consumer.resources['scratch']:
                if item['path']==str(checkout):item['removed']=True
            module.save(consumer.ledger,consumer.resources)
        return
    if args.action=='build':
        receipt=STATE/'runtime-image.json'
        if receipt.exists():
            saved=json.loads(receipt.read_text())
            if module.run(['docker','image','inspect','--format','{{.Id}}',saved['image']]).decode().strip()!=saved['image']:
                raise RuntimeError('parser_retained_image_missing')
            print(json.dumps(saved));return
        builder='rockingest-visual-'+uuid4().hex
        builder_entry={'name':builder,'removed':False};consumer.record('builders',builder_entry)
        scratch=STATE/('build-'+uuid4().hex);scratch.mkdir()
        scratch_entry={'path':str(scratch),'removed':False};consumer.record('scratch',scratch_entry)
        guard=['/usr/local/libexec/topomare-guarded-build','run','--profile','/etc/topomare/host-profile.json',
               '--expected-growth-gib','16','--label','rockingest-visual-integration','--']
        try:
            contexts=[]
            for name,image in [('engine',ENGINE),('ingestion',INGESTION)]:
                target=scratch/name
                module.run([*guard,'skopeo','--tmpdir',str(scratch),'copy','docker-daemon:'+image,
                            'oci:'+str(target)+':qualified'],timeout=900)
                contexts+=['--build-context','qualified-'+name+'=oci-layout://'+str(target)+':qualified']
            module.run(['docker','buildx','create','--name',builder,'--driver','docker-container'],timeout=90)
            command=['docker','buildx','build','--builder',builder,*contexts,'--load','--progress','plain',
                     '-f',str(source/'ops/engine/Dockerfile.visual'),'--build-arg','RELEASE_COMMIT=visual-integration-engineering',
                     '-t','rockingest-parser/visual-runtime:20261023',str(source)]
            # A private build log is retained; no source/provider output enters chat.
            with (STATE/'runtime-build.log').open('ab') as log:
                os.chmod(STATE/'runtime-build.log',0o600)
                result=subprocess.run([*guard,*command],stdout=log,stderr=subprocess.STDOUT,timeout=2400)
            if result.returncode:raise RuntimeError('parser_admission_deferred' if result.returncode==75 else 'parser_build_failed')
            image=module.run(['docker','image','inspect','--format','{{.Id}}','rockingest-parser/visual-runtime:20261023']).decode().strip()
            saved={'image':image,'owner':OWNER,'kind':'engineering-runtime','qualified':False,
                'removalCondition':'Retain until successor visual qualification is accepted and owner retires recovery artifacts.'}
            module.save(receipt,saved);consumer.record('images',saved)
            print(json.dumps(saved))
        finally:
            result=subprocess.run(['docker','buildx','inspect',builder],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if not result.returncode:module.run(['docker','buildx','rm','--force',builder],timeout=90)
            builder_entry['removed']=True
            shutil.rmtree(scratch);scratch_entry['removed']=True
            module.save(consumer.ledger,consumer.resources)
        return
    if args.action=='test':
        request=json.load(sys.stdin)
        image=request.get('image') or json.loads((STATE/'runtime-image.json').read_text())['image']
        mounts=[(source/'engine','/app/engine','ro'),
                (source/'workers/ingestion/src/climbing_ingest_worker','/app/adapters/climbing_ingest_worker','ro'),
                (source/'workers/ingestion/tests','/protected-tests','ro'),(source/'ops','/ops','ro')]
        if request.get('installed'):
            mounts = [(source/'workers/ingestion/tests','/protected-tests','ro')]
        if request.get('sourceEvidence'):
            mounts.append((ROOT/'merged','/captured','ro'))
        environment=['PYTHONPATH=/app/engine:/app/adapters:/app/engine/tests:/protected-tests','ENGINE_EVIDENCE_DIR=/tmp/evidence']
        if request.get('database'):
            database=request['database']
            if database!='rockingest_visual_integration_tests':raise ValueError('parser_test_database_invalid')
            environment+=['ENGINE_DATABASE_URL=postgresql://postgres@rockingest-qual-v3d-20261023-postgres/'+database]
        result=consumer.container(image,request['command'],data=request.get('input'),mounts=mounts,
            network=config['databaseNetwork'] if request.get('database') else 'none',environment=environment,
            visual=True,timeout=request.get('timeout',900))
        sys.stdout.buffer.write(result)
        return
    # Only exact ledger-owned transient resources; retained images are preserved.
    for item in consumer.resources['containers']:
        if item.get('id') and not item.get('removed'):
            module.run(['docker','rm','-f',item['id']]);item['removed']=True
    for item in consumer.resources['scratch']:
        if not item.get('removed'):
            path=Path(item['path'])
            if not path.is_relative_to(STATE):raise ValueError('parser_cleanup_scope')
            shutil.rmtree(path);item['removed']=True
    module.save(consumer.ledger,consumer.resources)
    print(json.dumps({'transientsRemoved':True,'retainedRuntime':str(STATE/'runtime-image.json')}))


if __name__=='__main__':main()

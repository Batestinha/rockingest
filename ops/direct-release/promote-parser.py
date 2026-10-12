#!/usr/bin/env python3
"""Consume controller exports. Candidate code runs only in an isolated container.

This root orchestration has no Platform, review, or Catalog authority. Its
allowlist and verifier come from the installed release, never the candidate.
"""
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import stat
import subprocess
import tempfile
import time
from uuid import UUID
from uuid import uuid4

BASE=Path('/opt/topomare/rockingest')
CURRENT=BASE/'direct-current'
STATE=Path('/var/lib/topomare/rockingest/automation-work/verified-promotions')
RELEASE_ENV=Path('/etc/topomare/rockingest/direct-releases/current.env')
LOCK=Path('/run/lock/rockingest-parser-promotion.lock')
LEASE=731058197222968115
BUILD_GUARD=Path('/usr/local/libexec/topomare-guarded-build')
SOURCE_PREFIX='workers/ingestion/src/climbing_ingest_worker/'
PARSER_FILES={'candidates.py','parsers.py','parser_version.py','rendered_tables.py','ocr_regions.py',
    'cleanup_ocr_plugin.py','topo_extraction.py','map_extraction.py','pdf_objects.py','guidebook_observations.py'}
TEST_FILES={'test_candidates.py','test_parsers.py','test_rendered_tables.py','test_ocr_regions.py',
    'test_ocr_quality.py','test_capture_preparation.py','test_topo_extraction.py','test_map_extraction.py',
    'test_pdf_objects.py','test_guidebook_observations.py'}
ALLOWED={SOURCE_PREFIX+name for name in PARSER_FILES}|{'workers/ingestion/tests/'+name for name in TEST_FILES}
EVIDENCE_VOLUME='topomare-rockingest-evidence-v1'
IMAGE_KEYS={role:'ROCKINGEST_'+role.upper().replace('-','_')+'_IMAGE'
    for role in ('database','api','web','gateway','ingestion','web-capture','automation')}

class VerificationFailure(RuntimeError):
    def __init__(self, feedback):
        super().__init__('promotion_regression_failed')
        # Only isolated tests/evaluation without credentials supply this text.
        # Keep it as quoted evidence for synthesis, never as host instructions.
        self.feedback=re.sub(r'[\x00-\x08\x0b-\x1f\x7f]','',str(feedback))[-16000:]


def run(*args,cwd=None,input=None,timeout=120,verification=False):
    process=subprocess.Popen(args,cwd=cwd,stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    output=bytearray();diagnostic=bytearray();size=0;deadline=time.monotonic()+timeout
    pending=memoryview(input.encode()) if input is not None else None
    try:
        with selectors.DefaultSelector() as selector:
            for stream in (process.stdout,process.stderr):
                os.set_blocking(stream.fileno(),False);selector.register(stream,selectors.EVENT_READ)
            if pending is not None:
                os.set_blocking(process.stdin.fileno(),False);selector.register(process.stdin,selectors.EVENT_WRITE)
            while selector.get_map():
                if time.monotonic()>=deadline:
                    if verification:raise VerificationFailure('Independent parser verification exceeded its execution budget.')
                    raise RuntimeError('promotion_command_timeout')
                for key,_ in selector.select(min(1,max(0,deadline-time.monotonic()))):
                    stream=key.fileobj
                    if stream is process.stdin:
                        if pending:
                            count=os.write(stream.fileno(),pending[:65536]);pending=pending[count:]
                        if not pending:selector.unregister(stream);stream.close()
                    else:
                        data=os.read(stream.fileno(),65536)
                        if not data:selector.unregister(stream);stream.close();continue
                        size+=len(data)
                        if size>4*1024*1024:
                            if verification:raise VerificationFailure('Independent parser verification exceeded its output bound.')
                            raise RuntimeError('promotion_output_bound')
                        if stream is process.stdout:output.extend(data)
                        elif verification:diagnostic.extend(data)
        code=process.wait(timeout=max(0.1,deadline-time.monotonic()))
        if code:
            if verification and code not in (125,126,127) and not diagnostic.startswith((
                    b'Error response from daemon:',b'Cannot connect to the Docker daemon',b'OCI runtime exec failed')):
                raise VerificationFailure('Independent protected parser checks failed. Untrusted test output follows:\n'
                    +(output+diagnostic).decode('utf-8',errors='replace'))
            raise RuntimeError('promotion_command_failed')
        return output.decode('utf-8').strip()
    finally:
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=10)
        for stream in (process.stdin,process.stdout,process.stderr):
            if stream is not None:stream.close()

def git(repo,*args):
    return run('git','-c','core.hooksPath=/dev/null','-C',str(repo),*args)

def sql(statement):
    return run('docker','exec','rockingest-database-1','psql','-U','climbing','-d','climbing_guide_ingest',
               '-X','-At','-v','ON_ERROR_STOP=1','-c',statement)

def private_bytes(path,limit):
    if path.resolve()!=path or not path.is_file() or path.is_symlink():raise RuntimeError('promotion_input_path')
    info=path.stat()
    if info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o400 or not 0<info.st_size<=limit:
        raise RuntimeError('promotion_input_permissions')
    return path.read_bytes()

def save_receipt(path,value):
    fd,temporary=tempfile.mkstemp(prefix='.promotion-receipt-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as saved:
            os.fchmod(saved.fileno(),0o400);saved.write(json.dumps(value,sort_keys=True)+'\n');saved.flush();os.fsync(saved.fileno())
        os.replace(temporary,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)

def finish_delivery(run_id,receipt):
    # JSON is passed as a PostgreSQL literal after ordinary SQL escaping. No
    # source text is treated as SQL, and this ledger has no human authority.
    encoded=json.dumps(receipt,sort_keys=True).replace("'","''")
    candidate=receipt['commit']
    if not re.fullmatch('[a-f0-9]{40}',candidate):raise RuntimeError('promotion_git_identity')
    sql(f"UPDATE auto_patch_runs SET status='merged',deployment_status='deployed',deployment_commit_sha='{candidate}',local_release_id='{candidate}',local_release_report_json=local_release_report_json||'{encoded}'::jsonb,deployment_completed_at=COALESCE(deployment_completed_at,now()),error_message=NULL,updated_at=now() WHERE id='{run_id}'")
    sql(f"UPDATE parser_gap_clusters SET status='merged',updated_at=now() WHERE id=(SELECT cluster_id FROM auto_patch_runs WHERE id='{run_id}')")

def requeue_promotion(run_id, *, verification_failure=None):
    """Retain the refused candidate and schedule one new, evidence-bound repair."""
    if verification_failure is not None and not isinstance(verification_failure,VerificationFailure):
        raise ValueError('Independent verifier feedback required')
    rejected=verification_failure is not None
    status='failed' if rejected else 'cancelled'
    reason='promotion_regression_failed' if rejected else 'promotion_stale_base'
    binding='supersedesRejectedRunId' if rejected else 'supersedesStaleRunId'
    feedback=json.dumps({'feedback':verification_failure.feedback if rejected else ''}).replace("'","''")
    run_id=str(UUID(run_id));replacement=str(uuid4())
    sql(f"""BEGIN;
      WITH stale AS (
        UPDATE auto_patch_runs SET status='{status}',error_message='{reason}',updated_at=now()
        WHERE id='{run_id}' AND status IN('promotion_queued','promotion_verifying','promotion_committing')
          AND deployment_status<>'deployed' RETURNING *
      ), replacement AS (
        INSERT INTO auto_patch_runs(id,cluster_id,base_branch,branch_name,status,risk_level,
          trigger_reason,parser_version_before,approved_for_auto_merge,fixture_evidence_digest,local_eligibility_json)
        SELECT '{replacement}',cluster_id,'main','auto/parser-gap/rebase/{replacement}','queued',risk_level,
          'Automatic resynthesis after {reason}',parser_version_before,
          approved_for_auto_merge,fixture_evidence_digest,jsonb_build_object('{binding}',id)
        FROM stale RETURNING id,cluster_id
      ), feedback AS (
        INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence)
        SELECT 'parser_patch',replacement.id,'patched_verification','failed',
          jsonb_build_object('baseSha',stale.base_sha,'fixtureDigest',stale.fixture_evidence_digest,
            'rejectedRunId',stale.id,'verifier','native_promotion')||'{feedback}'::jsonb
        FROM replacement JOIN stale ON stale.cluster_id=replacement.cluster_id
        WHERE '{reason}'='promotion_regression_failed'
      ) INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
        SELECT 'parser_patch','parser_gap',cluster_id,jsonb_build_object('autoPatchRunId',id::text)
        FROM replacement ON CONFLICT(workload,resource_type,resource_id)
          WHERE state IN('queued','running','rate_limited') DO NOTHING;
      COMMIT;""")

def deploy_candidate(source,run_id,checkpoint):
    """Build only parser roles, under host admission, with exactly owned cache."""
    run_id=str(UUID(run_id))
    suffix=uuid4().hex[:12]
    builder='rockingest-parser-'+run_id+'-'+suffix
    resource_path=STATE/(run_id+'.build-'+suffix+'.json')
    resources={'owner':'parser-promotion:'+run_id,'builder':builder,'builderRemoved':False,
        'expectedGrowthGiB':24,'retention':'Images belong to the direct release; scratch and builder are disposable.'}
    scratch=tempfile.TemporaryDirectory(prefix='build-'+run_id+'-',dir=STATE)
    directory=scratch.name
    try:
        resources['scratch']=directory;resources['scratchRemoved']=False
        save_receipt(resource_path,resources)
        try:
            # A fresh random name prevents adoption or removal of another
            # release's builder. The receipt precedes every allocation.
            run('docker','buildx','create','--name',builder,'--driver','docker-container')
            command=['/usr/bin/python3',str(CURRENT/'ops/direct-release/deploy.py'),'deploy',
                '--source',str(source),'--role','ingestion','--role','automation',
                '--builder',builder,'--scratch-root',directory,'--expected-current',checkpoint['commit']]
            for role in ('ingestion','automation'):
                command+=['--runtime-base',role+'='+checkpoint['images'][role]]
            if BUILD_GUARD.exists():
                command=[str(BUILD_GUARD),'run','--profile','/etc/topomare/host-profile.json',
                    '--expected-growth-gib','24','--label','rockingest-parser-'+run_id,'--',*command]
            run(*command,timeout=7200)
        finally:
            run('docker','buildx','rm',builder,timeout=120)
            resources['builderRemoved']=True
            save_receipt(resource_path,resources)
    finally:
        scratch.cleanup()
        resources['scratchRemoved']=True
        save_receipt(resource_path,resources)

def release_checkpoint(active):
    metadata=json.loads((CURRENT/'.direct-source.json').read_text())
    if metadata.get('commit')!=active:raise RuntimeError('promotion_stale_base')
    values={line.partition('=')[0]:line.partition('=')[2] for line in RELEASE_ENV.read_text().splitlines()
        if line and not line.startswith('#')}
    if values.get('ROCKINGEST_RELEASE_COMMIT')!=active or values.get('ROCKINGEST_RELEASE_TREE')!=metadata.get('tree'):
        raise RuntimeError('promotion_release_checkpoint')
    images={role:run('docker','image','inspect',values[key],'--format','{{.Id}}') for role,key in IMAGE_KEYS.items()}
    if any(not re.fullmatch('sha256:[a-f0-9]{64}',image) for image in images.values()):
        raise RuntimeError('promotion_release_checkpoint')
    return {'commit':active,'tree':metadata['tree'],'images':images}

def validate_rollback_binding(row,receipt,active):
    for key in ('id','patch_run_id'):UUID(row[key])
    if receipt.get('contract')!='rockingest.parser-promotion.receipt.v1' or receipt.get('actorKind')!='machine' or (
        receipt.get('runId'),receipt.get('commit'),receipt.get('bundleSha256'))!=(
        row['patch_run_id'],row['commit_sha'],row['promotion_bundle_sha256']):
        raise RuntimeError('rollback_receipt_binding')
    if receipt.get('state') not in ('verified','deployed'):raise RuntimeError('rollback_receipt_binding')
    checkpoint=receipt.get('priorRelease')
    if not isinstance(checkpoint,dict) or checkpoint.get('commit')!=receipt.get('baseCommit') or any(
        not re.fullmatch('[a-f0-9]{40}',str(checkpoint.get(key,''))) for key in ('commit','tree')):
        raise RuntimeError('rollback_checkpoint_binding')
    if not isinstance(checkpoint.get('images'),dict) or set(checkpoint['images'])!=set(IMAGE_KEYS) or any(
        not re.fullmatch('sha256:[a-f0-9]{64}',str(image)) for image in checkpoint['images'].values()):
        raise RuntimeError('rollback_checkpoint_binding')
    if active not in (receipt['commit'],checkpoint['commit']):raise RuntimeError('rollback_stale_release')
    return checkpoint

def restore_parser_release(row):
    rollback_id=str(UUID(row['id']));patch_id=str(UUID(row['patch_run_id']))
    active=json.loads((CURRENT/'.direct-source.json').read_text())['commit']
    promotion=json.loads(private_bytes(STATE/(patch_id+'.receipt.json'),65536))
    checkpoint=validate_rollback_binding(row,promotion,active)
    source=STATE/('rollback-'+rollback_id)
    if not source.exists():run('git','clone','--no-checkout',str(BASE/'source.bundle'),str(source))
    git(source,'checkout','-B','main',checkpoint['commit'])
    if git(source,'rev-parse','HEAD^{tree}')!=checkpoint['tree']:raise RuntimeError('rollback_checkpoint_binding')
    for image in checkpoint['images'].values():
        if run('docker','image','inspect',image,'--format','{{.Id}}')!=image:raise RuntimeError('rollback_image_binding')
    if json.loads((CURRENT/'.direct-source.json').read_text())['commit']!=active:raise RuntimeError('rollback_stale_release')
    restored={'contract':'rockingest.parser-rollback.receipt.v1','rollbackId':rollback_id,'runId':patch_id,
        'revertedCommit':promotion['commit'],'commit':checkpoint['commit'],'tree':checkpoint['tree'],
        'images':checkpoint['images'],'actorKind':'machine','state':'restoring'}
    receipt_path=STATE/('rollback-'+rollback_id+'.receipt.json')
    save_receipt(receipt_path,restored)
    sql(f"UPDATE parser_release_rollbacks SET status='running' WHERE id='{rollback_id}'")
    reuse=[arg for role,image in checkpoint['images'].items() for arg in ('--reuse',role+'='+image)]
    run('/usr/bin/python3',str(CURRENT/'ops/direct-release/deploy.py'),'deploy','--source',str(source),
        '--expected-current',active,*reuse,timeout=7200)
    if json.loads((CURRENT/'.direct-source.json').read_text())['commit']!=checkpoint['commit']:
        raise RuntimeError('rollback_activation_binding')
    restored['state']='succeeded';save_receipt(receipt_path,restored)
    encoded=json.dumps(restored,sort_keys=True).replace("'","''")
    sql(f"BEGIN;UPDATE parser_release_rollbacks SET status='succeeded',report_json='{encoded}'::jsonb,completed_at=now() WHERE id='{rollback_id}';"
        f"UPDATE auto_patch_runs SET status='rolled_back',rollback_commit_sha='{checkpoint['commit']}',rollback_report_json='{encoded}'::jsonb,updated_at=now() WHERE id='{patch_id}';"
        f"UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=(SELECT cluster_id FROM auto_patch_runs WHERE id='{patch_id}') AND status='merged';COMMIT;")

def consume_parser_rollback():
    encoded=sql("SELECT row_to_json(r) FROM (SELECT b.id,b.patch_run_id,b.report_json,p.commit_sha,p.promotion_bundle_sha256 "
        "FROM parser_release_rollbacks b JOIN auto_patch_runs p ON p.id=b.patch_run_id WHERE b.status IN('queued','running') "
        "AND COALESCE((b.report_json->>'nextRetryAt')::timestamptz,'epoch')<=now() ORDER BY b.requested_at,b.id LIMIT 1) r")
    if not encoded:return False
    row=json.loads(encoded);rollback_id=str(UUID(row['id']))
    try:restore_parser_release(row)
    except Exception as error:
        code=str(error) if re.fullmatch('rollback_[a-z_]+',str(error)) else 'rollback_runtime_unavailable'
        attempts=int(row['report_json'].get('attemptCount',0))+1
        failed=code in ('rollback_receipt_binding','rollback_checkpoint_binding','rollback_stale_release')
        state='failed' if failed else 'queued';delay=min(86400,60*2**min(attempts,11))
        sql(f"UPDATE parser_release_rollbacks SET status='{state}',completed_at=CASE WHEN '{state}'='failed' THEN now() ELSE NULL END,"
            f"report_json=jsonb_build_object('errorCode','{code}','attemptCount',{attempts},'nextRetryAt',now()+interval '{delay} seconds') WHERE id='{rollback_id}'")
        print(code)
    return True

def validate_request(directory,row,active_commit):
    request=json.loads(private_bytes(directory/'request.json',65536))
    if request.get('schemaVersion')!='rockingest.parser-promotion.v1' or request.get('runId')!=row['id']:
        raise RuntimeError('promotion_identity')
    UUID(row['id'])
    for name in ('baseCommit','candidateCommit','candidateTree'):
        if not re.fullmatch('[a-f0-9]{40}',str(request.get(name,''))):raise RuntimeError('promotion_git_identity')
    if request['baseCommit']!=active_commit:raise RuntimeError('promotion_stale_base')
    if (request['candidateCommit'],request['candidateTree'],request['bundleSha256'])!=(row['commit_sha'],row['candidate_tree'],row['promotion_bundle_sha256']):
        raise RuntimeError('promotion_controller_binding')
    bundle=private_bytes(directory/'candidate.bundle',32*1024*1024)
    if len(bundle)!=request['bundleBytes'] or hashlib.sha256(bundle).hexdigest()!=request['bundleSha256']:
        raise RuntimeError('promotion_bundle_hash')
    if not request.get('fixtures') or len(request['fixtures'])>200:raise RuntimeError('promotion_fixture_inventory')
    names=set()
    for fixture in request['fixtures']:
        name=fixture['name']
        if not re.fullmatch(r'fixture-[0-9]+\.json',name) or name in names:raise RuntimeError('promotion_fixture_path')
        names.add(name);data=private_bytes(directory/'fixtures'/name,8*1024*1024)
        if len(data)!=fixture['bytes'] or hashlib.sha256(data).hexdigest()!=fixture['sha256']:
            raise RuntimeError('promotion_fixture_hash')
        value=json.loads(data)
        if not isinstance(value,dict):raise RuntimeError('promotion_fixture_source_context')
        if value.get('schemaVersion')=='extraction-component-fixture.v1' and (
            not value.get('sourceWorkId') or not value.get('editionAssertionId')):
            raise RuntimeError('promotion_fixture_source_context')
        if not value.get('sourceDocumentId') or not value.get('sourcePageId'):
            raise RuntimeError('promotion_fixture_source_context')
        UUID(str(value['sourceDocumentId']));UUID(str(value['sourcePageId']))
    return request

def validate_tree(repo,request):
    candidate=request['candidateCommit'];base=request['baseCommit']
    parents=git(repo,'rev-list','--parents','-n','1',candidate).split()
    if parents!=[candidate,base] or git(repo,'rev-parse',candidate+'^{tree}')!=request['candidateTree']:
        raise RuntimeError('promotion_candidate_parent')
    paths=git(repo,'diff','--name-only',base,candidate).splitlines()
    if not paths or set(paths)-ALLOWED or SOURCE_PREFIX+'parser_version.py' not in paths:
        raise RuntimeError('promotion_changed_path')
    for path in paths:
        entry=git(repo,'ls-tree',candidate,'--',path).split()
        if len(entry)!=4 or entry[0]!='100644' or entry[1]!='blob':raise RuntimeError('promotion_file_type')
        if path.startswith(SOURCE_PREFIX):
            source=git(repo,'show',candidate+':'+path)
            if len(source.encode())>2*1024*1024:raise RuntimeError('promotion_source_bound')
            tree=ast.parse(source)
            original=ast.parse(git(repo,'show',base+':'+path))
            imports=lambda t:{ast.dump(node,include_attributes=False) for node in ast.walk(t) if isinstance(node,(ast.Import,ast.ImportFrom))}
            if imports(tree)-imports(original):raise RuntimeError('promotion_new_import')
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in {'exec','eval','__import__','compile'}:
                    raise RuntimeError('promotion_dynamic_execution')
    before=git(repo,'show',base+':'+SOURCE_PREFIX+'parser_version.py')
    after=git(repo,'show',candidate+':'+SOURCE_PREFIX+'parser_version.py')
    version=lambda text:re.search(r'DETERMINISTIC_PARSER_VERSION\s*=\s*[\'"]worker-heuristic-v([0-9]+)[\'"]',text)
    old,new=version(before),version(after)
    if not old or not new or int(new[1])!=int(old[1])+1:raise RuntimeError('promotion_parser_version')
    return paths

def verify_candidate(repo,request,directory,image):
    # Retain the release's tests. A candidate may add tests, but cannot replace
    # the independent test suite or protected positive/negative fixtures.
    with tempfile.TemporaryDirectory(prefix='parser-check-',dir=STATE) as temp:
        root=Path(temp)
        crops=root/'source-evidence'
        cropped=stage_fixture_evidence(request,directory,image,crops)
        archive=root/'candidate.tar'
        with archive.open('wb') as exported:
            subprocess.run(['git','-C',str(repo),'archive',request['candidateCommit']],stdout=exported,
                stderr=subprocess.DEVNULL,check=True,timeout=120)
        if archive.stat().st_size>128*1024*1024:raise RuntimeError('promotion_archive_bound')
        name='rockingest-parser-check-'+request['runId']
        run('docker','create','--name',name,'--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges:true',
            '--cpus','2','--memory','3072m','--pids-limit','256','--tmpfs','/tmp:rw,size=2g,mode=1777',
            '--tmpfs','/candidate:rw,size=128m,mode=0755','--tmpfs','/fixtures:rw,size=128m,mode=0755',
            '--mount',f'type=bind,src={archive},dst=/input/candidate.tar,readonly',
            '--mount',f'type=bind,src={directory / "fixtures"},dst=/input/fixtures,readonly',
            '--mount',f'type=bind,src={crops},dst=/input/source-evidence,readonly',
            '--entrypoint','/bin/sleep',image,'3600')
        try:
            run('docker','start',name)
            run('docker','exec',name,'tar','-xf','/input/candidate.tar','-C','/candidate')
            run('docker','exec',name,'cp','-r','/input/fixtures/.','/fixtures/')
            run('docker','exec',name,'cp','-r','/input/source-evidence','/tmp/source-evidence')
            run('docker','exec','-e','PYTHONPATH=/candidate/workers/ingestion/src:/app/workers/ingestion/tests',name,
                '/app/.venv/bin/python','-m','unittest',*[path.removesuffix('.py') for path in sorted(TEST_FILES)],timeout=900,verification=True)
            fixtures=['/fixtures/'+item['name'] for item in request['fixtures']]
            # Use the installed controller evaluator; parser imports are bound
            # to candidate code, while expectations and evaluator stay trusted.
            evaluation=run('docker','exec','--workdir','/tmp','-e','PYTHONPATH=/candidate/workers/ingestion/src',name,
                '/app/.venv/bin/python','-m','climbing_ingest_worker.eval_parser',
                '--require-component-work-context','--fixtures',*fixtures,'--output','/tmp/eval.json',timeout=900,verification=True)
            report=json.loads(run('docker','exec',name,'cat','/tmp/eval.json'))
            if not report.get('ok'):raise VerificationFailure('Independent fixture evaluation failed:\n'+json.dumps(report))
            return {'testSuite':'installed-parser-tests','triggerFixtureCount':len(fixtures),'sourceCropCount':cropped,
                'evaluationSha256':hashlib.sha256(json.dumps(report,sort_keys=True).encode()).hexdigest()}
        finally:subprocess.run(['docker','rm','--force',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)

def stage_fixture_evidence(request,directory,image,crops):
    # Only the installed reader sees original evidence. Candidate code receives
    # the exact bounded, digest-checked crops, never the whole evidence volume.
    crops.mkdir(mode=0o700)
    fixtures=[directory/'fixtures'/item['name'] for item in request['fixtures']]
    if not any('sourceCrop' in json.loads(path.read_bytes()) for path in fixtures):return 0
    name='rockingest-parser-evidence-'+request['runId']
    run('docker','create','--name',name,'--network','none','--read-only','--cap-drop','ALL','--cap-add','DAC_READ_SEARCH',
        '--security-opt','no-new-privileges:true','--cpus','1','--memory','768m','--pids-limit','64',
        '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=256m,mode=1777',
        '--mount',f'type=volume,src={EVIDENCE_VOLUME},dst=/var/lib/rockingest/evidence,readonly',
        '--mount',f'type=bind,src={directory / "fixtures"},dst=/input/fixtures,readonly',
        '--entrypoint','/bin/sleep',image,'3600')
    try:
        run('docker','start',name)
        program=('import json,sys;from pathlib import Path;'
            'from climbing_ingest_worker.component_evaluation import stage_fixture_crops;'
            'paths=stage_fixture_crops([Path(p) for p in sys.argv[1:]],Path("/tmp"),'
            'storage_root=Path("/var/lib/rockingest/evidence"));print(json.dumps({"sourceCropCount":len(paths)}))')
        staged=json.loads(run('docker','exec',name,'/app/.venv/bin/python','-c',program,
            *['/input/fixtures/'+item['name'] for item in request['fixtures']],timeout=300))
        count=staged['sourceCropCount']
        if not isinstance(count,int) or not 1<=count<=128:raise RuntimeError('promotion_fixture_crop_inventory')
        run('docker','cp',name+':/tmp/source-evidence/.',str(crops))
        expected={json.loads(path.read_bytes())['sourceCrop']['sha256'] for path in fixtures
            if json.loads(path.read_bytes()).get('schemaVersion')=='extraction-component-fixture.v1'
            and 'sourceCrop' in json.loads(path.read_bytes())}
        if validate_staged_evidence(crops,expected)!=count:raise RuntimeError('promotion_fixture_crop_inventory')
        return count
    finally:subprocess.run(['docker','rm','--force',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)

def validate_staged_evidence(crops,expected):
    total=0;observed=set()
    for crop in crops.iterdir():
        if crop.is_symlink() or not crop.is_file() or not re.fullmatch(r'[a-f0-9]{64}\.png',crop.name):
            raise RuntimeError('promotion_fixture_crop_path')
        size=crop.stat().st_size;total+=size
        if not 0<size<=64*1024*1024 or total>128*1024*1024 or hashlib.sha256(crop.read_bytes()).hexdigest()!=crop.stem:
            raise RuntimeError('promotion_fixture_crop_hash')
        observed.add(crop.stem)
    if not 1<=len(observed)<=128 or observed!=expected:raise RuntimeError('promotion_fixture_crop_inventory')
    return len(observed)

def main():
    if os.geteuid()!=0:raise RuntimeError('promotion_root_required')
    if STATE.parent.resolve()!=STATE.parent or STATE.parent.stat().st_uid!=0 or stat.S_IMODE(STATE.parent.stat().st_mode)!=0o700:
        raise RuntimeError('promotion_storage_permissions')
    STATE.mkdir(parents=True,mode=0o700,exist_ok=True);LOCK.parent.mkdir(parents=True,exist_ok=True)
    with LOCK.open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        ready=sql("SELECT rockingest_automation_allowed()")
        if ready!='t':return
        pressure=Path('/proc/loadavg').read_text().split()[0]
        memory=int(re.search(r'MemAvailable:\s+([0-9]+)',Path('/proc/meminfo').read_text())[1])
        if float(pressure)>=6 or memory<1572864:return
        keeper=subprocess.Popen(['docker','exec','-i','rockingest-database-1','psql','-U','climbing','-d','climbing_guide_ingest','-X','-Atq'],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            keeper.stdin.write(f'SELECT pg_try_advisory_lock({LEASE});\n');keeper.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(keeper.stdout,selectors.EVENT_READ)
                if not selector.select(30):raise RuntimeError('promotion_lease_timeout')
                if keeper.stdout.readline().strip()!='t':return
            if consume_parser_rollback():return
            fresh=sql("SELECT EXISTS(SELECT 1 FROM backup_recovery_sets WHERE status='completed' AND completed_at>now()-interval '36 hours') AND EXISTS(SELECT 1 FROM restore_rehearsal_receipts WHERE completed_at>now()-interval '30 days')")
            if fresh!='t':return
            encoded=sql("SELECT row_to_json(r) FROM (SELECT id,commit_sha,candidate_tree,promotion_bundle_sha256,status,promotion_attempt_count FROM auto_patch_runs WHERE status IN('promotion_queued','promotion_verifying','promotion_committing') AND promotion_next_retry_at<=now() ORDER BY created_at,id LIMIT 1) r")
            if not encoded:return
            row=json.loads(encoded);run_id=str(UUID(row['id']))
            active=json.loads((CURRENT/'.direct-source.json').read_text())['commit']
            receipt_path=STATE/(run_id+'.receipt.json')
            if active==row['commit_sha'] and receipt_path.exists():
                receipt=json.loads(private_bytes(receipt_path,65536))
                if receipt.get('runId')!=run_id or receipt.get('commit')!=active or receipt.get('bundleSha256')!=row['promotion_bundle_sha256']:
                    raise RuntimeError('promotion_receipt_binding')
                # A crash after activation leaves a verified receipt. Confirm
                # the actual native lifecycle again before acknowledging it.
                run('/usr/bin/python3',str(CURRENT/'ops/direct-release/deploy.py'),'deploy',
                    '--source',str(STATE/run_id),'--expected-current',active,timeout=7200)
                receipt['state']='deployed';save_receipt(receipt_path,receipt);finish_delivery(run_id,receipt);return
            work=Path(run('docker','volume','inspect','topomare-rockingest-automation-work-v1','--format','{{.Mountpoint}}'))
            directory=work/'promotions'/run_id
            request=validate_request(directory,row,active)
            source=STATE/run_id
            if not source.exists():run('git','clone','--no-checkout',str(BASE/'source.bundle'),str(source))
            git(source,'fetch',str(directory/'candidate.bundle'),'refs/heads/local-promotion/'+run_id)
            paths=validate_tree(source,request)
            sql(f"UPDATE auto_patch_runs SET status='promotion_verifying',updated_at=now() WHERE id='{run_id}'")
            references=[line.partition('=')[2] for line in RELEASE_ENV.read_text().splitlines() if line.startswith('ROCKINGEST_AUTOMATION_IMAGE=')]
            if len(references)!=1:raise RuntimeError('promotion_verifier_image')
            image=run('docker','image','inspect',references[0],'--format','{{.Id}}')
            if not re.fullmatch('sha256:[a-f0-9]{64}',image):raise RuntimeError('promotion_verifier_image')
            verification=verify_candidate(source,request,directory,image)
            if json.loads((CURRENT/'.direct-source.json').read_text())['commit']!=active:raise RuntimeError('promotion_stale_base')
            git(source,'checkout','-B','main',request['candidateCommit'])
            checkpoint=release_checkpoint(active)
            receipt={'contract':'rockingest.parser-promotion.receipt.v1','runId':run_id,'commit':request['candidateCommit'],
                'baseCommit':active,'bundleSha256':request['bundleSha256'],'changedPaths':paths,'verification':verification,
                'actorKind':'machine','state':'verified','priorRelease':checkpoint}
            save_receipt(receipt_path,receipt)
            sql(f"UPDATE auto_patch_runs SET status='promotion_committing',updated_at=now() WHERE id='{run_id}'")
            deploy_candidate(source,run_id,checkpoint)
            receipt['state']='deployed';save_receipt(receipt_path,receipt);finish_delivery(run_id,receipt)
        except Exception as error:
            code=str(error) if re.fullmatch('promotion_[a-z_]+',str(error)) else 'promotion_failed'
            if 'run_id' in locals():
                if isinstance(error,VerificationFailure):
                    requeue_promotion(run_id,verification_failure=error)
                    print(code)
                    return
                if code=='promotion_stale_base':
                    requeue_promotion(run_id)
                    print(code)
                    return
                # If activation survived an interrupted acknowledgement, let
                # the same trusted consumer restore its recorded prior images.
                # This queue has technical authority only; no fact/IAM writes.
                if ('receipt_path' in locals() and receipt_path.exists() and json.loads((CURRENT/'.direct-source.json').read_text())['commit']==row['commit_sha']
                    and json.loads(private_bytes(receipt_path,65536)).get('priorRelease')):
                    sql(f"INSERT INTO parser_release_rollbacks(patch_run_id,report_json) VALUES('{run_id}',"
                        "'{\"reason\":\"deployment_recovery\",\"requestedBy\":\"machine\"}'::jsonb) ON CONFLICT DO NOTHING")
                rejected=code.startswith(('promotion_input_','promotion_fixture_','promotion_candidate_',
                  'promotion_changed_','promotion_file_','promotion_new_','promotion_dynamic_',
                  'promotion_parser_','promotion_bundle_','promotion_controller_','promotion_git_','promotion_regression_'))
                attempts=int(row['promotion_attempt_count'])+1
                state='failed' if rejected else 'promotion_queued'
                delay=min(86400,60*2**min(attempts,11))
                sql(f"UPDATE auto_patch_runs SET status='{state}',promotion_attempt_count={attempts},promotion_next_retry_at=now()+interval '{delay} seconds',error_message='{code}',updated_at=now() WHERE id='{run_id}' AND deployment_status<>'deployed'")
            print(code)
        finally:
            if keeper.stdin:keeper.stdin.close()
            try:keeper.wait(timeout=10)
            except subprocess.TimeoutExpired:keeper.kill();keeper.wait(timeout=10)

if __name__=='__main__':main()

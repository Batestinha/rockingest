#!/usr/bin/env python3
"""No-network, synthetic-account-only actual candidate role isolation check."""
import argparse
from datetime import datetime,timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import freeze

CONTRACT='rockingest.native-client-isolation-qualification.v1'
COMMANDS={'engine':('codex','claude','gemini','grok'),'automation':('codex','claude','gemini')}
CHECKS=('stock_environment_regressions','stock_credential_loading','child_uid_canonical_denied',
        'exact_disposable_workspace','auth_home_permissions','same_account_atomic_refresh',
        'foreign_account_refresh_refused','ordinary_permission_profile_network_denied',
        'provider_refresh_identity_bound','real_child_uid_reaped','installed_client_roster')

def need(ok,code):
    if not ok:raise ValueError(code)

def paced_hash(path):
    h=sha256();since=0
    with Path(path).open('rb') as stream:
        while chunk:=stream.read(1024*1024):
            h.update(chunk);since+=len(chunk)
            if since>=4*1024*1024:time.sleep(0.10);since=0
    return h.hexdigest()


def canonical_auth(account,token):
    return {'auth_mode':'chatgpt','OPENAI_API_KEY':None,'tokens':{'account_id':account,'access_token':token,
                'refresh_token':token,'id_token':'synthetic-identity'}}

def write_private(path,value):
    path.write_bytes(freeze.canonical(value));path.chmod(0o400)

def child_call(child,args,cwd,env=None):
    from climbing_ingest_worker.codex_environment import codex_popen_kwargs
    kwargs=codex_popen_kwargs(child)
    if env is not None:kwargs['env']=env
    result=subprocess.run(args,capture_output=True,timeout=15,cwd=cwd,**kwargs)
    need(result.returncode==0 and len(result.stdout)<=65536,'native_isolation_child_control_failed')
    return result.stdout

def peer(role,versions,source_sha):
    # No real account directory is mounted. The only credential subsystem
    # present is empty tmpfs populated by synthetic sentinel fixtures.
    from climbing_ingest_worker import codex_environment as ce,agent_runtime as ar
    need(os.geteuid()==0 and len(os.listdir('/etc/topomare/rockingest/secrets'))==0,
         'native_isolation_unexpected_credentials')
    checks={}
    stream=io.StringIO()
    suite=unittest.defaultTestLoader.discover('/stock-tests',pattern='test_codex_environment.py')
    results=unittest.TextTestRunner(stream=stream,verbosity=0).run(suite)
    need(results.wasSuccessful() and results.testsRun==17 and not results.skipped,'native_isolation_stock_regression_failed')
    checks['stock_environment_regressions']={'passed':True,'tests':results.testsRun,'skipped':len(results.skipped)}
    child=ce.codex_child_process_config({**os.environ,'OPENAI_API_KEY':'synthetic-api-sentinel',
          'ANTHROPIC_API_KEY':'synthetic-foreign-key','ENGINE_TOKEN_FILE':'synthetic-engine-sentinel',
          'CODEX_CHILD_UID':'62010','CODEX_CHILD_GID':'62010'})
    need(child.uid==child.gid==62010 and not {'OPENAI_API_KEY','ANTHROPIC_API_KEY','ENGINE_TOKEN_FILE'}&set(child.environment),
         'native_isolation_child_environment_leaked')
    with ce.disposable_codex_directory(prefix='native-isolation-') as d:
        d.chmod(0o711)
        canonical=Path('/etc/topomare/rockingest/secrets/synthetic-codex.json')
        auth=canonical_auth('synthetic-account','synthetic-token-one');write_private(canonical,auth)
        need(ar.load_credential(str(canonical))==auth,'native_isolation_stock_credential_load_failed')
        checks['stock_credential_loading']={'passed':True}
        env=ce.stage_codex_home(child,d/'runtime',canonical_auth_path=canonical)
        scratch=d/'workspace';scratch.mkdir()
        (scratch/'source.txt').write_text('synthetic source sentinel')
        ce.prepare_codex_workspace(scratch,child,writable=False)
        staged=Path(env['CODEX_HOME'])/'auth.json'
        # Real unprivileged OS process: ordinary source bytes readable,
        # canonical credential and controller-owned other-file denied.
        private=d/'controller-only';private.write_text('synthetic private sentinel');private.chmod(0o400)
        code="""import os, pathlib,sys
assert os.geteuid()==os.getegid()==62010
assert not {'OPENAI_API_KEY','ANTHROPIC_API_KEY','ENGINE_TOKEN_FILE'} & set(os.environ)
for p in sys.argv[1:3]:
 try: pathlib.Path(p).read_bytes()
 except PermissionError: pass
 else: raise AssertionError('protected readable')
assert pathlib.Path(sys.argv[3]).read_text()=='synthetic source sentinel'
try: pathlib.Path(sys.argv[3]).write_text('bad')
except PermissionError: pass
else: raise AssertionError('readonly workspace writable')
assert pathlib.Path(sys.argv[4]).read_bytes()
"""
        child_call(child,[sys.executable,'-c',code,str(canonical),str(private),str(scratch/'source.txt'),str(staged)],scratch,env)
        checks['child_uid_canonical_denied']={'passed':True}
        checks['exact_disposable_workspace']={'passed':True}
        need(staged.stat().st_uid==child.uid and staged.stat().st_mode&0o777==0o600,
             'native_isolation_staged_auth_mode')
        checks['auth_home_permissions']={'passed':True}
        # Exercise stock real account-scoped refresh, not merely mocked
        # fixture assertions. A different synthetic account must be refused.
        staged.write_bytes(freeze.canonical(canonical_auth('synthetic-account','synthetic-token-two')))
        need(ce.synchronize_refreshed_codex_auth(env,child) and
             ar.load_credential(str(canonical))==canonical_auth('synthetic-account','synthetic-token-two'),
             'native_isolation_refresh_failed')
        checks['same_account_atomic_refresh']={'passed':True}
        foreign=ce.stage_codex_home(child,d/'foreign',canonical_auth_path=canonical)
        other=Path(foreign['CODEX_HOME'])/'auth.json'
        other.write_bytes(freeze.canonical(canonical_auth('other-account','synthetic-token-three')))
        try:ce.synchronize_refreshed_codex_auth(foreign,child)
        except RuntimeError:pass
        else:raise ValueError('native_isolation_foreign_refresh_accepted')
        need(ar.load_credential(str(canonical))==canonical_auth('synthetic-account','synthetic-token-two'),
             'native_isolation_foreign_refresh_mutated')
        checks['foreign_account_refresh_refused']={'passed':True}
        permission=ce.codex_review_permission_profile_override(Path(env['CODEX_HOME']),canonical)
        need('network={ enabled=false }' in permission and str(canonical.parent) in permission and 'deny' in permission,
             'native_isolation_ordinary_permission_profile_changed')
        checks['ordinary_permission_profile_network_denied']={'passed':True}
        # All carried native subscription integrations share the stock
        # identity-bound cache synchronization; exercise each carried one.
        fixtures={'anthropic':lambda who,t:{'accountUuid':who,'claudeAiOauth':{'accessToken':t,'refreshToken':t}},
                  'google':lambda who,t:{'account_id':who,'access_token':t,'refresh_token':t},
                  'xai':lambda who,t:{'synthetic-issuer':{'user_id':who,'key':t,'refresh_token':t,'expires_at':'synthetic'}}}
        provider_results={}
        for provider,make in fixtures.items():
            if provider=='xai' and role!='engine':continue
            real=Path('/etc/topomare/rockingest/secrets')/('synthetic-'+provider+'.json')
            initial=make('synthetic-account','one');write_private(real,initial)
            cache=d/('cache-'+provider);cache.write_bytes(freeze.canonical(make('synthetic-account','two')))
            connection={'provider':provider,'credential_file':str(real)}
            changed=ar.synchronize_subscription_cache(connection,initial,cache)
            need(changed==make('synthetic-account','two') and ar.load_credential(str(real))==changed,
                 'native_isolation_provider_refresh_failed')
            cache.write_bytes(freeze.canonical(make('other-account','three')))
            try:ar.synchronize_subscription_cache(connection,changed,cache)
            except ar.AgentError:pass
            else:raise ValueError('native_isolation_provider_foreign_refresh_accepted')
            need(ar.load_credential(str(real))==changed,'native_isolation_provider_foreign_refresh_mutated')
            provider_results[provider]=True
        checks['provider_refresh_identity_bound']={'passed':True,'providers':provider_results}
        # Real child process reaping in the candidate's own private PID
        # namespace. No fake /proc and no unrelated host process.
        proc=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],cwd=scratch,
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**ce.codex_popen_kwargs(child))
        try:
            need(proc.pid in ce.child_uid_process_ids(child.uid),'native_isolation_child_pid_unobserved')
            ce.require_child_uid_reaped(child)
            proc.wait(timeout=10)
            need(not ce.child_uid_process_ids(child.uid),'native_isolation_child_survived')
        finally:
            if proc.poll() is None:proc.kill();proc.wait(timeout=5)
        checks['real_child_uid_reaped']={'passed':True}
    # Actual installed CLI executables from the immutable candidate role.
    observed={}
    for command in COMMANDS[role]:
        executable=Path(shutil.which(command) or '')
        need(executable.is_file(),'native_isolation_client_missing')
        with tempfile.TemporaryDirectory(prefix='native-isolation-version-') as home:
            result=subprocess.run([str(executable),'--version'],capture_output=True,timeout=15,
                 env={'HOME':home,'PATH':os.environ['PATH'],'LANG':'C.UTF-8','TERM':'dumb'},cwd=home)
        need(result.returncode==0 and re.findall(r'\b\d+\.\d+\.\d+\b',result.stdout.decode(errors='replace')[:256])==[versions[command]],
             'native_isolation_client_version_mismatch')
        observed[command]={'version':versions[command],'executableSha256':paced_hash(executable.resolve())}
    checks['installed_client_roster']={'passed':True}
    runtime_files={'workers/ingestion/src/climbing_ingest_worker/codex_environment.py':Path(ce.__file__),
                   'workers/ingestion/src/climbing_ingest_worker/agent_runtime.py':Path(ar.__file__)}
    if role=='engine':
        from rockingest_engine import subscription_client
        runtime_files['engine/rockingest_engine/subscription_client.py']=Path(subscription_client.__file__)
    else:
        from climbing_ingest_worker import codex_review
        runtime_files['workers/ingestion/src/climbing_ingest_worker/codex_review.py']=Path(codex_review.__file__)
    runtime_hashes={k:sha256(p.read_bytes()).hexdigest() for k,p in runtime_files.items()}
    runtime_sha=freeze.digest(runtime_hashes)
    need(set(checks)==set(CHECKS),'native_isolation_check_roster_changed')
    return {'contract':'rockingest.native-client-isolation-role.v1','sourceSha256':source_sha,'runtimeSha256':runtime_sha,'runtimeFiles':runtime_hashes,
            'clients':observed,'checks':checks,'passed':True}


def source_basis(source):
    source=source.resolve(strict=True)
    raw=(source/'ops/native-clients/pins.json').read_bytes();pins=json.loads(raw);pin_sha=sha256(raw).hexdigest()
    versions={p['command']:p['version'] for p in pins['providers']}
    source_sha=freeze.digest({'pinsSha256':pin_sha,'stockTestSha256':sha256((source/'workers/ingestion/tests/test_codex_environment.py').read_bytes()).hexdigest(),
        'operatorSha256':sha256(Path(__file__).read_bytes()).hexdigest()})
    return source,pin_sha,versions,source_sha

def run_role(root,role,x,source,versions,source_sha):
    image=x['imageId']
    need(freeze.IMAGE.fullmatch(image),'native_isolation_wrong_role')
    name='rockingest-native-isolation-'+root.name[-16:]+'-'+role
    py='python3' if role=='engine' else '/app/.venv/bin/python'
    args=['docker','run','--rm','--pull','never','--name',name,'--network','none','--read-only','--cap-drop','ALL',
        *[part for cap in ('CHOWN','DAC_OVERRIDE','DAC_READ_SEARCH','SETUID','SETGID','KILL') for part in ('--cap-add',cap)],
        '--security-opt','no-new-privileges','--security-opt','apparmor=unconfined','--security-opt','seccomp=unconfined','--security-opt','systempaths=unconfined',
        '--cgroup-parent','topomare-work-light.slice','--cpu-shares','128','--memory','864m','--memory-swap','864m','--pids-limit','128',
        '--user','0:0','--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=160m,mode=1777',
        '--tmpfs','/etc/topomare/rockingest/secrets:rw,noexec,nosuid,nodev,size=2m,mode=0700',
        '--env','PYTHONDONTWRITEBYTECODE=1','--env','PYTHONPATH=/app/engine:/app/adapters:/operator',
        '--mount',f'type=bind,src={Path(__file__).resolve()},dst=/operator/isolate.py,readonly',
        '--mount',f'type=bind,src={Path(freeze.__file__).resolve()},dst=/operator/freeze.py,readonly',
        '--mount',f'type=bind,src={source/"workers/ingestion/tests/test_codex_environment.py"},dst=/stock-tests/test_codex_environment.py,readonly',
        '--entrypoint',py,image,'-B','/operator/isolate.py','peer','--role',role,'--versions',json.dumps(versions),'--source-sha',source_sha]
    result=subprocess.run(args,capture_output=True,timeout=240)
    removed=subprocess.run(['docker','container','inspect','--format','{{.Id}}',name],capture_output=True,timeout=10)
    need(removed.returncode!=0 and (b'No such container' in removed.stderr or b'No such object' in removed.stderr),
         'native_isolation_peer_cleanup_unconfirmed')
    need(result.returncode==0 and 0<len(result.stdout)<=262144,'native_isolation_candidate_role_refused')
    proof=json.loads(result.stdout)
    need(proof['contract']=='rockingest.native-client-isolation-role.v1' and proof['sourceSha256']==source_sha and
         proof['passed'] is True and set(proof['checks'])==set(CHECKS) and set(proof['clients'])==set(COMMANDS[role]),
         'native_isolation_candidate_receipt_invalid')
    need(proof['runtimeSha256']==freeze.digest(proof['runtimeFiles']) and
         set(proof['runtimeFiles'])=={'workers/ingestion/src/climbing_ingest_worker/codex_environment.py',
              'workers/ingestion/src/climbing_ingest_worker/agent_runtime.py',
              'engine/rockingest_engine/subscription_client.py' if role=='engine' else
              'workers/ingestion/src/climbing_ingest_worker/codex_review.py'} and
         all(sha256((source/path).read_bytes()).hexdigest()==raw for path,raw in proof['runtimeFiles'].items()),
         'native_isolation_candidate_runtime_source_changed')
    return {'imageId':image,'reference':x['reference'],**proof}
def validate_role_proof(proof,role,x,source,versions,source_sha):
    paths={'workers/ingestion/src/climbing_ingest_worker/codex_environment.py',
           'workers/ingestion/src/climbing_ingest_worker/agent_runtime.py',
           'engine/rockingest_engine/subscription_client.py' if role=='engine' else
           'workers/ingestion/src/climbing_ingest_worker/codex_review.py'}
    need(proof['contract']=='rockingest.native-client-isolation-role.v1' and proof['sourceSha256']==source_sha and
         proof['imageId']==x['imageId'] and proof['reference']==x['reference'] and proof['passed'] is True and
         set(proof['checks'])==set(CHECKS) and all(v['passed'] is True for v in proof['checks'].values()) and
         proof['checks']['stock_environment_regressions']['tests']==17 and
         proof['checks']['stock_environment_regressions']['skipped']==0 and
         set(proof['clients'])==set(COMMANDS[role]) and
         all(proof['clients'][c]['version']==versions[c] for c in COMMANDS[role]) and
         set(proof['runtimeFiles'])==paths and proof['runtimeSha256']==freeze.digest(proof['runtimeFiles']) and
         all(sha256((source/path).read_bytes()).hexdigest()==raw for path,raw in proof['runtimeFiles'].items()),
         'native_isolation_retained_role_proof_changed')
    return proof

def role_only(root,plan_sha,role,role_receipt,role_sha,source):
    source,pin_sha,versions,source_sha=source_basis(source)
    need(role_receipt==root/(role+'-qualified.json'),'native_isolation_role_receipt_outside_stage')
    x=freeze.read_pin(role_receipt,role_sha,cap=4*1024*1024)
    build=x['buildReceipt']
    need(x['activated'] is False and build['pinSha256']==pin_sha and build['noNetwork'] is True and
         {k:v['version'] for k,v in build['providerPackages'].items()}=={c:versions[c] for c in COMMANDS[role]},
         'native_isolation_role_packaging_unqualified')
    # Seal the actual existing immutable qualified role and exact source.
    target=root/(role+'-isolation.json')
    if target.exists():
        prior=freeze.read_pin(target,sha256(target.read_bytes()).hexdigest(),cap=4*1024*1024)
        need(prior['planSha256']==plan_sha and prior['roleReceiptSha256']==role_sha and prior['role']==role,
             'native_isolation_early_role_receipt_changed')
        validate_role_proof(prior['proof'],role,x,source,versions,source_sha)
        return prior
    proof=run_role(root,role,x,source,versions,source_sha)
    validate_role_proof(proof,role,x,source,versions,source_sha)
    value={'contract':'rockingest.native-client-isolation-single-role.v1','planSha256':plan_sha,'role':role,
           'roleReceiptSha256':role_sha,'proof':proof,'network':'none','productionCredentialsMounted':False,
           'providerCalls':0,'passed':True}
    from update import dump
    dump(target,value,immutable=True)
    return value

def host(root,plan_sha,qualification_sha,qualification,source):
    source,pin_sha,versions,source_sha=source_basis(source)
    q=freeze.read_pin(qualification,qualification_sha,cap=4*1024*1024)
    need(q['planSha256']==plan_sha,'native_isolation_wrong_plan')
    roles={}
    for role in ('engine','automation'):
        x=q['roles'][role];early=root/(role+'-isolation.json')
        if early.exists():
            prior=freeze.read_pin(early,sha256(early.read_bytes()).hexdigest(),cap=4*1024*1024)
            need(prior['contract']=='rockingest.native-client-isolation-single-role.v1' and
                 prior['planSha256']==plan_sha and prior['role']==role and
                 prior['roleReceiptSha256']==x.get('receiptSha256') and prior['providerCalls']==0 and
                 prior['productionCredentialsMounted'] is False,'native_isolation_early_role_receipt_changed')
            roles[role]=validate_role_proof(prior['proof'],role,x,source,versions,source_sha)
        else:
            proof=run_role(root,role,x,source,versions,source_sha)
            roles[role]=validate_role_proof(proof,role,x,source,versions,source_sha)
    value={'contract':CONTRACT,'planSha256':plan_sha,'qualificationSha256':qualification_sha,'roles':roles,
           'network':'none','productionCredentialsMounted':False,'providerCalls':0,'passed':True}
    from update import dump
    dump(root/'isolation-qualification.json',value,immutable=True)
    return value

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    x=sub.add_parser('peer');x.add_argument('--role',choices=COMMANDS,required=True);x.add_argument('--versions',required=True);x.add_argument('--source-sha',required=True)
    x=sub.add_parser('host');x.add_argument('--root',type=Path,required=True);x.add_argument('--plan-sha',required=True)
    x.add_argument('--qualification-sha',required=True);x.add_argument('--qualification',type=Path,required=True);x.add_argument('--source',type=Path,required=True)
    x=sub.add_parser('role');x.add_argument('--root',type=Path,required=True);x.add_argument('--plan-sha',required=True);x.add_argument('--role',choices=COMMANDS,required=True)
    x.add_argument('--role-receipt',type=Path,required=True);x.add_argument('--role-receipt-sha',required=True);x.add_argument('--source',type=Path,required=True)
    a=p.parse_args()
    if a.action=='peer':value=peer(a.role,json.loads(a.versions),a.source_sha)
    elif a.action=='role':value=role_only(a.root,a.plan_sha,a.role,a.role_receipt,a.role_receipt_sha,a.source)
    else:value=host(a.root,a.plan_sha,a.qualification_sha,a.qualification,a.source)
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()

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
    need(results.wasSuccessful() and results.testsRun>=15,'native_isolation_stock_regression_failed')
    checks['stock_environment_regressions']={'passed':True,'tests':results.testsRun}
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
        need(result.returncode==0 and versions[command] in result.stdout.decode(errors='replace')[:256],
             'native_isolation_client_version_mismatch')
        observed[command]={'version':versions[command],'executableSha256':sha256(executable.resolve().read_bytes()).hexdigest()}
    checks['installed_client_roster']={'passed':True}
    runtime_files=[Path(ce.__file__),Path(ar.__file__)]
    if role=='engine':
        from rockingest_engine import subscription_client
        runtime_files.append(Path(subscription_client.__file__))
    else:
        from climbing_ingest_worker import codex_review
        runtime_files.append(Path(codex_review.__file__))
    runtime_sha=freeze.digest({p.name:sha256(p.read_bytes()).hexdigest() for p in runtime_files})
    need(set(checks)==set(CHECKS),'native_isolation_check_roster_changed')
    return {'contract':'rockingest.native-client-isolation-role.v1','sourceSha256':source_sha,'runtimeSha256':runtime_sha,
            'clients':observed,'checks':checks,'passed':True}

def host(root,plan_sha,qualification_sha,qualification,source):
    source=source.resolve(strict=True)
    pins_raw=(source/'ops/native-clients/pins.json').read_bytes();pins=json.loads(pins_raw)
    pin_sha=sha256(pins_raw).hexdigest()
    q=freeze.read_pin(qualification,qualification_sha,cap=4*1024*1024)
    need(q['planSha256']==plan_sha,'native_isolation_wrong_plan')
    versions={p['command']:p['version'] for p in pins['providers']}
    source_sha=freeze.digest({'pinsSha256':pin_sha,'stockTestSha256':sha256((source/'workers/ingestion/tests/test_codex_environment.py').read_bytes()).hexdigest(),
        'operatorSha256':sha256(Path(__file__).read_bytes()).hexdigest()})
    roles={}
    for role in ('engine','automation'):
        x=q['roles'][role];image=x['imageId']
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
        need(result.returncode==0 and 0<len(result.stdout)<=262144,'native_isolation_candidate_role_refused')
        proof=json.loads(result.stdout)
        need(proof['contract']=='rockingest.native-client-isolation-role.v1' and proof['sourceSha256']==source_sha and
             proof['passed'] is True and set(proof['checks'])==set(CHECKS) and set(proof['clients'])==set(COMMANDS[role]),
             'native_isolation_candidate_receipt_invalid')
        roles[role]={'imageId':image,'reference':x['reference'],**proof}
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
    a=p.parse_args()
    value=peer(a.role,json.loads(a.versions),a.source_sha) if a.action=='peer' else host(a.root,a.plan_sha,a.qualification_sha,a.qualification,a.source)
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()

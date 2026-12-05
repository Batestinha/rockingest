#!/usr/bin/env python3
"""Fresh official registry metadata and actual immutable deployed client probes."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import importlib.util
from datetime import datetime,timezone

from update import need,read,dump,command,now
import native_client_drift as drift
import freeze
import work_lane
import release_runtime

def env_current():
    values={}
    for line in Path('/etc/topomare/rockingest/direct-releases/current.env').read_text().splitlines():
        if not line or line.startswith('#'):continue
        k,s,v=line.partition('=');need(s and k not in values,'native_client_live_release_invalid');values[k]=v
    return values

def module(path,name):
    spec=importlib.util.spec_from_file_location(name,path);value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value

BBA_NATIVE_ROLE_SOURCE='bba46bfd710fec762443a732e4550e288cc1377d'
BBA_INSTALLER='3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2'
UNIT_INSTALLER='0110c001cab515f0601141f001a83cf37ece106c81b98e20b438f2e7ec37c0be'

def installed_verifier_lineage(current,role,release,commit,observed):
    # Probe measures actual bytes in each immutable role. The retained dormant
    # BBA automation role is never presented as having the engine's new script.
    need(freeze.SHA.fullmatch(observed or ''),'native_client_installed_verifier_unavailable')
    expected=sha256((current/'ops/native-clients/install.mjs').read_bytes()).hexdigest()
    if observed==expected:
        return {'installedVerifierSha256':observed,'installedVerifierStatus':'current_source_bytes','installedVerifierRoleSourceRevision':release}
    need(role=='auto_patch' and release==BBA_NATIVE_ROLE_SOURCE and observed==BBA_INSTALLER and expected==UNIT_INSTALLER,
         'native_client_installed_verifier_lineage_unqualified')
    lineage=json.loads((current/'ops/native-clients/installer-lineage.json').read_bytes())
    need(lineage=={'contract':'rockingest.native-client-installer-unit-lineage.v1','priorInstallerSha256':BBA_INSTALLER,
          'controllerInstallerSha256':UNIT_INSTALLER,'normalCLI':'unchanged','receiptContract':'rockingest.native-client-build.v1',
          'unitContract':'rockingest.native-client-build-unit.v1','pinsChangeAllowed':False},'native_client_installed_verifier_lineage_unqualified')
    return {'installedVerifierSha256':observed,'installedVerifierStatus':'retained_bba_automation_source_bytes','installedVerifierRoleSourceRevision':release}

def role_versions(current,pins,role,reference,commit):
    # A single common boundary for both daily observation and sealing the
    # 48h baseline. The stock start guard checks fresh protected pressure,
    # WABP and kernel PSI under the actual host slot, before even inspect.
    with work_lane.heavy_slot():
        try:release_runtime.pressure()
        except (ValueError,OSError,KeyError,TypeError,StopIteration) as error:
            reason=str(error)
            if reason not in ('kernel_io_pressure_refused','pressure_witness_stale','io_pressure_refused','wabp_refused'):
                reason='native_client_guard_unavailable'
            raise work_lane.LaneDeferred(reason) from None
        return _role_versions(current,pins,role,reference,commit)

def _role_versions(current,pins,role,reference,commit):
    image=json.loads(command(['docker','image','inspect',reference,'--format','{{json .}}']))
    identity=image['Id'];need(freeze.IMAGE.fullmatch(identity),'native_client_live_image_invalid')
    labels=image.get('Config',{}).get('Labels',{}) or {}
    label=labels.get('de.topomare.rockingest.native-client-pins-sha256') or labels.get('de.topomare.native-client.pins-sha256')
    code=current/'ops/native-clients'
    mounted=['--mount',f'type=bind,src={code},dst=/native-operator,readonly']
    python='python3' if role=='engine' else '/app/.venv/bin/python'
    # Exactly one credential-free bounded read-only container per role. No
    # application service, daemon, source archive or provider call is started.
    probe="""import json,os,pathlib,sys
sys.path.insert(0,'/native-operator')
import native_client_drift as d
from datetime import datetime,timezone
pins=json.loads(pathlib.Path('/native-operator/pins.json').read_text())
result=d.local_observe(sys.argv[1],pins,datetime.now(timezone.utc))
from role_receipt import active_receipt
receipt=active_receipt(sys.argv[1],sys.argv[2] if sys.argv[2]!='-' else None)
result['embeddedPinSha256']=receipt['pinSha256'] if receipt else None
result['embeddedReceiptSha256']=receipt['receiptSha256'] if receipt else None
result['embeddedRolePinsSha256']=None
result['embeddedInstallerSha256']=None
if receipt:
 p=pathlib.Path('/app/native-client-pins.json')
 script=pathlib.Path('/app/native-client-install.mjs')
 if not p.is_file() or p.is_symlink() or not script.is_file() or script.is_symlink():raise ValueError('embedded native source bytes unavailable')
 import hashlib
 result['embeddedInstallerSha256']=hashlib.sha256(script.read_bytes()).hexdigest()
 if p.is_file():
  raw=p.read_bytes()
  if hashlib.sha256(raw).hexdigest()!=receipt['pinSha256']:raise ValueError('embedded source pins changed')
  result['embeddedRolePinsSha256']=d.role_pin_sha(json.loads(raw),sys.argv[1])
print(json.dumps(result))
"""
    args=['docker','run','--rm','--pull','never','--network','none','--read-only','--cap-drop','ALL',
          '--security-opt','no-new-privileges','--cgroup-parent','topomare-work-light.slice','--cpu-shares','128',
          '--memory','384m','--memory-swap','384m','--pids-limit','32',
          '--tmpfs','/tmp:rw,nosuid,nodev,size=32m',*mounted,'--entrypoint',python,identity,
          '-B','-c',probe,role,label or '-']
    result=json.loads(command(args,timeout=60))
    embedded=result.pop('embeddedPinSha256')
    receipt_sha=result.pop('embeddedReceiptSha256')
    role_pin_sha=result.pop('embeddedRolePinsSha256')
    installer=result.pop('embeddedInstallerSha256')
    labels=image.get('Config',{}).get('Labels',{}) or {}
    if role=='engine':
        running=command(['docker','inspect','--format','{{.Image}}','rockingest-engine-1']).decode().strip()
        need(running==identity,'native_client_observed_engine_not_running_release')
    release=labels.get('org.opencontainers.image.revision')
    # The probe is independent byte identity. Do not simply claim this
    # image's pin provenance based on current checkout or expected version.
    need(freeze.OID.fullmatch(release or ''),'native_client_image_release_revision_missing')
    pin_sha=labels.get('de.topomare.rockingest.native-client-pins-sha256') or labels.get('de.topomare.native-client.pins-sha256') or embedded
    need(not embedded or embedded==pin_sha,'native_client_image_pin_provenance_changed')
    if pin_sha is not None:need(freeze.SHA.fullmatch(pin_sha),'native_client_image_pin_label_invalid')
    lineage=installed_verifier_lineage(current,role,release,commit,installer) if embedded else {'installedVerifierSha256':None,'installedVerifierStatus':'unavailable','installedVerifierRoleSourceRevision':release}
    return {'imageId':identity,'releaseCommit':release,'pinsSha256':pin_sha,'reference':reference,'buildReceiptSha256':receipt_sha,'rolePinsSha256':role_pin_sha,**lineage,**result}

def merge_pipeline_observations(observations,public,all_results):
    for role in ('engine','auto_patch'):
        observations_role=observations['images'][role]
        for provider,obs in observations_role['providers'].items():
            # Compare only the exact same enabled account (prefer ordinary
            # commissioned deterministic accountRef order), never two logins.
            candidates=sorted((a['accountRef'] for a in public['enabledAccounts'] if a['provider']==provider and a['accessType']=='subscription'))
            if not candidates:continue
            row=next((x for x in all_results[role] if x['accountRef']==candidates[0]),None)
            obs.update(modelsStatus='observed' if row else 'unavailable',
                models=sorted({x['model'] for x in row['models']}) if row else None,
                modelsObservedAt=row['checkedAt'] if row else None,accountRef=candidates[0] if row else None,
                modelsSource=row['source'] if row else None,modelsComplete=bool(row))
    active={a['accountRef'] for a in public['enabledAccounts'] if a['accessType']=='subscription' and a['provider']!='xai'}
    observations['pipelineCatalogs']={'accounts':[{'accountRef':a['accountRef'],'provider':a['provider'],
       'accessType':a['accessType'],'roles':['engine','auto_patch'] if a['accountRef'] in active else ['engine']}
       for a in public['enabledAccounts']],
       'catalogs':[{'role':role,'accountRef':r['accountRef'],'provider':r['provider'],'accessType':r['accessType'],
             'source':r['source'],'checkedAt':r['checkedAt'],'models':sorted({m['model'] for m in r['models']}),
             'complete':True} for role in ('engine','auto_patch') for r in all_results[role]]}

def project_workstation(workstation):
    host={}
    for provider,row in workstation['providers'].items():
        v=row.get('reportedVersion');ok=isinstance(v,str) and drift.VERSION.fullmatch(v)
        cached=row.get('visibility')=='fresh_local_model_cache'
        codex=provider=='openai' and row.get('visibility')=='fresh_local_authenticated_native_catalog' and row.get('catalogSource')=='codex_app_server_model_list' and row.get('complete') is True and row.get('metadataOnly') is True
        claude=row.get('visibility')=='fresh_local_authenticated_control'
        grok=provider=='xai' and row.get('catalogSource')=='grok_models' and row.get('visibility')=='fresh_local_cli_models' and bool(row.get('models'))
        concrete=[m['model'] for m in row['models'] if not claude or m.get('concrete') is True] if cached or codex or claude or grok else []
        observed=bool(concrete);complete=cached or codex or grok or claude and len(concrete)==len(row['models'])
        host[provider]={'versionStatus':'observed' if ok else 'not_installed' if row.get('installed') is False else 'unavailable',
            'version':v if ok else None,'observedAt':workstation['observedAt'],'modelsStatus':'observed' if observed else 'unavailable',
            'models':sorted(set(concrete)) if observed else None,
            'modelsObservedAt':row.get('fetchedAt') if observed else None,'accountRef':None,
            'modelsSource':'local_cache' if cached else 'runtime_native' if observed else None,'modelsComplete':bool(complete),
            'modelsAccessType':'subscription' if observed else None}
    return host

def collect(root,current):
    pins,_=read(current/'ops/native-clients/pins.json')
    env=env_current();commit=env['ROCKINGEST_RELEASE_COMMIT']
    command([sys.executable,Path(__file__).with_name('native_client_drift.py'),'resolve',
             '--pins',current/'ops/native-clients/pins.json','--latest-out',root/'official-latest.json',
             '--linux-out',root/'official-linux.json','--now',now()],timeout=240)
    # Real Fedora workstation relay is distinct from Strongsidecar. Its
    # fresh provider model list is preferred; explicitly labelled cache is
    # fallback only. Neither establishes cross-host account equivalence.
    relay=json.loads(command([sys.executable,Path(__file__).with_name('board-relay.py'),'observe',
                              '--attempt',freeze.digest({'at':now(),'commit':commit})],timeout=660))
    need(relay['state']=='observed' and relay['observation']['host']=='fedora','native_client_workstation_observation_unavailable')
    workstation=relay['observation'];dump(root/'workstation.json',workstation,immutable=True)
    host=project_workstation(workstation)
    observations={'contract':drift.OBS,'observedAt':now(),'host':{'providers':host},'images':{}}
    for role,key in [('engine','ROCKINGEST_ENGINE_IMAGE'),('auto_patch','ROCKINGEST_AUTOMATION_IMAGE')]:
        observations['images'][role]=role_versions(current,pins,role,env[key],commit)
    # Fresh authenticated model visibility reads for each enabled account.
    # Credential material stays with the existing host controller / isolated
    # exact role; only opaque account references and model metadata survive.
    routes=module(Path(__file__).parent/'route-qualify.py','native_metadata')
    public,private=routes.assigned(routes.registry())
    scope=root/'metadata-private.json';routes.save(scope,private)
    all_results={};unavailable={}
    for role,role_key in [('engine','engine'),('automation','auto_patch')]:
        with work_lane.heavy_slot():
            result=routes.run_role(root,role+'-metadata',observations['images'][role_key]['imageId'],scope,private,metadata_only=True)
        all_results[role_key]=result['catalogs'];unavailable[role_key]=result.get('catalogsUnavailable',[])
    # Workstation metadata is not automatically the selected pipeline
    # subscription. The genuine role catalogs remain callable and separate.
    all_results['host']=[]
    enabled={a['accountRef'] for a in public['enabledAccounts']}
    dump(root/'registered-catalogs.json',{'contract':'rockingest.native-client-registered-catalogs.v1',
         'accounts':[{'accountRef':a['accountRef'],'provider':a['provider'],'accessType':a['access_type'],
                      'enabled':a['enabled']} for a in private['registeredAccounts']],
         'catalogs':all_results,'unavailable':unavailable},immutable=True)
    # Disabled accounts are genuine observed metadata, never routes or
    # commissioned candidate inference; aliases remain nonselectable.
    all_results={k:[r for r in rows if r['accountRef'] in enabled and r.get('complete',True)]
                 for k,rows in all_results.items()}
    dump(root/'catalogs.json',{**public,'catalogs':all_results},immutable=True)
    merge_pipeline_observations(observations,public,all_results)
    dump(root/'observations.json',observations,immutable=True)
    return {'contract':'rockingest.native-client-observation-receipt.v1','observationsSha256':sha256((root/'observations.json').read_bytes()).hexdigest()}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--current',type=Path,required=True);a=p.parse_args()
    need(os.geteuid()==0,'native_client_observation_root_required')
    try:print(json.dumps(collect(a.root,a.current)))
    except work_lane.LaneDeferred as error:
        print(json.dumps(error.receipt));raise SystemExit(75)
if __name__=='__main__':main()

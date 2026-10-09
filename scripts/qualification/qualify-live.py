#!/usr/bin/env python3
"""Read-only host orchestration; observe the app inside its deployed container."""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

from scenario_suite import qualify_live_completion


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--suite',type=Path,required=True)
    parser.add_argument('--source',type=Path,default=Path('/opt/topomare/rockingest/direct-current'))
    parser.add_argument('--platform-source',type=Path,default=Path('/srv/topomare-data/release-authority/providers/platform-host-tools'))
    parser.add_argument('--profile',type=Path,default=Path('/etc/topomare/host-profile.json'))
    parser.add_argument('--api-container',default='rockingest-api-1')
    parser.add_argument('--since',required=True,help='UTC activation timestamp of this exact release')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    report=json.loads(args.suite.read_text())
    spec=importlib.util.spec_from_file_location('stack_e2e',Path(__file__).with_name('run-stack-e2e.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source=args.source.resolve()
    identity=json.loads((source/'.direct-source.json').read_text())
    api=json.loads(subprocess.check_output(['docker','inspect',args.api_container],text=True))[0]
    image=json.loads(subprocess.check_output(['docker','image','inspect',api['Image']],text=True))[0]
    if image['Config']['Labels'].get('org.opencontainers.image.revision')!=identity['commit']:
        raise ValueError('The API image does not match the observed release source')
    bindings=dict(line.split('=',1) for line in Path('/etc/topomare/rockingest/direct-releases/current.env').read_text().splitlines()
        if line and not line.startswith('#') and '=' in line)
    images={}
    for role in ['API','WEB','DATABASE','INGESTION','AUTOMATION']:
        reference=bindings['ROCKINGEST_'+role+'_IMAGE']
        current=json.loads(subprocess.check_output(['docker','image','inspect',reference],text=True))[0]
        if current['Config']['Labels'].get('org.opencontainers.image.revision')!=identity['commit']:
            raise ValueError('A changed runtime role is not at the qualified revision: '+role)
        images[role]=current['Id']
    installed=Path('/usr/local/libexec/topomare-host-portability')
    for name in ['work-scheduler.mjs','work-fairness.mjs','heavy-work-runner.mjs','heavy-work-dispatch.mjs','release-manager.mjs']:
        if (installed/name).read_bytes()!=(args.platform_source/'ops/host-portability'/name).read_bytes():
            raise ValueError('Installed scheduler differs from the qualified source: '+name)
    observer=(source/'scripts/qualification/live_observation.mjs').read_text()
    result=subprocess.run(['docker','exec','-i',args.api_container,'node','--input-type=module','-',args.since],
        input=observer,text=True,capture_output=True,check=True,timeout=120)
    evidence=json.loads(result.stdout)
    profile=json.loads(args.profile.read_text())
    memory=dict(line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())
    status=json.loads(Path(profile['resources']['heavyWork']['summaryFile']).read_text())
    status_age=(datetime.now(timezone.utc)-datetime.fromisoformat(status['observedAt'].replace('Z','+00:00'))).total_seconds()
    evidence.update(sourceSha256=module.source_digest(source,args.platform_source.resolve()),runtimeImages=images,
        releaseCommit=identity['commit'],apiImage=api['Image'],observedSince=args.since,
        memoryTotalMiB=int(memory['MemTotal'].split()[0])/1024,
        hostReserveMiB=profile['resources']['hostReserveMiB'],
        rockdevEnabled=profile['services']['rockdev']['enabled'] and 0<=status_age<=120
            and status.get('rockdevScanningPaused') is False,
        pdfMemoryMiB=profile['resources']['heavyWork']['jobs']['rockingest-ingestion']['memoryMiB'],
        preparationMemoryMiB=profile['resources']['heavyWork']['jobs']['rockingest-preparation']['memoryMiB'],
        evidenceMemoryMiB=profile['resources']['heavyWork']['jobs']['rockingest-evidence']['memoryMiB'])
    qualify_live_completion(report,evidence,now=datetime.now(timezone.utc))
    report['lastLiveObservation']=evidence
    args.output.parent.mkdir(parents=True,exist_ok=True)
    temporary=args.output.with_suffix('.pending')
    temporary.write_text(json.dumps(report,indent=2)+'\n');temporary.replace(args.output)
    print(json.dumps({'qualifiedForSoak':report['qualifiedForSoak'],'checks':report['liveCompletionChecks'],
        'receipt':str(args.output)}))
    return 0 if report['qualifiedForSoak'] else 1


if __name__=='__main__':sys.exit(main())

#!/usr/bin/env python3
"""External trusted live-role witness for the ordinary 48h report baseline."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import freeze
from update import CURRENT,active_identity,read,dump,need,now
import observe
import work_lane

def seal(manifest,active):
    need(manifest.get('status')=='qualified_run' and manifest.get('deadlineHours')==48 and
         len(manifest['sources'])==3 and freeze.SHA.fullmatch(manifest.get('completeSourceGoldSha256','')) and
         not {'nativeClientFreeze','nativeClientWitness','nativeClientWitnessSha256'}&set(manifest),
         'unattended_native_client_source_manifest_invalid')
    commit,tree=active_identity(active)
    pins,pin_sha=read(active/'ops/native-clients/pins.json')
    env=observe.env_current();need(env['ROCKINGEST_RELEASE_COMMIT']==commit and env['ROCKINGEST_RELEASE_TREE']==tree,
                                  'unattended_native_client_live_identity_changed')
    roles={}
    for role,key in [('engine','ROCKINGEST_ENGINE_IMAGE'),('auto_patch','ROCKINGEST_AUTOMATION_IMAGE')]:
        actual=observe.role_versions(active,pins,role,env[key],commit)
        need((actual['pinsSha256']==pin_sha or role=='auto_patch' and actual.get('rolePinsSha256')==observe.drift.role_pin_sha(pins,role)) and freeze.SHA.fullmatch(actual.get('buildReceiptSha256','')) and
             all(r['versionStatus']=='observed' for r in actual['providers'].values()),
             'unattended_native_client_live_receipt_missing')
        roles['automation' if role=='auto_patch' else role]=actual
    clients={r['command']:{'version':r['version'],'artifactSha256':freeze.digest({'integrity':r['integrity'],'linuxX64':r['linuxX64']})}
             for r in pins['providers']}
    images={r:v['imageId'] for r,v in roles.items()}
    identity=freeze.digest({'manifest':manifest,'commit':commit,'tree':tree,'pinsSha256':pin_sha,'roleImages':images})
    frozen=freeze.validate_manifest({'contract':'rockingest.native-client-freeze.v1','windowId':identity,
       'releaseCommit':commit,'releaseTree':tree,'pinsSha256':pin_sha,'roleImages':images,'clients':clients,
       'durationSeconds':172800,'purpose':'unattended_48h_qualification'})
    freeze.verify_live_release(frozen)
    witness={'contract':'rockingest.unattended-client-witness.v1','observedAt':now(),'freeze':frozen,'roles':roles,
             'authority':'trusted_external_live_release_operator'}
    return {**manifest,'nativeClientFreeze':frozen,'nativeClientWitness':witness,'nativeClientWitnessSha256':freeze.digest(witness)}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--manifest-sha256',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    need(os.geteuid()==0,'unattended_native_client_host_root_required')
    manifest=freeze.read_pin(a.manifest,a.manifest_sha256,cap=4*1024*1024)
    try:result=seal(manifest,CURRENT.resolve(strict=True))
    except work_lane.LaneDeferred as error:
        print(json.dumps(error.receipt));raise SystemExit(75)
    d=dump(a.output,result,immutable=True)
    print(json.dumps({'contract':'rockingest.unattended-client-witness-receipt.v1','manifestSha256':d,
                      'windowId':result['nativeClientFreeze']['windowId']}))
if __name__=='__main__':main()

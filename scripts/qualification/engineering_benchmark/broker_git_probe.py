"""Broker-side no-provider exact historical Git/runtime and stock input check."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess as sp
import sys

import replay

GIT=Path('/usr/bin/git')
ENV={'PATH':'/usr/bin:/bin','LANG':'C','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1'}

def sha(path):
    s=path.stat()
    replay.need(stat.S_ISREG(s.st_mode) and 0<s.st_size<=64*1024**2,'broker_git_component_invalid')
    with path.open('rb') as f:
        return sha256(f.read()).hexdigest()

def toolchain():
    replay.need(GIT.is_file() and not GIT.is_symlink() and os.access(GIT,os.X_OK),'broker_canonical_git_unavailable')
    version=sp.check_output([str(GIT),'--version'],env=ENV,stderr=sp.DEVNULL,timeout=5).decode().strip()
    replay.need(re.fullmatch(r'git version [0-9][0-9A-Za-z.\-]+',version),'broker_git_version_unavailable')
    raw=sp.check_output(['/usr/bin/ldd',str(GIT)],env=ENV,stderr=sp.DEVNULL,timeout=5).decode()
    dependencies=[]
    for line in raw.splitlines():
        require=line.strip()
        if not require or require.startswith('linux-vdso.so'):continue
        replay.need('not found' not in require,'broker_git_dependency_unavailable')
        match=re.fullmatch(r'(?:(\S+)\s+=>\s+)?(/\S+)\s+\(0x[0-9a-f]+\)',require)
        replay.need(match is not None,'broker_git_dependency_unrecognized')
        soname,path=match.groups();resolved=Path(path).resolve(strict=True)
        dependencies.append({'soname':soname or resolved.name,'path':path,'resolvedPath':str(resolved),'sha256':sha(resolved)})
    replay.need(1<=len(dependencies)<=32,'broker_git_dependency_roster')
    return {'contract':'rockingest.broker-git-toolchain.v1','gitPath':str(GIT),'gitSha256':sha(GIT),'gitVersion':version,
            'dependencies':sorted(dependencies,key=lambda x:x['soname'])}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--toolchain-only',action='store_true');p.add_argument('--toolchain-sha');a=p.parse_args()
    t=toolchain()
    if a.toolchain_only:
        print(replay.canonical(t).decode());return
    replay.need(a.toolchain_sha==replay.digest(t),'broker_git_toolchain_changed')
    from rockingest_engine import guide_engineering_broker as stock
    from rockingest_guide_observer import engineering_native_protocol as wire
    cfg,_=stock.configuration()
    gate=wire.gate_module(cfg['gateFile'],cfg['gateSha256'])
    raw=sys.stdin.buffer.read(wire.MAX_BODY+1)
    request=wire.parse_request(gate,wire.strict_json(raw))
    replay.need(request['accessProfile']==wire.EXTENDED_PROFILE,'broker_profile_downgrade')
    stock.initial_baseline(gate,cfg,request)
    evidence,images,transient=stock.evidence_rows(cfg,request)
    primary=next(h for h in request['holds'] if h['workId']==request['primaryWorkId'])
    witnesses=[e for e in evidence if e['workId']==primary['workId']]
    replay.need(witnesses and not transient and (request.get('externalFinding') is not None or
        primary['row'] is not None and primary['view'] is None or any(e['kind']=='image' for e in witnesses)),
        'broker_exact_source_unavailable')
    # This is exactly the broker's pre-reservation Git/evidence operation, on
    # its actual runtime image and actual scoped HTTP peer; no native call.
    print(replay.canonical({'contract':'rockingest.broker-git-pre-dispatch.v1','toolchainSha256':replay.digest(t),
       'requestKey':request['key'],'requestSha256':wire.digest(request),'responseContract':request['responseContract'],
       'baseline':request['baseline'],'evidence':[{'kind':e['kind'],'id':e['evidenceId'],'bytesSha256':e['bytesSha256']} for e in evidence],
       'nativeImages':len(images),'providerCalls':0}).decode())
if __name__=='__main__':main()

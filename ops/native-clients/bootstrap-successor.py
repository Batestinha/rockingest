#!/usr/bin/env python3
"""Narrow R5 compatibility for the already running canonical bootstrap oneshot.

All image, V10 receipt, source, registry, guard and stock release checks
remain in the exact reviewed R5 operator. Only the systemd idle prerequisite
becomes proof that this precise single service owns the transition.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import types

import update
import release

SERVICE='topomare-rockingest-native-client-update.service'
TIMER='topomare-rockingest-native-client-update.timer'
CONTROLLER=Path('/opt/topomare/rockingest/native-client-controller')
SCRIPT=CONTROLLER/'ops/native-clients/bootstrap-update.py'
UNITS=Path('/etc/systemd/system')
PINS={
    'follow-on-runtime-dynamic.py':'7b76f5c11d5ca4f6552d2418250d1b537e941621cf80fcd4a6339a9d3ba27ebf',
    'follow-on-dynamic.py':'08d4529b8f0519b8b9178292508f1a5016ba8882df002d47bac9458ef00f8ee8',
    'follow-on-r4.py':'9c3c2db0ca1d65f201c9faec68a4ce9e4a15e71567c08152256813728ac3a1ad',
    'live-invariants.py':'7a168f6fdfd7c5c741bb51601fab9619a8f6488fe3fd817b229b3ddbdbb0cb38',
}

def need(ok,code):update.need(ok,code)
def digest(raw):return hashlib.sha256(raw).hexdigest()
def pinned(path,sha,maxbytes=2*1024*1024):
    path=Path(path);s=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(s.st_mode) and s.st_uid==0 and
         s.st_mode&0o022==0 and s.st_nlink==1 and 0<s.st_size<=maxbytes,
         'native_client_followon_untrusted_file')
    data=path.read_bytes();need(digest(data)==sha,'native_client_followon_operator_changed')
    return data

def verify_operator(folder):
    folder=Path(folder)
    need(folder.is_absolute() and folder.resolve()==folder and folder.stat().st_uid==0 and
         folder.stat().st_mode&0o022==0,'native_client_followon_operator_scope_changed')
    for name,sha in PINS.items():pinned(folder/name,sha)
    return folder

def prop(unit,key):
    return update.command(['systemctl','show',unit,'--property='+key,'--value'],timeout=15).decode().strip()

def controller_unit(manifest,pin):
    body=(CONTROLLER/'ops/native-clients'/SERVICE).read_text()
    args=[str(SCRIPT),'run','--manifest',str(manifest),'--manifest-sha',pin]
    return body.replace('ExecStart=', '# Original ExecStart=',1).replace(
        '[Service]\n','[Service]\nExecStart=/usr/bin/python3 -B '+' '.join(args)+'\n',1).encode()

def owns_service(*,pid=None,proc=Path('/proc'),systemd=prop,unitdir=UNITS):
    """Bind actual kernel parent and canonical oneshot, never fake idle state."""
    pid=os.getppid() if pid is None else pid
    need(pid>1 and systemd(SERVICE,'ActiveState')=='activating' and
         systemd(SERVICE,'SubState')=='start' and systemd(TIMER,'ActiveState')=='active',
         'native_client_followon_bootstrap_service_not_active')
    main=systemd(SERVICE,'MainPID');control=systemd(SERVICE,'ControlPID')
    need(main==str(pid) or main=='0' and control==str(pid),'native_client_followon_wrong_service_pid')
    need(systemd(SERVICE,'FragmentPath')==str(unitdir/SERVICE),'native_client_followon_foreign_unit')
    raw=(proc/str(pid)/'cmdline').read_bytes();need(0<len(raw)<=4096,'native_client_followon_wrong_service_argv')
    argv=raw.rstrip(b'\0').decode().split('\0')
    need(len(argv)==8 and argv[:4]==['/usr/bin/python3','-B',str(SCRIPT),'run'] and
         argv[4]=='--manifest' and argv[6]=='--manifest-sha' and re.fullmatch(r'[a-f0-9]{64}',argv[7]),
         'native_client_followon_wrong_service_argv')
    path=Path(argv[5]);pinned(path,argv[7])
    unit=unitdir/SERVICE;s=unit.lstat()
    need(unit.resolve()==unit and stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_mode&0o022==0 and
         unit.read_bytes()==controller_unit(path,argv[7]),'native_client_followon_foreign_unit')
    groups=(proc/str(pid)/'cgroup').read_text().splitlines()
    need(any(x.endswith('/'+SERVICE) for x in groups),'native_client_followon_wrong_service_cgroup')
    return True

def transform_source(raw,old_transform):
    text=old_transform(raw)
    old="need(systemd(SERVICE,'ActiveState') in ('inactive','failed','') and systemd(TIMER,'ActiveState') in ('inactive','failed',''),'unexpected_daily_timer_already_active')"
    need(text.count(old)==1,'native_client_followon_original_idle_check_changed')
    text=text.replace(old,"need(bootstrap_service_owned(),'unexpected_daily_timer_already_active')")
    # The one genuine updater is executing a normal recovery. It cannot stop
    # itself. Timer keeps one schedule and cannot start another oneshot
    # during this invocation. Only this exact running parent is admitted.
    old="""need(systemd(SERVICE,'ActiveState') in ('inactive','failed'),'daily_update_service_in_flight')
                if systemd(TIMER,'LoadState')!='not-found':cmd('systemctl','disable','--now',TIMER,timeout=30)
                need(systemd(SERVICE,'ActiveState') in ('inactive','failed'),'daily_update_service_started_during_rollback')"""
    need(text.count(old)==1,'native_client_followon_original_rollback_check_changed')
    text=text.replace(old,"need(bootstrap_service_owned(),'daily_update_service_in_flight')")
    # Preserve the kernel lock in actual guarded descendants on an ambiguous
    # cancellation; no extra lock is acquired in stock activation.
    old="child=sp.Popen(list(map(str,args)),stdout=f,stderr=sp.STDOUT)"
    need(text.count(old)==1,'native_client_followon_original_guard_child_changed')
    text=text.replace(old,"child=sp.Popen(list(map(str,args)),stdout=f,stderr=sp.STDOUT,pass_fds=bootstrap_guard_fds())")
    old="r=sp.run(list(map(str,args)),input=data,stdout=sp.PIPE,stderr=sp.PIPE,timeout=timeout)"
    need(text.count(old)==1,'native_client_followon_original_guard_command_changed')
    text=text.replace(old,"r=sp.run(list(map(str,args)),input=data,stdout=sp.PIPE,stderr=sp.PIPE,timeout=timeout,pass_fds=bootstrap_guard_fds() if str(args[0])==str(GUARD) else ())")
    return text

def load(folder):
    folder=verify_operator(folder)
    spec=importlib.util.spec_from_file_location('stock_r5',folder/'follow-on-runtime-dynamic.py')
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    def tool():
        path=folder/'follow-on-r4.py'
        text=pinned(path,PINS[path.name]).decode()
        f=types.ModuleType('bootstrap_r5');f.__file__=str(path)
        f.bootstrap_service_owned=owns_service
        f.bootstrap_guard_fds=lambda:(release.inherited_heavy_fd(required=True),)
        exec(compile(transform_source(text,m.transform),str(path),'exec'),f.__dict__)
        return f
    m.runtime_tool=tool
    return m

def main():
    need(os.geteuid()==0 and len(sys.argv)>=4 and sys.argv[1]=='--operator-dir','native_client_followon_root_and_operator_required')
    owns_service()
    m=load(Path(sys.argv[2]))
    sys.argv=[str(m.__file__),*sys.argv[3:]]
    try:m.main()
    except Exception as e:
        code=str(e)
        # Only known pressure or interrupted guard can be typed; arbitrary
        # exception details (including credential paths) are not emitted.
        allowed={'kernel_io_pressure_refused','pressure_witness_stale','io_pressure_refused','wabp_refused',
                 'guarded_build_cancel_pending_leave_lease','guarded_daily_runtime_build_incomplete'}
        print(json.dumps({'contract':'rockingest.native-client-bootstrap-followon-refusal.v1','reason':code if code in allowed else 'stock_followon_unconfirmed'}),file=sys.stderr)
        raise SystemExit(75 if code in allowed else 1) from None
if __name__=='__main__':main()

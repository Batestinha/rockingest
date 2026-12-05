#!/usr/bin/env python3
"""Install only the declared host timer from the active approved release."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile
from update import CONFIG,CURRENT,CODE,need,load_config

TIMER='topomare-rockingest-native-client-update.timer'
SERVICE='topomare-rockingest-native-client-update.service'
SYSTEMD=Path('/etc/systemd/system')

def run(*args):
    done=subprocess.run(args,timeout=20,capture_output=True)
    need(done.returncode==0,'native_client_timer_systemd_failed')

def install(expected,enable=False):
    need(os.geteuid()==0 and CODE==(CURRENT/'ops/native-clients').resolve() and
         CONFIG.resolve()==CONFIG and sha256(CONFIG.read_bytes()).hexdigest()==expected,
         'native_client_timer_config_or_release_changed')
    load_config(CONFIG)
    for filename in (TIMER,SERVICE):
        source=CODE/filename;dest=SYSTEMD/filename
        data=source.read_bytes()
        if dest.exists() and not dest.is_symlink() and dest.read_bytes()==data:continue
        need(not dest.is_symlink(),'native_client_timer_foreign_unit')
        fd,temp=tempfile.mkstemp(prefix='.rockingest-native-',dir=SYSTEMD)
        try:
            with os.fdopen(fd,'wb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno());os.fchmod(stream.fileno(),0o644)
            os.replace(temp,dest)
        finally:
            if os.path.exists(temp):os.unlink(temp)
    run('systemctl','daemon-reload')
    if enable:
        # Explicit initial commissioning; ordinary subsequent source releases
        # refresh unit files but cannot silently enable an uncommissioned timer.
        run('systemctl','enable','--now',TIMER)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config-sha256',required=True);p.add_argument('--enable',action='store_true');a=p.parse_args()
    install(a.config_sha256,a.enable)
if __name__=='__main__':main()

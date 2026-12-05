"""Identify the currently executable client prefix, not retained parent layers."""
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import time

COMMANDS={'engine':('codex','claude','gemini','grok'),'auto_patch':('codex','claude','gemini')}

def paced_hash(path):
    h=sha256();since=0
    with Path(path).open('rb') as stream:
        while chunk:=stream.read(1024*1024):
            h.update(chunk);since+=len(chunk)
            if since>=4*1024*1024:time.sleep(0.10);since=0
    return h.hexdigest()


def active_receipt(role,label,*,which=shutil.which,prefixes=None):
    if role not in COMMANDS:raise ValueError('native_client_role_invalid')
    commands=COMMANDS[role]
    active={c:Path(which(c)).resolve(strict=True) for c in commands if which(c)}
    if len(active)!=len(commands):return None
    if label is not None and not re.fullmatch(r'[a-f0-9]{64}',label):raise ValueError('native_client_image_pin_label_invalid')
    if prefixes is None:
        if role=='auto_patch':prefixes=[Path('/usr/local')]
        elif label:prefixes=[Path('/opt/rockingest-native-clients-'+label[:16]),Path('/opt/rockingest-native-clients')]
        else:
            # Old layers are possible but only a prefix containing ALL
            # current real executables can be live. Do not parse their files.
            prefixes=list({ancestor for p in active.values() for ancestor in p.parents
                           if ancestor.parent==Path('/opt') and ancestor.name.startswith('rockingest-native-clients')})
    matches=[]
    for prefix in prefixes:
        if not all(p.is_relative_to(prefix.resolve()) for p in active.values()):continue
        path=prefix/'share/rockingest/native-client-build.json'
        if not path.is_file():continue
        raw=path.read_bytes();r=json.loads(raw)
        if r.get('contract')!='rockingest.native-client-build.v1' or r.get('role')!=role:
            raise ValueError('native_client_active_receipt_invalid')
        pin=r.get('pinSha256')
        if not isinstance(pin,str) or not re.fullmatch(r'[a-f0-9]{64}',pin) or label and label!=pin:
            raise ValueError('native_client_active_receipt_pin_changed')
        rows=r['providers']
        if len(rows)!=len(commands) or {x['command'] for x in rows}!=set(commands):
            raise ValueError('native_client_active_receipt_roster_changed')
        for row in rows:
            p=(prefix/row['actualBin']).resolve(strict=True)
            if p!=active[row['command']] or not p.is_relative_to(prefix.resolve()) or paced_hash(p)!=row['executableSha256']:
                raise ValueError('native_client_active_executable_receipt_changed')
        matches.append({'pinSha256':pin,'receiptSha256':sha256(raw).hexdigest(),'providers':rows})
    if len(matches)>1:raise ValueError('native_client_ambiguous_active_receipt')
    if label and not matches:raise ValueError('native_client_labeled_executable_receipt_missing')
    return matches[0] if matches else None

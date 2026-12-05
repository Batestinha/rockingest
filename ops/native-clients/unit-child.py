"""Record exact child identity before launching the stock isolated unit.

If the parent is gone before the child records itself, exit before Docker
dispatch. The marker is attempt-specific, so late pre-dispatch exits cannot
be confused with a subsequent unit.
"""
import argparse,hashlib,importlib.util,json,os
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('checkpoint_files',HERE/'checkpoint-files.py');A=importlib.util.module_from_spec(s);s.loader.exec_module(A)
U=A.U
def main():
    p=argparse.ArgumentParser();p.add_argument('intent',type=Path);p.add_argument('--sha',required=True);a=p.parse_args()
    A.need(os.geteuid()==0,'native_unit_child_root_required')
    raw=U.read(a.intent);A.need(U.sha(raw)==a.sha,'native_unit_child_intent_changed')
    v=json.loads(raw);A.need(v['contract']=='rockingest.native-client-unit-intent.v1' and v['nonce'].isdecimal() and v['argv'][0]=='docker' and v['argv'][1]=='run','native_unit_child_intent_invalid')
    marker=a.intent.parent/('unit-'+v['nonce']+'.child.json')
    U.save(marker,{'contract':'rockingest.native-client-unit-child.v1','intentSha256':a.sha,'writer':A.own_writer()})
    if A.writer_closed(v['writer']):raise SystemExit(75)
    os.execvp('docker',v['argv'])
if __name__=='__main__':main()

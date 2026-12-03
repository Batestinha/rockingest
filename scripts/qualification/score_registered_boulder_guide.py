"""Observe one registered numbered-guide import and independently score its receiver publications."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

from rockingest_engine import blobs
from rockingest_engine.db import connect
from compare_foreground_guide import registered_reference
from fetch_native_evidence import fetch_native_evidence
from interrupted_foreground import INTERRUPTED_EMPTY, add_baseline_arguments, check_baseline_arguments
from verify_foreground_photo import inspect as inspect_photos
from verify_source_recordings import inspect as inspect_recordings


def save(path, value):
    with path.open('x') as out:
        json.dump(value,out,ensure_ascii=False,indent=2)
        out.write('\n')


def reader_status(db, version):
    edition=db.execute('SELECT source_id,sha256,current FROM versions WHERE id=%s',(version,)).fetchone()
    if not edition or not edition['current']:
        raise ValueError('The selected edition is missing or retired')
    runs=db.execute("""SELECT id,input->>'step' step,state,outcome,updated_at FROM source_import_runs
        WHERE version_id=%s AND state<>'superseded'
        AND input->>'step' IN ('discover','numbered_pdf','pdf_publication','publication:numbered PDF')""",
        (version,)).fetchall()
    by_step={run['step']:run for run in runs}
    if len(by_step)!=len(runs):
        raise ValueError('Multiple current jobs claim the same PDF import step')
    for run in runs:
        if run['state']=='blocked' and run['step']!='publication:numbered PDF':
            raise ValueError(f"{run['step']} held: {run['outcome'].get('reason')}")
    completed=by_step.get('numbered_pdf')
    publication=by_step.get('publication:numbered PDF')
    if completed and completed['state']=='completed' and publication:
        copy=db.execute('SELECT receipt FROM source_copy_receipts WHERE version_id=%s',(version,)).fetchone()
        if not copy:
            raise ValueError('Registered edition has no RockDB archive receipt')
        return edition,completed,publication,copy['receipt']
    return None


def await_reader(version, deadline):
    """Wait for the ordinary worker. A reader hold and an unpublished drawing have different outcomes."""
    while True:
        with connect() as db:
            if status := reader_status(db,version):
                edition,completed,_,receipt=status
                return edition,completed['outcome']['artifacts'],receipt
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError('Owner publication was still pending at the observer deadline')
        time.sleep(min(30,remaining))


def publication_keys(report):
    return [dict(climb=climb['climbId'],revision=view['publication']['revisionId'],
               png=view['publication']['sha256'],background=view['assetSha256']['CLEANED'])
          for climb in report['checked'] for view in climb['firstHandPhotoChecks'] if view.get('publication')]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',type=UUID,required=True)
    add_baseline_arguments(parser)
    parser.add_argument('--publication-timeout',type=int,default=48*3600)
    for key in ('gold','map-controls','output'):
        parser.add_argument('--'+key,type=Path,required=True)
    native=parser.add_mutually_exclusive_group(required=True)
    native.add_argument('--recordings',type=Path,
                        help='Use a retained JSONL for the exact native-keys.json written by this audit')
    native.add_argument('--fetch-native-evidence',action='store_true',
                        help='Acquire the exact current RockDev recordings with the configured provider credential')
    parser.add_argument('--resume-photo-audit',action='store_true',help='Use the retained owner snapshot and photo measurements')
    for peer in ('owner','catalog','rockdev'):
        parser.add_argument('--'+peer,required=True)
        parser.add_argument('--'+peer+'-token',type=Path,required=True)
        parser.add_argument('--'+peer+'-ca',type=Path,required=True)
    parser.add_argument('--keep-assets',action='store_true',help='Retain immutable checked media binaries')
    parser.add_argument('--record',action='store_true',help='Attach passing comparisons to still-current receiver revisions')
    args=parser.parse_args()
    check_baseline_arguments(parser,args)
    if not 0<=args.publication_timeout<=48*3600:
        parser.error('publication timeout must be between zero and 48 hours')
    out=args.output
    if not args.resume_photo_audit:
        out.mkdir(mode=0o700,parents=True,exist_ok=False)
    deadline=time.monotonic()+args.publication_timeout
    edition,artifacts,receipt=await_reader(args.version,deadline)
    args.source=str(edition['source_id'])
    args.pdf=blobs.path(edition['sha256'])
    args.copy_receipt=out/'archive-receipt.json'
    if args.resume_photo_audit:
        if json.loads(args.copy_receipt.read_bytes())!=receipt:
            raise ValueError('Retained photo audit used a different archived edition')
    else:
        save(args.copy_receipt,receipt)
    if registered_reference(args.gold,args.pdf,args.copy_receipt)['sourceVersionId']!=str(args.version):
        raise ValueError('The archive receipt identifies a different source edition')
    args.snapshot_output=out/'owner-published.json'
    if args.resume_photo_audit:
        photos=json.loads((out/'photos.json').read_bytes())
    else:
        for name in ('run.json','source-reading.json','owner-before.json','owner-after.json'):
            (out/name).write_bytes(blobs.read(artifacts[name]))
        args.climb=None
        args.received_assets=out/'received-assets' if args.keep_assets else None
        photos=inspect_photos(args)
        save(out/'photos.json',photos)
        save(out/'native-keys.json',publication_keys(photos))
    recordings=args.recordings
    if args.fetch_native_evidence:
        recordings=out/'native-recordings.jsonl'
        fetch_native_evidence(args.rockdev,args.rockdev_token,args.rockdev_ca,publication_keys(photos),recordings,deadline)
    else:
        while not recordings.is_file():
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise TimeoutError('RockDev recording export was still pending at the observer deadline')
            time.sleep(min(10,remaining))
    tapes=inspect_recordings(args.gold,args.pdf,out/'photos.json',recordings)
    save(out/'native-score.json',tapes)
    command=[sys.executable,'-B',Path(__file__).with_name('verify_foreground_result.py'),
             '--gold',args.gold,'--pdf',args.pdf,'--baseline',args.baseline,'--copy-receipt',args.copy_receipt,
             '--run',out,'--snapshot',args.snapshot_output,'--photos',out/'photos.json','--recordings',out/'native-score.json',
             '--output',out/'full-comparison.json']
    if args.baseline==INTERRUPTED_EMPTY:
        command.extend(['--fault-marker',args.fault_marker,'--interrupted-evidence',args.interrupted_evidence])
    if args.record:
        command.extend(['--record-version',str(args.version)])
    return subprocess.run(command,check=False).returncode


if __name__=='__main__':
    raise SystemExit(main())

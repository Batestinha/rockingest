"""Ingest bounded, replayable projection and browser receipts for a sealed source edition."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID

from PIL import Image, UnidentifiedImageError
from psycopg.types.json import Jsonb

from . import climb_assembly
from .db import connect, digest
from .source_supervision import visual_basis

APPS = ('rockdev','rockdb')
HASH = re.compile(r'[a-f0-9]{64}')


def sha(value):
    if not isinstance(value,str) or not HASH.fullmatch(value):
        raise ValueError('invalid_sha256')
    return value


def edition(db, version):
    row = db.execute("""SELECT v.id,v.source_id,v.sha256 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.current AND v.capture_closed AND s.retired_at IS NULL""", (version,)).fetchone()
    if not row or not row['sha256']:
        raise ValueError('sealed_current_edition_required')
    return row


def visual_page(db, version, after=None, limit=25, resume=False, builds=None):
    if not 1<=limit<=100:
        raise ValueError('invalid_page_bound')
    source=edition(db,version)
    owner=climb_assembly.snapshot(str(source['source_id']))
    aliases=dict(owner['aliases'])
    scope={aliases.get(key,key) for head in owner['heads'] if head['operation']=='UPSERT'
           for key in [head['climb_id'],*head['context_ids']]}
    records=[state['record'] for state in owner['records']]
    if builds is not None and (set(builds)!=set(APPS) or not all(sha(v) for v in builds.values())):
        raise ValueError('invalid_reader_builds')
    generation=digest([builds,sorted((r['id'],r['revision']) for r in records if r['id'] in scope)])
    if resume:
        db.execute('INSERT INTO source_supervision_cursors(version_id,cursor) VALUES(%s,%s) ON CONFLICT DO NOTHING',(version,Jsonb({})))
        saved=db.execute("SELECT cursor,observed_at>now()-interval '10 minutes' recent FROM source_supervision_cursors WHERE version_id=%s FOR UPDATE",(version,)).fetchone()
        bookmark=saved['cursor']
        if bookmark.get('generation')==generation:
            if bookmark.get('pending'):
                return {'versionId':str(version),'sourceSha256':source['sha256'],'ids':bookmark['pending'],'next':bookmark.get('after'),'visuals':0}
            if bookmark.get('complete') and saved['recent']:
                return {'versionId':str(version),'sourceSha256':source['sha256'],'next':None,'complete':True,'ids':[],'visuals':0}
            after=None if bookmark.get('complete') else bookmark.get('after')
        elif bookmark.get('builds')==builds:
            if bookmark.get('pending'):
                after=bookmark.get('pageStart')
            elif not bookmark.get('complete'):
                after=bookmark.get('after')
    ids=sorted(i for i in scope if after is None or i>after)[:limit]
    manifest=climb_assembly.compiler('visualInventory',{'records':records,'ids':ids}) if ids else []
    for item in manifest:
        db.execute("""INSERT INTO source_scope_records(version_id,record_id,owner_revision) VALUES(%s,%s,%s)
            ON CONFLICT(version_id,record_id) DO UPDATE SET owner_revision=excluded.owner_revision
            WHERE source_scope_records.owner_revision<excluded.owner_revision""",(version,item['id'],item['revision']))
        keys=[]
        for visual in item['visuals']:
            keys.append(visual['key'])
            db.execute("""INSERT INTO source_visual_expectations(version_id,record_id,visual_key,owner_revision,definition)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(version_id,record_id,visual_key) DO UPDATE
                SET definition=excluded.definition,owner_revision=excluded.owner_revision
                WHERE source_visual_expectations.owner_revision<excluded.owner_revision OR
                (source_visual_expectations.owner_revision=excluded.owner_revision AND
                source_visual_expectations.definition IS DISTINCT FROM excluded.definition)""",
                (version,item['id'],visual['key'],item['revision'],Jsonb(visual)))
        db.execute("""DELETE FROM source_visual_expectations WHERE version_id=%s AND record_id=%s
            AND owner_revision<=%s AND NOT (visual_key=ANY(%s::text[]))""",(version,item['id'],item['revision'],keys))
    current={item['id'] for item in manifest}
    for missing in set(ids)-current:
        db.execute('DELETE FROM source_visual_expectations WHERE version_id=%s AND record_id=%s',(version,missing))
    if resume:
        cursor={'generation':generation,'pageStart':after,'after':ids[-1] if ids else after,
                'complete':len(ids)<limit,'pending':sorted(current),'builds':builds}
        db.execute('UPDATE source_supervision_cursors SET cursor=%s,observed_at=now() WHERE version_id=%s',(Jsonb(cursor),version))
        if cursor['complete']:
            visible=[r['id'] for r in records if r['id'] in scope and r.get('visibility')=='PUBLIC' and r.get('stage')!='ARCHIVED']
            db.execute('DELETE FROM source_visual_expectations WHERE version_id=%s AND NOT(record_id=ANY(%s::text[]))',(version,visible))
            db.execute('DELETE FROM source_scope_records WHERE version_id=%s AND NOT(record_id=ANY(%s::text[]))',(version,visible))
    return {'versionId':str(version),'sourceSha256':source['sha256'],'ids':sorted(current),
            'next':ids[-1] if len(ids)==limit else None,'visuals':sum(len(item['visuals']) for item in manifest)}


def projection(db, version, report):
    source=edition(db,version)
    if (report.get('contract')!='rocksuite.projection-observation.v1' or report.get('versionId')!=str(version)
            or report.get('sourceSha256')!=source['sha256'] or set(report.get('applications',{}))!=set(APPS)):
        raise ValueError('projection_edition_or_application_mismatch')
    scope=report.get('ids')
    if not isinstance(scope,list) or not 1<=len(scope)<=100 or len(set(scope))!=len(scope):
        raise ValueError('invalid_projection_scope')
    public=db.execute('SELECT inventory FROM climb_reconciliation WHERE source_id=%s',(source['source_id'],)).fetchone()
    retained={item['id'] for item in public['inventory']} if public else set()
    retained.update(r['record_id'] for r in db.execute('SELECT record_id FROM source_scope_records WHERE version_id=%s AND record_id=ANY(%s::text[])',(version,scope)))
    if not set(scope)<=retained:
        raise ValueError('record_outside_observed_source')
    bookmark=db.execute('SELECT cursor FROM source_supervision_cursors WHERE version_id=%s FOR UPDATE',(version,)).fetchone()
    cursor=bookmark['cursor'] if bookmark else {}
    pending=cursor.get('pending') or []
    expected_builds=cursor.get('builds') or {}
    if pending and set(scope)==set(pending) and expected_builds and any(
            report['applications'][app].get('buildSha256')!=expected_builds[app] for app in APPS):
        raise ValueError('reader_build_changed')
    changed=0
    for app in APPS:
        sample=report['applications'][app]
        build=sha(sample['buildSha256'])
        through=sample['through']
        if sample.get('ready') is not True or type(through) is not int or not 0<=through<2**63:
            raise ValueError('invalid_reader_watermark')
        at=datetime.fromisoformat(sample['observedAt'].replace('Z','+00:00'))
        if at.tzinfo is None or at>datetime.now(timezone.utc):
            raise ValueError('invalid_observation_time')
        records=sample['records']
        if len(records)!=len(scope) or {r['id'] for r in records}!=set(scope):
            raise ValueError('reader_scope_mismatch')
        for item in records:
            revision=item.get('revision')
            if type(item['available']) is not bool or (revision is None and item['available']) or (
                    revision is not None and (type(revision) is not int or revision<1)):
                raise ValueError('invalid_reader_revision')
            changed+=db.execute("""INSERT INTO source_projection_observations
                (version_id,record_id,application,revision,available,through,observed_at,build_sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(version_id,record_id,application) DO UPDATE SET
                revision=excluded.revision,available=excluded.available,through=excluded.through,
                observed_at=excluded.observed_at,build_sha256=excluded.build_sha256
                WHERE excluded.observed_at>source_projection_observations.observed_at
                AND excluded.through>=source_projection_observations.through""",
                (version,item['id'],app,revision,item['available'],through,at,build)).rowcount
    if pending and sorted(scope)==sorted(pending):
        db.execute("UPDATE source_supervision_cursors SET cursor=cursor-'pending',observed_at=now() WHERE version_id=%s",(version,))
    return {'records':len(scope),'observationsWritten':changed}


def basis(item, readers):
    if (item.get('current_owner_revision') or 0)>item['owner_revision'] or any(
            app not in readers or not readers[app]['available'] or readers[app]['revision']!=item['owner_revision']
            for app in APPS):
        return None
    visual=item['definition']
    return visual_basis(visual['originals'],digest(visual['publication']),visual['bindings'],item['owner_revision'],
                        {app:readers[app]['build_sha256'] for app in APPS})


VISUAL_EXPECTATIONS="""SELECT e.*, (r.source_record_revisions->>e.record_id)::bigint AS current_owner_revision
    FROM source_visual_expectations e JOIN versions v ON v.id=e.version_id
    LEFT JOIN climb_reconciliation r ON r.source_id=v.source_id WHERE e.version_id=%s"""


def current_reviews(db, version, records):
    items=db.execute(VISUAL_EXPECTATIONS+" AND e.record_id=ANY(%s::text[]) ORDER BY e.record_id,e.visual_key",
                     (version,records)).fetchall()
    readers={}
    for row in db.execute("SELECT * FROM source_projection_observations WHERE version_id=%s AND record_id=ANY(%s::text[])",(version,records)):
        readers.setdefault(row['record_id'],{})[row['application']]=row
    wanted=[(row,basis(row,readers.get(row['record_id'],{}))) for row in items]
    hashes=[b for _,b in wanted if b]
    receipts={(r['record_id'],r['visual_key'],r['basis_sha256']):r for r in db.execute(
        """SELECT DISTINCT ON(record_id,visual_key,basis_sha256) * FROM source_visual_reviews WHERE version_id=%s
        AND record_id=ANY(%s::text[]) AND basis_sha256=ANY(%s::text[])
        ORDER BY record_id,visual_key,basis_sha256,reviewed_at DESC,evidence_sha256 DESC""",(version,records,hashes))}
    views={}
    for row,b in wanted:
        record,key=row['record_id'],row['visual_key']
        receipt=receipts.get((record,key,b)) or {}
        views.setdefault(record,[]).append({'key':key,'kind':row['definition']['kind'],'originals':row['definition']['originals'],
            'basisSha256':b,'status':receipt.get('verdict','pending'),'evidenceSha256':receipt.get('evidence_sha256')})
    return views


def record_review(db, version, report, folder):
    source=edition(db,version)
    if (report.get('contract')!='rocksuite.browser-visual-review.v1' or report.get('versionId')!=str(version)
            or report.get('sourceSha256')!=source['sha256'] or set(report.get('applications',{}))!=set(APPS)):
        raise ValueError('visual_review_scope_mismatch')
    rid,key=report['recordId'],report['visualKey']
    item=db.execute(VISUAL_EXPECTATIONS+" AND e.record_id=%s AND e.visual_key=%s FOR SHARE OF e",
                    (version,rid,key)).fetchone()
    readers={r['application']:r for r in db.execute("""SELECT * FROM source_projection_observations
        WHERE version_id=%s AND record_id=%s FOR SHARE""",(version,rid))}
    expected=basis(item,readers) if item else None
    if not expected or report.get('basisSha256')!=expected:
        raise ValueError('visual_evidence_stale')
    passed=True
    for app in APPS:
        view=report['applications'][app]
        if (view.get('buildSha256')!=readers[app]['build_sha256'] or view.get('recordId')!=rid
                or view.get('revision')!=item['owner_revision'] or view.get('visualKey')!=key
                or view.get('verdict') not in ('passed','discrepancy') or not str(view.get('finding') or '').strip()):
            raise ValueError('invalid_browser_observation')
        image=folder / (sha(view['screenshotSha256'])+'.png')
        if image.is_symlink() or not image.is_file() or not 8<image.stat().st_size<=16*1024*1024:
            raise ValueError('browser_capture_missing')
        with image.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=view['screenshotSha256']:
                raise ValueError('browser_capture_changed')
            stream.seek(0)
            try:
                with Image.open(stream,formats=['PNG']) as decoded:
                    if decoded.width*decoded.height>20_000_000:
                        raise ValueError('browser_capture_dimensions_invalid')
                    decoded.verify()
            except (UnidentifiedImageError,OSError,SyntaxError) as error:
                raise ValueError('browser_capture_format_invalid') from error
        passed=passed and view['verdict']=='passed'
    evidence=digest(report)
    verdict='passed' if passed else 'discrepancy'
    db.execute("""INSERT INTO source_visual_reviews(version_id,record_id,visual_key,basis_sha256,evidence_sha256,verdict,evidence)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(version,rid,key,expected,evidence,verdict,Jsonb(report)))
    return {'recordId':rid,'visualKey':key,'basisSha256':expected,'evidenceSha256':evidence,'verdict':verdict}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',type=UUID,required=True)
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--inventory',action='store_true')
    action.add_argument('--projection',type=Path)
    action.add_argument('--review',type=Path)
    action.add_argument('--expected',nargs='+',metavar='RECORD_ID')
    action.add_argument('--sector-status',type=UUID,metavar='SECTOR_UUID')
    parser.add_argument('--resume',action='store_true')
    for app in APPS: parser.add_argument('--'+app+'-build')
    parser.add_argument('--after')
    parser.add_argument('--limit',type=int,default=25)
    args=parser.parse_args()
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        if args.inventory:
            builds={app:getattr(args,app+'_build') for app in APPS}
            result=visual_page(db,args.version,args.after,args.limit,args.resume,builds if any(builds.values()) else None)
        elif args.sector_status:
            from .source_sector_status import report
            result=report(db,args.version,args.sector_status)
        elif args.expected:
            if len(args.expected)>100 or not all(re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,512}',i) for i in args.expected):
                raise ValueError('invalid_page_bound')
            edition(db,args.version)
            result=current_reviews(db,args.version,[str(i) for i in args.expected])
        else:
            f=args.projection or args.review
            if args.projection and str(f)=='-':
                import sys
                raw=sys.stdin.buffer.read(1024*1024+1)
                if len(raw)>1024*1024: raise ValueError('observation_byte_bound')
                print(json.dumps(projection(db,args.version,json.loads(raw))))
                return
            if not f.is_file() or f.stat().st_size>1024*1024:
                raise ValueError('observation_byte_bound')
            report=json.loads(f.read_bytes())
            result=projection(db,args.version,report) if args.projection else record_review(db,args.version,report,f.parent)
        print(json.dumps(result))


if __name__=='__main__':
    main()

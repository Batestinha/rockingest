"""Durable reader engineering handoff, sourced only from the observer ledger."""
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import sys
from threading import Event
import time

from .__main__ import SHA, bounded, packed
from . import engineering_triage,external_finding

CONTRACT = 'rockingest.reader-engineering.v1'
GATE_CONTRACT = 'rockingest.reader-engineering-gate.v1'
FORMATS = frozenset(('numbered_pdf', 'website'))
OID = re.compile(r'(?:[a-f0-9]{40}|[a-f0-9]{64})\Z')
WORKER = re.compile(r'[a-zA-Z0-9_-]{1,64}\Z')
NATIVE_PREREQUISITES = {
    'scoped_source_evidence_unavailable':'evidence',
    'source_evidence_changed_before_dispatch':'evidence',
    'source_evidence_changed_before_audit':'evidence',
    'source_evidence_changed_before_replay':'evidence',
    'reader_baseline_metadata_invalid':'baseline',
    'reader_baseline_file_size_limit':'baseline',
    'reader_baseline_format_unavailable':'baseline',
    'native_reader_attempt_unavailable':'routing',
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS intake (singleton INTEGER PRIMARY KEY CHECK(singleton=1), after_key TEXT NOT NULL);
INSERT OR IGNORE INTO intake VALUES(1,'');
CREATE TABLE IF NOT EXISTS external_intake (singleton INTEGER PRIMARY KEY CHECK(singleton=1),after_key TEXT NOT NULL);
INSERT OR IGNORE INTO external_intake VALUES(1,'');
CREATE TABLE IF NOT EXISTS work (
 id TEXT PRIMARY KEY, hold_key TEXT NOT NULL UNIQUE, first_seen INTEGER NOT NULL,
 available INTEGER NOT NULL, observation TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued', claimant TEXT, generation INTEGER NOT NULL DEFAULT 0,
 lease_until INTEGER, offer TEXT, submission TEXT);
CREATE INDEX IF NOT EXISTS engineering_due ON work(available,state,first_seen,id);
CREATE INDEX IF NOT EXISTS engineering_uncertain_by_age ON work(first_seen,id)
    WHERE available=1 AND state='no_code' AND json_extract(submission,'$.reason')='native_attempt_unconfirmed';
CREATE INDEX IF NOT EXISTS engineering_claimant ON work(claimant,state);
CREATE TABLE IF NOT EXISTS work_profiles (
 work_id TEXT PRIMARY KEY REFERENCES work(id), triage TEXT NOT NULL, group_id TEXT,
 linked_work TEXT REFERENCES work(id));
CREATE INDEX IF NOT EXISTS engineering_group ON work_profiles(group_id,triage,work_id);
CREATE TABLE IF NOT EXISTS work_wait (
 work_id TEXT PRIMARY KEY REFERENCES work(id), until_at INTEGER NOT NULL, attempts INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, work_id TEXT NOT NULL REFERENCES work(id),
 at INTEGER NOT NULL, kind TEXT NOT NULL, details TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS engineering_event_by_work ON events(work_id,sequence);
"""


class EngineeringError(Exception):
    pass


def digest(value):
    return sha256(packed(value).encode()).hexdigest()


def readonly(path):
    db = sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    return db


def writable(path):
    # State and WAL files live in a directory owned by the engineering coordinator.
    if path.is_symlink():
        raise EngineeringError('engineering_state_link_invalid')
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(SCHEMA)
    return db


@contextmanager
def transaction(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        yield


def event(db, work_id, now, kind, details):
    db.execute('INSERT INTO events(work_id,at,kind,details) VALUES(?,?,?,?)',
               (work_id, now, kind, packed(details)))


def source_query(ledger):
    metadata = ledger.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='observed_editions'").fetchone()
    media = 'e.media_type,e.original_sha256' if metadata else 'NULL AS media_type,NULL AS original_sha256'
    editions = 'LEFT JOIN observed_editions e ON e.source=h.source AND e.edition=h.edition' if metadata else ''
    discovery = ledger.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='discovery'").fetchone()
    edition_status = 'd.status' if discovery else 'NULL'
    scopes = "LEFT JOIN discovery d ON d.key=h.source||'/'||h.edition AND h.section=''" if discovery else ''
    return f'''SELECT h.*,s.inventory,s.status AS section_status,{edition_status} AS edition_status,{media} FROM holds h
        LEFT JOIN sections s USING(source,edition,section) {editions} {scopes}'''


def active(row, data):
    if data['kind']=='readerJob':
        return (row['state']=='open' and row['edition_status']=='active' and row['section']=='' and
                data['inventoryId'] is None and row['original_sha256']==data['editionSha256'])
    return row['state']=='open' and row['section_status']=='active' and row['inventory']==data['inventoryId']


def observation(ledger, row, data):
    hold = data['hold']
    view = data.get('appearance')
    # Keep run/snapshot provenance, but exclude it from the durable work identity.
    identifier = digest([CONTRACT, row['source'], row['edition'], data['editionSha256'],
                         row['section'], data['itemKey'], view['key'] if view else None, row['key']])
    owner = data.get('ownerReceipt')
    seen = {
        'id':identifier, 'holdKey':row['key'], 'itemKey':data['itemKey'], 'itemKind':data['kind'],
        'sourceId':row['source'], 'editionId':row['edition'], 'originalSha256':data['editionSha256'],
        'section':row['section'] or None, 'firstSeen':row['first_seen'], 'inventoryId':data['inventoryId'],
        'readerBasis':data['readerBasis'], 'snapshot':row['seen_snapshot'],
        'row':{'place':data.get('place'), 'number':data.get('number'), 'name':data.get('name'),
               'sourceSubjectId':data.get('sourceSubjectId')},
        'appearance':view,
        'issue':{'code':hold['code'], 'kind':hold.get('kind'), 'locator':hold.get('locator', {}),
                 'detail':hold.get('detail')},
        'evidence':[{key:value for key,value in spec.items() if key!='capability'} for spec in data['evidence']],
        'ownerStatus':'observed_receipt_unreviewed' if owner else 'no_observed_owner_receipt',
    }
    if data.get('resolutionState')=='verified_source_trace' and not active(row,data):
        seen['resolutionState']='verified_source_trace'
        seen['issue']['resolvedBy']=hold['resolvedBy']
    if data['kind']=='readerJob':
        seen['readerJobId'] = data['readerJobId']
    triage = engineering_triage.classify(seen,row['media_type'],row['original_sha256'])
    if triage['status']=='reader_ready' and seen['itemKind']!='entry':
        # The existing gate can select a sector-level hold only by its code.
        # Multiple live witnesses with that code stay visible for independent triage.
        same = ledger.execute('''SELECT key FROM holds WHERE (source,edition,section,state)=(?,?,?,'open')
            AND json_extract(observation,'$.kind')<>'entry' AND json_extract(observation,'$.hold.code')=?
            AND json_extract(observation,'$.inventoryId')=? LIMIT 2''',
            (row['source'],row['edition'],row['section'],hold['code'],row['inventory'])).fetchall()
        if len(same)!=1:
            triage['status'] = 'independent_selector_required'
    if triage['status']=='reader_ready' and seen['itemKind']=='entry' and not all(
            isinstance(seen['row'][field],str) and seen['row'][field] for field in ('place','number')):
        triage['status'] = 'independent_selector_required'
    seen['triage'] = triage
    return seen


def substantive(data):
    return {key:value for key,value in data.items() if key not in ('inventoryId','readerBasis','snapshot','readerJobId')}


def intake(db, ledger, now, limit):
    """Sweep by the observer's indexed hold key, with no writes to the observer."""
    with transaction(db):
        cursor = db.execute('SELECT after_key FROM intake').fetchone()[0]
        rows = ledger.execute(source_query(ledger)+' WHERE h.key>? ORDER BY h.key LIMIT ?', (cursor,limit)).fetchall()
        count = 0
        for row in rows:
            data = json.loads(row['observation'])
            available = active(row,data)
            prior = db.execute('SELECT * FROM work WHERE hold_key=?',(row['key'],)).fetchone()
            if not available and prior is None:
                continue
            seen = observation(ledger,row,data)
            if prior is None:
                db.execute('INSERT INTO work(id,hold_key,first_seen,available,observation) VALUES(?,?,?,?,?)',
                           (seen['id'],row['key'],row['first_seen'],available,packed(seen)))
                store_profile(db,seen)
                event(db,seen['id'],now,'opened',seen)
                count += 1
                continue
            previous = json.loads(prior['observation'])
            if seen['id']!=prior['id']:
                raise EngineeringError('observer_hold_identity_changed')
            if prior['available']==available and substantive(previous)==substantive(seen):
                continue
            db.execute('UPDATE work SET available=?,observation=? WHERE id=?',(available,packed(seen),seen['id']))
            store_profile(db,seen)
            kind = ('observation_changed' if prior['available']==available else
                    'reported_again' if available else 'no_current_observation')
            if not available and seen.get('resolutionState')=='verified_source_trace':
                kind='resolved_by_verified_source_trace'
            event(db,seen['id'],now,kind,seen)
            count += 1
        following = rows[-1]['key'] if len(rows)==limit else ''
        if cursor!=following:
            db.execute('UPDATE intake SET after_key=? WHERE singleton=1',(following,))
        return count+external_finding.intake(db,ledger,now,limit,sys.modules[__name__])


def store_profile(db, seen):
    triage = seen['triage']
    db.execute('''INSERT INTO work_profiles(work_id,triage,group_id) VALUES(?,?,?)
        ON CONFLICT(work_id) DO UPDATE SET triage=excluded.triage,group_id=excluded.group_id
        WHERE (work_profiles.triage,work_profiles.group_id) IS NOT (excluded.triage,excluded.group_id)''',
        (seen['id'],triage['status'],triage['groupId']))


def current(ledger, key):
    row = ledger.execute(source_query(ledger)+' WHERE h.key=?',(key,)).fetchone()
    if row is not None:
        data = json.loads(row['observation'])
        if active(row,data):
            return observation(ledger,row,data)
    return external_finding.current(ledger,key)


def claimable(seen):
    return seen is not None and seen['triage']['status']=='reader_ready'


def related_holds(db, ledger, item, group):
    rows = db.execute("""SELECT w.id,w.hold_key FROM work_profiles p JOIN work w ON w.id=p.work_id
        WHERE p.group_id=? AND p.triage='reader_ready' AND w.state='queued' AND w.available=1 AND w.id<>?
        ORDER BY w.first_seen,w.id LIMIT 7""",(group,item)).fetchall()
    related, size = [], 0
    for row in rows:
        seen = current(ledger,row['hold_key'])
        if claimable(seen) and seen['triage']['groupId']==group:
            size += len(packed(seen).encode())
            if size>512*1024:
                break
            related.append(seen)
    return related


def claim(db, ledger, worker, now, lease):
    if not WORKER.fullmatch(worker) or not 30<=lease<=3600:
        raise EngineeringError('claim_parameters_invalid')
    with transaction(db):
        alive = db.execute("""SELECT * FROM work WHERE state='claimed' AND claimant=? AND lease_until>?
                           ORDER BY first_seen,id LIMIT 1""",(worker,now)).fetchone()
        if alive is not None:
            seen = current(ledger,alive['hold_key'])
            offer = json.loads(alive['offer'])
            if claimable(seen) and substantive(seen)==substantive(offer['observation']):
                return offer
            db.execute("UPDATE work SET state='queued',claimant=NULL,lease_until=NULL,offer=NULL WHERE id=?",(alive['id'],))
            event(db,alive['id'],now,'claim_observation_superseded',{'generation':alive['generation']})
        candidates = db.execute("""SELECT w.* FROM work w JOIN work_profiles p ON p.work_id=w.id
            WHERE w.available=1 AND p.triage='reader_ready' AND
              (w.state='queued' OR (w.state='claimed' AND w.lease_until<=?)) AND NOT EXISTS (
                SELECT 1 FROM work_wait delay WHERE delay.work_id=w.id AND delay.until_at>?) AND NOT EXISTS (
                SELECT 1 FROM work_profiles peer JOIN work busy ON busy.id=peer.work_id
                WHERE peer.group_id=p.group_id AND peer.triage='reader_ready' AND busy.available=1
                  AND busy.state='claimed' AND busy.lease_until>?)
            ORDER BY EXISTS (SELECT 1 FROM work_profiles peer JOIN work_wait delay ON delay.work_id=peer.work_id
                WHERE peer.group_id=p.group_id AND delay.until_at>?),w.first_seen,w.id LIMIT 32""",(now,now,now,now)).fetchall()
        for item in candidates:
            seen = current(ledger,item['hold_key'])
            if seen is None:
                db.execute('UPDATE work SET available=0 WHERE id=?',(item['id'],))
                event(db,item['id'],now,'no_current_observation',{'holdKey':item['hold_key']})
                continue
            if not claimable(seen):
                store_profile(db,seen)
                continue
            if seen['id']!=item['id']:
                raise EngineeringError('observer_hold_identity_changed')
            offer = {'contract':CONTRACT,'workId':item['id'],'claimant':worker,'generation':item['generation']+1,
                     'leaseUntil':now+lease,'ageSeconds':max(0,now-item['first_seen']),'observation':seen,
                     'relatedHolds':related_holds(db,ledger,item['id'],seen['triage']['groupId'])}
            offer['offerSha256'] = digest(offer)
            db.execute("""UPDATE work SET state='claimed',claimant=?,generation=?,lease_until=?,offer=? WHERE id=?""",
                       (worker,offer['generation'],offer['leaseUntil'],packed(offer),item['id']))
            event(db,item['id'],now,'reclaimed' if item['state']=='claimed' else 'claimed',offer)
            return offer
    return None


def fields(value, expected):
    return isinstance(value,dict) and set(value)==set(expected.split())


def matches(pattern, value):
    return isinstance(value,str) and pattern.fullmatch(value) is not None


def candidate_branch(work_id, commit):
    return f'reader-engineering/{work_id}/{commit}'


def declared_targets(db, ledger, work_id, declaration, affected):
    if not fields(declaration,'contract baseline candidate formats affectedSectors targets') or (
            declaration['contract']!=GATE_CONTRACT or not matches(OID,declaration['baseline']) or
            not matches(OID,declaration['candidate']) or declaration['baseline']==declaration['candidate']):
        raise EngineeringError('reader_change_declaration_invalid')
    formats, sectors, targets = (declaration[key] for key in ('formats','affectedSectors','targets'))
    if not (isinstance(formats,list) and 1<=len(formats)<=len(FORMATS) and
            all(isinstance(value,str) and value in FORMATS for value in formats) and
            len(formats)==len(set(formats)) and isinstance(sectors,list) and 1<=len(sectors)<=16 and
            all(isinstance(value,str) and 1<=len(value)<=240 and value.isprintable() for value in sectors) and
            len(sectors)==len(set(sectors)) and isinstance(targets,list) and isinstance(affected,list) and
            1<=len(targets)==len(affected)<=64):
        raise EngineeringError('reader_affected_set_invalid')
    observed, ids, selectors, scope_formats = [], set(), set(), {}
    for selected,target in zip(affected,targets,strict=True):
        if not fields(selected,'workId scope format') or not fields(target,'scope row view code'):
            raise EngineeringError('reader_target_declaration_invalid')
        item_id, scope_id, format_name = (selected[key] for key in ('workId','scope','format'))
        if (not matches(SHA,item_id) or item_id in ids or scope_id not in sectors or format_name not in formats or
                target['scope']!=scope_id or scope_formats.get(scope_id,format_name)!=format_name):
            raise EngineeringError('reader_target_declaration_invalid')
        found = db.execute('''SELECT w.hold_key,w.state FROM work w JOIN work_profiles p ON p.work_id=w.id
                            WHERE w.id=? AND p.triage='reader_ready' ''',(item_id,)).fetchone()
        seen = current(ledger,found['hold_key']) if found is not None else None
        if not claimable(seen) or seen['id']!=item_id or seen['triage']['format']!=format_name:
            raise EngineeringError('declared_hold_no_current_reader_observation_in_format')
        if item_id!=work_id and found['state']!='queued':
            raise EngineeringError('declared_hold_already_has_engineering_outcome')
        row, view = seen['row'],seen['appearance']
        locator = [view.get('slot'),view.get('page'),view.get('panelId')] if view else None
        selectors_for_row = (None,) if seen['itemKind'] not in ('entry','externalFinding') or not row.get('place') or not row.get('number') else (
            [row['place'],row['number'],None], [row['place'],row['number'],row['name']])
        if target['row'] not in selectors_for_row or target['view']!=locator or target['code']!=seen['issue']['code']:
            raise EngineeringError('reader_target_does_not_match_observer_hold')
        selector = packed(target)
        if selector in selectors:
            raise EngineeringError('reader_target_not_unique')
        selectors.add(selector)
        ids.add(item_id)
        scope_formats[scope_id] = format_name
        observed.append({**selected,**{key:seen[key] for key in (
            'holdKey','itemKey','sourceId','editionId','originalSha256','section')}})
    if work_id not in ids or set(scope_formats)!=set(sectors) or set(scope_formats.values())!=set(formats):
        raise EngineeringError('reader_affected_set_incomplete')
    return observed


def submit(db, ledger, request, now):
    base = 'contract workId claimant generation offerSha256 outcome'
    outcome = request.get('outcome') if isinstance(request,dict) else None
    prerequisite = request.get('nativePrerequisite') if isinstance(request,dict) else None
    extras = {'no_code':'reason nativePrerequisite' if prerequisite is not None else 'reason','candidate':'changes affected'}
    if (not isinstance(outcome,str) or outcome not in extras or not fields(request,f'{base} {extras[outcome]}') or
            request['contract']!=CONTRACT or not matches(SHA,request['workId']) or
            not matches(SHA,request['offerSha256']) or not matches(WORKER,request['claimant']) or
            type(request['generation']) is not int or request['generation']<1 or
            outcome=='no_code' and not matches(WORKER,request['reason']) or prerequisite is not None and (
                not fields(prerequisite,'kind basis') or NATIVE_PREREQUISITES.get(request['reason'])!=prerequisite['kind'] or
                not matches(SHA,prerequisite['basis']))):
        raise EngineeringError('submission_invalid')
    work_id, request_sha = request['workId'],digest(request)
    with transaction(db):
        item = db.execute('SELECT * FROM work WHERE id=?',(work_id,)).fetchone()
        if item is not None and item['submission'] is not None:
            previous = json.loads(item['submission'])
            if previous['submissionSha256']==request_sha:
                return previous
        if (item is None or item['state']!='claimed' or item['claimant']!=request['claimant'] or
                item['generation']!=request['generation'] or item['lease_until']<=now):
            raise EngineeringError('claim_expired_or_replaced')
        offer = json.loads(item['offer'])
        seen = current(ledger,item['hold_key'])
        if offer['offerSha256']!=request['offerSha256'] or not claimable(seen) or (
                substantive(seen)!=substantive(offer['observation'])):
            raise EngineeringError('claim_observation_superseded')
        result = {'contract':CONTRACT,'workId':work_id,'generation':item['generation'],
                  'submissionSha256':request_sha,'outcome':outcome,'ownerStatus':seen['ownerStatus']}
        if outcome=='candidate':
            changes = request['changes']
            affected = declared_targets(db,ledger,work_id,changes,request['affected'])
            result.update(changes=changes,affected=affected,branch=candidate_branch(work_id,changes['candidate']),
                          gateRequestSha256=digest(changes),reviewStatus='unreviewed')
            for other in affected:
                if other['workId']==work_id:
                    continue
                db.execute("UPDATE work SET state='linked_candidate' WHERE id=?",(other['workId'],))
                db.execute('UPDATE work_profiles SET linked_work=? WHERE work_id=?',(work_id,other['workId']))
                event(db,other['workId'],now,'linked_candidate',{'workId':work_id,'submissionSha256':request_sha})
        else:
            result.update(reason=request['reason'],reviewStatus='no_code')
            if prerequisite is not None:
                result['nativePrerequisite'] = prerequisite
        db.execute('UPDATE work SET state=?,submission=? WHERE id=?',(outcome,packed(result),work_id))
        db.execute('DELETE FROM work_wait WHERE work_id=?',(work_id,))
        event(db,work_id,now,outcome,result)
        return result


def defer(db, offer, now, reason):
    """Release a fenced claim with bounded delay while other work can proceed."""
    if not matches(WORKER,reason):
        raise EngineeringError('work_deferral_invalid')
    with transaction(db):
        work_id = offer['workId']
        released = db.execute("""UPDATE work SET state='queued',claimant=NULL,lease_until=NULL,offer=NULL
            WHERE id=? AND state='claimed' AND claimant=? AND generation=? AND lease_until>?""",
            (work_id,offer['claimant'],offer['generation'],now))
        if not released.rowcount:
            raise EngineeringError('claim_expired_or_replaced')
        prior = db.execute('SELECT attempts,reason FROM work_wait WHERE work_id=?',(work_id,)).fetchone()
        attempt = prior['attempts']+1 if prior is not None and prior['reason']==reason else 1
        due = now+min(600,30*2**min(attempt,5))
        db.execute('''INSERT INTO work_wait VALUES(?,?,?,?) ON CONFLICT(work_id) DO UPDATE SET
            until_at=excluded.until_at,attempts=excluded.attempts,reason=excluded.reason''',(work_id,due,attempt,reason))
        event(db,work_id,now,'native_prerequisite_delayed',{'retryAt':due,'attempt':attempt,'reason':reason})
        return {'workId':work_id,'outcome':'deferred','reviewStatus':'pending_prerequisite','reason':reason,'retryAt':due}


def replay(db, after, limit, work_id=None):
    if not 0<=after<2**63 or not 1<=limit<=32 or work_id is not None and not SHA.fullmatch(work_id):
        raise EngineeringError('replay_parameters_invalid')
    where, params = ('sequence>?',(after,)) if work_id is None else ('work_id=? AND sequence>?',(work_id,after))
    rows = db.execute(f'SELECT * FROM events WHERE {where} ORDER BY sequence LIMIT ?',(*params,limit+1))
    records, size, more = [], 0, False
    for row in rows:
        record = dict(row)
        size += len(row['details'].encode())+512
        if len(records)==limit or records and size>1024*1024:
            more = True
            break
        record['details'] = json.loads(row['details'])
        records.append(record)
    return {'contract':CONTRACT,'records':records,'nextAfter':records[-1]['sequence'] if records else after,'more':more}


def uncertain_alarm(db):
    """Persistent, current hold alarm; not a retry or a resolution of dispatch."""
    where = "available=1 AND state='no_code' AND json_extract(submission,'$.reason')='native_attempt_unconfirmed'"
    totals = db.execute('SELECT count(*),min(first_seen) FROM work WHERE '+where).fetchone()
    rows = db.execute('SELECT id,first_seen FROM work WHERE '+where+' ORDER BY first_seen,id LIMIT 16').fetchall()
    return {'active':bool(totals[0]),'workItems':totals[0],'oldestFirstSeen':totals[1],
            'sample':[{'workId':row[0],'firstSeen':row[1]} for row in rows],
            'redispatchAllowed':False}


def status(db):
    groups = db.execute('''SELECT coalesce(p.triage,'not_triaged') AS triage,w.state,w.available,
        count(*) AS workItems,count(DISTINCT p.group_id) AS distinctGroups
        FROM work w LEFT JOIN work_profiles p ON p.work_id=w.id
        GROUP BY p.triage,w.state,w.available ORDER BY p.triage,w.state,w.available''').fetchall()
    return {'contract':CONTRACT,'accounting':[dict(record) for record in groups],'uncertainNativeAlarm':uncertain_alarm(db)}


def candidate(db, work_id):
    if not matches(SHA,work_id):
        raise EngineeringError('work_identity_invalid')
    row = db.execute("SELECT submission FROM work WHERE id=? AND state='candidate'",(work_id,)).fetchone()
    return json.loads(row['submission']) if row is not None else None


def read_document(path):
    descriptor = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(descriptor,'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>1024*1024:
            raise EngineeringError('engineering_document_size_or_type_invalid')
        raw = stream.read(1024*1024+1)
    if len(raw)>1024*1024:
        raise EngineeringError('engineering_document_too_large')
    def unique_pairs(pairs):
        result = dict(pairs)
        if len(result)!=len(pairs):
            raise EngineeringError('duplicate_document_key')
        return result

    return json.loads(raw,object_pairs_hook=unique_pairs)


def enabled(args):
    return args.enable and args.pause_file is not None and not args.pause_file.exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',required=True,type=Path)
    parser.add_argument('--ledger',type=Path,help='Read-only observer holds.sqlite')
    parser.add_argument('--enable',action='store_true')
    parser.add_argument('--pause-file',type=Path,help='Existing file pauses engineering state changes')
    operations = parser.add_subparsers(dest='operation',required=True)
    serve = operations.add_parser('watch')
    serve.add_argument('--once',action='store_true')
    serve.add_argument('--batch',type=bounded(1,128),default=32)
    serve.add_argument('--poll-seconds',type=bounded(30,3600),default=60)
    take = operations.add_parser('claim')
    take.add_argument('--worker',required=True)
    take.add_argument('--lease-seconds',type=bounded(30,3600),default=900)
    put = operations.add_parser('submit')
    put.add_argument('--response',required=True,type=Path)
    history = operations.add_parser('replay')
    history.add_argument('--after',type=bounded(0,2**63-1),default=0)
    history.add_argument('--limit',type=bounded(1,32),default=16)
    history.add_argument('--work-id')
    operations.add_parser('status')
    export = operations.add_parser('candidate',help='Export the exact gate handoff for one submitted work ID')
    export.add_argument('work_id')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.operation in ('replay','status','candidate'):
            with closing(readonly(args.state)) as db:
                if args.operation=='status':
                    result = status(db)
                elif args.operation=='candidate':
                    result = candidate(db,args.work_id)
                else:
                    result = replay(db,args.after,args.limit,args.work_id)
                print(packed(result))
            return
        if args.ledger is None or args.ledger.resolve()==args.state.resolve():
            parser.error('a separate --ledger and --state are required')
        if args.operation in ('claim','submit'):
            if not enabled(args):
                print(packed({'status':'paused_or_disabled'}))
                return
            with closing(readonly(args.ledger)) as ledger, closing(writable(args.state)) as db:
                now = int(time.time())
                result = (claim(db,ledger,args.worker,now,args.lease_seconds) if args.operation=='claim' else
                          submit(db,ledger,read_document(args.response),now))
                print(packed(result))
            return
        if not args.enable or args.pause_file is None:
            print(packed({'status':'disabled'}))
            return
        stop = Event()
        for sig in (signal.SIGTERM,signal.SIGINT):
            signal.signal(sig,lambda *_:stop.set())
        with closing(readonly(args.ledger)) as ledger, closing(writable(args.state)) as db:
            while not stop.is_set():
                changes = intake(db,ledger,int(time.time()),args.batch) if enabled(args) else 0
                if changes or args.once:
                    print(packed({'intakeChanges':changes}),flush=True)
                if args.once:
                    return
                stop.wait(args.poll_seconds)
    except (EngineeringError, OSError, sqlite3.Error, ValueError, KeyError) as error:
        print(packed({'error':str(error) if isinstance(error,EngineeringError) else 'engineering_state_or_input_unavailable'}),
              file=sys.stderr)
        raise SystemExit(1) from None


if __name__=='__main__':
    main()

"""Select, audit and export read-only guide proposals in a separate process."""
from contextlib import closing
import argparse
import fcntl
import json
import os
import re
from pathlib import Path
import signal
import sqlite3
from threading import Event
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import admission, anonymous_face, anonymous_face_optical, historical_native, historical_protocol, line_protocol, marked_delivery, pdf_recheck, physical_rock, proposal_liveness, related_surface, qualification_scope, review, supervision, finite_watch
from . import proposal_protocol as protocol
from .__main__ import (Feed, FeedError, bounded, cursor_after, database, packed, scope,
                       record_feed_diagnostic, feed_diagnostics, DEFAULT_FEED_TIMEOUT, MAX_FEED_TIMEOUT)

SCHEMA = """
CREATE TABLE IF NOT EXISTS capture_scans(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, inventory TEXT NOT NULL,
 cursor INTEGER NOT NULL DEFAULT 0, snapshot TEXT, complete_snapshot TEXT, next_at INTEGER NOT NULL DEFAULT 0,
 last_scan INTEGER NOT NULL DEFAULT 0, error TEXT, PRIMARY KEY(source,edition,section));
CREATE TABLE IF NOT EXISTS capture_items(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, inventory TEXT NOT NULL,
 key TEXT NOT NULL, snapshot TEXT NOT NULL, kind TEXT NOT NULL, item TEXT NOT NULL,
 PRIMARY KEY(source,edition,section,key));
CREATE INDEX IF NOT EXISTS capture_snapshot ON capture_items(source,edition,section,inventory,snapshot,kind);
CREATE TABLE IF NOT EXISTS capture_pending(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, inventory TEXT NOT NULL,
 key TEXT NOT NULL, snapshot TEXT NOT NULL, kind TEXT NOT NULL, item TEXT NOT NULL,
 PRIMARY KEY(source,edition,section,key));
CREATE TABLE IF NOT EXISTS proposal_targets(
 key TEXT PRIMARY KEY, source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,
 kind TEXT NOT NULL, case_json TEXT NOT NULL, first_seen INTEGER NOT NULL, last_attempt INTEGER,
 next_at INTEGER NOT NULL, evidence_state TEXT, runs INTEGER NOT NULL DEFAULT 0, result_key TEXT);
CREATE INDEX IF NOT EXISTS proposal_target_due ON proposal_targets(next_at,last_attempt,key);
CREATE TABLE IF NOT EXISTS proposal_results(
 key TEXT PRIMARY KEY, target_key TEXT NOT NULL, observed_at INTEGER NOT NULL, record TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS proposal_results_target ON proposal_results(target_key,observed_at);
CREATE INDEX IF NOT EXISTS proposal_failed_paragraphs ON proposal_results(target_key)
  WHERE json_extract(record,'$.status')='failed_deterministic_check'
    AND json_extract(record,'$.case.field')='pdfDescription';
CREATE TABLE IF NOT EXISTS proposal_source_rechecks(
 result_key TEXT NOT NULL, policy TEXT NOT NULL, target_key TEXT NOT NULL, attempts INTEGER NOT NULL,
 next_at INTEGER, state TEXT NOT NULL, reason TEXT, PRIMARY KEY(result_key,policy));
CREATE TABLE IF NOT EXISTS proposal_budget_reopens(result_key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS proposal_turn_schedule(key TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS anonymous_face_members(
 target_key TEXT NOT NULL,source TEXT NOT NULL,edition TEXT NOT NULL,section TEXT NOT NULL,
 scope_key TEXT NOT NULL,subject_id TEXT NOT NULL,representative INTEGER NOT NULL,hold_key TEXT,
 inventory TEXT NOT NULL,capture_snapshot TEXT NOT NULL,first_seen INTEGER NOT NULL,
 PRIMARY KEY(target_key,subject_id));
CREATE INDEX IF NOT EXISTS anonymous_face_members_hold ON anonymous_face_members(hold_key,inventory,capture_snapshot);
"""


def proposal_db(path):
    db = database(path)
    db.executescript(SCHEMA+admission.SCHEMA+marked_delivery.SCHEMA)
    with db:
        marked_delivery.resume_legacy(db,int(time.time()))
        # Legacy malformed receipts were terminal without a validation reason.
        # Allow their one explicitly linked follow-up without discarding history.
        db.execute("""UPDATE proposal_targets SET result_key=NULL,next_at=0
            WHERE evidence_state='provider_structured_output_invalid' AND runs<3 AND result_key IN (
              SELECT key FROM proposal_results WHERE json_extract(record,'$.provider.attemptId') IS NOT NULL
              AND json_type(record,'$.checks.retryable') IS NULL)""")
        for old in db.execute("""SELECT p.key,r.key AS result_key,r.record,r.observed_at FROM proposal_targets p
              JOIN proposal_results r ON r.key=p.result_key
              WHERE p.evidence_state='provider_unavailable'
                AND NOT EXISTS(SELECT 1 FROM proposal_budget_reopens b WHERE b.result_key=r.key)""").fetchall():
            if not protocol.legacy_budget_refusal(json.loads(old['record'])):
                continue
            db.execute('INSERT INTO proposal_budget_reopens VALUES(?)',(old['result_key'],))
            db.execute("""UPDATE proposal_targets SET result_key=NULL,evidence_state=?,runs=max(0,runs-1),
                         next_at=? WHERE key=?""",
                       (protocol.DEFERRED,protocol.budget_reset(old['observed_at']),old['key']))
            db.execute("""UPDATE proposal_admission SET state='eligible',reason='held_with_source_evidence'
                          WHERE target_key=? AND state='completed' AND reason='retained_model_result'""",(old['key'],))
    return db


def install_pending_scans(db):
    db.execute("""INSERT INTO capture_scans(source,edition,section,inventory)
        SELECT source,edition,section,inventory FROM sections WHERE status='active'
        ON CONFLICT(source,edition,section) DO UPDATE SET inventory=excluded.inventory,cursor=0,snapshot=NULL,
        complete_snapshot=NULL,next_at=0,error=NULL WHERE capture_scans.inventory<>excluded.inventory""")


def same_completed_capture(db,row,page):
    if row['cursor'] or not row['complete_snapshot'] or page['snapshot']!=row['complete_snapshot']:
        return False
    # Observe one returned capability before skipping a warm scan so a
    # signing-key rotation or website grant renewal refreshes every page.
    for item in page['items']:
        for spec in item['evidence']:
            known = db.execute("""SELECT snapshot,capability FROM observed_evidence
               WHERE (source,edition,section,item_key,id)=(?,?,?,?,?)""",(*scope(row),item['key'],spec['id'])).fetchone()
            return bool(known and known['snapshot']==page['snapshot'] and known['capability']==spec['capability'])
    return False


def store_capture_page(db,row,page,now,interval):
    if (page['sourceId'],page['editionId'],page['section'],page['inventoryId'])!=(*scope(row),row['inventory']):
        raise FeedError(422,'proposal_coverage_scope_changed')
    basis = page['snapshot']
    if same_completed_capture(db,row,page):
        if row['error']:
            db.execute('UPDATE capture_scans SET error=NULL WHERE (source,edition,section)=(?,?,?)',scope(row))
        return True
    if not row['cursor']:
        db.execute('DELETE FROM capture_pending WHERE (source,edition,section)=(?,?,?)',scope(row))
    elif row['snapshot']!=basis:
        raise FeedError(409,'proposal_coverage_snapshot_changed')
    for item in page['items']:
        key = item['key']
        if not protocol.checksum(key):
            raise FeedError(422,'proposal_coverage_identity_invalid')
        source_item = {**item,'editionSha256':page['originalSha256'],
                       'evidence':[{name:value for name,value in ref.items() if name!='capability'} for ref in item['evidence']]}
        inserted = db.execute("""INSERT INTO capture_pending VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
          (*scope(row),row['inventory'],key,basis,item['kind'],packed(source_item)))
        if not inserted.rowcount:
            raise FeedError(409,'proposal_coverage_duplicate_identity')
        for ref in item['evidence']:
            if not protocol.checksum(ref['id']) or not 1<=len(ref['capability'])<=7000:
                raise FeedError(422,'proposal_coverage_evidence_invalid')
            locator = {name:value for name,value in ref.items() if name!='capability'}
            db.execute("""INSERT INTO observed_evidence VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(source,edition,section,item_key,id) DO UPDATE SET
            snapshot=excluded.snapshot,locator=excluded.locator,capability=excluded.capability
            WHERE (observed_evidence.snapshot,observed_evidence.locator,observed_evidence.capability)
                   IS NOT (excluded.snapshot,excluded.locator,excluded.capability)""",
            (*scope(row),key,ref['id'],item['kind'],basis,packed(locator),ref['capability']))
    cursor,snapshot,after = cursor_after(page,now,interval)
    if not cursor:
        where = 'WHERE (source,edition,section)=(?,?,?) AND inventory=? AND snapshot=?'
        args = (*scope(row),row['inventory'],basis)
        count = db.execute('SELECT count(*) FROM capture_pending '+where,args).fetchone()[0]
        if count!=page['total']:
            raise FeedError(409,'proposal_coverage_snapshot_incomplete')
        if row['complete_snapshot']!=basis:
            db.execute('DELETE FROM capture_items WHERE (source,edition,section)=(?,?,?)',scope(row))
            db.execute('INSERT INTO capture_items SELECT * FROM capture_pending '+where,args)
        db.execute('DELETE FROM capture_pending '+where,args)
    db.execute("""UPDATE capture_scans SET cursor=?,snapshot=?,next_at=?,last_scan=?,error=NULL,
      complete_snapshot=CASE WHEN ?=0 THEN ? ELSE complete_snapshot END
      WHERE (source,edition,section)=(?,?,?)""",(cursor,snapshot,after,now,cursor,basis,*scope(row)))


def scan_step(db,feed,now,interval,warm_due):
    for key in [key for key,deadline in warm_due.items() if deadline<=now]:
        del warm_due[key]
    due=db.execute("""SELECT c.* FROM capture_scans c JOIN sections s USING(source,edition,section)
         WHERE s.status='active' AND c.next_at<=? ORDER BY c.last_scan,c.source,c.edition,c.section""",(now,))
    row=next((r for r in due if warm_due.get((*scope(r),r['inventory']),0)<=now),None)
    due.close()
    if not row:
        return
    path = f'/editions/{row["source"]}/{row["edition"]}/sections/{row["inventory"]}/coverage'
    try:
        page = feed.page(path,row['cursor'],row['snapshot'],20)
        with db:
            unchanged=store_capture_page(db,row,page,now,interval)
            if page['nextOffset'] is None:
                record_feed_diagnostic(db,feed,'coverage/'+protocol.digest(scope(row)),now)
        if unchanged:
            warm_due[(*scope(row),row['inventory'])]=now+interval
        return 'coverage_page_observed'
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        issue = error if isinstance(error,FeedError) else FeedError(422,'proposal_coverage_invalid')
        reset = issue.status==409
        with db:
            record_feed_diagnostic(db,feed,'coverage/'+protocol.digest(scope(row)),now,issue)
            db.execute("""UPDATE capture_scans SET cursor=?,snapshot=?,next_at=?,last_scan=?,error=?
              WHERE (source,edition,section)=(?,?,?)""",(0 if reset else row['cursor'],None if reset else row['snapshot'],
                   now+max(60,interval),now,issue.reason,*scope(row)))
        return issue.reason


def field_from(code):
    value = code.casefold()
    if 'physical_rock' in value or 'rock_position' in value or 'physical' in value:
        return 'physicalRock'
    if value=='printed_panel_grade_discrepancy':
        return 'websiteGradeConflict'
    if 'grade' in value:
        return 'grade'
    if 'name' in value:
        return 'name'
    if 'style' in value:
        return 'style'
    if any(fragment in value for fragment in ('legend','printed_key','historical_key','overlaid_photo_key')):
        return 'printedKey'
    if 'panel' in value:
        return 'panel'
    if any(fragment in value for fragment in ('attachment','original_not_retained','photo_unmapped')):
        return 'attachment'
    if value=='captioned_repeated_number_ink_present_full_trace_unverified':
        return 'appearance'
    if 'caption' in value:
        return 'photoCaption'
    if any(fragment in value for fragment in ('line','appear','stroke','trace','terminal','station','junction','clean')):
        return 'appearance'
    if 'number' in value or 'numeral' in value:
        return 'printedNumber'
    return 'sourceCoverage'


def candidate(case,source,edition,section,*,kind,field,key,inventory):
    locator = case.get('appearance') or case.get('source') or {}
    hold = case.get('hold') or {}
    nested = hold.get('locator') or {}
    witnesses = nested.get('printedLegendRows') or []
    compact = witnesses[0] if witnesses else {}
    found = {'sourceId':source,'editionId':edition,'editionSha256':case['editionSha256'],'inventoryId':inventory,
            'section':section,'place':case.get('place'),'number':case.get('number') or compact.get('number'),
            'name':case.get('name'),'page':locator.get('page') or nested.get('page'),
            'slot':locator.get('slot') or nested.get('slot'),'panelId':locator.get('panelId') or nested.get('panelId'),
            'kind':kind,'field':field,'holdCode':hold.get('code'),'targetKey':key}
    if compact:
        found['sourceLocation'] = {'box':compact.get('box'),'printedLabel':compact.get('number')}
    elif nested.get('keyNamespace') in ('number','letter') and nested.get('box'):
        # Unread column coverage has an actual source area, but no invented
        # row number/name to ask the model to confirm.
        found['sourceLocation'] = {'box':nested['box']}
    return found


def target(db,case,now,*,capture_snapshot=None):
    first_seen = now
    if case.get('field')==anonymous_face.FIELD:
        earliest=db.execute('SELECT min(first_seen) FROM anonymous_face_members WHERE target_key=?',
                            (case['targetKey'],)).fetchone()[0]
        if earliest is not None:
            first_seen=min(now,earliest)
    db.execute("""INSERT INTO proposal_targets(key,source,edition,section,kind,case_json,first_seen,next_at)
       VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET case_json=excluded.case_json,
       first_seen=min(proposal_targets.first_seen,excluded.first_seen),
       next_at=CASE WHEN proposal_targets.case_json<>excluded.case_json
                         AND proposal_targets.result_key IS NULL AND proposal_targets.evidence_state IS NOT ?
                   THEN excluded.next_at ELSE proposal_targets.next_at END
       WHERE proposal_targets.case_json<>excluded.case_json OR proposal_targets.first_seen>excluded.first_seen""",
       (case['targetKey'],case['sourceId'],case['editionId'],case['section'],case['kind'],packed(case),first_seen,now,
        protocol.DEFERRED))
    if capture_snapshot:
        old=db.execute("""SELECT p.result_key,p.runs,p.next_at,r.record FROM proposal_targets p
            JOIN proposal_results r ON r.key=p.result_key
            WHERE p.key=?""",(case['targetKey'],)).fetchone()
        if admission.retry_unpaid(old,case,capture_snapshot):
            db.execute("""UPDATE proposal_targets SET result_key=NULL,last_attempt=NULL,evidence_state=NULL,next_at=?
                WHERE key=? AND result_key=?""",(max(now,old['next_at']),case['targetKey'],old['result_key']))


def retain_face_scope(db,row,item,target_key,now):
    group=item.get('sharedReviewScope')
    subjects=(group or {}).get('subjectIds') if isinstance(group,dict) else None
    if (not isinstance(group,dict) or set(group)!={'key','subjectIds'} or
            not protocol.checksum(group['key']) or not isinstance(subjects,list) or
            not 2<=len(subjects)<=5 or not all(isinstance(v,str) for v in subjects) or
            len(set(subjects))!=len(subjects) or item.get('sourceSubjectId') not in subjects):
        return False
    try:
        if any(protocol.identifier(v)!=v for v in subjects):
            return False
    except ValueError:
        return False
    for subject in subjects:
        holds=db.execute("""SELECT key,first_seen FROM holds WHERE (source,edition,section)=(?,?,?)
                AND state='open' AND json_extract(observation,'$.inventoryId')=?
                AND json_extract(observation,'$.sourceSubjectId')=?
                AND json_extract(observation,'$.hold.code')='physical_rock_unresolved' ORDER BY key LIMIT 2""",
                (*scope(row),row['inventory'],subject)).fetchall()
        unique=holds[0] if len(holds)==1 else None
        db.execute("""INSERT INTO anonymous_face_members VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(target_key,subject_id) DO UPDATE SET hold_key=excluded.hold_key,inventory=excluded.inventory,
                capture_snapshot=excluded.capture_snapshot,first_seen=min(anonymous_face_members.first_seen,excluded.first_seen)
            WHERE (anonymous_face_members.hold_key,anonymous_face_members.inventory,anonymous_face_members.capture_snapshot)
                IS NOT (excluded.hold_key,excluded.inventory,excluded.capture_snapshot) OR
                anonymous_face_members.first_seen>excluded.first_seen""",
            (target_key,*scope(row),group['key'],subject,int(subject==item['sourceSubjectId']),
             unique['key'] if unique else None,row['inventory'],row['complete_snapshot'],unique['first_seen'] if unique else now))
    return True


def website_case(item,source,edition,section,inventory):
    """Wire identity shared by ordinary enrollment and a bounded signed study."""
    from . import website_assessment as website
    # Anonymous face already has a manual study's exact wire identity.
    # The normal worker must reuse its broker journal result rather than
    # issue a different key merely because selection is now autonomous.
    key = item['key'] if item['field']==anonymous_face.FIELD else protocol.digest([website.CONTRACT,source,edition,section,item['key']])
    case = candidate({**item,'source':{k:item[k] for k in ('slot','panelId') if k in item}},source,edition,section,
                     kind='held' if item['targeted'] else 'sample',field=item['field'],key=key,inventory=inventory)
    case['holdCode']='website_'+website.FIELDS[item['field']]+'_review_pending' if item['targeted'] else None
    case['sourceLocation']={'captureItemKey':item['key'],'accountingKey':item['questionKey']}
    return case


def website_placements(db,row,now):
    from . import website_assessment as website
    placements = []
    for item in capture_rows(db,row,(website.KIND,)):
        case=website_case(item,*scope(row),row['inventory'])
        if item['field']==anonymous_face.FIELD and not retain_face_scope(db,row,item,case['targetKey'],now):
            continue
        placements.append(admission.Placement(case,item,{'reason':case['holdCode'] or 'website_inspection_sample'}))
    return placements

def choose_targets(db,now,seed,samples,fields=None):
    open_holds = db.execute("""SELECT h.*,s.inventory FROM holds h JOIN sections s USING(source,edition,section)
         WHERE s.status='active' AND h.state='open' AND json_extract(h.observation,'$.inventoryId')=s.inventory
         AND NOT EXISTS(SELECT 1 FROM proposal_targets t WHERE t.key=h.key
             AND json_extract(t.case_json,'$.inventoryId')=s.inventory)
         AND NOT EXISTS(SELECT 1 FROM review_findings f WHERE f.key=h.key)
         ORDER BY h.first_seen,h.key LIMIT 96""").fetchall()
    for hold in open_holds:
        case = json.loads(hold['observation'])
        if case['inventoryId']==hold['inventory']:
            target(db,candidate(case,*scope(hold),kind='held',field=field_from(case['hold']['code']),
                                key=hold['key'],inventory=hold['inventory']),now)
    ready = db.execute("""SELECT s.*,c.complete_snapshot,p.basis AS planned
      FROM sections s JOIN capture_scans c USING(source,edition,section)
      LEFT JOIN proposal_admission_plans p USING(source,edition,section)
      WHERE s.status='active' AND c.complete_snapshot IS NOT NULL AND s.last_complete IS NOT NULL
      AND c.inventory=s.inventory ORDER BY s.source,s.edition,s.section""").fetchall()
    for row in ready:
        basis=protocol.digest([row['inventory'],row['complete_snapshot'],samples,seed,admission.POLICY])
        if row['planned']==basis:
            continue
        inventory = row['inventory']
        scoped_website = website_placements(db,row,now)
        accounted = capture_rows(db,row,('tableRow','gallery','pdfPage','uncataloguedImage','captureHold','sectionText'))
        db.execute("""INSERT INTO proposal_admission_plans VALUES(?,?,?,?)
            ON CONFLICT(source,edition,section) DO UPDATE SET basis=excluded.basis
            WHERE proposal_admission_plans.basis<>excluded.basis""",(*scope(row),basis))
        if any('accounting' in item for item in accounted):
            capture_targets(db,row,accounted,now,seed,samples,scoped_website=scoped_website)
            break
        if scoped_website:
            admission.plan(db,row,scoped_website,now,seed,samples,target)
        if not samples:
            break
        # Older feed snapshots did not carry field-level accounting. Keep their
        # existing replay behavior until the current representation is fetched.
        inputs = db.execute("""SELECT o.item_key,o.document FROM observed_items o
              WHERE (source,edition,section)=(?,?,?) AND inventory=? AND kind='entry'
              AND json_extract(document,'$.openIssues')=0 AND json_extract(document,'$.ownerReceipt.revision') IS NOT NULL
              AND NOT EXISTS(SELECT 1 FROM holds h WHERE (h.source,h.edition,h.section)=(o.source,o.edition,o.section)
                  AND h.state='open' AND json_extract(h.observation,'$.itemKey')=o.item_key)
              ORDER BY item_key LIMIT 600""",(*scope(row),inventory)).fetchall()
        choices = sorted(inputs,key=lambda entry:protocol.digest([seed,*scope(row),entry['item_key']]))
        for entry in choices[:samples]:
            selected=json.loads(entry['document'])
            key = protocol.digest(['checked-entry-sample-v1',seed,*scope(row),entry['item_key'],'grade'])
            target(db,candidate(selected,*scope(row),kind='sample',field='grade',key=key,inventory=inventory),now)
        # Keep a sample of independently inventoried table rows absent from the
        # reader's item list. A missing row is a source-coverage question.
        coverage = capture_rows(db,row,('tableRow',))
        observed = {(i['place'],i['number']) for i in [json.loads(v['document']) for v in db.execute(
            """SELECT document FROM observed_items WHERE (source,edition,section)=(?,?,?) AND inventory=? AND kind='entry'""",
            (*scope(row),inventory))]}
        skipped = [item for item in coverage if item.get('number') and item.get('place') and
                   (item['place'],item['number']) not in observed]
        skipped.sort(key=lambda item:protocol.digest([seed,item['key']]))
        for item in skipped[:samples]:
            key = protocol.digest(['unmatched-capture-row-v1',seed,*scope(row),item['key']])
            target(db,candidate(item,*scope(row),kind='sample',field='sourceCoverage',key=key,inventory=inventory),now)
        break
    admission.refill(db,now,samples,target,fields)


def capture_targets(db,row,items,now,seed,samples,*,scoped_website=()):
    placements={}
    for item in items:
        locator = item.get('locator') or {}
        for reading in item.get('accounting',[]):
            status,field = reading['status'],reading['field']
            if status=='ignore' or field not in protocol.FIELDS:
                continue
            kind = 'sample' if status=='read' else 'held'
            location = {key:reading[key] for key in ('column','label','line','byteSpan','box','printedLabel','entryLine','endLine','omission')
                        if reading.get(key) is not None}
            location['captureItemKey'] = item['key']
            location['accountingKey'] = reading['key']
            if (language := locator.get('language')):
                location['language'] = language
            if location.get('printedLabel') is not None:
                location['printedLabel'] = str(location['printedLabel'])
            if field==line_protocol.FIELD or field in historical_protocol.FIELDS:
                if item.get('originalSha256'):
                    location['originalSha256']=item['originalSha256']
            if field=='documentaryAttribution':
                companions,overflow = documentary_context(item,items)
                location.update(companionItemKeys=companions,companionTruncated=overflow)
            ident = reading.get('subject') or item
            source = {**ident,'editionSha256':item['editionSha256'],
                      'source':{'page':locator.get('page'),'slot':reading.get('slot') or item.get('slot'),
                                'panelId':reading.get('panelId')},
                      'hold':{'code':reading['reason']} if kind=='held' else {}}
            key = protocol.digest(['capture-reading-case-v1',*scope(row),reading['key'],kind,seed if kind=='sample' else None])
            case = candidate(source,*scope(row),kind=kind,field=field,key=key,inventory=row['inventory'])
            if field in ('printedKey','printedNumber') and not case['number'] and reading.get('printedLabel'):
                case['number'] = str(reading['printedLabel'])
            case['sourceLocation'] = location
            placement=admission.Placement(case,item,reading)
            placements.setdefault(placement.identity,placement)
    admission.plan(db,row,[*placements.values(),*scoped_website],now,seed,samples,target)


def documentary_context(item,items):
    """Offer exact name candidates without declaring one the correct answer."""
    peers=[other for other in items if other['key']!=item['key'] and other['kind']=='gallery'
           and item.get('slot')==other.get('slot') and item.get('slug')
           and (item['slug'],item.get('binding'))==(other.get('slug'),other.get('binding'))]
    captions=[re.split(r'(?:foto(?:grafia)? (?:de|por)|photo(?:graph)? by|photo credit:)',
                       protocol.normalized(p.get('caption') or ''),maxsplit=1)[0] for p in (item,*peers)]
    named=[]
    for other in items:
        if other['kind']!='tableRow' or not other.get('name'):
            continue
        name=protocol.normalized(other['name'])
        if name and any(re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',caption) for caption in captions):
            named.append(other['key'])
    combined=[*(p['key'] for p in sorted(peers,key=lambda p:p['key'])),*sorted(named)]
    return combined[:4],len(combined)>4


def capture_rows(db,row,kinds,*,keys=()):
    if not row['complete_snapshot']:
        return []
    placeholders = ','.join('?' for _ in kinds)
    only = 'AND key IN ('+','.join('?' for _ in keys)+')' if keys else ''
    entries = db.execute(f"""SELECT item FROM capture_items WHERE (source,edition,section,inventory,snapshot)=(?,?,?,?,?)
          AND kind IN ({placeholders}) {only} ORDER BY key LIMIT 2200""",
          (*scope(row),row['inventory'],row['complete_snapshot'],*kinds,*keys))
    return [json.loads(entry['item']) for entry in entries]


def read_refs(db,row,selectors):
    result = []
    for item_key,evidence_id in selectors:
        saved = db.execute("""SELECT snapshot,capability,locator FROM observed_evidence WHERE
            (source,edition,section,item_key,id)=(?,?,?,?,?)""",(*scope(row),item_key,evidence_id)).fetchone()
        if saved:
            location = json.loads(saved['locator'])
            result.append({'itemKey':item_key,'evidenceId':evidence_id,'snapshot':saved['snapshot'],
                           'capability':saved['capability'],'kind':location['kind'],
                           'visualIdentity':(location.get('originalSha256'),location.get('sha256'))})
    return result


def selection(db,row,case):
    from . import website_assessment as website

    location = case.get('sourceLocation') or {}
    capture_key = location.get('captureItemKey')
    if row['kind']=='held' and not capture_key:
        latest = db.execute("SELECT observation,state FROM holds WHERE key=?",(row['key'],)).fetchone()
        if not latest or latest['state']!='open':
            return [], 'hold_not_reported'
        data = json.loads(latest['observation'])
        if data['inventoryId']!=case['inventoryId']:
            return [], 'awaiting_current_inventory'
    else:
        data = {}
        # A sampled row is selected from the current capture independently.
        # For published PDF rows fall back to the exact observed page selector.
    active = db.execute("""SELECT s.*,c.complete_snapshot FROM sections s LEFT JOIN capture_scans c USING(source,edition,section)
        WHERE (s.source,s.edition,s.section)=(?,?,?) AND s.status='active'""",scope(row)).fetchone()
    if not active or active['inventory']!=case['inventoryId']:
        return [],'awaiting_current_inventory'
    if not active['complete_snapshot']:
        return [],'awaiting_independent_capture_inventory'
    if case['field']=='websiteGradeConflict' and not capture_key:
        return [],'grade_conflict_complete_comparative_packet_required'
    if case['field'] in website.FIELDS:
        items = capture_rows(db,active,(website.KIND,),keys=(capture_key,))
        if len(items)!=1 or items[0]['questionKey']!=location['accountingKey'] or items[0]['field']!=case['field']:
            return [],'website_assessment_scope_stale'
        expected=items[0]['evidence']
        refs=read_refs(db,row,[(capture_key,ref['id']) for ref in expected])
        if len(refs)!=len(expected) or not refs or {ref['snapshot'] for ref in refs}!={active['complete_snapshot']}:
            return [],'website_assessment_scope_unavailable'
        return [{k:v for k,v in ref.items() if k not in ('kind','visualIdentity')} for ref in refs],None
    capture = capture_rows(db,active,('tableRow','gallery','sectionText','pdfPage','uncataloguedImage','captureHold'),
                           keys=(capture_key,*location.get('companionItemKeys',[])) if capture_key else ())
    if case['field']=='physicalRock' and data:
        if db.execute("""SELECT 1 FROM anonymous_face_members WHERE hold_key=? AND inventory=?
                AND capture_snapshot=? LIMIT 1""",(row['key'],case['inventoryId'],active['complete_snapshot'])).fetchone():
            return [],'physical_rock_shared_face_review_pending'
        observed = db.execute("""SELECT document FROM observed_items
            WHERE (source,edition,section,item_key,inventory)=(?,?,?,?,?)""",
            (*scope(row),data['itemKey'],case['inventoryId'])).fetchone()
        source = (json.loads(observed['document']).get('source') if observed else None) or {}
        locator = (data['hold'].get('locator') or {})
        if not case['page'] and (source.get('sourceUrl') or locator.get('sourceUrl')):
            packets = capture_rows(db,active,(website.KIND,))
            selectors, reason = physical_rock.held_context(case,data,source,capture,packets)
            if reason:
                return [],reason
            refs=read_refs(db,row,selectors)
            if len(refs)!=len(selectors) or {ref['snapshot'] for ref in refs}!={active['complete_snapshot']}:
                return [],'physical_rock_evidence_not_current'
            return [{k:v for k,v in ref.items() if k not in ('kind','visualIdentity')} for ref in refs],None
    own = [(data['itemKey'],spec['id']) for spec in data.get('evidence',[])]
    matches = [item for item in capture if (
        item['kind']=='tableRow' and case['number'] and item.get('number')==case['number'] and
        (not case['place'] or protocol.normalized(item.get('place') or '')==protocol.normalized(case['place']))) or
        (item['kind']=='pdfPage' and case['page'] and item['locator']['page']==case['page'])]
    direct = [item for item in capture if item['key']==capture_key]
    if capture_key:
        expected = 'read' if row['kind']=='sample' else ('parked','coverage_hold')
        statuses = (expected,) if isinstance(expected,str) else expected
        if not any(r['key']==location['accountingKey'] and r['status'] in statuses
                   for item in direct for r in item.get('accounting',[])):
            return [],'source_accounting_target_no_longer_current'
        # Use the signed exact placement. Never substitute another language row,
        # PDF page or photo merely because its route number or slot agrees.
        selected = set(location.get('companionItemKeys',[]))
        matches = [*direct,*(item for item in capture if item['key'] in selected)]
    if case['field']=='photoMembership':
        if len(direct)!=1 or len(admission.original_previews(direct[0]))!=1:
            return [],'visual_membership_original_not_retained'
        preview=admission.original_previews(direct[0])[0]
        caption=[ref for ref in direct[0]['evidence'] if ref['kind']=='capture-block']
        picked=read_refs(db,row,[(direct[0]['key'],ref['id']) for ref in (preview,*caption)])
        if len(picked)!=2 or {r['snapshot'] for r in picked}!={active['complete_snapshot']}:
            return [],'visual_membership_original_or_caption_unavailable'
        return [{k:v for k,v in ref.items() if k not in ('kind','visualIdentity')} for ref in picked],None
    if case['field']==line_protocol.FIELD or case['field'] in historical_protocol.FIELDS:
        scope_kind='capture-block' if case['field']==line_protocol.FIELD else historical_protocol.KIND
        selectors=[(item['key'],ref['id']) for item in direct for ref in item['evidence']
                   if ref['kind']=='source-preview' or ref['kind']==scope_kind and
                   (scope_kind=='capture-block' or ref['accountingKey']==location['accountingKey'])]
        selected=read_refs(db,row,selectors)
        if len(selected)!=2 or {ref['kind'] for ref in selected}!={'source-preview',scope_kind} or len(
                {ref['snapshot'] for ref in selected})!=1:
            return [],'line_full_frame_or_caption_evidence_unavailable' if scope_kind=='capture-block' else (
                'numbered_visual_original_or_scope_unavailable')
        return [{k:v for k,v in ref.items() if k not in ('kind','visualIdentity')} for ref in selected],None
    if not data and not matches:
        # The sample's subject can be unknown to captured tables (e.g. a
        # completed PDF with a page number absent from its older item summary).
        return [],'source_context_unavailable'
    slots = {case['slot']} if case['slot'] else {spec.get('slot') for spec in data.get('evidence',[])
                                              if spec.get('appearanceKey') and spec.get('slot')}
    galleries = [] if capture_key else [item for item in capture if item['kind']=='gallery' and item.get('slot') in slots]
    galleries.sort(key=lambda item:(not (case['name'] and protocol.normalized(case['name']) in
                   protocol.normalized(item.get('caption') or '')),item.get('slot') or 0,item['key']))
    prose = [item for item in capture if item['kind']=='sectionText' and item.get('text') and item['role']=='text']
    if case['place']:
        place = protocol.normalized(case['place'])
        prose.sort(key=lambda item:(place not in protocol.normalized(' '.join([item['text'],*item.get('headings',[])])),
                                   -len(item['text']),item['key']))
    already = []
    for item in [*matches[:5 if case['field']=='documentaryAttribution' else 2],*galleries[:2]]:
        already.extend((item['key'],ref['id']) for ref in item['evidence'])
    context = [(item['key'],ref['id']) for item in prose[:2] for ref in item['evidence']] if not capture_key else []
    if case['field'] in (protocol.VISUAL|{'photoMembership'}):
        sparse = read_refs(db,row,[*already,*context,*own])
        sparse.sort(key=lambda ref:{'source-preview':0,'source-crop':1,'page-image':2,'capture-block':3,
                                    'page-text':4,'captured-dom':5}.get(ref['kind'],6))
    else:
        sparse = read_refs(db,row,[*already,*own,*context])
        sparse.sort(key=lambda ref:ref['kind'] in ('source-image','source-preview','source-crop','page-image'))
    output, chosen, images = [],set(),set()
    for ref in sparse:
        if (ref['evidenceId'] in chosen or ref['kind'] in (
                'unavailable','source-image','source-variant-preview','source-rendition-preview') or
                capture_key and ref['snapshot']!=active['complete_snapshot']):
            continue
        if ref['kind'] in ('source-preview','source-crop','page-image'):
            original = ref['visualIdentity'][0]
            visual = (original if case['field']=='physicalRock' and original else
                      ref['visualIdentity'] if any(ref['visualIdentity']) else ref['evidenceId'])
            if visual in images or len(images)>=2:
                continue
            images.add(visual)
        output.append(ref)
        chosen.add(ref['evidenceId'])
        if len(output)==protocol.MAX_REFERENCES:
            break
    if case['field'] in admission.VISUAL and not images:
        return [],'visual_source_evidence_not_retained'
    return [{key:value for key,value in ref.items() if key not in ('kind','visualIdentity')} for ref in output],None if output else 'source_context_unavailable'


class Broker(Feed):
    """Fixed sole-purpose transport with no redirects or proxy inheritance."""
    window=None
    def status(self):
        if self.window is None:raise ValueError('proposal_qualification_window_required')
        request=Request(self.origin+qualification_scope.STATUS_PATH,headers={'X-Guide-Proposal-Token':self.header['X-Guide-Observer-Token'],
                        qualification_scope.HEADER:protocol.digest(self.window)})
        try:
            with self.opener.open(request,timeout=min(15,self.timeout)) as response:
                result=json.loads(self.body(response,16000,time.monotonic()+15))
        except (HTTPError,URLError,TimeoutError,OSError,ValueError,FeedError):
            raise FeedError(0,'proposal_qualification_window_status_unavailable') from None
        if result.get('windowSha256')!=protocol.digest(self.window):raise FeedError(409,qualification_scope.MISMATCH)
        return result

    def propose(self,case,refs,retry_of=None,recheck_of=None,physical_upgrade_of=None):
        body = {'contract':protocol.CONTRACT,'case':case,'evidence':refs}
        if retry_of:
            body['retryOf'] = retry_of
        if recheck_of:
            body['recheckOf'] = recheck_of
        if physical_upgrade_of:
            body['physicalUpgradeOf'] = physical_upgrade_of
        data = protocol.canonical(body)
        request = Request(self.origin+protocol.BROKER_PATH,data=data,
                          headers={'X-Guide-Proposal-Token':self.header['X-Guide-Observer-Token'],
                                   'Content-Type':'application/json',**({qualification_scope.HEADER:protocol.digest(self.window)} if self.window else {})},method='POST')
        try:
            with self.opener.open(request,timeout=self.timeout) as response:
                raw = self.body(response,96_000,time.monotonic()+min(15,self.timeout))
        except HTTPError as error:
            with closing(error):
                try:
                    code = json.loads(self.body(error,4096,time.monotonic()+5)).get('error')
                except (ValueError,TypeError,AttributeError,OSError,FeedError):
                    code = None
                clean = code if isinstance(code,str) and code.replace('_','').isalnum() and len(code)<120 else 'proposal_broker_http_error'
                raise FeedError(error.code,clean) from None
        except (URLError,TimeoutError,OSError):
            raise FeedError(0,'proposal_broker_unreachable') from None
        result = json.loads(raw)
        expected = {protocol.proposal_key(case,refs)}
        if case['field']==physical_rock.FIELD and not physical_upgrade_of:
            expected.add(protocol.proposal_key(case,refs,legacy_physical=True))
        if result.get('key') not in expected:
            raise FeedError(409,'proposal_receipt_wrong_target')
        return result


def fair_target(db,now,fields=None,scope_window=None,*,earliest=False):
    selected=packed(sorted(fields)) if fields else None
    qualified=qualification_scope.selector(scope_window)
    return db.execute("""WITH activity AS (
        SELECT source,edition,section,max(last_attempt) AS last_attempt FROM proposal_targets GROUP BY source,edition,section)
        SELECT p.*,s.inventory AS active_inventory,c.complete_snapshot,h.seen_snapshot AS hold_snapshot
        FROM proposal_targets p JOIN sections s USING(source,edition,section)
        LEFT JOIN activity a USING(source,edition,section)
        LEFT JOIN capture_scans c USING(source,edition,section)
        LEFT JOIN holds h ON h.key=p.key
        WHERE p.next_at<=? AND p.result_key IS NULL AND p.runs<3 AND s.status='active'
          AND json_extract(p.case_json,'$.inventoryId')=s.inventory
          AND """+qualification_scope.SQL_MATCH+"""
          AND (? IS NULL OR json_extract(p.case_json,'$.field') IN (SELECT value FROM json_each(?)))
          AND NOT (json_extract(p.case_json,'$.field') IN ('panelHeadingForNumber','legendRowForNumber')
                   AND p.evidence_state IS 'provider_structured_output_invalid')
          AND (json_extract(p.case_json,'$.sourceLocation.captureItemKey') IS NULL OR EXISTS(
             SELECT 1 FROM proposal_admission d WHERE d.target_key=p.key AND d.state='eligible'
               AND d.inventory=s.inventory AND d.capture_snapshot=c.complete_snapshot
               AND json_extract(p.case_json,'$.inventoryId')=s.inventory))
          AND NOT EXISTS(SELECT 1 FROM proposal_waiting w WHERE w.target_key=p.key AND w.inventory=s.inventory
                       AND w.capture_snapshot IS c.complete_snapshot AND w.hold_snapshot IS h.seen_snapshot
                       AND w.reason<>'physical_rock_requires_exact_numbered_scope')
        ORDER BY CASE WHEN ? THEN p.next_at ELSE 0 END,(p.last_attempt IS NULL AND p.evidence_state IS NOT NULL),
                  coalesce(a.last_attempt,0),p.last_attempt IS NOT NULL,
                  json_extract(p.case_json,'$.field') NOT IN ('captionName','photoMembership','documentaryAttribution',
                      'panelHeading','printedKey','pdfName','pdfGrade','pdfDescription','pdfSourceOmission','routeLine',
                      'legendRowForNumber','panelHeadingForNumber','websiteLocation','websiteGuideMapImage','websitePhysicalRock','websiteGradeConflict','websiteAnonymousFace','websiteRelatedSurfaceIdentity'),
                  p.kind<>'held',p.first_seen,p.key LIMIT 1""",(now,qualified,qualified,selected,selected,earliest)).fetchone()


def unavailable(db,row,reason):
    with db:
        db.execute("""INSERT INTO proposal_waiting VALUES(?,?,?,?,?)
            ON CONFLICT(target_key) DO UPDATE SET inventory=excluded.inventory,capture_snapshot=excluded.capture_snapshot,
            hold_snapshot=excluded.hold_snapshot,reason=excluded.reason""",
            (row['key'],row['active_inventory'],row['complete_snapshot'],row['hold_snapshot'],reason))
        db.execute('UPDATE proposal_targets SET evidence_state=? WHERE key=? AND evidence_state IS NOT ?',
                   (reason,row['key'],reason))


def recheck_one(db,broker,now,interval,retain_marked,scope_window=None):
    qualified=qualification_scope.selector(scope_window)
    row=db.execute("""SELECT p.*,s.inventory AS active_inventory,c.complete_snapshot,
        a.case_json AS current_case,r.record,x.attempts AS rechecks
        FROM proposal_results r JOIN proposal_targets p ON p.key=r.target_key AND p.result_key=r.key
        JOIN sections s USING(source,edition,section) JOIN capture_scans c USING(source,edition,section)
        JOIN proposal_admission a ON a.target_key=p.key AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
        LEFT JOIN proposal_source_rechecks x ON x.result_key=r.key AND x.policy=?
        WHERE json_extract(r.record,'$.status')='failed_deterministic_check'
          AND json_extract(r.record,'$.case.field')='pdfDescription'
          AND json_extract(r.record,'$.checks.citations[0].check')='field_binding_mismatch'
          AND instr(json_extract(r.record,'$.output.value'),char(10))>0
          AND json_type(r.record,'$.sourceDerivation') IS NULL
          AND s.status='active' AND c.inventory=s.inventory AND s.last_complete IS NOT NULL
          AND a.state IN ('eligible','completed') AND p.kind='held'
          AND (x.state IS NULL OR x.state='retrying' AND x.attempts<? AND x.next_at<=?)
          AND """+qualification_scope.SQL_MATCH+"""
        ORDER BY p.first_seen,p.key LIMIT 1""",(pdf_recheck.POLICY,pdf_recheck.MAX_RECHECKS,now,qualified,qualified)).fetchone()
    if not row:
        return False
    original=json.loads(row['record'])
    old_case=original.pop('case')
    case=json.loads(row['current_case'])
    identity=(row['result_key'],pdf_recheck.POLICY,row['key'])
    attempts=row['rechecks'] or 0

    def save(state,reason=None,next_at=None):
        db.execute("""INSERT INTO proposal_source_rechecks(result_key,policy,target_key,attempts,next_at,state,reason)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(result_key,policy) DO UPDATE SET
            attempts=excluded.attempts,next_at=excluded.next_at,state=excluded.state,reason=excluded.reason""",
            (*identity,attempts,next_at,state,reason))

    attempt=pdf_recheck.predecessor(original)
    if (not attempt or not pdf_recheck.scoped(case) or
            {k:v for k,v in old_case.items() if k!='inventoryId'}!={k:v for k,v in case.items() if k!='inventoryId'}):
        with db:
            save('held','proposal_retained_scope_unverified')
        return False
    if db.execute("SELECT 1 FROM marked_offers WHERE json_extract(body,'$.offer.jobKey')=? LIMIT 1",
                  (original['key'],)).fetchone():
        with db:
            save('held','proposal_retained_offer_exists')
        return False
    refs,reason=selection(db,row,case)
    if reason or protocol.proposal_key(case,refs)!=original['key']:
        with db:
            save('held',reason or 'proposal_retained_evidence_changed')
        return False
    attempts+=1
    next_at=now+min(600,max(60,interval)*2**(attempts-1))
    with db:
        save('retrying',next_at=next_at)
    try:
        receipt=broker.propose(case,refs,recheck_of=attempt)
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        reason=error.reason if isinstance(error,FeedError) else 'proposal_retained_receipt_invalid'
        if reason=='proposal_broker_paused':
            attempts-=1
        retry=isinstance(error,FeedError) and error.status in marked_delivery.TRANSIENT and attempts<pdf_recheck.MAX_RECHECKS
        with db:
            save('retrying' if retry else 'held',reason,next_at if retry else None)
        return True
    if not pdf_recheck.verified_derivation(receipt,original):
        with db:
            save('held','proposal_retained_source_derivation_unverified')
        return True
    with db:
        if retain_marked and (offer:=receipt.get('markedOffer')):
            marked_delivery.retain(db,offer,case,receipt,now)
        derived={k:v for k,v in receipt.items() if k!='markedOffer'}
        result=protocol.digest([row['result_key'],pdf_recheck.POLICY])
        db.execute('INSERT OR IGNORE INTO proposal_results VALUES(?,?,?,?)',
                   (result,row['key'],now,packed({**derived,'case':case})))
        db.execute("""UPDATE proposal_targets SET result_key=?,evidence_state='source_literal_derived'
            WHERE key=? AND result_key=?""",(result,row['key'],row['result_key']))
        save('derived')
    return True


def historical_upgrade_one(db,broker,now,interval,scope_window=None):
    qualified=qualification_scope.selector(scope_window)
    # This is an exact retained request with a new native strategy, not an
    # ordinary malformed-output retry. Keep the old result selected until a
    # new receipt tied to its exact attempt is durable.
    row=db.execute("""SELECT p.*,a.case_json AS current_case,r.key AS previous_key,r.record,x.attempts AS rechecks
        FROM proposal_targets p JOIN sections s USING(source,edition,section)
        JOIN capture_scans c USING(source,edition,section)
        JOIN proposal_admission a ON a.target_key=p.key AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
        JOIN proposal_results r ON r.key=coalesce(p.result_key,
            CASE WHEN p.evidence_state='provider_structured_output_invalid' THEN
              (SELECT recent.key FROM proposal_results recent WHERE recent.target_key=p.key ORDER BY recent.rowid DESC LIMIT 1)
            END)
        LEFT JOIN proposal_source_rechecks x ON x.result_key=r.key AND x.policy=?
        WHERE json_extract(r.record,'$.status')='provider_structured_output_invalid'
          AND json_extract(r.record,'$.checks.validationReason')=?
          AND json_type(r.record,'$.historicalStrategy') IS NULL
          AND json_extract(r.record,'$.case.field') IN ('panelHeadingForNumber','legendRowForNumber')
          AND s.status='active' AND c.inventory=s.inventory AND s.last_complete IS NOT NULL
          AND a.state IN ('eligible','completed')
          AND (x.state IS NULL AND p.next_at<=? OR x.state='retrying' AND x.attempts<? AND x.next_at<=?)
          AND """+qualification_scope.SQL_MATCH+"""
        ORDER BY p.first_seen,p.key LIMIT 1""",(historical_native.CONTRACT,historical_native.LEGACY_ERROR,
                                   now,historical_native.MAX_UPGRADE_CHECKS,now,qualified,qualified)).fetchone()
    if not row:
        return None
    prior=json.loads(row['record'])
    old_case=prior.pop('case')
    case=json.loads(row['current_case'])
    identity=(row['previous_key'],historical_native.CONTRACT,row['key'])
    attempts=row['rechecks'] or 0

    def save(state,reason=None,next_at=None):
        db.execute("""INSERT INTO proposal_source_rechecks(result_key,policy,target_key,attempts,next_at,state,reason)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(result_key,policy) DO UPDATE SET
            attempts=excluded.attempts,next_at=excluded.next_at,state=excluded.state,reason=excluded.reason""",
            (*identity,attempts,next_at,state,reason))

    attempt=historical_native.predecessor(prior)
    if (not attempt or {k:v for k,v in old_case.items() if k!='inventoryId'}!=
            {k:v for k,v in case.items() if k!='inventoryId'}):
        with db:
            save('held','proposal_historical_legacy_scope_unverified')
        return 'proposal_historical_legacy_scope_unverified'
    refs,reason=selection(db,row,case)
    if reason or protocol.proposal_key(case,refs,legacy_historical=True)!=prior['key']:
        reason=reason or 'proposal_historical_legacy_evidence_changed'
        with db:
            save('held',reason)
        return reason
    attempts+=1
    next_at=now+min(3600,max(60,interval)*2**(attempts-1))
    with db:
        save('retrying',next_at=next_at)
    try:
        receipt=broker.propose(case,refs,retry_of=attempt)
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        reason=error.reason if isinstance(error,FeedError) else 'proposal_historical_receipt_invalid'
        if (deadline:=transport_deferral(error,now,interval)) is not None:
            with db:
                attempts-=1
                save('retrying',reason,max(now+interval,deadline))
            return reason
        delay=next_at if isinstance(error,FeedError) and error.status in marked_delivery.TRANSIENT else None
    else:
        expected={'previousJobKey':prior['key'],'previousAttemptId':attempt,
                  'previousReceiptSha256':protocol.digest(prior)}
        if (deadline:=protocol.deferred_until(receipt,now)) is not None and receipt.get('historicalUpgrade')==expected:
            with db:
                attempts-=1
                save('retrying',receipt['reason'],max(now+interval,deadline))
            return protocol.DEFERRED
        if (receipt.get('key')==protocol.proposal_key(case,refs) and
                receipt.get('historicalStrategy')==historical_native.CONTRACT and receipt.get('historicalUpgrade')==expected
                and receipt.get('status') not in ('evidence_changed_before_replay',protocol.DEFERRED)):
            with db:
                result=receipt['key']
                db.execute('INSERT OR IGNORE INTO proposal_results VALUES(?,?,?,?)',
                           (result,row['key'],now,packed({**receipt,'case':case})))
                db.execute("""UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=? AND result_key IS ?""",
                           (result,receipt['status'],row['key'],row['result_key']))
                save('upgraded')
            return receipt['status']
        reason=receipt.get('status') if receipt.get('status')=='numbered_visual_original_or_scope_unavailable' else (
            'proposal_historical_legacy_receipt_unverified')
        delay=next_at if reason=='numbered_visual_original_or_scope_unavailable' else None
    retry=delay is not None and attempts<historical_native.MAX_UPGRADE_CHECKS
    with db:
        save('retrying' if retry else 'held',reason,delay if retry else None)
    return reason


def physical_upgrade_one(db,broker,now,interval,*,retain_marked=False,scope_window=None):
    qualified=qualification_scope.selector(scope_window)
    row=db.execute("""SELECT p.*,s.inventory AS active_inventory,c.complete_snapshot,a.case_json AS current_case,
        r.key AS previous_key,r.record,x.attempts AS rechecks
        FROM proposal_targets p JOIN sections s USING(source,edition,section)
        JOIN capture_scans c USING(source,edition,section)
        JOIN proposal_admission a ON a.target_key=p.key AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
        JOIN proposal_results r ON r.key=p.result_key
        LEFT JOIN proposal_source_rechecks x ON x.result_key=r.key AND x.policy=?
        WHERE json_extract(r.record,'$.status') IN ('website_assessment_invalid_reading','website_assessment_incomplete_citations')
          AND json_type(r.record,'$.physicalStrategy') IS NULL
          AND json_extract(r.record,'$.case.field')=?
          AND s.status='active' AND c.inventory=s.inventory AND s.last_complete IS NOT NULL
          AND a.state IN ('eligible','completed')
          AND (x.state IS NULL AND p.next_at<=? OR x.state='retrying' AND x.attempts<? AND x.next_at<=?)
          AND """+qualification_scope.SQL_MATCH+"""
        ORDER BY p.first_seen,p.key LIMIT 1""",(physical_rock.STRATEGY,physical_rock.FIELD,now,
                                              physical_rock.MAX_UPGRADE_CHECKS,now,qualified,qualified)).fetchone()
    if not row:
        return None
    prior=json.loads(row['record'])
    old_case=prior.pop('case')
    case=json.loads(row['current_case'])
    identity=(row['previous_key'],physical_rock.STRATEGY,row['key'])
    attempts=row['rechecks'] or 0

    def save(state,reason=None,next_at=None):
        db.execute("""INSERT INTO proposal_source_rechecks(result_key,policy,target_key,attempts,next_at,state,reason)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(result_key,policy) DO UPDATE SET
            attempts=excluded.attempts,next_at=excluded.next_at,state=excluded.state,reason=excluded.reason""",
            (*identity,attempts,next_at,state,reason))

    attempt=physical_rock.predecessor(prior)
    if not attempt or {k:v for k,v in old_case.items() if k!='inventoryId'}!={k:v for k,v in case.items() if k!='inventoryId'}:
        with db:
            save('held','proposal_physical_upgrade_scope_unavailable')
        return 'proposal_physical_upgrade_scope_unavailable'
    refs,reason=selection(db,row,case)
    if reason or protocol.proposal_key(case,refs,legacy_physical=True)!=prior['key']:
        reason=reason or 'proposal_physical_upgrade_evidence_changed'
        with db:
            save('held',reason)
        return reason

    attempts+=1
    next_at=now+min(3600,max(60,interval)*2**(attempts-1))
    with db:
        save('retrying',next_at=next_at)
    try:
        receipt=broker.propose(case,refs,physical_upgrade_of=attempt)
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        reason = error.reason if isinstance(error,FeedError) else 'proposal_physical_upgrade_receipt_invalid'
        if (deadline:=transport_deferral(error,now,interval)) is not None:
            with db:
                attempts-=1
                save('retrying',reason,max(now+interval,deadline))
            return reason
        retry = isinstance(error,FeedError) and error.status in marked_delivery.TRANSIENT and attempts<physical_rock.MAX_UPGRADE_CHECKS
        with db:
            save('retrying' if retry else 'held',reason,next_at if retry else None)
        return reason

    linkage={'previousJobKey':prior['key'],'previousAttemptId':attempt,'previousReceiptSha256':protocol.digest(prior)}
    if (receipt.get('physicalStrategy')!=physical_rock.STRATEGY or receipt.get('physicalUpgrade')!=linkage or
            receipt.get('key')!=protocol.proposal_key(case,refs)):
        with db:
            save('held','proposal_physical_upgrade_receipt_unverified')
        return 'proposal_physical_upgrade_receipt_unverified'
    if receipt['status']==protocol.DEFERRED:
        deadline = protocol.deferred_until(receipt,now)
        if deadline is None or receipt.get('captureSnapshot')!=row['complete_snapshot']:
            with db:
                save('held','proposal_physical_upgrade_receipt_unverified')
            return 'proposal_physical_upgrade_receipt_unverified'
        attempt_key=protocol.digest([receipt['key'],protocol.DEFERRED,deadline,receipt['reason']])
        with db:
            db.execute('INSERT OR IGNORE INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                       (attempt_key,row['key'],now,packed({**receipt,'case':case})))
            attempts-=1
            save('retrying',receipt['reason'],max(now+interval,deadline))
        return protocol.DEFERRED
    if receipt['status']=='evidence_changed_before_replay':
        with db:
            save('held','proposal_physical_upgrade_evidence_changed')
        return 'proposal_physical_upgrade_evidence_changed'
    signed = receipt.get('markedOffer')
    receipt = {key:value for key,value in receipt.items() if key!='markedOffer'}
    with db:
        if retain_marked and signed:
            marked_delivery.retain(db,signed,case,receipt,now)
        db.execute('INSERT OR IGNORE INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                   (receipt['key'],row['key'],now,packed({**receipt,'case':case})))
        db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=? AND result_key=?',
                   (receipt['key'],receipt['status'],row['key'],row['previous_key']))
        save('complete',receipt['status'])
    return receipt['status']


def transport_deferral(error,now,interval):
    if not isinstance(error,FeedError):
        return None
    if error.status==429 and error.reason==protocol.BUDGET_REASON:
        return protocol.budget_reset(now)
    if error.status==429 and error.reason in ('proposal_qualification_attempt_cap_exhausted','proposal_qualification_window_expired','proposal_qualification_canary_cap_exhausted'):
        return now+max(3600,interval)
    if error.status==503 and error.reason in ('proposal_grade_conflict_strategy_uncommissioned','proposal_anonymous_face_strategy_uncommissioned',
                                          'proposal_related_surface_strategy_uncommissioned',
                                              'proposal_qualification_commissioned_routes_changed','proposal_qualification_route_cooldown'):
        # The broker refused before begin_job/native reservation. Preserve
        # its first age and run budget until ordinary field commissioning.
        return now+max(900,interval)
    if (error.status,error.reason) in ((429,'proposal_broker_busy'),(503,'proposal_broker_paused')):
        return now+max(60,interval)
    return None


def retained_cliff_offer(db,broker,now,scope_window=None):
    qualified=qualification_scope.selector(scope_window)
    policy = marked_delivery.CLIFF_CONTRACT
    target = db.execute('''SELECT p.*,s.inventory AS active_inventory,c.complete_snapshot,r.record,r.key AS attempt_key
         FROM proposal_targets p JOIN sections s USING(source,edition,section)
         JOIN capture_scans c USING(source,edition,section) JOIN proposal_results r ON r.key=p.result_key
         WHERE s.status='active' AND c.inventory=s.inventory AND s.last_complete IS NOT NULL
         AND json_extract(r.record,'$.case.field')=? AND json_extract(r.record,'$.physicalStrategy')=?
         AND json_extract(r.record,'$.checks.photographedSurfaceReading')='rock_surface_along_trace'
         AND json_extract(r.record,'$.provider.startedAt')>? AND r.observed_at<=?
         AND NOT EXISTS(SELECT 1 FROM marked_offers m WHERE json_extract(m.body,'$.offer.jobKey')=r.key)
         AND NOT EXISTS(SELECT 1 FROM proposal_source_rechecks x WHERE x.result_key=r.key AND x.policy=?
                     AND (x.state='complete' OR x.attempts>=3 OR x.next_at>?)) AND '''+qualification_scope.SQL_MATCH+''' ORDER BY r.observed_at,r.key LIMIT 1''',
         (physical_rock.FIELD,physical_rock.STRATEGY,now-86_400,now,policy,now,qualified,qualified)).fetchone()
    if not target:
        return None
    recorded = json.loads(target['record'])
    case = recorded.pop('case')
    refs,reason = selection(db,target,case)
    status = 'retrying'
    result = None
    if not reason:
        try:
            result = broker.propose(case,refs,recheck_of=recorded['provider']['attemptId'])
        except FeedError as error:
            reason = error.reason
    with db:
        if result and result.get('markedOffer') and {k:v for k,v in result.items() if k!='markedOffer'}==recorded:
            marked_delivery.retain(db,result['markedOffer'],case,recorded,now)
            status = 'complete'
            reason = 'retained_cliff_offer_attested'
        else:
            reason = reason or 'retained_cliff_offer_not_commissioned'
        db.execute('''INSERT INTO proposal_source_rechecks(result_key,policy,target_key,attempts,next_at,state,reason)
            VALUES(?,?,?,1,?,?,?) ON CONFLICT(result_key,policy) DO UPDATE SET attempts=attempts+1,
            next_at=excluded.next_at,state=excluded.state,reason=excluded.reason''',
                   (target['attempt_key'],policy,target['key'],now+300,status,reason))
    return reason


def anonymous_face_recheck_one(db,broker,now,interval,scope_window=None):
    qualified=qualification_scope.selector(scope_window)
    """One current retained anonymous-face attempt; no fresh native operation."""
    policy=anonymous_face_optical.POLICY
    row=db.execute("""SELECT p.*,a.case_json AS current_case,s.inventory AS active_inventory,c.complete_snapshot,
        r.record,r.key AS previous_key,x.attempts AS rechecks
        FROM proposal_results r JOIN proposal_targets p ON p.key=r.target_key AND p.result_key=r.key
        JOIN sections s USING(source,edition,section) JOIN capture_scans c USING(source,edition,section)
        JOIN proposal_admission a ON a.target_key=p.key AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
        LEFT JOIN proposal_source_rechecks x ON x.result_key=r.key AND x.policy=?
        WHERE json_extract(r.record,'$.case.field')=? AND json_extract(r.record,'$.status')='website_assessment_observed'
          AND json_extract(r.record,'$.checks.opticalValidation')='not_performed'
          AND json_extract(r.record,'$.output.decision')='propose'
          AND json_type(r.record,'$.anonymousFaceOpticalRecheck') IS NULL
          AND s.status='active' AND c.inventory=s.inventory AND s.last_complete IS NOT NULL
          AND a.state IN ('eligible','completed')
          AND (x.state IS NULL OR x.state='retrying' AND x.attempts<? AND x.next_at<=?)
          AND """+qualification_scope.SQL_MATCH+"""
        ORDER BY p.first_seen,p.key LIMIT 1""",(policy,anonymous_face.FIELD,anonymous_face_optical.MAX_RECHECKS,now,qualified,qualified)).fetchone()
    if not row:return None
    prior=json.loads(row['record']);old_case=prior.pop('case');case=json.loads(row['current_case'])
    identity=(row['previous_key'],policy,row['key']);attempts=row['rechecks'] or 0
    def save(state,reason=None,next_at=None):
        db.execute("""INSERT INTO proposal_source_rechecks(result_key,policy,target_key,attempts,next_at,state,reason)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(result_key,policy) DO UPDATE SET attempts=excluded.attempts,
            next_at=excluded.next_at,state=excluded.state,reason=excluded.reason""",(*identity,attempts,next_at,state,reason))
    attempt=(prior.get('provider') or {}).get('attemptId')
    if (old_case!=case or case['inventoryId']!=row['active_inventory'] or not attempt or
            prior.get('anonymousFaceStrategy')!=anonymous_face.STRATEGY):
        with db:save('held','anonymous_face_retained_scope_changed')
        return 'anonymous_face_retained_scope_changed'
    refs,reason=selection(db,row,case)
    if reason or protocol.proposal_key(case,refs)!=prior['key']:
        with db:save('held',reason or 'anonymous_face_retained_evidence_changed')
        return reason or 'anonymous_face_retained_evidence_changed'
    attempts+=1;next_at=now+min(600,max(60,interval)*2**(attempts-1))
    with db:save('retrying',next_at=next_at)
    try:
        receipt=broker.propose(case,refs,recheck_of=attempt)
        reading=anonymous_face_optical.retained_review(receipt,prior)
    except (FeedError,KeyError,TypeError,ValueError,AttributeError) as exc:
        reason=exc.reason if isinstance(exc,FeedError) else 'anonymous_face_retained_receipt_invalid'
        retry=isinstance(exc,FeedError) and exc.status in marked_delivery.TRANSIENT and attempts<anonymous_face_optical.MAX_RECHECKS
        with db:save('retrying' if retry else 'held',reason,next_at if retry else None)
        return reason
    if not reading:
        with db:save('held','anonymous_face_retained_optical_review_unverified')
        return 'anonymous_face_retained_optical_review_unverified'
    key=protocol.digest([row['previous_key'],policy])
    with db:
        db.execute('INSERT OR IGNORE INTO proposal_results VALUES(?,?,?,?)',(key,row['key'],now,packed({**receipt,'case':case})))
        db.execute("UPDATE proposal_targets SET result_key=? WHERE key=? AND result_key=?",(key,row['key'],row['previous_key']))
        save('complete',reading['status'])
    return 'anonymous_face_retained_optical_rechecked'


def run_one(db,broker,now,interval,*,retain_marked=False,fields=None,scope_window=None):
    if (not fields or 'pdfDescription' in fields) and recheck_one(db,broker,now,interval,retain_marked,scope_window):
        return 'retained_attempt_rechecked'
    if not fields or anonymous_face.FIELD in fields:
        if retained_face:=anonymous_face_recheck_one(db,broker,now,interval,scope_window):
            return retained_face
    if not fields or set(fields)&set(historical_protocol.FIELDS):
        if result:=historical_upgrade_one(db,broker,now,interval,scope_window):
            return result
    physical_upgrade=physical_upgrade_one(db,broker,now,interval,retain_marked=retain_marked,scope_window=scope_window) if not fields or physical_rock.FIELD in fields else None
    if physical_upgrade and physical_upgrade!='proposal_physical_strategy_uncommissioned':
        return physical_upgrade
    if retain_marked and (not fields or physical_rock.FIELD in fields) and (attested:=retained_cliff_offer(db,broker,now,scope_window)):
        return attested
    row = fair_target(db,now,fields,scope_window)
    if not row:
        return physical_upgrade
    case = json.loads(row['case_json'])
    refs, reason = selection(db,row,case)
    if reason:
        unavailable(db,row,reason)
        return reason
    with db:
        db.execute('DELETE FROM proposal_waiting WHERE target_key=?',(row['key'],))
        db.execute('UPDATE proposal_targets SET last_attempt=?,next_at=?,runs=runs+1,evidence_state=NULL WHERE key=?',
                   (now,now+max(60,interval),row['key']))

    def attempted_hold(receipt=None):
        db.execute('UPDATE holds SET last_attempt=?,next_eligible=? WHERE key=?',
                   (now,now+max(60,interval),row['key']))
        if case['field']==anonymous_face.FIELD and receipt and (receipt.get('provider') or receipt.get('attempts')):
            # Mentioning neighbours in the shared roster is not an
            # independent model reading or disposition of their holds.
            db.execute("""UPDATE holds SET last_attempt=?,next_eligible=? WHERE state='open' AND key IN (
                SELECT hold_key FROM anonymous_face_members WHERE target_key=? AND representative=1
                AND inventory=? AND capture_snapshot=?)""",
                (now,now+max(60,interval),row['key'],case['inventoryId'],row['complete_snapshot']))

    def defer(receipt,deadline):
        recorded={**receipt,'case':case}
        attempt_key=protocol.digest([receipt['key'],protocol.DEFERRED,deadline,receipt['reason']])
        db.execute('INSERT OR IGNORE INTO proposal_results VALUES(?,?,?,?)',
                   (attempt_key,row['key'],now,packed(recorded)))
        db.execute("""UPDATE proposal_targets SET runs=?,last_attempt=?,evidence_state=?,next_at=? WHERE key=?""",
                   (row['runs'],row['last_attempt'],protocol.DEFERRED,max(now+interval,deadline),row['key']))
    previous = db.execute("""SELECT record FROM proposal_results
        WHERE target_key=? ORDER BY rowid DESC LIMIT 1""",(row['key'],)).fetchone()
    last = json.loads(previous['record']) if previous else {}
    retry = ((last.get('provider') or {}).get('attemptId') if last.get('status')=='provider_structured_output_invalid'
             and last.get('checks',{}).get('retryable',True) and last['key']==protocol.proposal_key(case,refs) else None)
    try:
        receipt = broker.propose(case,refs,retry_of=retry) if retry else broker.propose(case,refs)
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        reason = error.reason if isinstance(error,FeedError) else 'proposal_receipt_invalid'
        with db:
            if (deadline:=transport_deferral(error,now,interval)) is not None:
                defer({'key':protocol.proposal_key(case,refs),'status':protocol.DEFERRED,'reason':reason,
                       'nextEligibleAt':deadline,'provider':None,'attempts':[]},deadline)
            elif isinstance(error,FeedError) and (error.status,error.reason)==(409,protocol.UNCONFIRMED):
                # The durable broker already fenced this key. Keep the refusal
                # separate from any provider record and stop polling the job.
                key = protocol.proposal_key(case,refs)
                result_key = protocol.digest([key,protocol.UNCONFIRMED])
                record = {'key':key,'status':protocol.UNCONFIRMED,'case':case,
                          'requestedEvidenceIds':[ref['evidenceId'] for ref in refs]}
                db.execute('INSERT OR IGNORE INTO proposal_results VALUES(?,?,?,?)',
                           (result_key,row['key'],now,packed(record)))
                db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                           (result_key,reason,row['key']))
                if row['kind']=='held':
                    attempted_hold()
            else:
                db.execute('UPDATE proposal_targets SET evidence_state=? WHERE key=?',(reason,row['key']))
                if row['kind']=='held' and case['field']!='physicalRock':
                    attempted_hold()
        return reason
    if receipt['status']==protocol.DEFERRED:
        with db:
            deadline=protocol.deferred_until(receipt,now)
            if deadline is None:
                reason='proposal_deferral_receipt_invalid'
                db.execute('UPDATE proposal_targets SET evidence_state=? WHERE key=?',(reason,row['key']))
                return reason
            defer(receipt,deadline)
        return protocol.DEFERRED
    failures=admission.unread_evidence(receipt)
    if (case['field']=='physicalRock' and receipt['status']=='physical_rock_evidence_not_current' and
            not receipt.get('provider') and not receipt.get('attempts')):
        with db:
            db.execute('UPDATE proposal_targets SET runs=?,last_attempt=?,evidence_state=? WHERE key=?',
                       (row['runs'],row['last_attempt'],receipt['status'],row['key']))
        return receipt['status']
    if (case['field']=='photoMembership' and receipt['status']=='visual_membership_original_unavailable'
            and not receipt.get('provider') and not receipt.get('attempts') and not failures):
        # The broker reopened the scoped frame before inference. A failed
        # evidence read is not a native attempt, even if it recovers on replay.
        with db:
            db.execute('UPDATE proposal_targets SET runs=?,last_attempt=?,evidence_state=? WHERE key=?',
                       (row['runs'],row['last_attempt'],receipt['status'],row['key']))
        return receipt['status']
    signed=receipt.get('markedOffer')
    receipt={key:value for key,value in receipt.items() if key!='markedOffer'}
    recorded = {**receipt,'case':case}
    malformed = receipt['status']=='provider_structured_output_invalid'
    attempt = (receipt.get('provider') or {}).get('attemptId')
    attempt_key=receipt['key']
    if failures:
        recorded['readScope']={'inventoryId':case['inventoryId'],'captureSnapshot':row['complete_snapshot']}
        attempt_key=protocol.digest([receipt['key'],'unpaid-evidence-read-v1',recorded['readScope']])
    elif malformed:
        attempt_key=protocol.digest([receipt['key'],attempt])
    else:
        retained=db.execute('SELECT record FROM proposal_results WHERE key=?',(attempt_key,)).fetchone()
        if retained and json.loads(retained['record'])!=recorded:
            attempt_key=protocol.digest([receipt['key'],attempt,receipt['status']])
    due = (malformed and row['runs']<2 and receipt.get('checks',{}).get('retryable') is True and attempt
           and retry!=attempt)
    with db:
        if row['kind']=='held' and (case['field']!='physicalRock' or receipt.get('provider') or receipt.get('attempts')):
            attempted_hold(receipt)
        if retain_marked and signed:
            marked_delivery.retain(db,signed,case,receipt,now)
        db.execute('INSERT OR IGNORE INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                   (attempt_key,row['key'],int(time.time()),packed(recorded)))
        condition=admission.unread_reason(receipt,failures) if failures else receipt['status']
        if pdf_recheck.verified_derivation(receipt):
            condition='source_literal_derived'
        db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                   (None if due else attempt_key,condition,row['key']))
        if failures:
            db.execute("""UPDATE proposal_admission SET state='held_without_evidence',reason=?
                WHERE target_key=? AND inventory=? AND capture_snapshot=? AND state='eligible'""",
                (condition,row['key'],case['inventoryId'],row['complete_snapshot']))
    return condition


def export(db,after,limit,admission_after=0,marked_after=0,findings_after=0):
    now = int(time.time())
    conditions = db.execute("""SELECT code,count(*) AS count FROM (
      SELECT coalesce(evidence_state,'awaiting_evidence_or_attempt') AS code FROM proposal_targets
      ) GROUP BY code ORDER BY code""")
    window = db.execute("""SELECT rowid,record FROM proposal_results WHERE rowid>? ORDER BY rowid LIMIT ?""",
                        (after,limit)).fetchall()
    coverage = [dict(row) for row in db.execute("""SELECT i.kind,
           json_extract(i.item,'$.status') AS status,json_extract(i.item,'$.originalStatus') AS original_status,count(*) AS count
        FROM capture_items i JOIN capture_scans c USING(source,edition,section)
        WHERE i.inventory=c.inventory AND i.snapshot=c.complete_snapshot GROUP BY i.kind,status,original_status
        ORDER BY i.kind,status,original_status""")]
    accounting = [dict(row) for row in db.execute("""SELECT i.kind,
           json_extract(a.value,'$.field') AS field,json_extract(a.value,'$.status') AS status,
           json_extract(a.value,'$.reason') AS reason,count(*) AS count
        FROM capture_items i JOIN capture_scans c USING(source,edition,section)
        JOIN json_each(i.item,'$.accounting') a
        WHERE i.inventory=c.inventory AND i.snapshot=c.complete_snapshot GROUP BY i.kind,field,status,reason
        ORDER BY i.kind,field,status,reason""")]
    rechecks=[]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='proposal_source_rechecks'").fetchone():
        rechecks=[{'originalResultKey':row['result_key'],'policy':row['policy'],'targetKey':row['target_key'],
                   'attempts':row['attempts'],'state':row['state'],'reason':row['reason'],'nextAt':row['next_at']}
                  for row in db.execute('SELECT * FROM proposal_source_rechecks ORDER BY rowid DESC LIMIT ?',(limit,))]
    faces=[]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='anonymous_face_members'").fetchone():
        faces=[dict(r) for r in db.execute("""SELECT m.scope_key,m.target_key,m.subject_id,m.representative,
                    m.hold_key,m.first_seen,t.evidence_state,t.result_key,
                    (s.status='active' AND m.inventory=s.inventory AND m.capture_snapshot=c.complete_snapshot) AS current
             FROM anonymous_face_members m JOIN sections s USING(source,edition,section)
             LEFT JOIN capture_scans c USING(source,edition,section)
             LEFT JOIN proposal_targets t ON t.key=m.target_key ORDER BY m.first_seen,m.target_key,m.subject_id LIMIT ?""",(limit,))]
    return {'contract':protocol.CONTRACT,'anonymousFaceReviewMembers':faces,'feedDiagnostics':feed_diagnostics(db,limit),
            'targetStates':[dict(r) for r in conditions],'captureCoverage':coverage,
            **marked_delivery.export(db,now,limit,marked_after),
            'independentReview':review.export(db,findings_after,limit),
            'providerLivenessAlarm':proposal_liveness.alarm(db,now,3600,limit),
            'captureAccounting':accounting,**export_admission(db,admission_after,limit),
            'sourceRechecks':rechecks,
            'records':[json.loads(r['record']) for r in window],
            'nextAfter':window[-1]['rowid'] if window else after}


def export_admission(db,after,limit):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='proposal_admission'").fetchone():
        return {}
    now=int(time.time())
    window=db.execute("""SELECT a.rowid,a.*,t.result_key AS prior_result,
                 t.last_attempt AS native_attempt,p.result_key AS own_result,p.evidence_state,p.runs,p.next_at,
                 (s.status='active' AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot) AS current
          FROM proposal_admission a JOIN sections s USING(source,edition,section)
          LEFT JOIN capture_scans c USING(source,edition,section)
          LEFT JOIN proposal_targets t ON t.key=a.reference_key LEFT JOIN proposal_targets p ON p.key=a.target_key
          WHERE a.rowid>? ORDER BY a.rowid LIMIT ?""",(after,limit)).fetchall()
    counts={r['state']:r['n'] for r in db.execute("""SELECT state,count(*) AS n FROM (
          SELECT CASE WHEN a.state='eligible' AND p.result_key IS NOT NULL THEN 'completed'
                      WHEN a.state='eligible' AND p.evidence_state=? AND p.next_at>? THEN 'deferred'
                      WHEN a.state='eligible' AND p.runs>=3 THEN 'attempt_budget_exhausted'
                      WHEN a.state='eligible' AND (w.target_key IS NOT NULL OR p.evidence_state LIKE 'visual_membership_original%')
                           THEN 'held_without_evidence'
                      ELSE a.state END AS state
          FROM proposal_admission a JOIN sections s USING(source,edition,section)
          JOIN capture_scans c USING(source,edition,section)
          LEFT JOIN proposal_targets p ON p.key=a.target_key
          LEFT JOIN proposal_waiting w ON w.target_key=a.target_key AND w.inventory=s.inventory
                                        AND w.capture_snapshot IS c.complete_snapshot
          WHERE s.status='active' AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
        ) GROUP BY state""",(protocol.DEFERRED,now))}
    holds=db.execute("""SELECT count(*) FROM proposal_waiting w JOIN proposal_targets p ON p.key=w.target_key
       JOIN sections s USING(source,edition,section) LEFT JOIN capture_scans c USING(source,edition,section)
       LEFT JOIN holds h ON h.key=w.target_key WHERE s.status='active' AND w.inventory=s.inventory
          AND w.capture_snapshot IS c.complete_snapshot AND w.hold_snapshot IS h.seen_snapshot
          AND json_extract(p.case_json,'$.sourceLocation.captureItemKey') IS NULL""").fetchone()[0]
    normal_jobs=db.execute("""SELECT count(*) FROM proposal_targets p JOIN sections s USING(source,edition,section)
       LEFT JOIN capture_scans c USING(source,edition,section) LEFT JOIN holds h ON h.key=p.key
       WHERE p.result_key IS NULL AND p.runs<3 AND s.status='active' AND h.state='open'
         AND (p.evidence_state IS NOT ? OR p.next_at<=?)
         AND c.complete_snapshot IS NOT NULL AND c.inventory=s.inventory AND s.inventory=json_extract(p.case_json,'$.inventoryId')
         AND json_extract(p.case_json,'$.sourceLocation.captureItemKey') IS NULL AND NOT EXISTS(
           SELECT 1 FROM proposal_waiting w WHERE w.target_key=p.key AND w.inventory=s.inventory
             AND w.capture_snapshot IS c.complete_snapshot AND w.hold_snapshot IS h.seen_snapshot)""",
       (protocol.DEFERRED,now)).fetchone()[0]
    prior_references=db.execute("""SELECT count(*) FROM proposal_admission a JOIN sections s USING(source,edition,section)
       JOIN capture_scans c USING(source,edition,section)
       JOIN proposal_targets p ON p.key=a.reference_key
       JOIN proposal_results r ON r.key=p.result_key
       WHERE s.status='active' AND a.inventory=s.inventory AND a.capture_snapshot=c.complete_snapshot
         AND a.state IN ('prior_observation','identical_observation')
         AND json_extract(r.record,'$.provider.attemptId') IS NOT NULL""").fetchone()[0]
    return {'proposalAdmission':{'eligibleModelJobs':counts.get('eligible',0)+normal_jobs,
            'heldWithoutEvidence':counts.get('held_without_evidence',0)+holds,
            'identicalObservationReferences':counts.get('identical_observation',0)+counts.get('prior_observation',0),
            'referencesWithPriorNativeResult':prior_references,
            'byState':counts,'placements':[{'key':r['key'],'case':json.loads(r['case_json']),'firstSeen':r['first_seen'],
                'ageSeconds':max(0,now-r['first_seen']),'state':r['state'],'reason':r['reason'],'sourceReason':r['source_reason'],
                'current':bool(r['current']),
                'resultKey':r['own_result'],'referenceTargetKey':r['reference_key'],'referenceResultKey':r['prior_result'],
                'nextEligibleAt':r['next_at'] if r['evidence_state']==protocol.DEFERRED else None,
                'lastReferencedAttemptAt':r['native_attempt'],'currentEvidenceState':r['evidence_state']} for r in window],
            'nextAfter':window[-1]['rowid'] if window else after}}


def turn_schedule(db,now,interval,fields=None,window=None,*,native_result=None,source_result=None,broker_status=None,native_enabled=True):
    key=protocol.digest(window) if window else 'ordinary'
    prior=db.execute('SELECT body FROM proposal_turn_schedule WHERE key=?',(key,)).fetchone()
    previous=json.loads(prior[0]) if prior else {}
    future=fair_target(db,2**62,fields,window,earliest=True) if native_enabled and (not window or qualification_scope.native_fields(window)) else None
    target_at=future['next_at'] if future else None
    incomplete=db.execute("""SELECT count(*) FROM sections s LEFT JOIN capture_scans c USING(source,edition,section)
        WHERE s.status='active' AND (c.inventory IS NOT s.inventory OR c.complete_snapshot IS NULL OR c.cursor<>0)""").fetchone()[0]
    discovery_pending=db.execute("SELECT count(*) FROM discovery WHERE status='active' AND (last_scan=0 OR cursor<>0)").fetchone()[0]
    output_pending=db.execute("""SELECT count(*) FROM sections s LEFT JOIN review_item_scans i USING(source,edition,section)
        WHERE s.status='active' AND (i.inventory IS NOT s.inventory OR s.last_complete IS NULL OR s.cursor<>0 OR s.error IS NOT NULL)""").fetchone()[0]
    review_pending=db.execute("""SELECT count(*) FROM sections s JOIN capture_scans c USING(source,edition,section)
        JOIN review_item_scans i USING(source,edition,section) LEFT JOIN review_plans r USING(source,edition,section)
        WHERE s.status='active' AND (s.inventory=c.inventory AND s.inventory=i.inventory AND c.complete_snapshot IS NOT NULL)
          AND (r.inventory IS NOT s.inventory OR r.capture_snapshot IS NOT c.complete_snapshot OR r.output_snapshot IS NOT i.snapshot
               OR r.policy IS NOT ? OR json_type(r.summary,'$.fieldComparisons') IS NULL)""",(review.POLICY,)).fetchone()[0]
    retry=db.execute("""SELECT min(x.next_at) FROM proposal_source_rechecks x JOIN proposal_targets p ON p.key=x.target_key
        JOIN sections s USING(source,edition,section) WHERE x.state='retrying' AND x.next_at IS NOT NULL
        AND s.status='active' AND json_extract(p.case_json,'$.inventoryId')=s.inventory AND """+qualification_scope.SQL_MATCH,
        (qualification_scope.selector(window),qualification_scope.selector(window))).fetchone()[0]
    if not native_enabled:retry=None
    pending_marked=db.execute('SELECT min(next_at) FROM marked_delivery_checks WHERE next_at IS NOT NULL').fetchone()[0]
    blocked=(broker_status or {}).get('nativeBlocked')
    progressed=bool(native_result and native_result not in ('proposal_qualification_window_status_unavailable',))
    ready=target_at is not None and target_at<=now
    # Read-only/source discovery cannot be permanently suspended. A quiet
    # window revisits periodically, while real future targets wake precisely.
    delay=interval if incomplete or discovery_pending or output_pending or review_pending or ready or progressed else max(60,interval)
    poll=previous.get('nextSourcePollAt')
    if not isinstance(poll,int) or poll<=now or poll>now+delay:poll=now+delay
    deadlines=[poll,*[when for when in (target_at,retry,pending_marked,(broker_status or {}).get('nextBudgetAt'))
                      if isinstance(when,int) and when>now]]
    when=min(deadlines)
    state='source_scan_pending' if incomplete or discovery_pending or output_pending or review_pending else 'target_ready' if ready else 'awaiting_next_event'
    if window and not qualification_scope.native_fields(window):state='read_only_no_commissioned_routes'
    value={'contract':'rockingest.guide-proposal-schedule.v1','windowSha256':None if window is None else key,
           'state':state,'currentTargetDue':ready,'incompleteCaptureSections':incomplete,'unscannedDiscoveryScopes':discovery_pending,
           'incompleteOutputSections':output_pending,'incompleteReviewSections':review_pending,'nextTargetAt':target_at,
           'nextRetainedRecheckAt':retry,'nextMarkedCheckAt':pending_marked,'nextSourcePollAt':poll,
           'nextInterestingAt':when,'nativeBlocked':blocked,'nativeAttempts':(broker_status or {}).get('attempts'),
           'nativeCanaries':(broker_status or {}).get('canaries'),'lastNativeDisposition':native_result,
           'lastSourceDisposition':source_result}
    with db:
        db.execute("INSERT INTO proposal_turn_schedule VALUES(?,?) ON CONFLICT(key) DO UPDATE SET body=excluded.body WHERE body<>excluded.body",(key,packed(value)))
    return value


def read_schedule(db,window=None):
    key=protocol.digest(window) if window else 'ordinary'
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='proposal_turn_schedule'").fetchone():return None
    row=db.execute('SELECT body FROM proposal_turn_schedule WHERE key=?',(key,)).fetchone()
    return json.loads(row[0]) if row else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',required=True,type=Path)
    parser.add_argument('--control',type=Path,help='Operator-provisioned pause directory')
    parser.add_argument('--feed-origin')
    parser.add_argument('--feed-token-file',type=Path)
    parser.add_argument('--feed-timeout-seconds',type=bounded(1,MAX_FEED_TIMEOUT),default=DEFAULT_FEED_TIMEOUT)
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file',type=Path)
    parser.add_argument('--marked-delivery-origin',default=os.environ.get('GUIDE_MARKED_DELIVERY_ORIGIN') or None)
    parser.add_argument('--marked-delivery-token-file',type=Path,
                        default=os.environ.get('GUIDE_MARKED_DELIVERY_TOKEN_FILE') or None)
    parser.add_argument('--poll-seconds',type=bounded(10,3600),default=30)
    parser.add_argument('--seed',default='guide-quality-sample-v1')
    parser.add_argument('--samples-per-section',type=bounded(0,8),default=2)
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--until-idle-seconds',type=bounded(30,3600),help='Supervised finite watch; park when due work is settled, not when all holds are resolved')
    parser.add_argument('--export',action='store_true')
    parser.add_argument('--schedule',action='store_true',help='Read the durable next-interesting-event report without HTTP or writes')
    parser.add_argument('--review-only',action='store_true',help='Compare scoped coverage and output without a provider')
    parser.add_argument('--plan-only',action='store_true',help='Perform ordinary evidence admission planning without a provider or owner delivery')
    parser.add_argument('--qualification-window-file',type=Path,help='Reviewed immutable finite source/edition/original/field/route roster (no credentials)')
    parser.add_argument('--native-field',choices=sorted(protocol.FIELDS),action='append',help='Optional global finite native profile selection; ordinary holds/accounting remain unfiltered')
    parser.add_argument('--retain-marked-offers',action='store_true',help='Retain sealed broker offers locally, never send without a distinct delivery origin/token')
    parser.add_argument('--after',type=bounded(0,2**31-1),default=0)
    parser.add_argument('--limit',type=bounded(1,100),default=30)
    parser.add_argument('--admission-after',type=bounded(0,2**31-1),default=0)
    parser.add_argument('--marked-after',type=bounded(0,2**31-1),default=0)
    parser.add_argument('--findings-after',type=bounded(0,2**31-1),default=0)
    args = parser.parse_args()
    if args.once and args.until_idle_seconds:parser.error('qualification_watch_conflicting_modes')
    window=None
    if args.qualification_window_file:
        with args.qualification_window_file.open('rb') as stream:raw=stream.read(65_537)
        if len(raw)>65_536:parser.error('qualification_window_too_large')
        try:
            window=qualification_scope.validate(json.loads(raw))
            if window is None:raise ValueError("missing_window")
        except (ValueError,TypeError,KeyError):parser.error('qualification_window_invalid')
        allowed=qualification_scope.native_fields(window)
        if args.native_field and not set(args.native_field)<=set(allowed):parser.error('qualification_window_field_override')
        if not allowed:args.plan_only=True
        elif not args.native_field:args.native_field=allowed
    if args.export or args.schedule:
        with closing(sqlite3.connect(args.state.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory = sqlite3.Row
            print(packed(read_schedule(db,window) if args.schedule else export(db,args.after,args.limit,args.admission_after,args.marked_after,args.findings_after)))
        return
    if not all((args.feed_origin,args.feed_token_file)):
        parser.error('independent coverage requires its read-only origin and token file')
    if args.plan_only:
        args.review_only=True
    if args.review_only and any((args.broker_origin,args.broker_token_file,args.marked_delivery_origin,args.marked_delivery_token_file,args.retain_marked_offers)):
        parser.error('--review-only uses only the read-only feed')
    if not args.review_only and not all((args.broker_origin,args.broker_token_file)):
        parser.error('proposal execution requires the separate feed and broker origins and token files')
    if bool(args.marked_delivery_origin)!=bool(args.marked_delivery_token_file):
        parser.error('marked delivery requires its separate producer origin and token file')
    os.umask(0o077)
    args.state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    stop = Event()
    for caught in (signal.SIGINT,signal.SIGTERM):
        signal.signal(caught,lambda *_:stop.set())
    with args.state.with_name(args.state.name+'.proposals.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('another proposal runner owns this state file')
        feed = Feed(args.feed_origin,args.feed_token_file,args.feed_timeout_seconds)
        broker = None if args.review_only else Broker(args.broker_origin,args.broker_token_file,2000)
        if broker is not None:broker.window=window
        submitter = (marked_delivery.Submitter(args.marked_delivery_origin,args.marked_delivery_token_file,12)
                     if args.marked_delivery_origin else None)
        warm_due={}
        runtime = supervision.Runtime(args.control,args.state.with_name(args.state.name+'.proposals.json'),
                                      mode='marked' if submitter else 'read-only') if args.control else None
        if runtime:
            runtime.update('starting')
        if args.until_idle_seconds and runtime and runtime.gate.paused():
            print(packed({'state':'watch_paused_before_start','park':True,'nextInterestingAt':None,'qualificationPassed':False}),flush=True);return
        db = supervision.open_state(runtime,stop,args.once,lambda: proposal_db(args.state))
        if db is None:
            return
        with closing(db):
            watch_deadline=int(time.time())+args.until_idle_seconds if args.until_idle_seconds else None
            def coverage():
                with db:
                    install_pending_scans(db)
                now = int(time.time())
                result = scan_step(db,feed,now,args.poll_seconds,warm_due)
                if broker or args.plan_only:
                    with db:
                        choose_targets(db,now,args.seed,args.samples_per_section,args.native_field)
                return result

            def compare_acknowledged_output():
                with db:
                    review.step(db,int(time.time()))

            while not stop.is_set():
                if watch_deadline is not None and int(time.time())>=watch_deadline:
                    print(packed({'state':'watch_deadline','park':True,'nextInterestingAt':None,'qualificationPassed':False}),flush=True);return
                turn={};next_wait=args.poll_seconds
                def capture_turn():
                    turn['source']=coverage();return turn['source']
                def native_turn():
                    if window:
                        try:turn['broker']=broker.status()
                        except FeedError as error:
                            turn['native']=error.reason;return turn['native']
                    turn['native']=run_one(db,broker,int(time.time()),args.poll_seconds,
                        retain_marked=bool(submitter) or args.retain_marked_offers,fields=args.native_field,scope_window=window)
                    return turn['native']
                admitted=supervision.perform(runtime,'accounting',capture_turn)
                if admitted and submitter and not stop.is_set():
                    admitted=supervision.perform(runtime,'reconciling_marked',lambda:marked_delivery.step(db,submitter,int(time.time())))
                if admitted and broker and not stop.is_set():
                    admitted=supervision.perform(runtime,'proposing',native_turn)
                if admitted and not stop.is_set():
                    supervision.perform(runtime,'reviewing',compare_acknowledged_output)
                    def schedule_turn():
                        now=int(time.time());turn['schedule']=turn_schedule(db,now,args.poll_seconds,args.native_field,window,
                            native_result=turn.get('native'),source_result=turn.get('source'),broker_status=turn.get('broker'),native_enabled=broker is not None)
                        return turn['schedule']['state']
                    if supervision.perform(runtime,'scheduling',schedule_turn):
                        now=int(time.time());next_wait=max(10,turn['schedule']['nextInterestingAt']-now)
                        if watch_deadline is not None:
                            watch=finite_watch.disposition(turn['schedule'],now,watch_deadline)
                            if watch['park']:
                                print(packed(watch),flush=True);return
                            next_wait=watch['sleepSeconds']
                if args.once:return
                if runtime:runtime.interruptible(stop,next_wait)
                else:stop.wait(next_wait)


if __name__=='__main__':
    main()

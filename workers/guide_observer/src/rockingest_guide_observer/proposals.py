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

from . import historical_protocol, line_protocol, proposal_protocol as protocol
from .__main__ import Feed, FeedError, bounded, cursor_after, database, packed, scope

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
CREATE TABLE IF NOT EXISTS selected_samples(
  source TEXT NOT NULL,edition TEXT NOT NULL,section TEXT NOT NULL,seed TEXT NOT NULL,
  basis TEXT NOT NULL, PRIMARY KEY(source,edition,section,seed,basis));
"""


def proposal_db(path):
    db = database(path)
    db.executescript(SCHEMA)
    with db:
        # Legacy malformed receipts were terminal without a validation reason.
        # Allow their one explicitly linked follow-up without discarding history.
        db.execute("""UPDATE proposal_targets SET result_key=NULL,next_at=0
            WHERE evidence_state='provider_structured_output_invalid' AND runs<3 AND result_key IN (
              SELECT key FROM proposal_results WHERE json_extract(record,'$.provider.attemptId') IS NOT NULL
              AND json_type(record,'$.checks.retryable') IS NULL)""")
    return db


def install_pending_scans(db):
    db.execute("""INSERT INTO capture_scans(source,edition,section,inventory)
        SELECT source,edition,section,inventory FROM sections WHERE status='active'
        ON CONFLICT(source,edition,section) DO UPDATE SET inventory=excluded.inventory,cursor=0,snapshot=NULL,
        complete_snapshot=NULL,next_at=0,error=NULL WHERE capture_scans.inventory<>excluded.inventory""")


def same_completed_capture(db,row,page):
    if row['cursor'] or not row['complete_snapshot'] or page['snapshot']!=row['complete_snapshot']:
        return False
    # Capabilities have no time-varying nonce. Observe one returned capability
    # before skipping a warm scan so a signing-key rotation refreshes every page.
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
        db.execute("""UPDATE capture_scans SET next_at=?,last_scan=?,error=NULL
                      WHERE (source,edition,section)=(?,?,?)""",(now+interval,now,*scope(row)))
        return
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


def scan_step(db,feed,now,interval):
    row = db.execute("""SELECT c.* FROM capture_scans c JOIN sections s USING(source,edition,section)
         WHERE s.status='active' AND c.next_at<=? ORDER BY c.last_scan,c.source,c.edition,c.section LIMIT 1""",(now,)).fetchone()
    if not row:
        return
    path = f'/editions/{row["source"]}/{row["edition"]}/sections/{row["inventory"]}/coverage'
    try:
        page = feed.page(path,row['cursor'],row['snapshot'],20)
        with db:
            store_capture_page(db,row,page,now,interval)
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        issue = error if isinstance(error,FeedError) else FeedError(422,'proposal_coverage_invalid')
        reset = issue.status==409
        with db:
            db.execute("""UPDATE capture_scans SET cursor=?,snapshot=?,next_at=?,last_scan=?,error=?
              WHERE (source,edition,section)=(?,?,?)""",(0 if reset else row['cursor'],None if reset else row['snapshot'],
                   now+max(60,interval),now,issue.reason,*scope(row)))


def field_from(code):
    value = code.casefold()
    if 'physical_rock' in value or 'rock_position' in value or 'physical' in value:
        return 'physicalRock'
    if 'grade' in value:
        return 'grade'
    if 'name' in value:
        return 'name'
    if 'style' in value:
        return 'style'
    if any(fragment in value for fragment in ('legend','printed_key','historical_key')):
        return 'printedKey'
    if 'panel' in value:
        return 'panel'
    if any(fragment in value for fragment in ('attachment','original_not_retained','photo_unmapped')):
        return 'attachment'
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
    return found


def target(db,case,now):
    db.execute("""INSERT INTO proposal_targets(key,source,edition,section,kind,case_json,first_seen,next_at)
       VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET case_json=excluded.case_json,
       next_at=CASE WHEN proposal_targets.result_key IS NULL THEN excluded.next_at ELSE proposal_targets.next_at END
       WHERE proposal_targets.case_json<>excluded.case_json""",
       (case['targetKey'],case['sourceId'],case['editionId'],case['section'],case['kind'],packed(case),now,now))


def choose_targets(db,now,seed,samples):
    open_holds = db.execute("""SELECT h.*,s.inventory FROM holds h JOIN sections s USING(source,edition,section)
         WHERE s.status='active' AND h.state='open' AND NOT EXISTS(SELECT 1 FROM proposal_targets t WHERE t.key=h.key
             AND json_extract(t.case_json,'$.inventoryId')=s.inventory)
         ORDER BY h.first_seen,h.key LIMIT 96""").fetchall()
    for hold in open_holds:
        case = json.loads(hold['observation'])
        if case['inventoryId']==hold['inventory']:
            target(db,candidate(case,*scope(hold),kind='held',field=field_from(case['hold']['code']),
                                key=hold['key'],inventory=hold['inventory']),now)
    ready = db.execute("""SELECT s.*,c.complete_snapshot FROM sections s JOIN capture_scans c USING(source,edition,section)
      WHERE s.status='active' AND c.complete_snapshot IS NOT NULL AND s.last_complete IS NOT NULL
      AND c.inventory=s.inventory ORDER BY s.source,s.edition,s.section""").fetchall()
    scope_bases = [(row,protocol.digest([row['inventory'],row['complete_snapshot'],samples,'accounting-v1'])) for row in ready]
    scopes = [(row,basis) for row,basis in scope_bases if not db.execute("""SELECT 1 FROM selected_samples
           WHERE (source,edition,section,seed,basis)=(?,?,?,?,?)""",(*scope(row),seed,basis)).fetchone()]
    for row,basis in scopes[:1]:
        inventory = row['inventory']
        accounted = capture_rows(db,row,('tableRow','gallery','pdfPage','uncataloguedImage','captureHold','sectionText'))
        if any('accounting' in item for item in accounted):
            capture_targets(db,row,accounted,now,seed,samples)
            db.execute('INSERT INTO selected_samples VALUES(?,?,?,?,?)',(*scope(row),seed,basis))
            continue
        if not samples:
            db.execute('INSERT INTO selected_samples VALUES(?,?,?,?,?)',(*scope(row),seed,basis))
            continue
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
        db.execute('INSERT INTO selected_samples VALUES(?,?,?,?,?)',(*scope(row),seed,basis))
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


def capture_targets(db,row,items,now,seed,samples):
    families = {}
    seen = set()
    for item in items:
        locator = item.get('locator') or {}
        for reading in item.get('accounting',[]):
            status,field = reading['status'],reading['field']
            if status=='ignore' or field not in protocol.FIELDS or reading['reason']=='native_pdf_paragraph_exceeds_proposal_limit':
                continue
            if (item['kind']=='sectionText' or not item.get('evidence') or
                    (field=='pageLiteral' and not reading.get('line')) or
                    (field in protocol.VISUAL and not any(
                         ref['kind'] in ('source-preview','source-crop','page-image') for ref in item['evidence']))):
                continue  # Still reported through captureAccounting.
            kind = 'sample' if status=='read' else 'held'
            # Avoid requesting the same unresolved field on every persisted inventory replay.
            if kind=='sample' and not samples:
                continue
            location = {key:reading[key] for key in ('column','label','line','byteSpan','box','printedLabel','entryLine','endLine','omission')
                        if reading.get(key) is not None}
            location['captureItemKey'] = item['key']
            location['accountingKey'] = reading['key']
            if (language := locator.get('language')):
                location['language'] = language
            if location.get('printedLabel') is not None:
                location['printedLabel'] = str(location['printedLabel'])
            if field==line_protocol.FIELD or field in historical_protocol.FIELDS:
                if not item.get('originalSha256') or not any(ref['kind']=='source-preview' for ref in item['evidence']):
                    continue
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
            if key in seen:
                continue
            seen.add(key)
            case = candidate(source,*scope(row),kind=kind,field=field,key=key,inventory=row['inventory'])
            if field in ('printedKey','printedNumber') and not case['number'] and reading.get('printedLabel'):
                case['number'] = str(reading['printedLabel'])
            case['sourceLocation'] = location
            family = kind,field
            families.setdefault(family,[]).append(case)
    # Bound one poll's extra targets while representing each available field.
    # An unselected placement remains accounted for, with its exact reason.
    for (kind,field),cases in sorted(families.items()):
        chosen = sorted(cases,key=lambda case:protocol.digest([seed,case['targetKey']]))
        semantic_all = field in protocol.SEMANTIC and field not in protocol.PDF_FIELDS
        for case in chosen if semantic_all else chosen[:(samples if kind=='sample' else max(1,samples))]:
            target(db,case,now)


def documentary_context(item,items):
    """Offer exact name candidates without declaring one the correct answer."""
    caption=protocol.normalized(item.get('caption') or '')
    caption=re.split(r'(?:foto(?:grafia)? (?:de|por)|photo(?:graph)? by|photo credit:)',caption,maxsplit=1)[0]
    matches = {}
    peers = []
    for other in items:
        if other['key']==item['key']:
            continue
        if other['kind']=='gallery' and item.get('slot')==other.get('slot') and item.get('slug') and (
                item['slug'],item.get('binding'))==(other.get('slug'),other.get('binding')):
            peers.append(other['key'])
        if other['kind']!='tableRow' or not other.get('name'):
            continue
        name=protocol.normalized(other['name'])
        if name and re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',caption):
            identity=(other.get('place'),other.get('number'),name, (other.get('locator') or {}).get('language'))
            matches.setdefault(identity,[]).append(other['key'])
    named=[key for found in matches.values() for key in found]
    combined=[*sorted(peers),*sorted(named)]
    return combined[:4],len(combined)>4


def capture_rows(db,row,kinds):
    if not row['complete_snapshot']:
        return []
    placeholders = ','.join('?' for _ in kinds)
    entries = db.execute(f"""SELECT item FROM capture_items WHERE (source,edition,section,inventory,snapshot)=(?,?,?,?,?)
          AND kind IN ({placeholders}) ORDER BY key LIMIT 2200""",
          (*scope(row),row['inventory'],row['complete_snapshot'],*kinds))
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
    capture = capture_rows(db,active,('tableRow','gallery','sectionText','pdfPage','uncataloguedImage','captureHold'))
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
        if ref['evidenceId'] in chosen or ref['kind'] in ('unavailable','source-image'):
            continue
        if ref['kind'] in ('source-preview','source-crop','page-image'):
            visual = ref['visualIdentity'] if any(ref['visualIdentity']) else ref['evidenceId']
            if visual in images or len(images)>=2:
                continue
            images.add(visual)
        output.append(ref)
        chosen.add(ref['evidenceId'])
        if len(output)==protocol.MAX_REFERENCES:
            break
    return [{key:value for key,value in ref.items() if key not in ('kind','visualIdentity')} for ref in output],None if output else 'source_context_unavailable'


class Broker(Feed):
    """Fixed sole-purpose transport with no redirects or proxy inheritance."""
    def propose(self,case,refs,retry_of=None):
        body = {'contract':protocol.CONTRACT,'case':case,'evidence':refs}
        if retry_of:
            body['retryOf'] = retry_of
        data = protocol.canonical(body)
        request = Request(self.origin+protocol.BROKER_PATH,data=data,
                          headers={'X-Guide-Proposal-Token':self.header['X-Guide-Observer-Token'],
                                   'Content-Type':'application/json'},method='POST')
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
        if result.get('key')!=protocol.proposal_key(case,refs):
            raise FeedError(409,'proposal_receipt_wrong_target')
        return result


def fair_target(db,now):
    return db.execute("""SELECT p.* FROM proposal_targets p JOIN sections s USING(source,edition,section)
         WHERE p.next_at<=? AND p.result_key IS NULL AND p.runs<3 AND s.status='active'
         ORDER BY (SELECT coalesce(max(other.last_attempt),0) FROM proposal_targets other
                   WHERE (other.source,other.edition,other.section)=(p.source,p.edition,p.section)),
                  p.last_attempt IS NOT NULL,
                  json_extract(p.case_json,'$.field') NOT IN ('captionName','photoMembership','documentaryAttribution',
                      'panelHeading','printedKey','pdfName','pdfGrade','pdfDescription','pdfSourceOmission','routeLine',
                      'legendRowForNumber','panelHeadingForNumber'),
                  p.kind<>'held',p.first_seen,p.key LIMIT 1""",(now,)).fetchone()


def run_one(db,broker,now,interval):
    row = fair_target(db,now)
    if not row:
        return
    case = json.loads(row['case_json'])
    refs, reason = selection(db,row,case)
    if reason:
        with db:
            db.execute('UPDATE proposal_targets SET evidence_state=?,next_at=? WHERE key=?',(reason,now+max(60,interval),row['key']))
        return
    with db:
        db.execute('UPDATE proposal_targets SET last_attempt=?,next_at=?,runs=runs+1,evidence_state=NULL WHERE key=?',
                   (now,now+max(60,interval),row['key']))
        if row['kind']=='held':
            db.execute('UPDATE holds SET last_attempt=?,next_eligible=? WHERE key=?',
                       (now,now+max(60,interval),row['key']))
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
            db.execute('UPDATE proposal_targets SET evidence_state=? WHERE key=?',(reason,row['key']))
        return
    recorded = {**receipt,'case':case}
    malformed = receipt['status']=='provider_structured_output_invalid'
    attempt = (receipt.get('provider') or {}).get('attemptId')
    attempt_key = protocol.digest([receipt['key'],attempt]) if malformed else receipt['key']
    due = (malformed and row['runs']<2 and receipt.get('checks',{}).get('retryable') is True and attempt
           and retry!=attempt)
    with db:
        db.execute('INSERT OR IGNORE INTO proposal_results(key,target_key,observed_at,record) VALUES(?,?,?,?)',
                   (attempt_key,row['key'],int(time.time()),packed(recorded)))
        db.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                   (None if due else attempt_key,receipt['status'],row['key']))


def export(db,after,limit):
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
    return {'contract':protocol.CONTRACT,'targetStates':[dict(r) for r in conditions],'captureCoverage':coverage,
            'captureAccounting':accounting,
            'records':[json.loads(r['record']) for r in window],
            'nextAfter':window[-1]['rowid'] if window else after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',required=True,type=Path)
    parser.add_argument('--feed-origin')
    parser.add_argument('--feed-token-file',type=Path)
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file',type=Path)
    parser.add_argument('--poll-seconds',type=bounded(10,3600),default=30)
    parser.add_argument('--seed',default='guide-quality-sample-v1')
    parser.add_argument('--samples-per-section',type=bounded(0,8),default=2)
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--export',action='store_true')
    parser.add_argument('--after',type=bounded(0,2**31-1),default=0)
    parser.add_argument('--limit',type=bounded(1,100),default=30)
    args = parser.parse_args()
    if args.export:
        with closing(sqlite3.connect(args.state.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory = sqlite3.Row
            print(packed(export(db,args.after,args.limit)))
        return
    if not all((args.feed_origin,args.feed_token_file,args.broker_origin,args.broker_token_file)):
        parser.error('proposal execution requires the separate feed and broker origins and token files')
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
        feed = Feed(args.feed_origin,args.feed_token_file,8)
        broker = Broker(args.broker_origin,args.broker_token_file,2000)
        with closing(proposal_db(args.state)) as db:
            while not stop.is_set():
                now = int(time.time())
                with db:
                    install_pending_scans(db)
                scan_step(db,feed,now,args.poll_seconds)
                with db:
                    choose_targets(db,now,args.seed,args.samples_per_section)
                run_one(db,broker,now,args.poll_seconds)
                if args.once:
                    return
                stop.wait(args.poll_seconds)


if __name__=='__main__':
    main()

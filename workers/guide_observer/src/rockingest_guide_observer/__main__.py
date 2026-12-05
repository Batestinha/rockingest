"""Observe deterministic guide holds over the dedicated read API."""
import argparse
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
from threading import Event
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from . import supervision

PREFIX = '/guide-observer/v1'
MAX_BODY = 540 * 1024
MAX_EVIDENCE = 1024 * 1024
DEFAULT_FEED_TIMEOUT = 20
MAX_FEED_TIMEOUT = 60
SHA = re.compile(r'[a-f0-9]{64}\Z')
NAME = re.compile(r'[a-z0-9_]{1,120}\Z')


def packed(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


class FeedError(Exception):
    def __init__(self,status,reason):
        super().__init__(reason)
        self.status,self.reason = status,reason
        self.diagnostic = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class Feed:
    def __init__(self,origin,token_file,timeout):
        address = urlsplit(origin)
        if (address.scheme not in ('http','https') or not address.hostname or address.username is not None
                or address.password is not None or address.path not in ('','/') or address.query or address.fragment):
            raise ValueError('feed_origin_invalid')
        with token_file.open('rb') as stream:
            token = stream.read(1024).strip()
        if not re.fullmatch(rb'[!-~]{32,256}',token):
            raise ValueError('feed_token_invalid')
        self.origin = origin.rstrip('/')
        self.header = {'X-Guide-Observer-Token':token.decode('ascii')}
        self.timeout = timeout
        self.last_request = None
        self.opener = build_opener(ProxyHandler({}),NoRedirect())

    def body(self,response,limit,deadline):
        data = bytearray()
        while time.monotonic()<deadline:
            chunk = response.read1(min(65536,limit+1-len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
            if len(data)>limit:
                raise FeedError(422,'feed_response_too_large')
        raise FeedError(0,'feed_response_deadline')

    def request(self,path,params,limit,*,capability=None):
        headers = self.header if capability is None else {**self.header,'X-Guide-Evidence-Capability':capability}
        request = Request(self.origin+PREFIX+path+'?'+urlencode(params),headers=headers)
        started = time.monotonic()
        deadline = started+self.timeout
        operation = ('reader-evidence' if '/reader-evidence/' in path else 'evidence' if '/evidence/' in path else
                     'anonymous-face-study' if '/anonymous-face-study/' in path else path.rsplit('/',1)[-1])
        if operation not in ('editions','sections','items','coverage','reader-evidence','evidence','anonymous-face-study'):
            operation = 'other'
        def diagnostic(status,phase,reason=None):
            self.last_request={'method':'GET','operation':operation,'phase':phase,'httpStatus':status or None,
                'elapsedMs':max(0,round((time.monotonic()-started)*1000)),
                'deadlineSeconds':self.timeout,'byteLimit':limit,
                **{k:params[k] for k in ('offset','limit') if type(params.get(k)) is int},
                **({'reason':reason} if reason else {})}
            return self.last_request
        def failed(status,phase,reason):
            error=FeedError(status,reason)
            error.diagnostic=diagnostic(status,phase,reason)
            return error
        phase='headers'
        try:
            with self.opener.open(request,timeout=self.timeout) as response:
                phase='body'
                raw=self.body(response,limit,deadline)
                diagnostic(response.status,'complete')
                return raw,response.headers
        except HTTPError as error:
            with closing(error):
                try:
                    code = json.loads(self.body(error,4096,deadline)).get('error')
                except (ValueError,TypeError,AttributeError,OSError,FeedError):
                    code = None
                raise failed(error.code,'http_error',code if isinstance(code,str) and NAME.fullmatch(code) else 'feed_http_error') from None
        except FeedError as error:
            error.diagnostic=diagnostic(error.status,phase,error.reason)
            raise
        except TimeoutError:
            raise failed(0,phase,'feed_response_deadline') from None
        except URLError as error:
            reason='feed_response_deadline' if isinstance(error.reason,TimeoutError) else 'feed_transport_error'
            raise failed(0,phase,reason) from None
        except OSError:
            raise failed(0,phase,'feed_transport_error') from None

    def page(self,base,offset,snapshot,limit):
        args = {'offset':offset,'limit':limit}
        if not offset and base.endswith('/sections'):
            args['includeReaderStatus'] = 'true'
        if snapshot:
            args['snapshot'] = snapshot
        raw,_ = self.request(base,args,MAX_BODY)
        try:
            data = json.loads(raw)
            items = data['items']
            basis = data['snapshot']
            total,following = data['total'],data['nextOffset']
            if (not isinstance(items,list) or len(items)>limit or not isinstance(basis,str) or not SHA.fullmatch(basis)
                    or type(total) is not int or total<offset+len(items)
                    or following is not None and (type(following) is not int or following!=offset+len(items) or
                                                  following<=offset or following>=total)
                    or following is None and offset+len(items)!=total
                    or snapshot is not None and basis!=snapshot):
                raise ValueError('invalid_page')
            return data
        except (ValueError,KeyError,TypeError,AttributeError):
            raise FeedError(422,'feed_page_invalid') from None

    def evidence(self,source,edition,inventory,item,evidence,snapshot,capability):
        if not all(SHA.fullmatch(value) for value in (item,evidence,snapshot)):
            raise ValueError('invalid_evidence_identity')
        root = f'/editions/{UUID(source)}/{UUID(edition)}'
        url = (root+f'/sections/{UUID(inventory)}/evidence/{evidence}' if inventory is not None
               else root+f'/reader-evidence/{evidence}')
        raw,headers = self.request(url,{'item':item,'snapshot':snapshot},MAX_EVIDENCE,capability=capability)
        if (headers.get('X-Evidence-Id')!=evidence or headers.get('X-Evidence-Sha256')!=sha256(raw).hexdigest()
                or not SHA.fullmatch(headers.get('X-Evidence-Source-Sha256','')) or
                headers.get_content_type() not in ('image/jpeg','image/webp','image/png','text/plain','application/json')):
            raise FeedError(409,'feed_evidence_digest_mismatch')
        return raw,headers


SCHEMA = """
CREATE TABLE IF NOT EXISTS feed_diagnostics(
 key TEXT PRIMARY KEY, observed_at INTEGER NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS discovery(
    key TEXT PRIMARY KEY, source TEXT, edition TEXT, cursor INTEGER NOT NULL DEFAULT 0, snapshot TEXT,
    next_at INTEGER NOT NULL DEFAULT 0, last_scan INTEGER NOT NULL DEFAULT 0,
    catalog_seen TEXT, status TEXT NOT NULL DEFAULT 'active', error TEXT);
CREATE TABLE IF NOT EXISTS observed_editions(
    source TEXT NOT NULL, edition TEXT NOT NULL, original_sha256 TEXT, media_type TEXT,
    PRIMARY KEY(source,edition));
CREATE TABLE IF NOT EXISTS sections(
    source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, inventory TEXT NOT NULL,
    cursor INTEGER NOT NULL DEFAULT 0, snapshot TEXT, next_at INTEGER NOT NULL DEFAULT 0,
    last_scan INTEGER NOT NULL DEFAULT 0, last_success INTEGER, catalog_seen TEXT,
    last_complete INTEGER, item_count INTEGER,
    status TEXT NOT NULL DEFAULT 'active', failures INTEGER NOT NULL DEFAULT 0, error TEXT,
    PRIMARY KEY(source,edition,section));
CREATE TABLE IF NOT EXISTS holds(
    key TEXT PRIMARY KEY, source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,
    first_seen INTEGER NOT NULL, last_progress INTEGER NOT NULL, last_attempt INTEGER,
    next_eligible INTEGER NOT NULL, state TEXT NOT NULL, observation TEXT NOT NULL, seen_snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS hold_scope ON holds(source,edition,section,state);
CREATE INDEX IF NOT EXISTS hold_age ON holds(state,first_seen,key);
CREATE INDEX IF NOT EXISTS edition_reader_hold_age ON holds(state,first_seen,key) WHERE section='';
CREATE TABLE IF NOT EXISTS history(
    id INTEGER PRIMARY KEY, hold_key TEXT NOT NULL REFERENCES holds(key), at INTEGER NOT NULL,
    disposition TEXT NOT NULL, observation TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observed_evidence(
    source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, item_key TEXT NOT NULL, id TEXT NOT NULL,
    item_kind TEXT NOT NULL, snapshot TEXT NOT NULL, locator TEXT NOT NULL, capability TEXT NOT NULL,
    PRIMARY KEY(source,edition,section,item_key,id));
CREATE INDEX IF NOT EXISTS evidence_scope ON observed_evidence(source,edition,section,snapshot,item_kind);
CREATE TABLE IF NOT EXISTS observed_items(
    source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, item_key TEXT NOT NULL,
    snapshot TEXT NOT NULL, inventory TEXT NOT NULL, kind TEXT NOT NULL, document TEXT NOT NULL,
    PRIMARY KEY(source,edition,section,item_key));
"""


def database(path):
    from . import review,external_finding

    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(SCHEMA+review.SCHEMA+external_finding.OBSERVER_SCHEMA)
    db.execute("INSERT OR IGNORE INTO discovery(key) VALUES('catalog')")
    db.commit()
    return db


def scope(row):
    return row['source'],row['edition'],row['section']


def record_feed_diagnostic(db,feed,key,now,issue=None):
    details=getattr(issue,'diagnostic',None) or getattr(feed,'last_request',None)
    if not details:
        return
    if issue:
        details={**details,'reason':issue.reason}
    db.execute("""INSERT INTO feed_diagnostics VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET observed_at=excluded.observed_at,details=excluded.details
        WHERE feed_diagnostics.details<>excluded.details""",(key,now,packed(details)))


def feed_diagnostics(db,limit=30):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='feed_diagnostics'").fetchone():
        return []
    return [{'key':r['key'],'observedAt':r['observed_at'],**json.loads(r['details'])} for r in db.execute(
        'SELECT * FROM feed_diagnostics ORDER BY observed_at DESC,key LIMIT ?',(limit,))]


def observation_fields(value):
    return {key:field for key,field in value.items() if key not in ('inventoryId','readerBasis','readerJobId')}


def due(db,table,now):
    if table not in ('sections','discovery'):
        raise ValueError('invalid_poll_scope')
    status = "status IN ('active','refresh_pending')" if table=='sections' else "status='active'"
    return db.execute(f"""SELECT * FROM {table} WHERE {status} AND next_at<=?
        ORDER BY last_scan,next_at,{('source,edition,section' if table=='sections' else 'key')} LIMIT 1""",(now,)).fetchone()


def observe_evidence(db,scope_key,item,basis):
    evidence = []
    for spec in item['evidence']:
        evidence_id = spec['id']
        capability = spec['capability']
        if not SHA.fullmatch(evidence_id) or not isinstance(capability,str) or not 1<=len(capability)<=7000:
            raise FeedError(422,'feed_evidence_identity_invalid')
        locator = {name:value for name,value in spec.items() if name!='capability'}
        evidence.append(locator)
        db.execute("""INSERT INTO observed_evidence(source,edition,section,item_key,id,item_kind,snapshot,locator,capability)
          VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(source,edition,section,item_key,id) DO UPDATE SET
           snapshot=excluded.snapshot,locator=excluded.locator,capability=excluded.capability,item_kind=excluded.item_kind
          WHERE (observed_evidence.snapshot,observed_evidence.locator,observed_evidence.capability)
               IS NOT (excluded.snapshot,excluded.locator,excluded.capability)""",
          (*scope_key,item['key'],evidence_id,item['kind'],basis,packed(locator),capability))
    return evidence


def verified_optical_resolution(hold,view,context):
    # Additive proof recognized only for the exact trusted producer's
    # current verified whole-view issue. Unknown/malformed metadata is OPEN.
    try:
        proof=hold.get('resolvedBy');detail=hold['detail']
        return (isinstance(proof,dict) and isinstance(view,dict) and
            proof.get('contract')=='rockingest.source-optical-hold-resolution.v1' and
            hold['code']==proof['code']==detail['code']=='disconnected_numbered_markers' and hold['kind']=='appearance' and
            proof['issueSha256']==sha256(packed(detail).encode()).hexdigest() and
            view['trace']=='verified' and view['visibility']=='visible' and not view.get('panelId') and
            proof['traceRequirementId']==view['traceRequirementId'] and proof['subjectId']==context['sourceSubjectId'] and
            proof['originalSha256']==view['originalSha256'] and proof['number']==view['number']==context['number'] and
            proof['slot']==view['slot'] and all(SHA.fullmatch(proof[k]) for k in ('geometrySha256','sourceFactRevisionSha256','originalSha256')) and
            str(UUID(proof['sourceFactRevisionId']))==proof['sourceFactRevisionId'] and
            type(proof['groupSize']) is int and 2<=proof['groupSize']<=24 and
            isinstance(proof['distanceNativePixels'],(int,float)) and isinstance(proof['limitNativePixels'],(int,float)) and
            0<=proof['distanceNativePixels']<=proof['limitNativePixels'] and proof['limitNativePixels']>0)
    except (TypeError,ValueError,AttributeError,KeyError):return False


def resolve_view_holds(view,context):
    holds=view.get('holds',[])
    if any(h.get('kind')=='appearance' and h.get('code')!='disconnected_numbered_markers' for h in holds):return set()
    # All observations in the one disconnected group must be accounted for.
    proven=[h for h in holds if verified_optical_resolution(h,view,context)]
    if len(proven)<2 or any(h['resolvedBy']['groupSize']!=len(proven) for h in proven):return set()
    if len({h['resolvedBy']['issueSha256'] for h in proven})!=len(proven):return set()
    if len({(h['resolvedBy']['traceRequirementId'],h['resolvedBy']['geometrySha256'],h['resolvedBy']['sourceFactRevisionId']) for h in proven})!=1:return set()
    if sum(h.get('code')=='disconnected_numbered_markers' for h in holds)!=len(proven):return set()
    return {h['key'] for h in proven}


def observe_holds(db,scope_key,basis,known,now,*,refresh=False):
    for key,observation in known.items():
        previous = db.execute('SELECT * FROM holds WHERE key=?',(key,)).fetchone()
        if previous is not None and scope(previous)!=scope_key:
            raise FeedError(422,'feed_hold_scope_conflict')
        disposition = None
        current=json.loads(observation)
        desired='refresh_pending' if refresh else 'resolved' if current.get('resolutionState')=='verified_source_trace' else 'open'
        if previous is None:
            db.execute("""INSERT INTO holds(key,source,edition,section,first_seen,last_progress,next_eligible,
                state,observation,seen_snapshot) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (key,*scope_key,now,now,now,desired,observation,basis))
            disposition = 'inventory_refresh_pending' if refresh else 'resolved_by_verified_source_trace' if desired=='resolved' else 'observed'
        elif previous['state']!=desired or previous['observation']!=observation:
            prior = json.loads(previous['observation'])
            current = json.loads(observation)
            unchanged = observation_fields(prior)==observation_fields(current)
            db.execute("""UPDATE holds SET state=?,observation=?,seen_snapshot=?,last_progress=? WHERE key=?""",
                       (desired,observation,basis,previous['last_progress'] if refresh or unchanged and previous['state']==desired else now,key))
            if refresh and previous['state']!=desired:
                disposition = 'inventory_refresh_pending'
            elif desired=='resolved' and (previous['state']!='resolved' or not unchanged):
                disposition = 'resolved_by_verified_source_trace'
            elif previous['state']!=desired:
                disposition = 'reopened'
            elif not unchanged:
                disposition = 'changed'
            elif (prior['inventoryId'],prior['readerBasis'])!=(current['inventoryId'],current['readerBasis']):
                disposition = 'reobserved'
        elif previous['seen_snapshot']!=basis:
            db.execute('UPDATE holds SET seen_snapshot=? WHERE key=?',(basis,key))
        if disposition:
            db.execute('INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,?,?)',
                       (key,now,disposition,observation))


def inventory_refresh_pending(value,inventory,stage=None):
    continuity=value.get('inventoryContinuity')
    if continuity is None:
        return False
    current=continuity['current']
    if current['inventoryId']!=inventory or stage is not None and current['stage']!=stage:
        raise FeedError(422,'feed_inventory_continuity_changed')
    if continuity.get('state')!='refresh_pending':
        return False
    prior=continuity['retainedOptical']
    if (current['stage']!=0 or prior['inventoryId']==inventory or
            str(UUID(prior['inventoryId']))!=prior['inventoryId'] or prior['stage'] not in (1,2,3) or
            prior['binding']!='historical_not_current'):
        raise FeedError(422,'feed_inventory_continuity_invalid')
    return True


def section_updates(db,row,page,now):
    from . import review

    if (str(UUID(page['sourceId'])),str(UUID(page['editionId'])),page['section'],str(UUID(page['inventoryId'])))!=(
            *scope(row),row['inventory']) or not SHA.fullmatch(page['originalSha256']):
        raise FeedError(422,'feed_section_identity_changed')
    refresh=inventory_refresh_pending(page,row['inventory'],page['stage'] if 'stage' in page else None)
    if refresh != (row['status']=='refresh_pending'):
        raise FeedError(409,'feed_inventory_continuity_changed')
    basis = page['snapshot']
    known = {}
    for item in page['items']:
        key = item['key']
        if not SHA.fullmatch(key):
            raise FeedError(422,'feed_item_identity_invalid')
        context = {'itemKey':key,'kind':item['kind'],'sourceSubjectId':item.get('sourceSubjectId'),
                   'place':item.get('place'),'number':item.get('number'),'name':item.get('name'),
                   'editionSha256':page['originalSha256'],'readerBasis':page['readerBasis'],
                   'inventoryId':row['inventory'],'ownerReceipt':item.get('ownerReceipt')}
        resolved={v['key']:resolve_view_holds(v,context) for v in item.get('appearances',[])}
        open_issues = bool(item['holds']) or any(any(h['key'] not in resolved[v['key']] for h in v['holds']) for v in item.get('appearances',[]))
        projected = {k:item[k] for k in ('climbId','reviewOutput') if k in item} if 'reviewOutput' in item else {}
        db.execute("""INSERT INTO observed_items VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(source,edition,section,item_key) DO UPDATE SET snapshot=excluded.snapshot,
            inventory=excluded.inventory,document=excluded.document
            WHERE (observed_items.snapshot,observed_items.document) IS NOT (excluded.snapshot,excluded.document)""",
            (*scope(row),key,basis,row['inventory'],item['kind'],packed({**context,'openIssues':open_issues,
            'allViewsChecked':bool(item.get('allViewsChecked')),'source':item.get('source'),**projected})))
        evidence = observe_evidence(db,scope(row),item,basis)
        for view in [None,*item.get('appearances',[])]:
            appearance = {key:value for key,value in view.items() if key not in ('holds','publicationCheck')} if view else None
            evidence_for = [spec for spec in evidence if not view or spec.get('appearanceKey') in (None,view['key'])]
            for hold in (view or item)['holds']:
                key = hold['key']
                if not SHA.fullmatch(key) or not isinstance(hold['code'],str):
                    raise FeedError(422,'feed_hold_identity_invalid')
                resolution={'resolutionState':'verified_source_trace'} if view and key in resolved[view['key']] else {}
                record = packed({**context,'hold':hold,'appearance':appearance,'evidence':evidence_for,**resolution})
                if key in known and known[key]!=record:
                    raise FeedError(422,'feed_hold_identity_conflict')
                known[key] = record
    order = (*scope(row),basis)
    observe_holds(db,scope(row),basis,known,now,refresh=refresh)
    if page['nextOffset'] is None:
        # Positive observations are durable page by page. Absence is recorded
        # only after the next stable, complete inventory has been traversed.
        if refresh:
            vanished=db.execute("""SELECT key,observation FROM holds
                WHERE (source,edition,section)=(?,?,?) AND state IN ('open','resolved') AND seen_snapshot<>?
                    AND NOT EXISTS(SELECT 1 FROM review_findings f WHERE f.key=holds.key)""",order).fetchall()
            # No clock reset, no false resolution, no new snapshot for a
            # historical observation. Its original evidence identity persists.
            target,disposition='refresh_pending','inventory_refresh_pending'
            db.executemany("UPDATE holds SET state=? WHERE key=?",((target,h['key']) for h in vanished))
        else:
            vanished = db.execute("""SELECT key,observation FROM holds
                WHERE (source,edition,section)=(?,?,?) AND state IN ('open','refresh_pending') AND seen_snapshot<>?
                    AND NOT EXISTS(SELECT 1 FROM review_findings f WHERE f.key=holds.key)""",order).fetchall()
            disposition='not_reported'
            db.executemany("UPDATE holds SET state='not_reported',last_progress=? WHERE key=?",((now,h['key']) for h in vanished))
        db.executemany("INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,?,?)",
                       ((h['key'],now,disposition,h['observation']) for h in vanished))
        if not refresh:
            review.record_scan(db,row,page)


def discover_editions(db,results,now):
    for entry in results['items']:
        source,edition = str(UUID(entry['sourceId'])),str(UUID(entry['editionId']))
        key = f'{source}/{edition}'
        status = 'active' if entry['state'] in ('ready','partial','awaiting_inventory') else entry['state']
        if status not in ('active','edition_not_sealed','edition_missing','edition_superseded','edition_original_not_retained'):
            raise FeedError(422,'feed_edition_state_invalid')
        db.execute("""INSERT INTO discovery(key,source,edition,catalog_seen,status)
            VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET catalog_seen=excluded.catalog_seen,status=excluded.status
            WHERE discovery.catalog_seen<>excluded.catalog_seen OR discovery.status<>excluded.status""",
                   (key,source,edition,results['snapshot'],status))
        if 'mediaType' in entry:
            original, media = entry.get('originalSha256'),entry['mediaType']
            if (original is not None and (not isinstance(original,str) or not SHA.fullmatch(original)) or
                    media is not None and (not isinstance(media,str) or not 1<=len(media)<=128)):
                raise FeedError(422,'feed_edition_media_invalid')
            db.execute("""INSERT INTO observed_editions VALUES(?,?,?,?) ON CONFLICT(source,edition) DO UPDATE SET
                original_sha256=excluded.original_sha256,media_type=excluded.media_type
                WHERE (observed_editions.original_sha256,observed_editions.media_type)
                      IS NOT (excluded.original_sha256,excluded.media_type)""",
                       (source,edition,original,media))
        if status!='active':
            db.execute("UPDATE sections SET status=? WHERE source=? AND edition=? AND status<>?",(status,source,edition,status))
    if results['nextOffset'] is None:
        db.execute("""UPDATE discovery SET status='scope_unavailable'
            WHERE source IS NOT NULL AND catalog_seen IS NOT ? AND status='active'""",(results['snapshot'],))
        db.execute("""UPDATE sections SET status='scope_unavailable' WHERE status IN ('active','refresh_pending') AND EXISTS(
          SELECT 1 FROM discovery d WHERE d.source=sections.source AND d.edition=sections.edition AND d.status='scope_unavailable')""")


def discover_sections(db,row,results):
    if (str(UUID(results['sourceId'])),str(UUID(results['editionId'])))!=(row['source'],row['edition']):
        raise FeedError(422,'feed_edition_identity_changed')
    for section in results['items']:
        name, inventory = section['section'],str(UUID(section['inventoryId']))
        if not isinstance(name,str) or not 1<=len(name)<=2048:
            raise FeedError(422,'feed_section_identity_invalid')
        status='refresh_pending' if inventory_refresh_pending(section,inventory) else 'active'
        db.execute("""INSERT INTO sections(source,edition,section,inventory,catalog_seen,status)
          VALUES(?,?,?,?,?,?) ON CONFLICT(source,edition,section) DO UPDATE SET
          inventory=excluded.inventory,catalog_seen=excluded.catalog_seen,status=excluded.status,
          cursor=CASE WHEN sections.inventory=excluded.inventory THEN sections.cursor ELSE 0 END,
          snapshot=CASE WHEN sections.inventory=excluded.inventory THEN sections.snapshot END,
          next_at=CASE WHEN sections.inventory=excluded.inventory AND sections.status=excluded.status THEN sections.next_at ELSE 0 END
          WHERE sections.inventory<>excluded.inventory OR sections.status<>excluded.status
                OR sections.catalog_seen IS NOT excluded.catalog_seen""",
          (row['source'],row['edition'],name,inventory,results['snapshot'],status))
    if results['nextOffset'] is None:
        db.execute("""UPDATE sections SET status='section_unavailable' WHERE source=? AND edition=? AND catalog_seen IS NOT ?
            AND status IN ('active','refresh_pending')""",(row['source'],row['edition'],results['snapshot']))


def observe_reader_status(db,row,page,now):
    status = page.get('readerStatus')
    if status is None:
        return  # Producers predating the optional extension.
    state = status['state']
    if state in ('unavailable','in_progress'):
        return  # Preserve an outstanding earlier hold during a retry or evidence gap.
    original = page['originalSha256']
    scope_key = row['source'],row['edition'],''  # No section exists at this scope.
    catalog = db.execute('SELECT original_sha256,media_type FROM observed_editions WHERE (source,edition)=(?,?)',
                         scope_key[:2]).fetchone()
    if (catalog is None or tuple(catalog)!=(original,'application/pdf') or not SHA.fullmatch(original) or
            status['scope']!='edition' or status['stage']!='numbered_pdf' or
            not SHA.fullmatch(status['snapshot']) or not SHA.fullmatch(status['readerBasis'])):
        raise FeedError(422,'feed_reader_status_invalid')
    job = str(UUID(status['jobId']))
    item_key = sha256(packed(['edition-numbered-pdf',*scope_key[:2],original]).encode()).hexdigest()
    key = sha256(packed([item_key,'layout']).encode()).hexdigest()
    if status['itemKey']!=item_key:
        raise FeedError(422,'feed_reader_identity_changed')
    semantic = {field:value for field,value in status.items() if field!='snapshot'}
    if state=='held':
        item = status['item']
        hold, = item['holds']
        if (item['kind']!='readerJob' or item['key']!=item_key or hold['kind']!='readerJob' or hold['key']!=key or
                not NAME.fullmatch(hold['code']) or not isinstance(item['evidence'],list) or len(item['evidence'])>8 or
                any(ref['kind'] not in ('page-image','page-text') or not SHA.fullmatch(ref['sourceSha256']) or
                    type(ref['page']) is not int or ref['page']<1 or str(UUID(ref['pageId']))!=ref['pageId']
                    for ref in item['evidence'])):
            raise FeedError(422,'feed_reader_status_invalid')
        semantic['item'] = {**item,'evidence':[{field:value for field,value in spec.items() if field!='capability'}
                                              for spec in item['evidence']]}
    if sha256(packed(semantic).encode()).hexdigest()!=status['snapshot']:
        raise FeedError(422,'feed_reader_snapshot_invalid')
    if state=='held':
        evidence = observe_evidence(db,scope_key,item,status['snapshot'])
        context = {'itemKey':item_key,'kind':'readerJob','inventoryId':None,'editionSha256':original,
                   'readerBasis':status['readerBasis'],'readerJobId':job,'appearance':None,'hold':hold,'evidence':evidence}
        observe_holds(db,scope_key,status['snapshot'],{key:packed(context)},now)
    elif state in ('layout_read','represented_in_inventory'):
        prior = db.execute("""SELECT observation FROM holds WHERE key=? AND (source,edition,section)=(?,?,?)
                            AND state='open'""",(key,*scope_key)).fetchone()
        if prior:
            proof = {'jobId':job,'inventoryId':str(UUID(status['inventoryId'])),'readerBasis':status['readerBasis'],
                     'snapshot':status['snapshot']}
            event = 'reader_layout_read' if state=='layout_read' else 'reader_hold_represented_in_inventory'
            db.execute('UPDATE holds SET state=?,last_progress=? WHERE key=?',
                       ('resolved' if state=='layout_read' else 'represented_in_inventory',now,key))
            db.execute('INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,?,?)',
                       (key,now,event,packed({**json.loads(prior['observation']),'readerTransition':proof})))
    else:
        raise FeedError(422,'feed_reader_status_invalid')


def cursor_after(page,now,interval):
    following = page['nextOffset']
    if following is None:
        return 0,None,now+interval
    return following,page['snapshot'],now


def catalog_step(db,feed,row,now,interval):
    source,edition = row['source'],row['edition']
    path = f'/editions/{source}/{edition}/sections' if source else '/editions'
    try:
        page = feed.page(path,row['cursor'],row['snapshot'],16)
        with db:
            reader_error = None
            if source:
                discover_sections(db,row,page)
                # Section discovery remains usable if an optional extension from
                # an independently upgraded peer cannot be understood.
                db.execute('SAVEPOINT edition_reader')
                try:
                    observe_reader_status(db,row,page,now)
                except (FeedError,ValueError,TypeError,KeyError,AttributeError):
                    db.execute('ROLLBACK TO edition_reader')
                    reader_error = 'feed_reader_status_invalid'
                finally:
                    db.execute('RELEASE edition_reader')
            else:
                discover_editions(db,page,now)
            db.execute("""UPDATE discovery SET cursor=?,snapshot=?,next_at=?,last_scan=?,error=? WHERE key=?""",
                       (*cursor_after(page,now,interval),now,reader_error,row['key']))
            if page['nextOffset'] is None:
                record_feed_diagnostic(db,feed,'catalog/'+row['key'],now)
        return reader_error or 'feed_page_observed'
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        issue = error if isinstance(error,FeedError) else FeedError(422,'feed_catalog_invalid')
        with db:
            reset = issue.status==409
            record_feed_diagnostic(db,feed,'catalog/'+row['key'],now,issue)
            db.execute("""UPDATE discovery SET cursor=?,snapshot=?,next_at=?,last_scan=?,error=? WHERE key=?""",
                       (0 if reset else row['cursor'],None if reset else row['snapshot'],
                        now+interval,now,issue.reason,row['key']))
        return issue.reason


def section_step(db,feed,row,now,interval):
    source,edition,section = scope(row)
    path = f'/editions/{source}/{edition}/sections/{row["inventory"]}/items'
    try:
        page = feed.page(path,row['cursor'],row['snapshot'],10)
        with db:
            section_updates(db,row,page,now)
            db.execute("""UPDATE sections SET cursor=?,snapshot=?,next_at=?,last_scan=?,last_success=?,failures=0,error=NULL
                WHERE (source,edition,section)=(?,?,?)""",(*cursor_after(page,now,interval),now,now,source,edition,section))
            if page['nextOffset'] is None and row['status']=='active':
                db.execute("""UPDATE sections SET last_complete=?,item_count=? WHERE (source,edition,section)=(?,?,?)""",
                           (now,page['total'],source,edition,section))
                record_feed_diagnostic(db,feed,'items/'+sha256(packed(scope(row)).encode()).hexdigest(),now)
        return 'section_observed'
    except (FeedError,ValueError,TypeError,KeyError,AttributeError) as error:
        issue = error if isinstance(error,FeedError) else FeedError(422,'feed_inventory_invalid')
        with db:
            reset = issue.status==409
            record_feed_diagnostic(db,feed,'items/'+sha256(packed(scope(row)).encode()).hexdigest(),now,issue)
            failures = min(row['failures']+1,12)
            db.execute("""UPDATE sections SET cursor=?,snapshot=?,next_at=?,last_scan=?,failures=?,error=?
                WHERE (source,edition,section)=(?,?,?)""",(0 if reset else row['cursor'],None if reset else row['snapshot'],
                    now+min(3600,interval*2**min(6,failures-1)),now,failures,issue.reason,source,edition,section))
            if issue.reason in ('inventory_superseded','edition_superseded','guide_observer_edition_unknown'):
                db.execute("UPDATE discovery SET next_at=0 WHERE key IN ('catalog',?)",(source+'/'+edition,))
        return issue.reason


def report(db,now,overdue):
    from . import marked_delivery, proposal_liveness, review, source_liveness

    totals = [dict(row) for row in db.execute('SELECT state,count(*) AS count FROM holds GROUP BY state ORDER BY state')]
    opened = db.execute("SELECT count(*) FROM holds WHERE state='open' AND last_attempt IS NULL AND first_seen<=?",(now-overdue,)).fetchone()[0]
    stalled = db.execute("SELECT count(*) FROM holds WHERE state='open' AND last_progress<=?",(now-overdue,)).fetchone()[0]
    overdue_holds = [dict(row) for row in db.execute("""SELECT h.key,h.source,h.edition,NULLIF(h.section,'') AS section,
          h.first_seen,h.last_progress,h.last_attempt,h.next_eligible,coalesce(s.status,d.status) AS section_status,
          json_extract(h.observation,'$.hold.code') AS code,
          json_extract(h.observation,'$.hold.locator.stage') AS reader_stage
        FROM holds h LEFT JOIN sections s ON (s.source,s.edition,s.section)=(h.source,h.edition,h.section)
        LEFT JOIN discovery d ON d.key=h.source||'/'||h.edition AND h.section=''
        WHERE h.state='open' AND h.first_seen<=? ORDER BY h.first_seen,h.key LIMIT 100""",(now-overdue,))]
    scopes = [dict(row) for row in db.execute("""SELECT source,edition,section,failures,error,status,last_success FROM sections
        WHERE error IS NOT NULL OR status<>'active' ORDER BY last_success LIMIT 100""")]
    catalogs = [dict(row) for row in db.execute("""SELECT key,status,error,last_scan FROM discovery
        WHERE error IS NOT NULL OR status<>'active' ORDER BY last_scan LIMIT 100""")]
    coverage = dict(db.execute("""SELECT count(*) AS knownSections,count(last_complete) AS observedSections,
        coalesce(sum(item_count),0) AS observedItems FROM sections WHERE status='active'""").fetchone())
    reader_jobs = [dict(row) for row in db.execute("""SELECT h.key,h.source,h.edition,h.state,h.first_seen,
          d.status AS scope_status,json_extract(h.observation,'$.hold.code') AS code,
          json_extract(h.observation,'$.hold.locator.stage') AS stage,
          json_extract(h.observation,'$.hold.detail.evidenceState') AS evidence_state
        FROM holds h LEFT JOIN discovery d ON d.key=h.source||'/'||h.edition
        WHERE h.section='' AND h.state='open' ORDER BY h.first_seen,h.key LIMIT 100""")]
    result={'at':now,'totals':totals,'overdueUnclaimed':opened,'overdue':overdue_holds,'stalledOpen':stalled,'coverage':coverage,
            'feedIssues':scopes,'catalogIssues':catalogs,'feedDiagnostics':feed_diagnostics(db),'editionReaderHolds':reader_jobs,
            'markedDeliveryAlarm':marked_delivery.alarm(db,now,overdue),
            'independentReviewAlarm':review.alarm(db,now,overdue),
            'providerLivenessAlarm':proposal_liveness.alarm(db,now,overdue),
             'sourceScopes':source_liveness.report(db,now,overdue)}
    from . import external_finding
    if external_finding.table_exists(db) and db.execute('SELECT 1 FROM external_scans LIMIT 1').fetchone():
        result['externalFindingAlarm']={
            'retained':db.execute('SELECT count(*) FROM external_findings').fetchone()[0],
            'sourceScopes':[dict(row) for row in db.execute('SELECT source,edition,status,error,last_scan FROM external_scans ORDER BY source,edition LIMIT 100')],
            'overdue':[dict(row) for row in db.execute("""SELECT f.finding_id,f.source,f.edition,f.first_seen,x.status,
              json_extract(f.observation,'$.issue.code') code FROM external_findings f JOIN external_scans x USING(source,edition)
              WHERE f.available=1 AND f.first_seen<=? ORDER BY f.first_seen,f.finding_id LIMIT 100""",(now-overdue,))]}
    return result


def run(db,feed,stop,*,interval,batch,overdue,once,runtime=None,external_findings=False):
    previous = None
    while not stop.is_set():
        if runtime and runtime.gate.paused():
            runtime.update('paused')
            if once:
                return
            runtime.interruptible(stop,interval)
            continue
        # Alternate discovery and section work strictly. A failing section gets
        # bounded backoff and cannot consume another section's request slot.
        for _ in range(batch):
            now = int(time.time())
            if stop.is_set():
                break
            if row := due(db,'discovery',now):
                if not supervision.perform(runtime,'discovering',lambda: catalog_step(db,feed,row,now,interval)):
                    break
            if stop.is_set():
                break
            if row := due(db,'sections',now):
                if not supervision.perform(runtime,'observing',lambda: section_step(db,feed,row,now,interval)):
                    break
        if external_findings and not stop.is_set():
            from . import external_finding
            supervision.perform(runtime,'observing',lambda: external_finding.poll(db,feed,int(time.time()),interval))
        def report_turn():
            nonlocal previous
            result = report(db,int(time.time()),overdue)
            changed = packed({key:value for key,value in result.items() if key!='at'})
            if once or changed!=previous:
                print(packed(result),flush=True)
                previous = changed

        # A local alarm scan can touch many rows on a large registry. Keep it
        # inside the same handoff boundary, without writing a heartbeat each poll.
        if runtime:
            with runtime.gate.permit() as admitted:
                if admitted:
                    report_turn()
        else:
            report_turn()
        if once:
            return
        if runtime:
            runtime.interruptible(stop,interval)
        else:
            stop.wait(interval)


def bounded(lo,hi):
    def value(text):
        number = int(text)
        if not lo<=number<=hi:
            raise argparse.ArgumentTypeError(f'expected {lo} through {hi}')
        return number
    return value


def main():
    from . import review

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,required=True,help='Private sidecar SQLite file')
    parser.add_argument('--control',type=Path,help='Operator-provisioned pause directory')
    parser.add_argument('--origin',help='Pinned observer HTTP origin on the isolated network')
    parser.add_argument('--token-file',type=Path,help='Observer token only')
    parser.add_argument('--poll-seconds',type=bounded(5,3600),default=30)
    parser.add_argument('--timeout-seconds',type=bounded(1,MAX_FEED_TIMEOUT),default=DEFAULT_FEED_TIMEOUT)
    parser.add_argument('--batch',type=bounded(1,16),default=4,help='Discovery and section request slots per poll')
    parser.add_argument('--overdue-seconds',type=bounded(60,30*86400),default=3600)
    parser.add_argument('--once',action='store_true',help='Perform one bounded polling turn')
    parser.add_argument('--external-findings',action='store_true',help='Poll independently authenticated external reviewer findings')
    parser.add_argument('--status',action='store_true',help='Read local alarms without HTTP or writes')
    parser.add_argument('--source-holds',nargs=2,metavar=('SOURCE_ID','EDITION_ID'),help='Read a paged current/historical subject hold roster')
    parser.add_argument('--after-hold-key',default='')
    parser.add_argument('--hold-limit',type=bounded(1,100),default=100)
    parser.add_argument('--evidence',nargs=2,metavar=('HOLD_KEY','EVIDENCE_ID'),help='Read exact scoped bytes on stdout')
    args = parser.parse_args()
    if args.status or args.source_holds:
        from . import source_liveness
        with closing(sqlite3.connect(args.state.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory = sqlite3.Row
            print(packed(source_liveness.hold_page(db,*args.source_holds,int(time.time()),args.after_hold_key,args.hold_limit) if args.source_holds else report(db,int(time.time()),args.overdue_seconds)))
        return
    if not args.origin or not args.token_file:
        parser.error('--origin and --token-file are required to poll')
    feed = Feed(args.origin,args.token_file,args.timeout_seconds)
    if args.evidence:
        key,evidence_id = args.evidence
        with closing(sqlite3.connect(args.state.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM holds WHERE key=? AND state='open'",(key,)).fetchone()
            if not row:
                parser.error('unknown open hold')
            data = json.loads(row['observation'])
            if evidence_id not in {spec['id'] for spec in data['evidence']}:
                parser.error('unknown evidence for the hold')
            if data['hold'].get('kind')==review.KIND and not review.current_evidence(db,row,data):
                parser.error('independent review evidence is stale')
            selected = db.execute("""SELECT capability FROM observed_evidence WHERE
               (source,edition,section,item_key,id,snapshot)=(?,?,?,?,?,?)""",
               (*scope(row),data['itemKey'],evidence_id,row['seen_snapshot'])).fetchone()
        if not selected:
            parser.error('evidence handle is stale')
        try:
            raw,headers = feed.evidence(row['source'],row['edition'],data['inventoryId'],data['itemKey'],evidence_id,
                                        row['seen_snapshot'],selected['capability'])
            if data['kind']=='readerJob':
                spec = next(spec for spec in data['evidence'] if spec['id']==evidence_id)
                if (headers.get('X-Evidence-Edition-Sha256')!=data['editionSha256'] or
                        headers.get('X-Evidence-Source-Sha256')!=spec['sourceSha256'] or
                        headers.get('X-Evidence-Representation')!=spec['kind'] or
                        headers.get('X-Evidence-Page')!=str(spec['page'])):
                    raise FeedError(409,'feed_reader_page_changed')
        except FeedError as error:
            parser.error(f'evidence read rejected ({error.reason})')
        sys.stdout.buffer.write(raw)
        return
    os.umask(0o077)
    stop = Event()
    for caught in (signal.SIGTERM,signal.SIGINT):
        signal.signal(caught,lambda *_:stop.set())
    args.state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with args.state.with_name(args.state.name+'.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('another sidecar owns this state file')
        runtime = supervision.Runtime(args.control,args.state.with_name(args.state.name+'.observer.json'),
                                      mode='read-only') if args.control else None
        if runtime:
            runtime.update('starting')
        db = supervision.open_state(runtime,stop,args.once,lambda: database(args.state))
        if db is None:
            return
        with closing(db):
            run(db,feed,stop,interval=args.poll_seconds,
                batch=args.batch,overdue=args.overdue_seconds,once=args.once,runtime=runtime,external_findings=args.external_findings)


if __name__=='__main__':
    main()

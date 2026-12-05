"""Optional delivery of broker-attested offers to the scoped producer API."""
from contextlib import closing
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import proposal_protocol as protocol
from .__main__ import Feed, FeedError, packed


PATH='/guide-delivery/v1/offers'
CONTRACT='rockingest.guide-marked-literal.v1'
CLIFF_CONTRACT='rockingest.reader-cliff-placement-offer.v1'
MIN_DELAY=60
MAX_DELAY=1800
STATUS_WINDOW=48*3600
MAX_CHECKS=96
WARN_AFTER=3600
RECEIPT_RECOVERY_POLICY='guide_marked_receipt_recovery_v1'
RECEIPT_RECOVERY_WINDOW=15*60
RECEIPT_RECOVERY_CHECKS=4
ASSEMBLY_HELD='guide_marked_ordinary_assembly_held'
TRANSIENT=frozenset((0,408,425,429,500,502,503,504))
UNCHANGED=frozenset(('guide_marked_already_verified','guide_marked_owner_already_has_value'))
ACTIVE=frozenset(('ready','running','waiting'))
PUBLICATIONS=frozenset(('unconfirmed','pending_human_review','accepted_not_displayed','displayed_marked',
                        'displayed_unmarked','displayed_other_mark','replaced','withdrawn'))
DISPLAY=frozenset(('offer_value','different_value','empty','unconfirmed'))
WATCH=frozenset(('awaiting_submission','queued','running','waiting','retrying','owner_acknowledged',
                 'pending_human_review','accepted_not_displayed','displayed_marked','displayed_other_mark','displayed_unmarked'))
SCHEMA="""
CREATE TABLE IF NOT EXISTS marked_offers(
 key TEXT PRIMARY KEY, body TEXT NOT NULL, next_at INTEGER NOT NULL,
 runs INTEGER NOT NULL DEFAULT 0, receipt TEXT);
CREATE TABLE IF NOT EXISTS marked_delivery_checks(
 key TEXT PRIMARY KEY REFERENCES marked_offers(key), first_seen INTEGER NOT NULL, age_basis TEXT NOT NULL,
 retained_at INTEGER NOT NULL, deadline INTEGER NOT NULL, next_at INTEGER,
 checks INTEGER NOT NULL DEFAULT 0, checked_at INTEGER, state TEXT NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS marked_delivery_checks_due ON marked_delivery_checks(next_at,key) WHERE next_at IS NOT NULL;
"""


def status_code(value):
    return value if isinstance(value,str) and re.fullmatch(r'[a-z0-9_][a-zA-Z0-9_.:>\-]{0,159}',value) else None


def first_seen(db,target,retained_at):
    if target:
        found=db.execute("""SELECT min(first_seen) FROM (
            SELECT first_seen FROM proposal_admission WHERE target_key=?
            UNION ALL SELECT first_seen FROM holds WHERE key=?
            UNION ALL SELECT first_seen FROM proposal_targets WHERE key=?)""",(target,target,target)).fetchone()[0]
        if found is not None:
            return min(found,retained_at),'source_hold'
    return retained_at,'retained_offer'


def start(db,key,target,retained_at,initial,checks=0,now=None):
    since,basis=first_seen(db,target,retained_at)
    if now is None:
        now=retained_at
    result={'offerKey':key,'state':'awaiting_submission'}
    if initial:
        try:
            result=interpret(key,initial,{})
        except FeedError:
            result['lastError']={'httpStatus':409,'reason':'guide_marked_legacy_status_unavailable'}
    state=result['state']
    if initial and initial.get('state')=='submission_failed':
        # A failed old transport may have lost the acknowledgement. Replay
        # the same offer under a new bounded observation window.
        state=result['state']='retrying'
    next_at=now if state in WATCH else None
    db.execute("""INSERT OR IGNORE INTO marked_delivery_checks
        (key,first_seen,age_basis,retained_at,deadline,next_at,checks,state,result) VALUES(?,?,?,?,?,?,?,?,?)""",
        (key,since,basis,retained_at,now+STATUS_WINDOW,next_at,min(checks,MAX_CHECKS-1),state,packed(result)))


def resume_legacy(db,now):
    rows=db.execute("""SELECT o.* FROM marked_offers o LEFT JOIN marked_delivery_checks c ON c.key=o.key
        WHERE c.key IS NULL ORDER BY o.next_at,o.key""").fetchall()
    for row in rows:
        offer=json.loads(row['body'])['offer']
        prior=db.execute('SELECT target_key,observed_at FROM proposal_results WHERE key=?',(offer.get('jobKey'),)).fetchone()
        retained_at=min(now,prior['observed_at'] if prior else row['next_at'])
        start(db,row['key'],prior['target_key'] if prior else None,retained_at,
              json.loads(row['receipt']) if row['receipt'] else None,row['runs'],now)
    # Earlier observer builds used delivered for a receipt alone. Retain the
    # acceptance and start one observation window for its owner publication.
    db.execute("""UPDATE marked_delivery_checks SET state='owner_acknowledged',next_at=?,deadline=?,
        checks=0,result=json_set(result,'$.state','owner_acknowledged','$.ownerAcknowledged',json('true'))
        WHERE state='delivered' AND json_type(result,'$.receipt')='object'""",(now,now+STATUS_WINDOW))
    for row in db.execute("""SELECT * FROM marked_delivery_checks WHERE state='blocked' AND next_at IS NULL
        AND json_extract(result,'$.reason')=? AND json_type(result,'$.receiptRecovery') IS NULL""",
        (ASSEMBLY_HELD,)).fetchall():
        result=json.loads(row['result'])
        if recoverable_block(result):
            begin_receipt_recovery(db,row,result,now,now,row['checks'])


def recoverable_block(result):
    """The producer's old empty assembly hold can hide an exact lost acknowledgement."""
    return (result.get('state')=='blocked' and result.get('jobState')=='blocked' and
            result.get('reason')==ASSEMBLY_HELD and offer_id(result.get('jobId')) and
            result.get('ordinaryErrors')==[] and result.get('additionalOrdinaryErrors',0)==0 and
            not result.get('receipt') and not result.get('retryBudgetExhausted'))


def begin_receipt_recovery(db,row,result,now,next_at,checks):
    recovery={'policy':RECEIPT_RECOVERY_POLICY,'state':'checking','startedAt':now,'deadline':now+RECEIPT_RECOVERY_WINDOW,
              'previousChecks':checks,'previousDeadline':row['deadline'],'previousReason':result['reason'],
              'previousCheckedAt':now if row['checks']<checks else row['checked_at']}
    db.execute('UPDATE marked_delivery_checks SET state=?,deadline=?,next_at=?,result=? WHERE key=?',
               (result['state'],now+STATUS_WINDOW,next_at,packed({**result,'receiptRecovery':recovery}),row['key']))


def retain(db,signed,case,record,now):
    """Keep the write capability out of ordinary proposal receipts and export."""
    if not isinstance(signed,dict) or set(signed)!={'offer','signature'} or not protocol.checksum(signed['signature']):
        return
    offer=signed['offer']
    if (not isinstance(offer,dict) or offer.get('contract') not in (CONTRACT,CLIFF_CONTRACT) or offer.get('jobKey')!=record['key']
            or any(offer.get(k)!=case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field'))
            or (offer.get('native') or {}).get('attemptId')!=(record.get('provider') or {}).get('attemptId')):
        return
    body=packed(signed)
    if len(body.encode())<=18_000:
        key=protocol.digest(offer)
        if db.execute('INSERT OR IGNORE INTO marked_offers(key,body,next_at) VALUES(?,?,?)',
                      (key,body,now)).rowcount:
            start(db,key,case.get('targetKey'),now,None)


def offer_id(value):
    try:
        return isinstance(value,str) and protocol.identifier(value)==value
    except ValueError:
        return False


def invalid():
    return FeedError(409,'guide_marked_producer_receipt_invalid')


def publication_status(raw):
    observed=raw.get('ownerPublication')
    if observed is None:
        return {'state':'unconfirmed','effectiveDescription':'unconfirmed'}
    if (not isinstance(observed,dict) or observed.get('state') not in PUBLICATIONS or
            observed.get('effectiveDescription') not in DISPLAY):
        raise invalid()
    state=observed['state']
    effective=observed['effectiveDescription']
    if state.startswith('displayed_') and effective!='offer_value':
        raise invalid()
    result={'state':state,'effectiveDescription':effective}
    for key in ('currentOwnerRevisionId','pendingRequestId'):
        if key in observed:
            if not offer_id(observed[key]):
                raise invalid()
            result[key]=observed[key]
    if state=='pending_human_review' and ('pendingRequestId' not in result or 'currentOwnerRevisionId' not in result):
        raise invalid()
    return result


def cliff_publication(raw):
    placement = raw.get('ownerCliffPlacement')
    if not isinstance(placement,dict) or placement.get('state') not in PUBLICATIONS-{'pending_human_review'} or \
            set(placement)-{'state','currentOwnerRevisionId','effectiveCliffId'}:
        raise invalid()
    if ('currentOwnerRevisionId' in placement and not offer_id(placement['currentOwnerRevisionId']) or
            'effectiveCliffId' in placement and not offer_id(placement['effectiveCliffId']) or
            placement['state'].startswith('displayed_') and not all(
                field in placement for field in ('currentOwnerRevisionId','effectiveCliffId'))):
        raise invalid()
    return placement


def reader_status(raw):
    observed=raw.get('readerReconciliation')
    if observed is None:
        return None
    if not isinstance(observed,dict) or observed.get('state') not in ('pending','agreed','disagreed','replaced'):
        raise invalid()
    result={'state':observed['state']}
    for key in ('readerRevisionId','engineeringItemId'):
        if key in observed:
            if not offer_id(observed[key]):
                raise invalid()
            result[key]=observed[key]
    if result['state']!='pending' and 'readerRevisionId' not in result:
        raise invalid()
    return result


def interpret(key,raw,previous):
    """Project only a matching admission, job status and complete durable receipt."""
    if not isinstance(raw,dict) or raw.get('offerKey')!=key or raw.get('state') not in ('queued','unchanged','held'):
        raise invalid()
    state=raw['state']
    reason=status_code(raw.get('reason'))
    job=raw.get('jobId')
    if previous.get('jobId') and job!=previous['jobId']:
        raise invalid()
    if state!='queued':
        if job is not None or raw.get('receipt'):
            raise invalid()
        return {'offerKey':key,'state':state,'reason':reason}
    if not offer_id(job):
        raise invalid()
    job_status=raw.get('jobState',previous.get('jobState'))
    if job_status is not None and (not isinstance(job_status,str) or
                                   job_status not in ACTIVE|{'blocked','completed','superseded'}):
        raise invalid()
    reason=status_code(raw.get('jobReason')) or reason
    errors=raw.get('ordinaryErrors',[])
    if not isinstance(errors,list):
        raise invalid()
    allowed=list(dict.fromkeys(code for value in errors[:12] if (code:=status_code(value))))
    extra=raw.get('additionalOrdinaryErrors',0)
    extra=extra if type(extra) is int and 0<=extra<=100_000 else 0
    due=raw.get('jobDueAt')
    due=due if type(due) is int and 0<=due<=2**53-1 else None
    result={'offerKey':key,'state':'queued','jobId':job,'jobState':job_status,'reason':reason,
            'ordinaryErrors':allowed,'additionalOrdinaryErrors':extra+len(errors)-len(allowed)}
    if due is not None:
        result['jobDueAt']=due
    if raw.get('retryBudgetExhausted') is True:
        result['retryBudgetExhausted']=True
    receipt=raw.get('receipt',{})
    if not isinstance(receipt,dict):
        raise invalid()
    if receipt:
        fields=('deliveryId','revisionId','factRevisionId','payloadSha256')
        if not all(offer_id(receipt.get(k)) for k in fields[:3]) or not protocol.checksum(receipt.get('payloadSha256')):
            raise invalid()
        retained=previous.get('receipt')
        if retained and any(retained.get(k)!=receipt[k] for k in fields):
            raise invalid()
        held={k:receipt[k] for k in fields}
        receipt_id=receipt.get('receiptId')
        if receipt_id is not None and (not offer_id(receipt_id) or retained and retained.get('receiptId',receipt_id)!=receipt_id):
            raise invalid()
        if receipt_id is not None or (retained or {}).get('receiptId'):
            held['receiptId']=receipt_id or retained['receiptId']
        is_cliff = 'ownerCliffPlacement' in raw
        publication = cliff_publication(raw) if is_cliff else publication_status(raw)
        reader=reader_status(raw)
        state=publication['state'] if publication['state']!='unconfirmed' else 'owner_acknowledged'
        result.update(state=state,receipt=held,ownerAcknowledged=True,audiencePublication='not_observed',
                      **({'ownerCliffPlacement':publication} if is_cliff else {'ownerPublication':publication}))
        if reader:
            result['readerReconciliation']=reader
    elif previous.get('receipt'):
        raise invalid()
    elif job_status=='completed':
        result['state']='unchanged' if reason in UNCHANGED else 'status_unconfirmed'
        if result['state']=='status_unconfirmed':
            result['reason']='guide_marked_completed_without_owner_receipt'
    elif job_status=='blocked':
        result['state']='waiting' if due is not None else 'blocked'
    elif job_status in ('running','waiting','superseded'):
        result['state']=job_status
    return result


class Submitter(Feed):
    def submit(self,key,body):
        req=Request(self.origin+PATH,data=body.encode(),method='POST',headers={
            'X-Guide-Delivery-Token':self.header['X-Guide-Observer-Token'],'Content-Type':'application/json'})
        try:
            with self.opener.open(req,timeout=self.timeout) as response:
                raw=self.body(response,4096,time.monotonic()+self.timeout)
        except HTTPError as error:
            with closing(error):
                try:
                    reason=json.loads(self.body(error,4096,time.monotonic()+self.timeout)).get('error')
                except (FeedError,ValueError,TypeError,AttributeError,OSError):
                    reason=None
            safe=reason if isinstance(reason,str) and re.fullmatch(r'guide_marked_[a-z0-9_]{1,100}',reason) else (
                'guide_marked_http_error')
            raise FeedError(error.code,safe) from None
        except (URLError,TimeoutError,OSError):
            raise FeedError(0,'guide_marked_producer_unreachable') from None
        return json.loads(raw)


def step(db,submitter,now):
    row=db.execute("""SELECT c.*,o.body FROM marked_delivery_checks c JOIN marked_offers o USING(key)
        WHERE c.next_at<=? ORDER BY c.next_at,c.key LIMIT 1""",(now,)).fetchone()
    if not row:
        return
    previous=json.loads(row['result'])
    recovery=previous.get('receiptRecovery')
    checking=bool(recovery and recovery['state']=='checking')
    checks=row['checks']-(recovery['previousChecks'] if recovery else 0)
    if checking and (now>=recovery['deadline'] or checks>=RECEIPT_RECOVERY_CHECKS):
        save(db,row['key'],{**previous,'receiptRecovery':{**recovery,'state':'exhausted'},
                           'lastError':{'reason':'guide_marked_receipt_recovery_exhausted'}},None)
        return 'guide_marked_receipt_recovery_exhausted'
    if now>=row['deadline'] or checks>=MAX_CHECKS:
        save(db,row['key'],{**previous,'state':previous['state'] if previous.get('receipt') else 'status_unconfirmed','lastError':{
            'reason':'guide_marked_status_budget_exhausted'}},None)
        return 'guide_marked_status_budget_exhausted'
    deadline=recovery['deadline'] if checking else row['deadline']
    delay=min(MAX_DELAY,MIN_DELAY*2**min(6,checks))
    scheduled=min(deadline,now+delay)
    # Reserve the next slot before sending. A killed process leaves an exact
    # pending replay and its backoff on disk, even if the owner committed.
    with db:
        db.execute('UPDATE marked_delivery_checks SET next_at=?,checked_at=?,checks=checks+1 WHERE key=?',
                   (scheduled,now,row['key']))
    failed=False
    try:
        result=interpret(row['key'],submitter.submit(row['key'],row['body']),previous)
    except (FeedError,ValueError,TypeError) as error:
        failed=True
        status=error.status if isinstance(error,FeedError) else 422
        reason=status_code(error.reason) if isinstance(error,FeedError) else None
        terminal=previous['state'] if previous.get('receipt') else (
            'status_unconfirmed' if previous.get('jobId') else 'submission_failed')
        result={**previous,'state':'retrying' if status in TRANSIENT and not previous.get('receipt') else terminal,
                'lastError':{'httpStatus':status,'reason':reason or 'guide_marked_producer_receipt_invalid'}}
        if checking:
            result['state']=previous['state']
        if status not in TRANSIENT:
            if checking:
                result['receiptRecovery']={**recovery,'state':'stopped'}
            save(db,row['key'],result,None)
            return result['state']
    if checking:
        if failed or recoverable_block(result):
            save(db,row['key'],{**result,'receiptRecovery':recovery},scheduled)
            return result['state']
        outcome='receipt_observed' if result.get('receipt') else 'producer_status_changed'
        recovery={**recovery,'state':outcome}
        scheduled=min(row['deadline'],now+delay)
    elif not recovery and recoverable_block(result):
        with db:
            begin_receipt_recovery(db,row,result,now,now+MIN_DELAY,row['checks']+1)
        return 'checking_owner_receipt'
    if recovery:
        result['receiptRecovery']=recovery
    if result['state'] in WATCH:
        wake=result.get('jobDueAt') or scheduled
        next_at=min(row['deadline'],now+MAX_DELAY,max(wake,scheduled))
    else:
        next_at=None
    save(db,row['key'],result,next_at)
    return result['state']


def save(db,key,result,next_at):
    with db:
        db.execute('UPDATE marked_delivery_checks SET state=?,result=?,next_at=? WHERE key=?',
                   (result['state'],packed(result),next_at,key))


def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='marked_delivery_checks'").fetchone() is not None


def details(row,now=None):
    result={**json.loads(row['result']),'firstSeen':row['first_seen'],'ageBasis':row['age_basis'],
            'offerRetainedAt':row['retained_at'],'checkedAt':row['checked_at'],'nextCheckAt':row['next_at'],
            'checks':row['checks'],'statusDeadline':row['deadline']}
    if now is not None:
        result['holdAgeSeconds']=max(0,now-row['first_seen'])
    return result


def alarm(db,now,overdue):
    if not exists(db):
        return {'overdueCount':0,'offers':[]}
    where="""FROM marked_delivery_checks
        WHERE state NOT IN ('displayed_unmarked','unchanged','withdrawn','replaced') AND first_seen<=?"""
    limit=now-overdue
    count=db.execute('SELECT count(*) '+where,(limit,)).fetchone()[0]
    return {'overdueCount':count,'offers':[details(row) for row in db.execute(
        'SELECT * '+where+' ORDER BY first_seen,key LIMIT 100',(limit,))]}


def export(db,now,limit,after):
    if not exists(db):
        legacy=[]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='marked_offers'").fetchone():
            legacy=[dict(row) for row in db.execute("""SELECT CASE json_extract(receipt,'$.state')
                WHEN 'queued' THEN 'queued' WHEN 'held' THEN 'held' WHEN 'unchanged' THEN 'unchanged'
                WHEN 'submission_failed' THEN 'submission_failed' ELSE 'awaiting_submission' END AS state,
                count(*) AS count FROM marked_offers GROUP BY 1 ORDER BY 1""")]
        return {'markedDeliveryStates':legacy}
    rows=db.execute('SELECT rowid,* FROM marked_delivery_checks WHERE rowid>? ORDER BY rowid LIMIT ?',(after,limit)).fetchall()
    return {'markedDeliveryStates':[dict(r) for r in db.execute(
        'SELECT state,count(*) AS count FROM marked_delivery_checks GROUP BY state ORDER BY state')],
        'markedDelivery':{'offers':[details(row,now) for row in rows],'nextAfter':rows[-1]['rowid'] if rows else after,
                          'alarm':alarm(db,now,WARN_AFTER)}}

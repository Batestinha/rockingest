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
MAX_ATTEMPTS=4
SCHEMA="""
CREATE TABLE IF NOT EXISTS marked_offers(
 key TEXT PRIMARY KEY, body TEXT NOT NULL, next_at INTEGER NOT NULL,
 runs INTEGER NOT NULL DEFAULT 0, receipt TEXT);
CREATE INDEX IF NOT EXISTS marked_offers_due ON marked_offers(next_at,key) WHERE receipt IS NULL;
"""


def retain(db,signed,case,record,now):
    """Keep the write capability out of ordinary proposal receipts and export."""
    if not isinstance(signed,dict) or set(signed)!={'offer','signature'} or not protocol.checksum(signed['signature']):
        return
    offer=signed['offer']
    if (not isinstance(offer,dict) or offer.get('contract')!=CONTRACT or offer.get('jobKey')!=record['key']
            or any(offer.get(k)!=case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field'))
            or (offer.get('native') or {}).get('attemptId')!=(record.get('provider') or {}).get('attemptId')):
        return
    body=packed(signed)
    if len(body.encode())<=18_000:
        db.execute('INSERT OR IGNORE INTO marked_offers(key,body,next_at) VALUES(?,?,?)',
                   (protocol.digest(offer),body,now))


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
        result=json.loads(raw)
        if (not isinstance(result,dict) or result.get('offerKey')!=key or
                result.get('state') not in ('queued','unchanged','held')):
            raise FeedError(409,'guide_marked_producer_receipt_invalid')
        return {k:result[k] for k in ('offerKey','state','reason','jobId') if k in result}


def step(db,submitter,now):
    row=db.execute("""SELECT * FROM marked_offers WHERE receipt IS NULL AND next_at<=?
        AND runs<? ORDER BY next_at,key LIMIT 1""",(now,MAX_ATTEMPTS)).fetchone()
    if not row:
        return
    runs=row['runs']+1
    try:
        result=submitter.submit(row['key'],row['body'])
    except (FeedError,ValueError,TypeError) as error:
        status=error.status if isinstance(error,FeedError) else 422
        reason=error.reason if isinstance(error,FeedError) else 'guide_marked_producer_receipt_invalid'
        if runs<MAX_ATTEMPTS and status in (0,408,425,429,500,502,503,504):
            with db:
                db.execute('UPDATE marked_offers SET runs=?,next_at=? WHERE key=?',
                           (runs,now+30*2**runs,row['key']))
            return
        result={'offerKey':row['key'],'state':'submission_failed','reason':reason,'httpStatus':status}
    with db:
        db.execute('UPDATE marked_offers SET runs=?,receipt=? WHERE key=? AND receipt IS NULL',
                   (runs,packed(result),row['key']))

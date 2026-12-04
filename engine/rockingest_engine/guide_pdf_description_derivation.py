"""Derive a literal from a reopened PDF without replacing the native receipt."""
from hashlib import sha256

from fastapi import HTTPException

from rockingest_guide_observer import pdf_recheck, proposal_protocol as protocol

from . import guide_literal_offer


def evidence_projection(row):
    return {k:row[k] for k in ('evidenceId','itemKey','readSha256','sourceSha256','representation','readFrame') if k in row}


def derive(case,receipt,refs,records,skips):
    if not pdf_recheck.scoped(case) or not (attempt:=pdf_recheck.predecessor(receipt)):
        return None
    if (skips or len(records)!=len(refs) or len({ref['snapshot'] for ref in refs})!=1 or
            sorted(map(evidence_projection,records),key=lambda r:r['evidenceId'])!=
            sorted(receipt.get('evidence',[]),key=lambda r:r['evidenceId'])):
        return None
    loc=case.get('sourceLocation',{})
    if set(loc)!=guide_literal_offer.LOCATION:
        return None
    output=receipt['output']
    cite,=output['citations']
    pages=[record for record in records if record['kind']=='pdfText' and record['evidenceId']==cite['evidenceId'] and
           record['representation']=='page-text' and record['itemKey']==loc['captureItemKey']]
    images=[record for record in records if record['kind']=='image' and record['representation']=='page-image' and
            record['itemKey']==loc['captureItemKey'] and record.get('readFrame')]
    if len(pages)!=1 or len(images)!=1 or len(records)!=2:
        return None
    page,=pages
    raw=page.get('nativePageText')
    if not raw or sha256(raw).hexdigest()!=page['readSha256'] or page['readSha256']!=page['sourceSha256']:
        return None
    quote=cite['quote']
    span=loc['byteSpan']
    if not isinstance(span,list) or len(span)!=2 or not all(type(offset) is int for offset in span):
        return None
    start,end=span
    encoded=quote.encode()
    if raw[start:end]!=encoded or raw.find(encoded)!=start or raw.find(encoded,start+1)!=-1:
        return None
    # This is the existing marked admission's pure source check. It requires a unique
    # numbered entry and whole description plus the same accounting key and byte span.
    from .guide_marked_delivery import literal

    try:
        literal(raw,{**case,'location':loc,'quote':quote},page['itemKey'])
    except HTTPException:
        return None
    if protocol.check(case,output,records)!=receipt['checks']:
        return None
    derived={**output,'value':raw[start:end].decode()}
    checks=protocol.check(case,derived,records)
    if checks['status']!='literal_supported':
        return None
    return {'policy':pdf_recheck.POLICY,'originalReceiptSha256':protocol.digest(receipt),
            'nativeAttemptId':attempt,'output':derived,'checks':checks}

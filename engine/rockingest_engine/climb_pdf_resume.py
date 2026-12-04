"""Recognize already committed numbered-PDF deliveries against a fresh owner snapshot."""
from typing import NamedTuple


class LegacyTimeoutBasis(NamedTuple):
    current: str
    previous: str


class TextOnlyReaderBasis(NamedTuple):
    current: str
    previous: str
    whole_source_sha256: str


def evidence_bases(reader, candidate):
    from .fact_revisions import wire_digest
    proof = [candidate['evidenceRevisionIds'],candidate['mediaSha256'],
             candidate.get('requirementProofs'),candidate.get('humanReview')]
    if isinstance(reader,LegacyTimeoutBasis):
        return wire_digest([reader.current,*proof]),wire_digest([reader.previous,*proof])
    if isinstance(reader,TextOnlyReaderBasis):
        source=(candidate.get('_letteredTextOnly') or {}).get('sha256')
        previous=wire_digest([reader.previous,*proof]) if source==reader.whole_source_sha256 else None
        return wire_digest([reader.current,*proof]),previous
    return wire_digest([reader,*proof]),None


def record_content(record):
    return {key:value for key,value in record.items() if key!='revision'}


def contribution(state, source, record, *, exact=False):
    key = f'rocksuite:{source}:{record["id"]}'
    matching = [item for item in (state.get('contributions') or []) if item['key']==key and not item['withdrawn']]
    if len(matching)!=1:
        return None
    [current] = matching
    revision = record['revision']
    if current['revision']<revision or (exact and current['revision']!=revision):
        return None
    return current


def parking_projection(fields):
    projection = {key:value for key,value in fields.items() if key not in ('sectorIds','sources','spatial')}
    projection['spatial'] = {key:value for key,value in (fields.get('spatial') or {}).items() if key!='evidenceIds'}
    return projection


def parking_links(after, before, state, source):
    """The wider parking projection is already carried by this source's accepted contribution."""
    if 'referenceRevision' in before or 'referenceRevision' in after:
        return False
    current = contribution(state,source,before)
    if not current:
        return False
    original, proposed = before['fields'],after['fields']
    if record_content(before)!={**after,'fields':{**proposed,'sectorIds':original.get('sectorIds',[])}}:
        return False
    old, wanted = (set(fields.get('sectorIds',[])) for fields in (original,proposed))
    live = state['record']
    owned = current['fields']
    projection = parking_projection(proposed)
    agreed = parking_projection({key:live.get(key) for key in proposed})
    return (old<=wanted<=set(owned.get('sectorIds',[])) and wanted<=set(live.get('sectorIds',[])) and
            projection==parking_projection(owned)==agreed)


def region_reference(after, before, state, source):
    """The same live region serves as a reference without making any new source claim."""
    from .climb_assembly import context_reference
    live = state['record']
    if after!=context_reference(live) or any(before['fields'].get(key)!=live.get(key) for key in ('kind','name','parentId')):
        return False
    return 'referenceRevision' in before or contribution(state,source,before) is not None


def support_is_current(after, before, state, source):
    held = state['record']
    if after['fields']['kind']!=held.get('kind') or before['fields']['kind']!=held.get('kind') or held.get('stage')=='ARCHIVED':
        return False
    if record_content(before)==after:
        if 'referenceRevision' in before:
            return before['referenceRevision']==held['revision']
        accepted = contribution(state,source,before)
        if accepted and accepted['fields']==before['fields']:
            return True
    if held['kind']=='PARKING':
        return parking_links(after,before,state,source)
    if held['kind']=='REGION':
        return region_reference(after,before,state,source)
    return False


def already_committed(version, candidate, owner, head, last, approvals, sources, assessments, *, previous_basis=None):
    """Only reuse the same source edition, evidence, and exact accepted owner head."""
    if not last or not head or not candidate.get('numberedPdfBasis') or candidate['retireLegacyContext']:
        return False
    retained_basis = last.get('numbered_pdf_basis')
    if not retained_basis or retained_basis not in (candidate['numberedPdfBasis'],previous_basis):
        return False
    from .fact_revisions import wire_digest
    payload, receipt = last['payload'],last['receipt'] or {}
    source = str(version['source_id'])
    climb = candidate['id']
    if (payload.get('operation')!='UPSERT' or head.get('operation')!='UPSERT' or payload.get('climbId')!=climb or
            head.get('climb_id')!=climb or source!=owner.get('sourceId') or payload.get('sourceId')!=source or
            payload.get('sourceDocumentId')!=str(version['id']) or payload.get('sourceSha256')!=version['sha256'] or
            payload['revisionId']!=str(head['revision_id']) or str(payload['revision'])!=str(head['revision']) or
            payload['idempotencyKey']!=str(last['id']) or receipt.get('payloadSha256')!=last['payload_sha256'] or
            wire_digest(payload)!=last['payload_sha256'] or
            any(receipt.get(key)!=payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')) or
            payload['approvals']!=approvals or payload['sources']!=sources or payload['assembly']['assessmentIds']!=assessments):
        return False
    before = {item['id']:item for item in payload['records']}
    after = {item['id']:item for item in candidate['records']}
    if (len(before)!=len(payload['records']) or len(after)!=len(candidate['records']) or
            before.keys()!=after.keys() or climb not in before or before.keys()-{climb}!=set(head['context_ids'])):
        return False
    held = {item['record']['id']:item for item in owner['records']}
    if not after.keys()<=held.keys() or after[climb]!=record_content(before[climb]):
        return False
    current = contribution(held[climb],source,before[climb],exact=True)
    if (held[climb]['record'].get('stage')=='ARCHIVED' or not current or current['fields']!=before[climb]['fields']):
        return False
    return all(support_is_current(record,before[key],held[key],source) for key,record in after.items() if key!=climb)

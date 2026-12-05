"""Bounded downstream owner refusal evidence, never an acceptance or retry permit."""
from uuid import UUID
import re

from .db import audit
from .fact_revisions import wire_digest

APPROACH = 'approach_valhalla_verification_required'
CONTRACT = 'rockingest.owner-approach-refusal.v1'
ACTION = 'rocksuite.climb_delivery.owner_refused'
REASONS = frozenset(('receipt_unknown','receipt_source_mismatch','graph_mismatch','outside_coverage',
                     'stretch_mismatch','chain_broken','geometry_mismatch','route_mismatch'))
BODY_LIMIT = 8192
SHA = re.compile(r'[0-9a-f]{64}\Z')
CODE = re.compile(r'[A-Za-z0-9_:-]{1,120}\Z')


def machine_code(value):
    return value if isinstance(value,str) and CODE.fullmatch(value) else None


# Stable diagnostics from the shared owner Rules 7–9 and its explicit
# capability checks. This is a display/audit vocabulary, not a second validator.
# A future unknown rule is still a terminal generic refusal, without copying
# arbitrary response strings or treating them as a verified rule.
RULE_CONTRACT = 'rockingest.owner-rule-refusal.v1'
RULE_ERROR = 'climb_rules_refused'
RULE_RECEIPT_PENDING = 'owner_rule_refusal_receipt_pending'
DOCUMENTARY_DISABLED='documentary_photos_disabled'
DOCUMENTARY_HELD='owner_documentary_capability_held'
CAPABILITY_RECHECK_SECONDS=900

RULE_REASONS = frozenset(("""
    approach_assessment_required approach_classification_evidence_required approach_distance_mismatch
    approach_not_stated_evidence_required approach_passage_climb_scope approach_passage_evidence_required
    approach_passage_off_walk approach_passage_origin approach_passages_disabled approach_rocks_disabled
    approach_stated_preference_evidence_required approach_trace_comparison_required
    climb_container_ancestry_required climb_missing_element_unverified climb_pending_assessment_evidence_required
    climb_pending_assessment_scope_conflict climb_pending_line_conflicting_assertion climb_pending_line_evidence_required
    climb_pending_line_scope_conflict climb_pending_location_conflicting_assertion climb_pending_map_scope_conflict
    climb_physical_rock_required climb_preparation_rules_required climb_processing_not_allowed climb_rock_kind_mismatch
    climb_whereabouts_required complete_sector_access_required complete_sector_requires_connected_approach
    container_boundary_evidence_required container_map_absence_unverified container_neighbour_evidence_required
    container_original_maps_required container_pending_map_conflicting_assertion container_preparation_required
    documentary_photo_source_binding documentary_photos_disabled duplicate_container_same_source delivered_alias_owned_elsewhere
    estimated_parking_evidence_required guide_approach_evidence_required guide_drawing_source_binding
    guide_drawings_disabled guide_spread_continuity_required marked_cliff_placement_disabled
    marked_cliff_placement_evidence_required marked_cliff_placement_invalid marked_public_review_disabled
    marked_publication_disposition_invalid one_stated_preferred_approach original_topo_binding original_topo_cannot_receive_overlay
    pending_source_assessments_disabled pending_source_lines_disabled rock_position_evidence_required
    sector_access_completeness_conflict sector_access_completeness_required sector_access_references_invalid
    shared_guide_trail_binding_required sketch_parking_evidence_required sketch_parkings_disabled
    source_contribution_v2_required topo_clean_display_required topo_preparation_required topo_source_binding
    topo_verification_required unverified_field_evidence_not_supported unverified_field_not_markable
    unverified_field_not_stated unverified_path_repeated unverified_readings_disabled unverified_whereabouts
""").split())


def rule_detail(body):
    if not isinstance(body,dict) or body.get('error')!=RULE_ERROR:
        return None
    reason=body.get('reason')
    return {'error':RULE_ERROR,**({'reason':reason} if isinstance(reason,str) and reason in RULE_REASONS else {})}


def rule(status, body, row):
    """An authenticated owner 422 refusal for this immutable payload; never a receipt."""
    detail=rule_detail(body)
    if status!=422 or detail is None or detail.get('reason')=='unverified_readings_disabled':
        return None
    try:
        payload=row['payload']
        key,source,edition,assembly=(str(row[k]) for k in ('id','source_id','version_id','assembly_id'))
        digest=row['payload_sha256']
        if (not all(uuid_text(v) for v in (key,source,edition,assembly,payload.get('revisionId')))
                or not sha(digest) or wire_digest(payload)!=digest or
                payload.get('idempotencyKey')!=key or (payload.get('assembly') or {}).get('id')!=assembly or
                payload.get('sourceId')!=source or payload.get('sourceDocumentId')!=edition or
                not sha(payload.get('sourceSha256')) or payload.get('climbId')!=row['climb_id'] or
                not record_id(row['climb_id']) or type(row['revision']) is not int or not 1<=row['revision']<=9007199254740991
                or payload.get('revision')!=row['revision']):
            return None
        reason=detail.get('reason',RULE_ERROR)
        return {'contract':RULE_CONTRACT,'httpStatus':422,'code':reason,'reason':reason,'ownerError':RULE_ERROR,
                'sourceId':source,'editionId':edition,'sourceSha256':payload['sourceSha256'],
                'deliveryId':key,'climbId':row['climb_id'],'recordId':row['climb_id'],'revision':row['revision'],
                'revisionId':payload['revisionId'],'assemblyId':assembly,'payloadSha256':digest}
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return None


def response_body(response, *, limit=BODY_LIMIT):
    """Never project body text, unknown keys or an over-limit response."""
    try:
        if len(response.content) > limit:
            return {}
        value = response.json()
        return value if isinstance(value,dict) else {}
    except (ValueError,AttributeError,TypeError):
        return {}


def uuid_text(value):
    try:
        return isinstance(value,str) and str(UUID(value)) == value
    except (ValueError,AttributeError):
        return False


def record_id(value):
    return isinstance(value,str) and 0<len(value)<=512 and not any(c.isspace() or ord(c)<32 or ord(c)==127 for c in value)


def sha(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def approach(status, body, row):
    """The detail is useful only if it names this exact sent contribution.

    Validate the producer's immutable sealed identity and the owner's exact
    source/idempotency/record/chunk selector. The owner cannot attribute a
    rejection to a reference-only record or a sibling's unrelated chunk.
    """
    if status != 409 or not isinstance(body,dict) or body.get('error') != APPROACH:
        return None
    detail = body.get('detail')
    if not isinstance(detail,dict):
        return None
    try:
        payload = row['payload']
        key,source,edition,assembly = (str(row[k]) for k in ('id','source_id','version_id','assembly_id'))
        digest = row['payload_sha256']
        if (not all(uuid_text(v) for v in (key,source,edition,assembly,payload.get('revisionId'))) or
                not sha(digest) or wire_digest(payload)!=digest or payload.get('operation')!='UPSERT' or
                payload.get('idempotencyKey')!=key or (payload.get('assembly') or {}).get('id')!=assembly or payload.get('sourceId')!=source or
                payload.get('sourceDocumentId')!=edition or not sha(payload.get('sourceSha256')) or
                payload.get('climbId')!=row['climb_id'] or not record_id(row['climb_id']) or
                type(row['revision']) is not int or not 1<=row['revision']<=9007199254740991 or payload.get('revision')!=row['revision']):
            return None
        if detail.get('sourceSystem')!='ROCKINGEST' or detail.get('sourceId')!=source or detail.get('idempotencyKey')!=key:
            return None
        reason,record = detail.get('reason'), detail.get('recordId')
        if not isinstance(reason,str) or reason not in REASONS or not record_id(record):
            return None
        records = payload.get('records')
        if not isinstance(records,list) or len(records)>256:
            return None
        selected = [r for r in records if isinstance(r,dict) and r.get('id')==record]
        if len(selected)!=1 or 'referenceRevision' in selected[0]:
            return None
        fields=selected[0].get('fields')
        if not isinstance(fields,dict) or fields.get('kind')!='PATH_SEGMENT':
            return None
        comparisons=fields.get('traceComparisons',[])
        if not isinstance(comparisons,list) or len(comparisons)>4096:
            return None
        witness={'contract':CONTRACT,'httpStatus':409,'code':APPROACH,'reason':reason,'sourceId':source,
                 'editionId':edition,'sourceSha256':payload['sourceSha256'],'deliveryId':key,
                 'climbId':row['climb_id'],'revision':row['revision'],'revisionId':payload['revisionId'],
                 'assemblyId':assembly,'payloadSha256':digest,'recordId':record}
        if 'chunkId' not in detail:
            # The owner omits the chunk only when the segment had no proof
            # comparison (or the legacy missing receipt has no chunk ID).
            if not comparisons:
                if reason!='receipt_unknown':
                    return None
            elif not any(isinstance(c,dict) and 'chunkId' not in c for c in comparisons):
                return None
        else:
            chunk=detail['chunkId']
            if not uuid_text(chunk):
                return None
            matches=[c for c in comparisons if isinstance(c,dict) and c.get('chunkId')==chunk]
            if len(matches)!=1:
                return None
            c=matches[0]
            if not sha(c.get('proofSha256')) or c.get('graphSha256') is not None and not sha(c['graphSha256']):
                return None
            witness.update(chunkId=chunk,proofSha256=c['proofSha256'],graphSha256=c.get('graphSha256'))
            if c.get('traceSha256') is not None:
                if not sha(c['traceSha256']):
                    return None
                witness['traceSha256']=c['traceSha256']
        return witness
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return None


BASE_FIELDS=frozenset(('contract','httpStatus','code','reason','sourceId','editionId','sourceSha256',
    'deliveryId','climbId','revision','revisionId','assemblyId','payloadSha256','recordId'))
CHUNK_FIELDS=frozenset(('chunkId','proofSha256','graphSha256'))


def witness_shape(w):
    if not isinstance(w,dict):
        return False
    fields=set(w)
    if w.get('contract')==RULE_CONTRACT:
        return (fields==BASE_FIELDS|{'ownerError'} and w.get('httpStatus')==422 and
                w.get('ownerError')==RULE_ERROR and isinstance(w.get('reason'),str) and
                w['reason'] in RULE_REASONS|{RULE_ERROR} and w['reason']!='unverified_readings_disabled' and
                w.get('code')==w['reason'] and w.get('recordId')==w.get('climbId') and
                all(uuid_text(w[k]) for k in ('sourceId','editionId','deliveryId','revisionId','assemblyId')) and
                all(sha(w[k]) for k in ('sourceSha256','payloadSha256')) and record_id(w.get('climbId')) and
                type(w.get('revision')) is int and 1<=w['revision']<=9007199254740991)
    if fields not in (BASE_FIELDS,BASE_FIELDS|CHUNK_FIELDS,BASE_FIELDS|CHUNK_FIELDS|{'traceSha256'}):
        return False
    if (w.get('contract')!=CONTRACT or w.get('httpStatus')!=409 or w.get('code')!=APPROACH or
            not isinstance(w.get('reason'),str) or w['reason'] not in REASONS or
            not all(uuid_text(w[k]) for k in ('sourceId','editionId','deliveryId','revisionId','assemblyId')) or
            not all(sha(w[k]) for k in ('sourceSha256','payloadSha256')) or
            not all(record_id(w[k]) for k in ('climbId','recordId')) or type(w['revision']) is not int or
            not 1<=w['revision']<=9007199254740991):
        return False
    return ('chunkId' not in w or (uuid_text(w['chunkId']) and sha(w['proofSha256']) and
            (w['graphSha256'] is None or sha(w['graphSha256'])) and
            ('traceSha256' not in w or sha(w['traceSha256']))))


def checked_witness(row, witness):
    """An inventory/audit copy must still reproduce exactly from its sealed row."""
    if not witness_shape(witness):
        return None
    if witness['contract']==RULE_CONTRACT:
        body={'error':RULE_ERROR,'reason':witness['reason']}
        rebuilt=rule(witness['httpStatus'],body,row)
        return rebuilt if rebuilt==witness else None
    detail={'sourceSystem':'ROCKINGEST','sourceId':witness.get('sourceId'),
            'idempotencyKey':witness.get('deliveryId'),'recordId':witness.get('recordId'),
            'reason':witness.get('reason')}
    if 'chunkId' in witness:
        detail['chunkId']=witness['chunkId']
    rebuilt=approach(witness.get('httpStatus'),{'error':witness.get('code'),'detail':detail},row)
    return rebuilt if rebuilt is not None and rebuilt==witness else None


def retain(db, row, witness):
    """Indexed exact-ID append; identical retries do not grow the ledger."""
    if not checked_witness(row,witness):
        return False
    locked=db.execute('''SELECT id FROM climb_outbox WHERE id=%s AND payload_sha256=%s FOR UPDATE''',
                      (row['id'],row['payload_sha256'])).fetchone()
    if not locked:
        return False
    latest=db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
                         ORDER BY id DESC LIMIT 1''',(row['id'],ACTION)).fetchone()
    if latest and latest['details']==witness:
        return True
    audit(db,None,ACTION,row['id'],witness)
    return True


def documentary_payload(row):
    try:
        return row['payload']['operation']=='UPSERT' and any(m.get('documentaryPhoto') for r in row['payload']['records']
            for m in r['fields']['media'])
    except (AttributeError,TypeError,KeyError):
        return False


def hold_documentary(db,row,witness):
    if (witness.get('contract')!=RULE_CONTRACT or witness['reason']!=DOCUMENTARY_DISABLED or
            not documentary_payload(row) or not checked_witness(row,witness)):
        return False
    moved=db.execute("""UPDATE climb_outbox SET state='waiting',error_code=%s
        WHERE id=%s AND payload_sha256=%s AND state IN ('pending','waiting') AND receipt IS NULL
        AND (state,error_code) IS DISTINCT FROM ('waiting',%s) RETURNING id""",
        (DOCUMENTARY_HELD,row['id'],row['payload_sha256'],DOCUMENTARY_HELD)).fetchone()
    if not moved:
        current=db.execute("""SELECT id FROM climb_outbox WHERE id=%s AND payload_sha256=%s AND
            state='waiting' AND error_code=%s AND receipt IS NULL FOR UPDATE""",
            (row['id'],row['payload_sha256'],DOCUMENTARY_HELD)).fetchone()
        if not current:return False
    if not retain(db,row,witness):
        raise ValueError('owner_rule_refusal_not_retained')
    return True


def verified_documentary_hold(db,row):
    if row.get('error_code')!=DOCUMENTARY_HELD or not documentary_payload(row):
        return None
    witness=retained(db,row['id'])
    return witness if witness and witness.get('contract')==RULE_CONTRACT and witness.get('reason')==DOCUMENTARY_DISABLED and checked_witness(row,witness) else None


def settle_rule(db,row,witness):
    if witness.get('reason')==DOCUMENTARY_DISABLED and documentary_payload(row):
        return hold_documentary(db,row,witness)
    return supersede_rule(db,row,witness)


def retain_pending_rule(db,row,witness):
    """Refusal seen, but receipt lookup did not conclusively settle the seal."""
    if witness.get('contract')!=RULE_CONTRACT or not checked_witness(row,witness):
        return False
    moved=db.execute("""UPDATE climb_outbox SET error_code=%s
        WHERE id=%s AND payload_sha256=%s AND state IN ('pending','waiting') AND receipt IS NULL RETURNING id""",
        (RULE_RECEIPT_PENDING,row['id'],row['payload_sha256'])).fetchone()
    if not moved:
        return False
    if not retain(db,row,witness):
        raise ValueError('owner_rule_refusal_not_retained')
    return True


def supersede_rule(db,row,witness):
    """Terminal 422 on the exact sealed envelope, with append-only details.

    The caller obtains an authentic HTTP response, and foreground additionally
    repeats the authoritative receipt lookup before reaching this transition.
    Lock and state/payload checks protect concurrent receipt recovery.
    """
    if witness.get('contract')!=RULE_CONTRACT or not checked_witness(row,witness):
        return False
    moved=db.execute("""UPDATE climb_outbox SET state='superseded',error_code=%s
        WHERE id=%s AND payload_sha256=%s AND state IN ('pending','waiting') AND receipt IS NULL RETURNING id""",
        (RULE_ERROR,row['id'],row['payload_sha256'])).fetchone()
    if not moved:
        return False
    if not retain(db,row,witness):
        raise ValueError('owner_rule_refusal_not_retained')
    import json
    detail={'error':RULE_ERROR,**({'reason':witness['reason']} if witness['reason']!=RULE_ERROR else {})}
    audit(db,None,'rocksuite.climb_delivery.superseded',row['id'],
          {'reason':RULE_ERROR,'detail':json.dumps(detail,sort_keys=True)})
    return True


def retained(db, delivery_id):
    row=db.execute('SELECT * FROM climb_outbox WHERE id=%s',(delivery_id,)).fetchone()
    event=db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
                       ORDER BY id DESC LIMIT 1''',(delivery_id,ACTION)).fetchone()
    return checked_witness(row,event['details']) if row and event else None


def for_assembly(refusals, climb, assembly, existing=()):
    """Only a matching current assembly may inherit a refused envelope."""
    candidates=[*existing,*(r.get('ownerRefusal') for r in refusals if r.get('climbId')==climb)]
    selected={}
    for witness in candidates:
        if (witness_shape(witness) and witness.get('climbId')==climb and witness.get('assemblyId')==str(assembly)):
            selected[witness['deliveryId']]=witness
    newest=max((w['revision'] for w in selected.values()),default=0)
    return [w for w in selected.values() if w['revision']==newest]


def current_entries(db, source, edition, edition_sha, rows, deliveries):
    """Read only named immutable IDs and matching audit witnesses.

    A past receipt remains visible, but a later refusal is an outstanding
    publication hold. A delivered or superseded-for-other-reasons seal no
    longer represents a current refusal. Old inventory copies are immutable.
    No full envelope, owner body or unrelated audit fields leave this query.
    """
    selected=[]
    for row in rows:
        for witness in row.get('ownerDeliveryRefusals',()) or ():
            if (witness_shape(witness) and witness.get('sourceId')==str(source) and
                    witness.get('editionId')==str(edition) and witness.get('sourceSha256')==edition_sha):
                selected.append(witness)
    ids=sorted({w['deliveryId'] for w in selected})
    sealed={str(r['id']):r for r in db.execute('SELECT id,assembly_id,climb_id,revision,payload_sha256,state,error_code '
        'FROM climb_outbox WHERE source_id=%s AND version_id=%s AND id=ANY(%s::uuid[])',(source,edition,ids))} if ids else {}
    # Read just the latest typed event on each exact sealed ID. It may
    # legitimately name a different failed chunk on a later attempt of the
    # same unchanged envelope; previous observations remain audit history.
    audited={str(e['resource_id']):e['details'] for e in db.execute('''SELECT DISTINCT ON (resource_id) resource_id,details
        FROM audit WHERE resource_id=ANY(%s::uuid[]) AND action=%s
        ORDER BY resource_id,id DESC''',(ids,ACTION))} if ids else {}
    for row in rows:
        if 'ownerDeliveryRefusals' not in row:
            continue
        result=[]
        receipt=deliveries.get(row.get('climbId'))
        for marker in row['ownerDeliveryRefusals'] or ():
            if (not witness_shape(marker) or marker['sourceId']!=str(source) or
                    marker['editionId']!=str(edition) or marker['sourceSha256']!=edition_sha or
                    not (outbox:=sealed.get(marker['deliveryId']))):
                continue
            if (marker['climbId']!=row.get('climbId') or marker['assemblyId']!=row.get('deliveryAssemblyId') or
                    marker['revision']!=outbox['revision'] or marker['payloadSha256']!=outbox['payload_sha256']):
                continue
            witness=audited.get(str(outbox['id']))
            if not witness_shape(witness):
                continue
            if (witness['deliveryId']!=str(outbox['id']) or witness['sourceId']!=str(source) or
                    witness['editionId']!=str(edition) or witness['sourceSha256']!=edition_sha or
                    outbox['climb_id']!=row.get('climbId') or witness.get('climbId')!=outbox['climb_id'] or
                    str(outbox['assembly_id'])!=row.get('deliveryAssemblyId') or witness.get('assemblyId')!=str(outbox['assembly_id']) or
                    witness.get('payloadSha256')!=outbox['payload_sha256'] or witness.get('revision')!=outbox['revision'] or
                    receipt and receipt['revision']>=outbox['revision'] or
                    not (outbox['state'] in ('pending','waiting') or
                         outbox['state']=='superseded' and outbox.get('error_code')=='climb_rules_refused')):
                continue
            if witness not in result:
                result.append(witness)
        row['ownerDeliveryRefusals']=result

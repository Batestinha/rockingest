"""Keep a still-current partial delivery when the same source merely references its accepted context."""
from .fact_revisions import wire_digest
from .website_photo_stability import except_fields, owner_reference_is_current


def equivalent_trace_upgrade(db, version, old_ids, new_ids, previous, current):
    """Compare one-to-one current calculations of a retained identical owner proof, not just the outcome."""
    from .climb_approach_routing import LEGACY_TRACE_RECIPE, TRACE_RECIPE, trace_input
    old = set(old_ids)-set(new_ids)
    new = set(new_ids)-set(old_ids)
    if not old and not new:
        return True
    if not old or len(old)!=len(new) or len(old)>48:
        return False
    def read(candidate, ids, recipe):
        witnesses = {entry['assessmentId']:entry for entry in candidate.get('traceReceipts',())}
        if not ids<=witnesses.keys():
            return None
        results = {}
        for identifier in ids:
            expected=witnesses[identifier]
            unit=db.execute("""SELECT input,input_key,receipt FROM units WHERE id=%s AND version_id=%s
                AND kind='climb_approach_route' AND completed_at IS NOT NULL AND error_code IS NULL""",
                (identifier,version['id'])).fetchone()
            if not unit or not unit['receipt']:
                return None
            data,receipt=unit['input'],unit['receipt']
            key=wire_digest([recipe,trace_input(data)])
            if (data.get('operation')!='trace' or receipt.get('recipe')!=recipe or
                    expected.get('dependencySha256')!=unit['input_key'] or
                    unit['input_key']!=key or receipt.get('dependencySha256')!=key or
                    expected.get('resultSha256')!=receipt.get('resultSha256') or
                    wire_digest(receipt.get('result'))!=receipt.get('resultSha256') or
                    not receipt.get('proofBlob') or not (receipt.get('result') or {}).get('comparison')):
                return None
            # The new calculation must explicitly retain the same issued request.
            retained=data.get('retainedProof') or {}
            if recipe==TRACE_RECIPE:
                if data.get('comparisonRecipe')!=recipe or retained.get('proofBlob')!=receipt['proofBlob']:
                    return None
                source=retained.get('unitId')
            else:
                if data.get('comparisonRecipe') not in (None,recipe):
                    return None
                if retained and retained.get('proofBlob')!=receipt['proofBlob']:
                    return None
                source=retained.get('unitId') or identifier
            identity=wire_digest([trace_input(data),receipt['proofBlob'],receipt['result']])
            if identity in results or not source:
                return None
            results[identity]=source
        return results
    before=read(previous,old,LEGACY_TRACE_RECIPE)
    return before is not None and before==read(current,new,TRACE_RECIPE)


def unchanged_pending_context(db,version,candidate,owner,head,delivered,approvals,sources,assessments,*,refresh_owner):
    """Suppress only a previously received pending source's own context → reference change.

    A reference does not write its owner's contribution. Require that contribution
    is already active, byte-identical, revision-accepted and still attached to
    this same owner head. Never replace a source assertion with somebody else's
    record, suppress a change to pending/marked fields, or reuse stale proof.
    """
    from .reader_delivery import assembly_fields, evidence_fingerprint
    from .climb_approach_routing import assert_current_delivery, verify_receipts
    prior=delivered.get('payload') or {}
    receipt=delivered.get('receipt') or {}
    previous=delivered.get('candidate') or {}
    new_basis=evidence_fingerprint(candidate)
    if not (refresh_owner and new_basis and new_basis==evidence_fingerprint(previous) and
            prior.get('sourceDocumentId')==str(version['id'])==str(delivered['version_id']) and
            prior.get('sourceSha256')==version['sha256'] and prior.get('sourceId')==str(version['source_id'])==owner.get('sourceId') and
            prior.get('climbId')==candidate['id']==head['climb_id']==receipt.get('climbId') and
            prior.get('operation')==head.get('operation')==receipt.get('operation')=='UPSERT' and
            receipt.get('complete') is False and prior.get('approvals')==approvals and prior.get('sources')==sources and
            prior.get('idempotencyKey')==receipt.get('idempotencyKey') and
            prior.get('revisionId')==str(head['revision_id'])==receipt.get('revisionId') and
            prior.get('revision')==int(head['revision'])==receipt.get('revision') and
            wire_digest(prior)==delivered.get('payload_sha256')==receipt.get('payloadSha256') and
            prior.get('releaseContextIds')==[] and prior.get('retireLegacyContext')==[] and not candidate['retireLegacyContext'] and
            previous.get('subjectId')==candidate['subjectId'] and previous.get('dependencySha256')==prior['assembly']['dependencySha256'] and
            previous.get('records')==[except_fields(record,{'revision'}) for record in prior['records']] and
            prior['assembly'].get('humanReview')==candidate.get('humanReview') and
            {key:prior['assembly'][key] for key in ('rulesVersion','publication') if key in prior['assembly']}==assembly_fields(candidate)):
        return None
    records={r['id']:r for r in prior['records']}
    expected={candidate['id'],*head['context_ids']}
    if not (set(records)==expected=={r['id'] for r in candidate['records']} and
            len(records)==len(prior['records'])==len(candidate['records'])):
        return None
    references=[]
    changed=[]
    for current in candidate['records']:
        accepted=records[current['id']]
        if 'referenceRevision' in current:
            if (current['id']==candidate['id'] or accepted['revision']!=current['referenceRevision'] or
                    not owner_reference_is_current(current,owner)):
                return None
            references.append(current)
            if 'referenceRevision' in accepted:
                if except_fields(accepted,{'revision'})!=current:
                    return None
            else:
                # This path does not replace a previously marked contribution
                # with a reference. Leave that decision to the normal assembly.
                if accepted.get('unverified') or current.get('unverified'):
                    return None
                changed.append(current['id'])
        elif except_fields(accepted,{'revision'})!=current:
            return None
    if not references:
        return None
    if not equivalent_trace_upgrade(db,version,prior['assembly']['assessmentIds'],assessments,previous,candidate):
        return None
    try:
        verify_receipts(db,version['id'],candidate)
        assert_current_delivery(db,version['id'],candidate)
    except ValueError:
        return None
    fresh=refresh_owner()
    if not (fresh and fresh.get('sourceId')==owner['sourceId'] and
            [item for item in fresh['heads'] if item['climb_id']==candidate['id']]==[head] and
            all(owner_reference_is_current(ref,fresh) for ref in references)):
        return None
    owned={identifier:record for identifier,record in records.items() if 'referenceRevision' not in record}
    states=lambda snapshot:{r['record']['id']:r for r in snapshot['records'] if r['record']['id'] in expected}
    before,now=states(owner),states(fresh)
    if set(before)!=expected or before!=now:
        return None
    if any((now[identifier]['record'].get('verification') or {}).get('unverified')
           or now[identifier]['record'].get('review')=='MARKED_PENDING' for identifier in changed):
        return None
    ledger={r['record_id']:r for r in db.execute("""SELECT record_id,revision,accepted_revision,content_sha256
        FROM climb_record_revisions WHERE source_id=%s AND record_id=ANY(%s)""",
        (version['source_id'],list(owned))).fetchall()}
    prefix='rocksuite:'+str(version['source_id'])+':'
    for identifier,accepted in owned.items():
        mine=[item for item in now[identifier]['contributions'] if item['key']==prefix+identifier and not item['withdrawn']]
        revision=accepted['revision']
        row=ledger.get(identifier) or {}
        if not (len(mine)==1 and mine[0]['revision']==revision and mine[0]['fields']==accepted['fields'] and
                row.get('revision')==row.get('accepted_revision')==revision and
                row.get('content_sha256')==wire_digest(except_fields(accepted,{'revision'}))):
            return None
    return sorted(changed)

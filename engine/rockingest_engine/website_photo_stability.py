"""Recognize an already accepted climb when a sibling expands its photo proof."""
from uuid import UUID

from .fact_revisions import wire_digest


PREPARATION_RECEIPTS = {'cleanupId','verificationId','lineMatchingSha256'}
PROOF_LINE_FIELDS = {'subjectIds','lines'}


def except_fields(value, excluded):
    return {name:item for name,item in value.items() if name not in excluded}


def unit(db, version, kind, identifier):
    try:
        identifier = UUID(str(identifier))
    except (ValueError,TypeError):
        return None
    return db.execute('''SELECT id,input,receipt FROM units WHERE id=%s AND version_id=%s AND kind=%s
        AND completed_at IS NOT NULL AND error_code IS NULL AND receipt IS NOT NULL''',
        (identifier,version,kind)).fetchone()


def photo_proof(db, version, photo):
    """Use the genuine immutable input and result of native foreground verification."""
    proof = photo['preparation']
    checked = unit(db,version['id'],'climb_topo_verify',proof.get('verificationId'))
    if not checked:
        return None
    data,receipt = checked['input'],checked['receipt']
    if not isinstance(data,dict) or not isinstance(receipt,dict):
        return None
    result = data.get('result')
    original = photo.get('imageView') or {}
    if not (receipt.get('preparation')==proof and receipt.get('assetId')==photo.get('assetId') and
            receipt.get('outcome')==proof.get('outcome')=='CLEANED' and receipt.get('linesRegistered') is True and
            receipt.get('rockPhotograph') is True and receipt.get('remainingInk')==[] and
            all(isinstance(receipt.get(key),str) and receipt[key] for key in ('reason','repairRecipe')) and
            receipt['reason']==proof.get('reason') and
            proof.get('sourceId')==str(version['source_id']) and proof.get('sourceDocumentId')==str(version['id']) and
            proof.get('owner')=='ROCKINGEST' and proof.get('recipe')=='topo-cleanup-v1' and
            data.get('assetId')==original.get('id') and original.get('role')=='CLEANED' and
            data.get('imageBlob')==data.get('originalSha256')==original.get('originalSha256')==proof.get('originalSha256') and
            data.get('sourcePages')==proof.get('sourcePages') and data.get('cleanupId')==proof.get('cleanupId') and
            isinstance(data.get('lines'),list) and isinstance(data.get('subjectIds'),list) and
            isinstance(result,dict) and isinstance(result.get('lines'),list) and result.get('attempted') is True and
            result.get('imageBlob')==result.get('imageSha256')==proof.get('outputSha256')==photo.get('sha256') and
            all(isinstance(result.get(key),str) and result[key] for key in ('pixelCleanupRecipe','lineTracingRecipe','maskOutcome')) and
            receipt.get('lines')==result['lines'] and wire_digest(receipt['lines'])==proof.get('lineMatchingSha256')):
        return None
    if not all(isinstance(line,dict) for line in [*data['lines'],*result['lines']]):
        return None
    cleanup = unit(db,version['id'],'climb_topo_cleanup',data['cleanupId'])
    if not cleanup or cleanup['receipt']!=result or cleanup['input']!=except_fields(data,{'cleanupId','result'}):
        return None
    return data,receipt


def equivalent_media(db, version, subject, accepted, current, *, drawn):
    if except_fields(accepted,{'preparation'})!=except_fields(current,{'preparation'}):
        return False
    a,b = accepted.get('preparation'),current.get('preparation')
    if not (a and b and except_fields(a,PREPARATION_RECEIPTS)==except_fields(b,PREPARATION_RECEIPTS)):
        return False
    old,new = photo_proof(db,version,accepted),photo_proof(db,version,current)
    if not old or not new:
        return False
    old_data,old_receipt = old
    new_data,new_receipt = new
    # The receipt covers the photograph and a group of subjects. Only the
    # offered climb's evidence may be compared without its neighbours.
    if (except_fields(old_data,PROOF_LINE_FIELDS|{'cleanupId','result'})!=
            except_fields(new_data,PROOF_LINE_FIELDS|{'cleanupId','result'}) or
            except_fields(old_data['result'],{'lines'})!=except_fields(new_data['result'],{'lines'}) or
            except_fields(old_receipt,{'lines','preparation'})!=except_fields(new_receipt,{'lines','preparation'}) or
            subject not in old_data['subjectIds'] or subject not in new_data['subjectIds']):
        return False
    for before,after in ((old_data['lines'],new_data['lines']),(old_receipt['lines'],new_receipt['lines'])):
        old_lines = [line for line in before if line.get('subjectId')==subject]
        new_lines = [line for line in after if line.get('subjectId')==subject]
        if old_lines!=new_lines or (drawn and not old_lines):
            return False
    return True


def owner_reference_is_current(reference, owner):
    """Verify a pure area or region reference against the owner's current record."""
    from .climb_assembly import context_reference

    identifier = reference['id']
    revision = reference['referenceRevision']
    kind = reference['fields'].get('kind')
    if kind not in ('AREA','REGION') or type(revision) is not int or revision<=0:
        return False
    boundary = [record for record in owner.get('boundaryRecords',()) if record['id']==identifier]
    states = [state['record'] for state in owner['records'] if state['record']['id']==identifier]
    if len(boundary)!=1 or len(states)!=1 or states[0]!=boundary[0]:
        return False
    current = boundary[0]
    return (dict(owner.get('aliases') or []).get(identifier,identifier)==identifier and
            current.get('stage') not in (None,'ARCHIVED') and current.get('kind')==kind and
            current.get('revision')==revision and context_reference(current)==reference)


def retained_records(db, version, candidate, owner, head, delivered, approvals, sources, other_assessments,
                     refresh_owner=None):
    """Return an exact owner no-op witness. Never substitute anything into a payload."""
    from .climb_preparation import assessment_ids
    from .reader_delivery import assembly_fields

    prior = delivered.get('payload') if delivered else None
    receipt = delivered.get('receipt') if delivered else None
    if not (prior and receipt and str(delivered['version_id'])==str(version['id']) and
            prior.get('approvals')==approvals and prior.get('sources')==sources and
            prior['assembly'].get('humanReview')==candidate.get('humanReview') and
            {key:prior['assembly'][key] for key in ('rulesVersion','publication') if key in prior['assembly']}==
            assembly_fields(candidate) and not candidate['retireLegacyContext'] and
            prior.get('sourceDocumentId')==str(version['id']) and prior.get('sourceId')==str(version['source_id']) and
            prior.get('sourceSha256')==version['sha256'] and prior.get('climbId')==candidate['id'] and
            receipt.get('climbId')==candidate['id'] and
            prior.get('operation')==head.get('operation')==receipt.get('operation')=='UPSERT' and type(receipt.get('complete')) is bool and
            prior.get('idempotencyKey')==receipt.get('idempotencyKey') and
            prior.get('revisionId')==receipt.get('revisionId')==str(head['revision_id']) and
            prior.get('revision')==receipt.get('revision')==int(head['revision'])):
        return None
    records = {record['id']:record for record in prior['records']}
    expected = {candidate['id'],*head['context_ids']}
    if not (set(records)==expected=={record['id'] for record in candidate['records']} and
            len(records)==len(prior['records'])==len(candidate['records'])):
        return None
    retained,references = [],[]
    for current in candidate['records']:
        accepted = records[current['id']]
        record = except_fields(accepted,{'revision'})
        if 'referenceRevision' in accepted or 'referenceRevision' in current:
            if (current['id']==candidate['id'] or record!=current or
                    accepted['revision']!=current.get('referenceRevision')):
                return None
            references.append(current)
            continue
        if record!=current:
            if (current['id']!=candidate['id'] or except_fields(accepted,{'revision','fields'})!=except_fields(current,{'fields'}) or
                    except_fields(accepted['fields'],{'media'})!=except_fields(current['fields'],{'media'}) or
                    len(accepted['fields'].get('media',()))!=len(current['fields'].get('media',()))):
                return None
            for old,new in zip(accepted['fields'].get('media',()),current['fields'].get('media',()),strict=True):
                if old==new:
                    continue
                drawings = accepted['fields'].get('climb',{}).get('drawings',())
                drawn = any((drawing['photoId'],drawing['photoSha256'])==(old['assetId'],old['sha256'])
                            for drawing in drawings)
                if not equivalent_media(db,version,candidate['subjectId'],old,new,drawn=drawn):
                    return None
                retained.append({'assetId':old['assetId'],'from':new['preparation']['verificationId'],
                                 'verificationId':old['preparation']['verificationId']})
    if not (retained and wire_digest(prior)==delivered.get('payload_sha256')==receipt.get('payloadSha256') and
            prior['assembly'].get('assessmentIds')==sorted(set(assessment_ids(prior['records']))|other_assessments)):
        return None
    if references:
        if not refresh_owner or not all(owner_reference_is_current(ref,owner) for ref in references):
            return None
        fresh = refresh_owner()
        if (not fresh or fresh.get('sourceId')!=str(version['source_id']) or
                [item for item in fresh['heads'] if item['climb_id']==candidate['id']]!=[head] or
                not all(owner_reference_is_current(ref,fresh) for ref in references)):
            return None
        owner = fresh
    # References assert no source contribution. They have been checked
    # against both owner snapshots and do not participate in its write ledger.
    owner_records = {record['record']['id']:record for record in owner['records'] if record['record']['id'] in expected}
    contribution = 'rocksuite:'+str(version['source_id'])+':'
    written = {identifier:record for identifier,record in records.items() if 'referenceRevision' not in record}
    ledgers = {row['record_id']:row for row in db.execute('''SELECT record_id,revision,accepted_revision,content_sha256
        FROM climb_record_revisions WHERE source_id=%s AND record_id=ANY(%s)''',(version['source_id'],list(written))).fetchall()}
    for identifier,accepted in written.items():
        mine = [item for item in owner_records.get(identifier,{}).get('contributions',[]) if
                item['key']==contribution+identifier and not item['withdrawn']]
        revision = accepted['revision']
        if len(mine)!=1 or mine[0]['revision']!=revision or mine[0]['fields']!=accepted['fields']:
            return None
        ledger = ledgers.get(identifier)
        hashed = wire_digest(except_fields(accepted,{'revision'}))
        if not (ledger and ledger['revision']==ledger.get('accepted_revision')==revision and
                ledger['content_sha256']==hashed):
            return None
    return retained

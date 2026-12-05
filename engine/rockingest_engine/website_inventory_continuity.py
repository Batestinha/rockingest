"""Current website preview vs immutable earlier optical/settled readings.

No prior inventory ever becomes current through this module. Older immutable
units found by the legacy fallback are retained candidates, not proof that a
specific unit previously held the active pointer.
"""
from copy import deepcopy
from uuid import UUID

METADATA = """id,ordinal,input->>'basis' AS basis,input->>'sourceEvidenceBasis' AS evidence,
    input->'stage' AS stage,jsonb_array_length(input->'entries') AS entries"""


def descriptor(row, current=None):
    result = {'inventoryId':str(row['id']), 'readerBasis':row['basis'],
              'sourceEvidenceBasis':row['evidence'], 'stage':row['stage'], 'entryCount':row['entries']}
    if current is not None:
        same = current['evidence'] and row['evidence']
        result.update(binding='historical_not_current',
                      sourceEvidenceRelation=('same' if same and row['evidence']==current['evidence'] else
                                              'different' if same else 'unknown'))
    return result


def summaries(db, version, sections):
    """One round-trip, two indexed older candidates per requested current sector."""
    if not sections:
        return {}
    rows=db.execute(f"""SELECT s.section,to_jsonb(current_unit) AS current_metadata,
        to_jsonb(optical) AS retained_optical,to_jsonb(settled) AS retained_settled
        FROM source_import_sections s JOIN LATERAL (
            SELECT {METADATA} FROM units u WHERE u.id=s.inventory_id
            AND u.version_id=s.version_id AND u.kind='source_entry_inventory' AND u.input->>'section'=s.section
        ) current_unit ON true
        LEFT JOIN LATERAL (
            SELECT {METADATA} FROM units u WHERE u.version_id=s.version_id AND u.kind='source_entry_inventory'
            AND u.input->>'section'=s.section AND u.input->>'stage' IN ('1','2','3')
            AND u.ordinal<current_unit.ordinal ORDER BY u.ordinal DESC LIMIT 1
        ) optical ON true
        LEFT JOIN LATERAL (
            SELECT {METADATA} FROM units u WHERE u.version_id=s.version_id AND u.kind='source_entry_inventory'
            AND u.input->>'section'=s.section AND u.input->>'stage'='3'
            AND u.ordinal<current_unit.ordinal ORDER BY u.ordinal DESC LIMIT 1
        ) settled ON true
        WHERE s.version_id=%s AND s.section=ANY(%s::text[]) ORDER BY s.section""",
        (version,sections)).fetchall()
    return {row['section']:state(row) for row in rows}


def summary(db, version, section):
    return summaries(db,version,[section]).get(section)


def state(row):
    current=row['current_metadata']
    result={'current':descriptor(current)}
    if current['stage'] not in (0,1,2,3):
        return result
    # Current is never a retained candidate; newer unreferenced units are
    # excluded by the ordinal bound in the lateral index queries.
    for field,column in (('retainedOptical','retained_optical'),('retainedSettled','retained_settled')):
        prior=row[column]
        if prior:
            result[field]=descriptor(prior,current)
    previous=result.get('retainedOptical')
    if current['stage']==0 and previous:
        result['state']='refresh_pending'
    elif current['stage'] in (1,2) and previous:
        # Staged source optics are genuinely current; assembly/owner checks
        # are not settled for this inventory. Don't infer current delivery
        # from prior same-edition subject identity, even if the last stage-one
        # duplicate has the same nominal basis.
        result['state']='optics_current_delivery_pending'
    else:
        result['state']='current'
    return result


def subject_id(value):
    try:
        return str(UUID(value))
    except (TypeError,ValueError,AttributeError):
        return None


def acknowledged_subjects(db,source,version,subjects):
    """Read exact edition-bound sealed acknowledgments through their assembly IDs.

    This is an independent same-edition receipt history at read time. It does
    not associate any previous source reading with a new preview.
    """
    subjects=sorted({key for raw in subjects if (key:=subject_id(raw))})
    if not subjects:
        return {}
    rows=db.execute("""WITH candidate_climbs AS MATERIALIZED (
        SELECT DISTINCT a.climb_id FROM climb_assemblies a
        WHERE a.version_id=%s AND a.subject_id=ANY(%s::uuid[])
        ), ranked AS MATERIALIZED (
        SELECT o.id,dense_rank() OVER(PARTITION BY o.climb_id ORDER BY o.revision DESC) AS rank
        FROM candidate_climbs c JOIN climb_outbox o ON o.climb_id=c.climb_id
        WHERE o.source_id=%s AND o.version_id=%s AND o.state='delivered'
        ) SELECT a.subject_id,o.climb_id,o.payload_sha256,o.revision,o.receipt->>'operation' AS operation,
            (count(*) OVER(PARTITION BY o.climb_id)=1
             AND a.subject_id=ANY(%s::uuid[]) AND a.version_id=o.version_id AND a.climb_id=o.climb_id
             AND o.receipt->>'payloadSha256'=o.payload_sha256
             AND o.payload->>'sourceDocumentId'=o.version_id::text AND o.payload->>'sourceId'=o.source_id::text
             AND o.payload->>'sourceSha256'=v.sha256 AND o.payload#>>'{assembly,id}'=o.assembly_id::text
             AND o.payload->>'idempotencyKey'=o.id::text AND o.receipt->>'idempotencyKey'=o.id::text
             AND o.receipt->>'climbId'=o.climb_id AND o.receipt->>'revision'=o.revision::text
             AND o.receipt->>'revisionId'=o.payload->>'revisionId' AND o.receipt->>'operation'=o.payload->>'operation'
             AND (SELECT count(*) FROM jsonb_array_elements(
                     CASE WHEN jsonb_typeof(o.payload->'records')='array' THEN o.payload->'records' ELSE '[]'::jsonb END
                   ) AS root WHERE root->>'id'=o.climb_id)=1
             AND (SELECT count(*) FROM jsonb_array_elements(
                     CASE WHEN jsonb_typeof(o.payload->'records')='array' THEN o.payload->'records' ELSE '[]'::jsonb END
                   ) AS root CROSS JOIN LATERAL jsonb_array_elements(
                     CASE WHEN jsonb_typeof(root#>'{fields,sources}')='array' THEN root#>'{fields,sources}' ELSE '[]'::jsonb END
                   ) refs WHERE root->>'id'=o.climb_id AND refs->>'sourceId'=o.source_id::text)=1
             AND EXISTS(SELECT 1 FROM jsonb_array_elements(
                     CASE WHEN jsonb_typeof(o.payload->'records')='array' THEN o.payload->'records' ELSE '[]'::jsonb END
                   ) AS root CROSS JOIN LATERAL jsonb_array_elements(
                     CASE WHEN jsonb_typeof(root#>'{fields,sources}')='array' THEN root#>'{fields,sources}' ELSE '[]'::jsonb END
                   ) refs WHERE root->>'id'=o.climb_id AND refs->>'sourceId'=o.source_id::text
                    AND refs->>'subjectId'=a.subject_id::text)) AS exact
        FROM ranked q JOIN climb_outbox o ON o.id=q.id JOIN versions v ON v.id=o.version_id AND v.source_id=o.source_id
        JOIN climb_assemblies a ON a.id=o.assembly_id WHERE q.rank=1""",
        (version,subjects,source,version,subjects)).fetchall()
    output={}
    ambiguous=set()
    for row in rows:
        key=str(row['subject_id'])
        if key in output:
            ambiguous.add(key)
        if not row['exact']:
            ambiguous.add(key)
        output[key]={'sourceSubjectId':key,'climbId':row['climb_id'],'revision':row['revision'],
                     'payloadSha256':row['payload_sha256'],'operation':row['operation'],
                     'binding':'historical_same_edition_subject'}
    return {key:value for key,value in output.items() if key not in ambiguous and value['operation']=='UPSERT'}


def historical_receipt_counts(db,source,version,histories):
    selected={h['retainedOptical']['inventoryId']:section for section,h in histories.items()
              if 'retainedOptical' in h and h.get('state') in ('refresh_pending','optics_current_delivery_pending')}
    if not selected:
        return {},{}
    members={i:set() for i in selected}
    for row in db.execute("""SELECT u.id,entry->>'subjectId' AS subject
        FROM units u CROSS JOIN LATERAL jsonb_array_elements(u.input->'entries') entry
        WHERE u.id=ANY(%s::uuid[]) AND u.version_id=%s AND u.kind='source_entry_inventory'
        AND entry ? 'subjectId'""",(list(selected),version)):
        if (subject:=subject_id(row['subject'])):
            members[str(row['id'])].add(subject)
    acknowledgments=acknowledged_subjects(db,source,version,{subject for group in members.values() for subject in group})
    counts={selected[i]:sum(subject in acknowledgments for subject in group) for i,group in members.items()}
    return counts,acknowledgments


def historical(db, version, section, inventory, *,offset,limit,source=None):
    continuity=summary(db,version,section)
    allowed=[continuity.get(k) for k in ('retainedOptical','retainedSettled')] if continuity else []
    prior=next((p for p in allowed if p and p['inventoryId']==str(inventory)),None)
    if prior is None:
        raise LookupError('retained_inventory_not_found')
    row=db.execute("""SELECT input FROM units WHERE id=%s AND version_id=%s
        AND kind='source_entry_inventory' AND input->>'section'=%s""",(inventory,version,section)).fetchone()
    if not row:
        raise LookupError('retained_inventory_not_found')
    data=row['input']
    # No dynamic owner readback, current grants, or current check decoration.
    entries=deepcopy(data['entries'][offset:offset+limit])
    for entry in entries:
        for key in ('ownerReceipt','allViewsChecked','verifiedLineOmission','ownerDeliveryRefusals','reviewOutput'):
            entry.pop(key,None)
        for view in entry.get('appearances',[]):
            for key in ('publicationCheck','absenceChecked','resolvedIssueProofs'):
                view.pop(key,None)
    receipts=acknowledged_subjects(db,source,version,[e.get('subjectId') for e in entries]) if source else {}
    return {'versionId':str(version),'section':section,'state':'historical_not_current','inventory':prior,
            'currentInventoryId':continuity['current']['inventoryId'],'entries':entries,'totalEntries':len(data['entries']),
            'unresolved':data.get('unresolved',[]),'sameEditionAcknowledgments':list(receipts.values())}

"""Current website preview vs immutable earlier optical/settled readings.

No prior inventory ever becomes current through this module. Older immutable
units found by the legacy fallback are retained candidates, not proof that a
specific unit previously held the active pointer.
"""
from copy import deepcopy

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


def summary(db, version, section):
    """At most two indexed older units for one exact current section pointer."""
    current = db.execute(f"""SELECT {METADATA} FROM units WHERE id=(
        SELECT inventory_id FROM source_import_sections WHERE version_id=%s AND section=%s)
        AND version_id=%s AND kind='source_entry_inventory' AND input->>'section'=%s""",
        (version,section,version,section)).fetchone()
    if not current:
        return None
    result={'current':descriptor(current)}
    if current['stage'] not in (0,1,2,3):
        return result
    # The current unit itself is never eligible as retained history. Never
    # select a newer orphan inventory that has not become the active pointer.
    for field,predicate in (('retainedOptical',"input->>'stage' IN ('1','2','3')"),
                            ('retainedSettled',"input->>'stage'='3'")):
        prior=db.execute(f"""SELECT {METADATA} FROM units WHERE version_id=%s
            AND kind='source_entry_inventory' AND input->>'section'=%s AND {predicate}
            AND ordinal<%s ORDER BY ordinal DESC LIMIT 1""",
            (version,section,current['ordinal'])).fetchone()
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


def historical(db, version, section, inventory, *,offset,limit):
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
    return {'versionId':str(version),'section':section,'state':'historical_not_current','inventory':prior,
            'currentInventoryId':continuity['current']['inventoryId'],'entries':entries,'totalEntries':len(data['entries']),
            'unresolved':data.get('unresolved',[])}

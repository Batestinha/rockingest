"""Bound the publisher history and equipment claims in an acknowledged root."""

from collections import defaultdict
import re

from .db import stable_id
from .fact_revisions import wire_digest
from .guide_observer_evidence import DOM, page_id, sha

HISTORY = {'Opened by':'opened_by','Date':'opened_at'}
EQUIPMENT = ('Bolt Conditions','Rebolted')
COLUMNS = (*HISTORY,*EQUIPMENT)
MAX_CLAIMS = 8
MAX_REFS = 4
MAX_LOOKUP = 4096
MAX_VALUE = 512
DATE_LITERAL = re.compile(r'(?:\d{4}|\d{1,4}[-/.]\d{1,2}(?:[-/.]\d{1,4})?)')


def equipment_column(text):
    return next((column for column in EQUIPMENT if isinstance(text,str) and text.startswith(column+': ')),None)


def claims(root, source):
    info = root['fields'].get('information') or {}
    selected = defaultdict(list)
    for candidate in info.get('history') or ():
        if isinstance(candidate,dict) and candidate.get('sourceId')==source and candidate.get('kind')=='OPENED':
            selected['Date' if 'dateText' in candidate else 'Opened by'].append(candidate)
    for candidate in info.get('equipment') or ():
        if isinstance(candidate,dict) and candidate.get('sourceId')==source:
            selected[equipment_column(candidate.get('text'))].append(candidate)
    return selected


def root_refs(root):
    return {ref for ref in root.get('evidenceIds') or () if isinstance(ref,str) and page_id(ref)==ref}


def claim_refs(claim, root_evidence):
    refs = claim.get('evidenceIds')
    if (isinstance(refs,list) and 1<=len(refs)<=MAX_REFS and
            all(isinstance(ref,str) and ref in root_evidence for ref in refs)):
        return tuple(dict.fromkeys(refs))
    return ()


def accepted_facts(db, edition, ids):
    if not ids or len(ids)>MAX_LOOKUP:
        return {}
    rows = db.execute("""SELECT r.id,r.payload,r.sha256 FROM source_fact_revisions r
        JOIN source_observation_identities o ON o.id=r.observation_id
        WHERE r.id=ANY(%s::uuid[]) AND o.source_id=%s AND r.payload->>'sourceVersionId'=%s
          AND r.payload->>'sourceSubjectId'=o.source_subject_id::text
          AND r.payload->>'operation'='upsert' AND r.payload->>'field' IN ('opened_by','opened_at','equipment_condition')""",
        (sorted(ids),edition['source_id'],str(edition['id']))).fetchall()
    return {str(row['id']):row['payload'] for row in rows if row['payload'].get('revisionId')==str(row['id'])
            and row['payload'].get('uncertain') is False and wire_digest(row['payload'])==row['sha256']}


def citation(fact, subject, column):
    field = HISTORY.get(column,'equipment_condition')
    if fact.get('sourceSubjectId')!=subject or fact.get('field')!=field:
        return None
    quote = fact.get('value')
    if not isinstance(quote,str) or not quote.strip() or len(quote)>MAX_VALUE:
        return None
    if field=='equipment_condition':
        if equipment_column(quote)!=column:
            return None
        quote = quote[len(column)+2:]
    retained = fact.get('citation') or {}
    origin = retained.get('locator') or {}
    publisher = origin.get('publisherRecord') or {}
    locator = origin.get('sourceBlock') or {}
    if (origin.get('sourceColumn') not in (None,column) or not sha(publisher.get('datasetSha256'))
            or not locator.get('sourceUrl') or not sha(locator.get('sourceSha256'))
            or retained.get('pageId')!=str(stable_id(fact['sourceVersionId'],'published-page',locator['sourceUrl']))
            or locator.get('sourceUrl')!=origin.get('sourceUrl') or locator['sourceSha256']!=origin.get('sourceSha256')
            or not locator.get('block') or not isinstance(locator.get('domPath'),str)
            or not DOM.fullmatch(locator['domPath']) or not sha(locator.get('stateSha256'))
            or type(locator.get('stateRow')) is not int or locator['stateRow']<0):
        return None
    keys = ('collection','sourceSectorId','sourceRowId')
    if not all(isinstance(publisher.get(k),str) and 0<len(publisher[k])<=256 for k in keys):
        return None
    return {'factRevisionId':fact['revisionId'],'quote':quote,'pageId':retained['pageId'],
            'publisherRecord':{k:publisher[k] for k in (*keys,'datasetSha256')},
            'locator':{k:locator[k] for k in ('sourceUrl','sourceSha256','block','domPath','stateSha256','stateRow')}}


def projection(root, subject, entries, facts):
    refs = root_refs(root)
    result = {}
    ambiguous = set()
    other_equipment = entries.get(None,())
    if len(other_equipment)>MAX_CLAIMS:
        ambiguous.update(EQUIPMENT)
    else:
        for reading in other_equipment:
            labels = {equipment_column(facts.get(ref,{}).get('value')) for ref in claim_refs(reading,refs)}
            ambiguous.update(EQUIPMENT if not labels or None in labels else labels)
    for column,other in (('Opened by','Date'),('Date','Opened by')):
        for reading in entries.get(column,()):
            if any(facts.get(ref,{}).get('field')==HISTORY[other] for ref in claim_refs(reading,refs)) or (
                    column=='Opened by' and DATE_LITERAL.fullmatch(str(reading.get('text') or '').strip())):
                ambiguous.add(other)
    for column in COLUMNS:
        readings = entries.get(column,())
        if len(readings)>MAX_CLAIMS:
            result[column] = {'claims':[],'complete':False}
            continue
        accepted = []
        for reading in readings:
            evidence = claim_refs(reading,refs)
            text = reading.get('text')
            if (not evidence or not isinstance(text,str) or not text.strip() or len(text)>MAX_VALUE or
                    column=='Date' and text!=reading.get('dateText')):
                continue
            witnesses = [citation(facts.get(ref,{}),subject,column) for ref in evidence]
            if not all(witnesses):
                continue
            value = text[len(column)+2:] if column in EQUIPMENT else text
            accepted.append({'value':value,'citations':witnesses})
        result[column] = {'claims':accepted,'complete':len(readings)==len(accepted) and column not in ambiguous}
    return result

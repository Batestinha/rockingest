"""Read-only alarm for source work whose provider result is still unavailable."""
import json
import re

from . import proposal_protocol as protocol

NO_ROUTE = 'proposal_commissioned_route_unavailable'


def label(value):
    return value if isinstance(value,str) and re.fullmatch('[a-z0-9_]{1,120}',value) else None


def last_attempt(record):
    attempts = [row for row in (record.get('attempts') or []) if isinstance(row,dict)]
    ambiguous = [row for row in attempts if row.get('kind')=='proposal' and
                 not protocol.checksum(row.get('nativeResponseSha256')) and row.get('dispatch')!='not_dispatched']
    # Preserve the ambiguous proposal as the deciding evidence even if an old
    # broker subsequently attempted a different route.
    attempt = (ambiguous or attempts or [{}])[-1]
    result = {key:attempt[key] for key in ('kind','outcome','dispatch','status') if label(attempt.get(key))}
    identifier = attempt.get('attemptId')
    if isinstance(identifier,str) and re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',identifier):
        result['attemptId'] = identifier
    if type(attempt.get('startedAt')) is int:
        result['startedAt'] = attempt['startedAt']
    if protocol.checksum(attempt.get('nativeResponseSha256')):
        result['nativeResponseSha256'] = attempt['nativeResponseSha256']
    if protocol.checksum(attempt.get('route')):
        result['route'] = attempt['route']
    return result or None,bool(ambiguous)


def alarm(db,now,overdue,limit=100):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='proposal_targets'").fetchone():
        return {'open':0,'overdue':0,'oldestAgeSeconds':None,'items':[]}
    base = """FROM proposal_targets p JOIN sections s USING(source,edition,section)
        LEFT JOIN holds h ON h.key=p.key LEFT JOIN proposal_results r ON r.key=p.result_key
        WHERE s.status='active' AND json_extract(p.case_json,'$.inventoryId')=s.inventory
          AND (h.state IS NULL OR h.state='open')
          AND (p.evidence_state IN (?,?) OR p.evidence_state=? AND p.runs>=3)
          AND NOT (coalesce(json_array_length(r.record,'$.attempts'),-1)=0
            AND json_array_length(r.record,'$.routeFailures')>0
            AND NOT EXISTS (SELECT 1 FROM json_each(r.record,'$.routeFailures')
                            WHERE json_extract(value,'$.reason') IS NOT ?))"""
    states = ('provider_unavailable',protocol.UNCONFIRMED,NO_ROUTE,protocol.BUDGET_REASON)
    counts = db.execute("SELECT count(*) n,count(*) FILTER(WHERE p.first_seen<=?) overdue,min(p.first_seen) oldest "
                        +base,(now-overdue,*states)).fetchone()
    rows = db.execute("""SELECT p.key,p.source,p.edition,p.section,s.inventory,p.evidence_state,p.first_seen,
        coalesce(r.observed_at,p.last_attempt,p.first_seen) observed,
        json_extract(p.case_json,'$.field') field,r.record """+base+
        " ORDER BY p.first_seen,p.key LIMIT ?",(*states,min(limit,100)))
    items = []
    for row in rows:
        record = json.loads(row['record']) if row['record'] else {}
        attempt,ambiguous = last_attempt(record)
        status = row['evidence_state']
        reasons = {label(failure.get('reason')) for failure in (record.get('routeFailures') or []) if isinstance(failure,dict)}
        if attempt:
            reasons.add(attempt.get('outcome'))
        proof = [{key:ref[key] for key in ('itemKey','evidenceId','readSha256','sourceSha256')
                  if protocol.checksum(ref.get(key))} for ref in (record.get('evidence') or [])
                 if isinstance(ref,dict) and protocol.checksum(ref.get('evidenceId'))]
        requested = [value for value in record.get('requestedEvidenceIds',[]) if protocol.checksum(value)]
        next_trigger = ('reconcile_reserved_native_attempt' if ambiguous or status==protocol.UNCONFIRMED
                        else 'verify_current_commissioned_route')
        items.append({'targetKey':row['key'],'sourceId':row['source'],'editionId':row['edition'],'section':row['section'],
                      'inventoryId':row['inventory'],'field':row['field'],'status':status,
                      'ageSeconds':max(0,now-row['first_seen']),'lastEvidenceAt':row['observed'],
                      'lastEvidenceAgeSeconds':max(0,now-row['observed']),
                      'lastAttempt':attempt,'reasons':sorted(reasons-{None}),'nextTrigger':next_trigger,
                      'evidence':proof[:protocol.MAX_REFERENCES],'requestedEvidenceIds':requested[:protocol.MAX_REFERENCES]})
    oldest = counts['oldest']
    return {'open':counts['n'],'overdue':counts['overdue'],
            'oldestAgeSeconds':max(0,now-oldest) if oldest is not None else None,'items':items}

"""Bounded, per-edition sidecar accounting; a quiet source is not a passing source."""


def available(db,name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",(name,)).fetchone() is not None


def report(db,now,overdue,limit=100):
    # Discovery, not a successful items/coverage scan, defines the population.
    # Include a granted edition even if the producer has not created a section.
    total=db.execute('SELECT count(*) FROM discovery WHERE source IS NOT NULL').fetchone()[0]
    rows=db.execute("""SELECT d.source,d.edition,d.status,d.error,e.original_sha256,e.media_type
        FROM discovery d LEFT JOIN observed_editions e USING(source,edition)
        WHERE d.source IS NOT NULL ORDER BY d.source,d.edition LIMIT ?""",(limit,)).fetchall()
    capture_available=available(db,'capture_scans')
    target_available=available(db,'proposal_targets')
    results=[]
    for edition in rows:
        pair=(edition['source'],edition['edition'])
        present=edition['status']=='active'
        sections=dict(db.execute("""SELECT count(*) AS known,
            count(*) FILTER(WHERE s.status='active') AS active,
            count(*) FILTER(WHERE s.status='refresh_pending') AS refreshPending,
            count(*) FILTER(WHERE s.status NOT IN ('active','refresh_pending')) AS unavailable,
            count(*) FILTER(WHERE s.status='active' AND s.cursor=0 AND s.error IS NULL
                    AND i.inventory=s.inventory AND s.last_complete IS NOT NULL) AS currentOutputComplete
            FROM sections s LEFT JOIN review_item_scans i USING(source,edition,section)
            WHERE (s.source,s.edition)=(?,?)""",pair).fetchone())
        sections.update(currentCaptureComplete=None,currentReviewComplete=None)
        if capture_available:
            from . import review
            sections.update(dict(db.execute("""SELECT
             count(*) FILTER(WHERE s.status='active' AND c.inventory=s.inventory AND c.cursor=0 AND c.error IS NULL
                    AND c.complete_snapshot IS NOT NULL) AS currentCaptureComplete,
             count(*) FILTER(WHERE s.status='active' AND c.inventory=s.inventory AND c.cursor=0 AND c.error IS NULL
                    AND c.complete_snapshot IS NOT NULL AND s.cursor=0 AND s.error IS NULL AND i.inventory=s.inventory
                    AND s.last_complete IS NOT NULL AND r.inventory=s.inventory AND r.policy=?
                    AND r.capture_snapshot=c.complete_snapshot AND r.output_snapshot=i.snapshot
                    AND r.proposal_rowid=coalesce((SELECT max(pr.rowid) FROM proposal_targets pt JOIN proposal_results pr ON pr.target_key=pt.key
                        WHERE (pt.source,pt.edition,pt.section)=(s.source,s.edition,s.section)
                        AND json_extract(pr.record,'$.status')='literal_supported' AND json_extract(pr.record,'$.case.field')
                            IN ('pdfName','pdfGrade','pdfDescription')),0)) AS currentReviewComplete
             FROM sections s LEFT JOIN capture_scans c USING(source,edition,section)
             LEFT JOIN review_item_scans i USING(source,edition,section) LEFT JOIN review_plans r USING(source,edition,section)
             WHERE (s.source,s.edition)=(?,?)""",(review.POLICY,*pair)).fetchone()))
        # A source inventory may have advanced while a previous hold remains
        # durable. Keep it visible as historical/pending, never current proof.
        holds=dict(db.execute("""WITH scoped AS(
            SELECT h.state,h.first_seen,h.last_attempt,h.last_progress,h.next_eligible,
                   (? AND (h.section='' OR (s.status='active' AND s.inventory=json_extract(h.observation,'$.inventoryId')))) AS current
              FROM holds h LEFT JOIN sections s USING(source,edition,section)
              WHERE (h.source,h.edition)=(?,?))
            SELECT count(*) AS retained,
             count(*) FILTER(WHERE current AND state IN ('open','review_pending')) AS currentUnresolved,
             count(*) FILTER(WHERE current AND state='review_pending') AS currentDisputed,
             count(*) FILTER(WHERE current AND state='open' AND last_attempt IS NULL) AS currentNeverAttempted,
             count(*) FILTER(WHERE current AND state='open' AND last_attempt IS NULL AND first_seen<=?) AS currentOverdueNeverAttempted,
             count(*) FILTER(WHERE current AND state IN ('open','review_pending') AND first_seen<=?) AS currentOverdue,
             count(*) FILTER(WHERE current AND state IN ('open','review_pending') AND last_progress<=?) AS currentStalled,
             count(*) FILTER(WHERE state='refresh_pending' OR (NOT coalesce(current,0) AND state IN ('open','review_pending'))) AS historicalOrRefreshingUnresolved,
             count(*) FILTER(WHERE state='refresh_pending') AS refreshPending,
             min(first_seen) FILTER(WHERE current AND state IN ('open','review_pending')) AS oldestCurrentUnresolved
            FROM scoped""",(present,*pair,now-overdue,now-overdue,now-overdue)).fetchone())
        held_by_code=[dict(r) for r in db.execute("""SELECT json_extract(h.observation,'$.hold.code') AS code,
                json_extract(h.observation,'$.hold.detail.field') AS field,h.state,count(*) AS count
              FROM holds h LEFT JOIN sections s USING(source,edition,section)
              WHERE (h.source,h.edition)=(?,?) AND ? AND h.state IN ('open','review_pending')
                AND (h.section='' OR (s.status='active' AND s.inventory=json_extract(h.observation,'$.inventoryId')))
              GROUP BY code,field,h.state ORDER BY code,field,h.state""",(*pair,present))]
        comparisons=None
        if capture_available:
            current_review="""FROM review_plans r JOIN sections s USING(source,edition,section)
                JOIN capture_scans c USING(source,edition,section) JOIN review_item_scans i USING(source,edition,section)
                WHERE (r.source,r.edition)=(?,?) AND ? AND s.status='active' AND s.cursor=0 AND c.cursor=0
                  AND s.error IS NULL AND c.error IS NULL AND r.inventory=s.inventory AND c.inventory=s.inventory AND i.inventory=s.inventory
                  AND r.policy=? AND c.complete_snapshot=r.capture_snapshot AND i.snapshot=r.output_snapshot
                  AND r.proposal_rowid=coalesce((SELECT max(pr.rowid) FROM proposal_targets pt JOIN proposal_results pr ON pr.target_key=pt.key
                    WHERE (pt.source,pt.edition,pt.section)=(s.source,s.edition,s.section)
                    AND json_extract(pr.record,'$.status')='literal_supported' AND json_extract(pr.record,'$.case.field')
                      IN ('pdfName','pdfGrade','pdfDescription')),0)"""
            from collections import Counter,defaultdict
            import json
            merged=defaultdict(Counter);unscored=Counter();without=0;reviewed=0
            for saved in db.execute('SELECT r.summary '+current_review,(*pair,present,review.POLICY)):
                reviewed+=1;summary=json.loads(saved[0]);fields=summary.get('fieldComparisons')
                if fields is None:without+=1;continue
                for item in fields:
                    for k in ('deterministicMatches','deterministicMismatches','unscored'):merged[item['field']][k]+=item[k]
                for item in summary['unverified']:unscored[item['field'],item['reason']]+=item['count']
            comparisons={'externalQualification':'not_scored_here','reviewedSections':reviewed,'sectionsWithoutFieldBreakdown':without,
                'fields':[{'field':field,**dict(counts)} for field,counts in sorted(merged.items())],
                'unscoredReasons':[{'field':f,'reason':r,'count':n} for (f,r),n in sorted(unscored.items())]}
        targets=None
        if target_available:
            targets=dict(db.execute("""WITH scoped AS (
                SELECT p.*, (? AND s.status='active' AND json_extract(p.case_json,'$.inventoryId')=s.inventory
                    AND (json_extract(p.case_json,'$.sourceLocation.captureItemKey') IS NULL OR EXISTS (
                        SELECT 1 FROM proposal_admission a WHERE a.target_key=p.key AND a.inventory=s.inventory
                          AND a.capture_snapshot=c.complete_snapshot AND c.inventory=s.inventory))) AS current
                FROM proposal_targets p JOIN sections s USING(source,edition,section)
                LEFT JOIN capture_scans c USING(source,edition,section)
                WHERE (p.source,p.edition)=(?,?))
              SELECT count(*) FILTER(WHERE current) AS current,
               count(*) FILTER(WHERE current AND result_key IS NOT NULL) AS currentWithResult,
               count(*) FILTER(WHERE current AND result_key IS NULL AND last_attempt IS NULL) AS currentNeverAttempted,
               count(*) FILTER(WHERE current AND result_key IS NULL AND runs>=3) AS currentAttemptBudgetExhausted,
               count(*) FILTER(WHERE current AND result_key IS NULL AND evidence_state IS NOT NULL AND next_at>?) AS currentDeferredOrWaiting
              FROM scoped""",(present,*pair,now)).fetchone())
        if not present:
            # Discovery withdrawal may be applied before all old sections have
            # reflected it. No stale scan is current as of that withdrawal.
            for key in ('active','currentOutputComplete','currentCaptureComplete','currentReviewComplete'):
                if sections[key] is not None:sections[key]=0
        results.append({'sourceId':pair[0],'editionId':pair[1],'originalSha256':edition['original_sha256'],
            'mediaType':edition['media_type'],'scopeState':edition['status'],'hasDiscoveryError':edition['error'] is not None,
            'sections':sections,'holds':holds,'currentHeldByCode':held_by_code,'comparisonReport':comparisons,'proposalTargets':targets})
    return {'knownScopes':total,'returnedScopes':len(results),'truncated':total>len(results),'scopes':results}


def hold_page(db,source,edition,now,after='',limit=100):
    """Exact current/historical hold roster. Group context is not a per-subject result."""
    from . import proposal_protocol as protocol
    from uuid import UUID
    import json
    if str(UUID(source))!=source or str(UUID(edition))!=edition or after and not protocol.checksum(after) or not 1<=limit<=100:
        raise ValueError('guide_source_hold_page_invalid')
    scope=db.execute('SELECT status FROM discovery WHERE source=? AND edition=?',(source,edition)).fetchone()
    if not scope:raise ValueError('guide_source_scope_unknown')
    rows=db.execute("""SELECT h.*,s.status AS section_status,s.inventory AS current_inventory
        FROM holds h LEFT JOIN sections s USING(source,edition,section)
        WHERE (h.source,h.edition)=(?,?) AND h.key>? ORDER BY h.key LIMIT ?""",(source,edition,after,limit+1)).fetchall()
    have_targets=available(db,'proposal_targets');have_faces=available(db,'anonymous_face_members')
    held=[]
    for row in rows[:limit]:
        data=json.loads(row['observation']);subject=data.get('sourceSubjectId');inventory=data.get('inventoryId')
        current=scope['status']=='active' and (not row['section'] or row['section_status']=='active' and row['current_inventory']==inventory)
        target=None;groups=[]
        if current and have_targets:
            candidate=db.execute("""SELECT p.key,p.last_attempt,p.next_at,p.runs,p.evidence_state,p.result_key,r.record,
                       w.reason AS waiting_reason
                 FROM proposal_targets p LEFT JOIN proposal_results r ON r.key=p.result_key
                 LEFT JOIN sections s USING(source,edition,section) LEFT JOIN capture_scans c USING(source,edition,section)
                 LEFT JOIN proposal_waiting w ON w.target_key=p.key AND w.inventory=s.inventory AND w.capture_snapshot IS c.complete_snapshot
                   AND w.hold_snapshot IS ?
                 WHERE p.key=? AND json_extract(p.case_json,'$.inventoryId')=?""",(row['seen_snapshot'],row['key'],inventory)).fetchone()
            if candidate:
                result=json.loads(candidate['record']) if candidate['record'] else {}
                target={'key':candidate['key'],'lastAttemptAt':candidate['last_attempt'],'nextAt':candidate['next_at'],
                        'runs':candidate['runs'],'waitingReason':candidate['waiting_reason'],'evidenceState':candidate['evidence_state'],
                        'resultKey':candidate['result_key'],'resultStatus':result.get('status')}
                if isinstance(result.get('output'),dict):target['decision']=result['output'].get('decision')
        if current and subject and have_faces:
            for member in db.execute("""SELECT m.scope_key,m.target_key,m.representative,p.last_attempt,p.next_at,p.evidence_state,r.record
                       FROM anonymous_face_members m JOIN capture_scans c USING(source,edition,section)
                       LEFT JOIN proposal_targets p ON p.key=m.target_key LEFT JOIN proposal_results r ON r.key=p.result_key
                       WHERE (m.source,m.edition,m.section,m.subject_id,m.inventory)=(?,?,?,?,?)
                       AND c.inventory=m.inventory AND c.complete_snapshot=m.capture_snapshot
                       ORDER BY m.scope_key,m.target_key LIMIT 33""",(source,edition,row['section'],subject,inventory)):
                if len(groups)>=32:raise ValueError('guide_source_face_scope_bound')
                result=json.loads(member['record']) if member['record'] else {};output=result.get('output') or {}
                groups.append({'scopeKey':member['scope_key'],'targetKey':member['target_key'],'representative':bool(member['representative']),
                    'status':result.get('status'),'decision':output.get('decision') if isinstance(output,dict) else None,
                    'lastAttemptAt':member['last_attempt'],'nextAt':member['next_at'],'evidenceState':member['evidence_state'],
                    'individualReading':False})
        if not current:disposition='historical_or_refreshing'
        elif row['state'] not in ('open','review_pending'):disposition=row['state']
        elif target and target.get('resultStatus'):disposition='result_retained_hold_open'
        elif target and target.get('waitingReason'):disposition='awaiting_evidence'
        elif groups and all(g['status'] for g in groups):disposition='shared_face_results_retained_hold_open'
        elif target and target['nextAt']>now:disposition='durably_waiting'
        elif target and target['runs']>=3:disposition='attempt_budget_exhausted'
        elif target:disposition='due'
        elif groups:disposition='shared_scope_waiting'
        else:disposition='no_current_proposal_binding'
        held.append({'holdKey':row['key'],'section':row['section'] or None,'inventoryId':inventory,'current':current,
            'subjectId':subject,'number':data.get('number'),'name':data.get('name'),'code':data['hold']['code'],
            'state':row['state'],'disposition':disposition,'firstSeen':row['first_seen'],'lastAttemptAt':row['last_attempt'],
            'ageSeconds':max(0,now-row['first_seen']),'nextEligibleAt':row['next_eligible'],'proposal':target,'faceGroups':groups})
    return {'contract':'rockingest.guide-source-holds.v1','sourceId':source,'editionId':edition,'scopeState':scope['status'],
            'qualificationPassed':False,'items':held,'nextAfter':held[-1]['holdKey'] if len(rows)>limit else None}

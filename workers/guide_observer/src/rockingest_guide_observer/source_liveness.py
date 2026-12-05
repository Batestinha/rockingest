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
            'sections':sections,'holds':holds,'proposalTargets':targets})
    return {'knownScopes':total,'returnedScopes':len(results),'truncated':total>len(results),'scopes':results}

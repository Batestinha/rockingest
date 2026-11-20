"""Import proposals: what a person reviews before a climb is imported.

The user decided on 2026-11-19 that human review happens on the assembled climb,
not on Raw Facts. A proposal is one climb as Rockingest would import it: its rock,
sector, area and region, media, approach and confirmed omissions, assembled from
the approved facts plus the readings still awaiting a person ("open" facts).

- A source that approves clean facts automatically keeps delivering clean climbs
  unattended. A climb waits for a person only while it depends on an open fact:
  one the automatic checks could not settle, such as competing grades.
- A source with automatic approval off (``coalesce(auto_publish, kind='file')`` is
  false) also needs a person to approve every new or changed record it delivers.
  Each approval covers records by their reviewed content, so shared context
  approved with one climb also covers it in that climb's neighbours.

A proposal is never delivered as such. Approving it records the person's fact
decisions (one Platform-authorized request); the climb then assembles again from
approved rows only, and the outbox still refuses anything not approved. Raw Facts
remain the evidence and citations shown with each proposal.

Nothing here runs unless ``settings.proposal_review`` is on, and the operation mode
(operation_modes.py) decides which climbs wait for a person: every climb in review_all,
the cases above in review_doubts, none in automatic.
"""
import json

from psycopg.types.json import Jsonb

from .db import audit, stable_id
from .fact_revisions import wire_digest
from .operation_modes import source_automatic_sql

BLOCKER = 'awaiting_human_review'
# A reviewer's own reading of a fact, written from a proposal. Also matched by literal
# in interpretation_publish.protected_sql, workflows and auto_publish.clean_facts.
REVIEWER_RECIPE = 'reviewer-edit-v1'
OPEN_FACTS = BLOCKER + ':facts'
# Automatic mode while the apps cannot mark a value as unverified (operation_modes.UNVERIFIED):
# nobody is asked, but the climb waits, saying which kind of reading holds it.
UNVERIFIED_HELD = 'awaiting_unverified_marking'
APPROVAL_PENDING = 'automatic_approval_pending'
# A reading whose statement a person rejected or corrected: never approved again automatically
# (auto_publish.sent_back); the climb waits for the corrected reading the person asked for.
CORRECTION_PENDING = 'awaiting_correction'
AUTOMATIC_WAITS = frozenset((UNVERIFIED_HELD, APPROVAL_PENDING, CORRECTION_PENDING))
UNREVIEWED_RECORDS = BLOCKER + ':records'
# Revision numbers, contribution replacements, fact lineage and the identity of the
# independent check behind an omission are bookkeeping: they change when a neighbour
# is delivered, the owner bumps a revision or a gap is checked again with the same
# result. A person reviews what the record says, so these never reopen a review.
BOOKKEEPING = frozenset(('revision', 'referenceRevision', 'replaces', 'evidenceIds', 'assessmentId'))
VALUE_BYTES = 4000
MAX_OPEN = 500
MAX_CHANGES = 200


def enabled(db):
    row = db.execute('SELECT proposal_review FROM settings WHERE id=1').fetchone()
    return bool(row and row['proposal_review'])


def mode(db, version_id):
    """None when no person reviews this version's climbs (automatic mode, or proposal review
    off); 'source' when a person reviews every record; 'doubts' when only readings the checks
    could not settle wait. The operation mode decides (operation_modes.review_need)."""
    from .operation_modes import review_need
    return review_need(db, version_id)


# Each ready fact has exactly one delivery revision. Behind the materialized scope the planner
# cannot see how few facts a climb has, so it hashed source_fact_revisions instead: every
# completion's re-check on Cabo wrote 43 MB of temp (187 MB with payloads) and took 0.4-1 s under
# the version lock, ~1 GB/min of temp in all (2026-11-20, after proposal review went on). Looked up
# per fact, the same rows take ~90 ms and no temp. A whole guide's payload read keeps the hash join
# (3.5 s; 6.2 s looked up one by one).
_REVISION_LOOKUP = '''JOIN LATERAL (SELECT r.id,r.created_at,r.observation_id,r.revision,r.payload
            FROM source_fact_revisions r WHERE r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256 OFFSET 0) r ON true'''
_REVISION_HASH = 'JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256'


def proposed_rows(db, version_id, subjects, *, revision_ids=False):
    """Current ready readings that no current decision covers, shaped like approved rows.

    Rejected and corrected facts stay out: their reviewer already answered them and
    a new reading follows. An approval by a reviewer whose authority ended is history,
    so its fact is open again, as the automatic review also treats it. With revision_ids,
    the same selection without reading any payload (see review_rows)."""
    from .auto_publish import doubt, sent_back
    from .climb_assembly import subject_scope
    from .current_publications import active_sql
    from .retired_reviewers import lapsed
    from .bolt_cells import held_sql
    scope, ids = subject_scope(subjects)  # from the subjects' bindings (climb_assembly.SUBJECT_SCOPE)
    return db.execute('''WITH scoped AS MATERIALIZED (
         SELECT f.* FROM facts f WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND f.ready
         AND f.delivery_revision_id IS NOT NULL AND f.inherited_decision_id IS NULL
         '''+scope+'''
         AND '''+active_sql()+'''
         AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND NOT '''+lapsed('d')+''')
         -- A held bolt cell is no open reading either (bolt_cells): its approval lapsed, but it is still no gear.
         AND NOT '''+held_sql('f')+''')
        SELECT DISTINCT ON (r.observation_id)
         '''+('NULL::jsonb' if revision_ids else
             """jsonb_set(jsonb_set(r.payload,'{citation,sourceText}','""'::jsonb),'{citation,locator}','{}'::jsonb)""")+''' payload,
         r.id revision_id,r.created_at,r.observation_id,r.revision,NULL::uuid decision_id,NULL::uuid actor_id,
         f.evidence_sha256,NULL::uuid request_id,NULL::uuid authorization_id,NULL::text payload_sha256,false automatic,
         f.subject_key,f.page_id,f.id fact_id,f.field,f.value,f.uncertain,f.verification_note,
         '''+doubt('f.')+''' doubtful,'''+sent_back('r')+''' sent_back,true proposed
        FROM scoped f '''+(_REVISION_LOOKUP if subjects is not None or revision_ids else _REVISION_HASH)+'''
        -- A person's own reading of an observation outranks any automatic re-reading of it.
        WHERE f.recipe=%s OR NOT EXISTS(SELECT 1 FROM source_fact_revisions edited JOIN facts edit ON edit.id=edited.fact_id
            WHERE edited.observation_id=r.observation_id AND edit.recipe=%s AND edit.id<>f.id AND NOT edit.superseded)
        ORDER BY r.observation_id,(f.recipe=%s) DESC,r.revision DESC,r.created_at DESC''',
        (version_id, subjects, ids, REVIEWER_RECIPE, REVIEWER_RECIPE, REVIEWER_RECIPE)).fetchall()


def review_rows(db, version_id, subjects=None, *, revision_ids=False):
    """Approved rows plus open readings, one revision per observation.

    An open reading newer than an observation's approved revision replaces it in the
    proposal; the approved revision stays the delivered one until a person decides.
    With revision_ids, the same selection as ids only, for a completion's re-check under
    the version lock: reading every payload there held Cabo's lock 20-40 s (2026-11-19)."""
    from .climb_assembly import approved_rows
    if revision_ids:
        ids = [str(r['revision_id']) for r in approved_rows(db, version_id, subjects, revision_ids=True)]
        heads = {r['observation_id']: r for r in db.execute(
            'SELECT id revision_id,observation_id,revision FROM source_fact_revisions WHERE id=ANY(%s::uuid[])', (ids,))}
        for row in proposed_rows(db, version_id, subjects, revision_ids=True):
            prior = heads.get(row['observation_id'])
            if prior is None or row['revision'] > prior['revision']:
                heads[row['observation_id']] = row
        return [{'revision_id': r['revision_id']} for r in heads.values()]
    rows = {r['payload']['observationId']: r for r in approved_rows(db, version_id, subjects)}
    for row in proposed_rows(db, version_id, subjects):
        key = row['payload']['observationId']
        prior = rows.get(key)
        if prior is None or row['payload']['revision'] > prior['payload']['revision']:
            rows[key] = row
    return sorted(rows.values(), key=lambda r: (r['created_at'], str(r['revision_id'])))


def review_digest(record):
    """The reviewed content of one record, without delivery bookkeeping."""
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k not in BOOKKEEPING}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value
    return wire_digest(strip(record))


def reviewed_records(records):
    """Records a delivery would change, with their review digests. A reference to an
    owner record at its accepted revision changes nothing and needs no review."""
    return {r['id']: review_digest(r) for r in records if 'referenceRevision' not in r}


def uncovered(db, source_id, records):
    """Records of a delivery no current human proposal approval covers."""
    wanted = reviewed_records(records)
    if not wanted:
        return []
    covered = {(r['record_id'], r['review_sha256']) for r in db.execute('''SELECT c.record_id,c.review_sha256
        FROM climb_record_reviews c JOIN decision_requests q ON q.id=c.request_id AND q.state='committed'
        WHERE c.source_id=%s AND c.record_id=ANY(%s)
        AND NOT EXISTS(SELECT 1 FROM retired_reviewers rr WHERE rr.user_id=q.actor_id)''',
        (source_id, sorted(wanted))).fetchall()}
    return sorted(i for i, digest in wanted.items() if (i, digest) not in covered)


def open_rows(candidate, rows):
    """The open readings a candidate depends on."""
    dependencies = set(candidate.get('dependencies') or [])
    return [r for r in rows if r.get('proposed') and r['payload']['sourceSubjectId'] in dependencies]


def held(db, version_id, subject_keys):
    """Subjects whose readings still have unfinished work: an open interpretation or
    identity finding, an unready fact or a pending map calibration (the holds the
    automatic review also respects)."""
    if not subject_keys:
        return set()
    from .publication_readiness import held_subjects_cte
    return {r['subject_key'] for r in db.execute(f'''WITH RECURSIVE {held_subjects_cte('%(version)s')}
        SELECT subject_key FROM held_publication_subjects WHERE subject_key=ANY(%(keys)s)''',
        {'version': version_id, 'keys': sorted(subject_keys)}).fetchall()}


def mark(candidate, rows, db=None, version_id=None):
    """Hold a candidate built with open readings; it may never enter the outbox.

    An open reading whose subject still has unfinished work keeps the climb on that
    work: a person is asked only once nothing but their decision remains."""
    opened = open_rows(candidate, rows)
    candidate['openRevisionIds'] = sorted(str(r['revision_id']) for r in opened)
    if opened:
        candidate['errors'] = sorted({*candidate['errors'], *open_codes(candidate, opened)})
        if db is not None and held(db, version_id, {r['subject_key'] for r in opened}):
            candidate['errors'] = sorted({*candidate['errors'], 'required_processing_pending'})
    return opened


def open_codes(candidate, opened):
    """Why open readings hold a climb: a person's review, or in automatic mode an unverified reading
    waiting for the apps' marking, a reading a person sent back waiting for its correction, or a
    verified one Rockingest has not approved yet (its pace)."""
    from .operation_modes import UNVERIFIED
    if candidate.get('proposalMode') != UNVERIFIED:
        return {OPEN_FACTS}
    return {UNVERIFIED_HELD if r.get('doubtful') else CORRECTION_PENDING if r.get('sent_back') else APPROVAL_PENDING
            for r in opened}


def gate(db, version, candidate):
    """Before the outbox: a source without automatic approval needs every record reviewed."""
    if candidate.get('openRevisionIds') and not (AUTOMATIC_WAITS & set(candidate['errors'])):
        candidate['errors'] = sorted({*candidate['errors'], OPEN_FACTS})
    if candidate.get('proposalMode') == 'source' and candidate.get('records'):
        missing = uncovered(db, version['source_id'], candidate['records'])
        candidate['unreviewedRecordIds'] = missing
        if missing:
            candidate['errors'] = sorted({*candidate['errors'], UNREVIEWED_RECORDS})


def review_held(db, version_id, source_id, candidate):
    """True when a candidate still needs a person: checked again at the outbox and the seal.

    The current setting decides, not the one the candidate was assembled under, so
    nothing assembled before proposal review was turned on bypasses it afterwards.
    A candidate built with open readings never leaves, whatever the setting."""
    if candidate.get('openRevisionIds'):
        return True
    return mode(db, version_id) == 'source' and bool(uncovered(db, source_id, candidate.get('records') or []))


def only_review(errors):
    return bool(errors) and all(e.split(':', 1)[0] == BLOCKER for e in errors)


def bounded(value):
    """A value small enough to list; a long one keeps a preview and its digest."""
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    if len(encoded.encode()) <= VALUE_BYTES:
        return value
    return {'truncated': True, 'preview': encoded[:VALUE_BYTES], 'sha256': wire_digest(value)}


def _name(record):
    fields = record.get('fields') or {}
    return fields.get('name') or fields.get('printedLabel') or None


def changes(records, owner):
    """Field changes against the owner's accepted records, for updates."""
    accepted = {s['record']['id']: s['record'] for s in (owner or {}).get('records', ())}
    result = []
    for record in records:
        if 'referenceRevision' in record or record['id'] not in accepted:
            continue
        before = accepted[record['id']]
        for field, value in sorted((record.get('fields') or {}).items()):
            if field in BOOKKEEPING or before.get(field) == value:
                continue
            result.append({'recordId': record['id'], 'field': field, 'before': bounded(before.get(field)), 'after': bounded(value)})
            if len(result) >= MAX_CHANGES:
                return result, True
    return result, False


def summary(candidate, opened, owner, unreviewed):
    """What the review lists and binds; the full records stay on the assembly."""
    records = candidate.get('records') or []
    reviewed = reviewed_records(records)
    by_revision = {}
    for record in records:
        for revision in record.get('evidenceIds') or ():
            by_revision.setdefault(revision, []).append(record['id'])
    climb = records[0]['fields'] if records else {}
    sector = next((r for r in records if (r.get('fields') or {}).get('kind') == 'SECTOR'), None)
    sector_id = (climb.get('climb') or {}).get('sectorId') or (sector or {}).get('id')
    opened = opened[:MAX_OPEN + 1]
    if len(opened) > MAX_OPEN:
        raise ValueError('climb_proposal_open_bound')
    changed, more = changes(records, owner)
    head = next((h for h in (owner or {}).get('heads', ()) if h['climb_id'] == candidate['id']), None)
    return {
        'climb': {'id': candidate['id'], 'subjectId': candidate['subjectId'], 'name': climb.get('name'),
                  'kind': climb.get('kind'), 'grade': bounded(climb.get('grade'))},
        'sector': {'id': sector_id, 'name': _name(sector) if sector else None},
        'records': [{'id': r['id'], 'kind': (r.get('fields') or {}).get('kind'), 'name': _name(r),
                     'reference': 'referenceRevision' in r, 'reviewSha256': reviewed.get(r['id']),
                     'unreviewed': r['id'] in unreviewed} for r in records],
        'openFacts': [{'factId': str(r['fact_id']), 'revisionId': str(r['revision_id']),
                       'observationId': str(r['observation_id']), 'subjectId': r['payload']['sourceSubjectId'],
                       'subjectKind': r['payload']['subjectKind'], 'field': r['field'], 'value': bounded(r['value']),
                       'doubtful': bool(r['doubtful']), 'sentBack': bool(r.get('sent_back')), 'uncertain': bool(r['uncertain']),
                       'verificationNote': r['verification_note'], 'pageId': str(r['page_id']) if r['page_id'] else None,
                       'recordIds': sorted(by_revision.get(str(r['revision_id']), ()))} for r in opened],
        'unreviewedRecordIds': list(unreviewed),
        'update': {'revision': int(head['revision']), 'operation': head['operation']} if head else None,
        'changes': changed, 'moreChanges': more,
        'omissions': (climb.get('climb') or {}).get('omissions') or [],
    }


def review_sha256(summary_value):
    """What a person approves: each changed record's content and each open reading."""
    return wire_digest({'records': {r['id']: r['reviewSha256'] for r in summary_value['records'] if not r['reference']},
                        'openRevisionIds': sorted(f['revisionId'] for f in summary_value['openFacts'])})


def refresh(db, version, job, candidate, assembly_id, rows, owner):
    """Keep the climb's reviewable proposal in step with its assembly.

    A proposal is offered only while human review is all the climb still waits for.
    Any other remaining work, a delivery, or a changed proposal supersedes it. A
    proposal a person sent back stays sent back until its content changes, or until
    the correction it asked for has finished without changing it; then it is
    offered again with that outcome, so nothing waits on a finished correction."""
    work_id = job['id']
    if not only_review(candidate['errors']):
        db.execute('''UPDATE climb_proposals SET state='superseded',updated_at=now()
            WHERE work_id=%s AND state='awaiting_review' ''', (work_id,))
        return None
    opened = open_rows(candidate, rows)
    value = summary(candidate, opened, owner, candidate.get('unreviewedRecordIds') or [])
    digest = review_sha256(value)
    identifier = stable_id('climb-proposal-v1', str(work_id), digest)
    prior = db.execute('SELECT * FROM climb_proposals WHERE id=%s', (identifier,)).fetchone()
    if prior and prior['state'] == 'sent_back':
        waiting = prior['summary'].get('feedbackIds') or []
        if waiting and db.execute("SELECT 1 FROM feedback WHERE id=ANY(%s::uuid[]) AND state='processing'",
                                  (waiting,)).fetchone():
            return identifier
        outcomes = [r['summary'] for r in db.execute('SELECT summary FROM feedback WHERE id=ANY(%s::uuid[]) ORDER BY created_at',
                                                     (waiting,)).fetchall() if r['summary']]
        db.execute('''UPDATE climb_proposals SET state='awaiting_review',request_id=NULL,summary=%s,updated_at=now()
            WHERE id=%s''', (Jsonb({**value, 'returnedWith': outcomes}), identifier))
        audit(db, None, 'climb_proposal.reoffered', identifier, {'workId': str(work_id), 'reviewSha256': digest})
        return identifier
    if prior and prior['state'] in ('awaiting_review', 'approved'):
        # The same reviewed content on a newer assembly: show the current records.
        db.execute('''UPDATE climb_proposals SET assembly_id=%s,summary=%s,updated_at=now()
            WHERE id=%s AND state='awaiting_review' AND assembly_id<>%s''', (assembly_id, Jsonb(value), identifier, assembly_id))
        return identifier
    db.execute('''UPDATE climb_proposals SET state='superseded',updated_at=now()
        WHERE work_id=%s AND state='awaiting_review' AND id<>%s''', (work_id, identifier))
    db.execute('''INSERT INTO climb_proposals(id,source_id,version_id,work_id,climb_id,assembly_id,sector_id,review_sha256,summary)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET state='awaiting_review',summary=excluded.summary,
        assembly_id=excluded.assembly_id,updated_at=now() WHERE climb_proposals.state='superseded' ''',
        (identifier, version['source_id'], version['id'], work_id, candidate['id'], assembly_id,
         value['sector']['id'], digest, Jsonb(value)))
    audit(db, None, 'climb_proposal.offered', identifier, {'workId': str(work_id), 'climbId': candidate['id'],
          'reviewSha256': digest, 'openFacts': len(value['openFacts']), 'unreviewedRecords': len(value['unreviewedRecordIds'])})
    return identifier


PREPARED_MINUTES = 10


def expire_prepared(db):
    """A proposal decision prepared but never committed (Platform unavailable, a closed
    tab) goes stale. A prepared request pauses the source's automatic review and
    protects its facts, so one left behind would stall that source for good."""
    stale = db.execute('''UPDATE decision_requests SET state='stale' WHERE state='prepared'
        AND input->>'kind'='proposal' AND created_at<now()-%s*interval '1 minute' RETURNING id,source_id''',
                       (PREPARED_MINUTES,)).fetchall()
    for row in stale:
        audit(db, None, 'climb_proposals.prepared_expired', row['id'], {'sourceId': str(row['source_id'])})
    return len(stale)


# Climbs a switch changes at once: open climbs of sources needing a person for every
# record, climbs whose readiness waits on an approval (an open reading), and, when
# turning it off, climbs waiting for a proposal review.
AFFECTED = '''v.current AND w.state NOT IN ('imported','withdrawn','superseded') AND (
    EXISTS(SELECT 1 FROM sources s WHERE s.id=w.source_id AND NOT ''' + source_automatic_sql() + ''')
    OR w.blocker ? 'required_processing_pending'
    OR (NOT %s AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) b(code) WHERE b.code LIKE 'awaiting\\_human\\_review%%')))'''


def switch(db, enabled_value, reason, request_id, *, apply=False):
    """Turn proposal review on or off; read-only unless apply.

    Turning it on moves human review from Raw Facts to climb import proposals:
    fact decisions answer 410, and every climb assembles as a proposal on its
    next completion. Turning it off restores fact review; recorded proposal
    approvals stay as history."""
    if not reason.strip() or not request_id.strip():
        raise ValueError('proposal_review_switch_incomplete')
    current = enabled(db)
    affected = db.execute('SELECT count(*) n FROM climb_work w JOIN versions v ON v.id=w.version_id WHERE ' + AFFECTED,
                          (bool(enabled_value),)).fetchone()['n']
    result = {'requestId': request_id, 'from': current, 'to': bool(enabled_value), 'reason': reason,
              'climbsToReassemble': affected, 'applied': apply}
    if apply and current != bool(enabled_value):
        db.execute('UPDATE settings SET proposal_review=%s,updated_at=now() WHERE id=1', (bool(enabled_value),))
        # Only climbs the switch changes assemble again now; every other climb takes
        # the new review on its next ordinary turn (thousands of re-assemblies at once
        # would hold the climb queue for days).
        db.execute('''UPDATE climb_work w SET generation=generation+1,updated_at=now() FROM versions v
            WHERE v.id=w.version_id AND ''' + AFFECTED, (bool(enabled_value),))
        if not enabled_value:
            db.execute("UPDATE climb_proposals SET state='superseded',updated_at=now() WHERE state='awaiting_review'")
        audit(db, None, 'climb_proposals.switched', None, {**result, 'humanApprovalCreated': False})
    return result


def main():
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=switch.__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--enable', action='store_true')
    group.add_argument('--disable', action='store_true')
    parser.add_argument('--reason', required=True)
    parser.add_argument('--request-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with connect() as db:
        print(json.dumps(switch(db, args.enable, args.reason, args.request_id, apply=args.apply), indent=2))


if __name__ == '__main__':
    main()

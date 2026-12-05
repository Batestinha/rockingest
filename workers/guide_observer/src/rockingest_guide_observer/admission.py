"""Plan read-only model jobs without treating each source placement as a new call."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from itertools import islice
import re

from . import line_protocol, pdf_recheck, proposal_protocol as protocol
from .__main__ import packed, scope

POLICY = 'guide-model-admission-v2'
REUSABLE_FIELDS = frozenset(('captionName','photoMembership','photoCaption',line_protocol.FIELD))
VISUAL = protocol.VISUAL | {line_protocol.FIELD,'photoMembership'}
IMAGE_KINDS = frozenset(('source-preview','source-crop','page-image'))
USABLE_RESULTS = frozenset(('literal_supported','partial_requires_independent_review','abstained',
                            'full_line_proposed_pending_verification','partial_line_proposed_pending_verification',
                            'no_defensible_line_proposed'))
DIRECT_REUSE = REUSABLE_FIELDS|protocol.PDF_FIELDS|protocol.FIELD_LABELS.keys()|{'pageLiteral'}
UNAVAILABLE_RESULTS = frozenset(('evidence_unavailable','visual_membership_original_unavailable',
                                 'line_full_frame_or_caption_evidence_unavailable',
                                 'numbered_visual_original_or_scope_unavailable','website_assessment_scope_unavailable'))
REFRESHABLE_EVIDENCE = frozenset(('inventory_superseded','guide_observer_snapshot_changed',
                                 'feed_transport_error','feed_response_deadline','website_assessment_scope_stale'))
MAX_TARGET_ATTEMPTS = 3


SCHEMA = """
CREATE TABLE IF NOT EXISTS proposal_admission(
 key TEXT PRIMARY KEY, source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,
 inventory TEXT NOT NULL, capture_snapshot TEXT NOT NULL, case_json TEXT NOT NULL,
 first_seen INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, source_reason TEXT NOT NULL, target_key TEXT NOT NULL,
 reference_key TEXT);
CREATE INDEX IF NOT EXISTS proposal_admission_target ON proposal_admission(target_key,capture_snapshot,state);
CREATE INDEX IF NOT EXISTS proposal_admission_scope ON proposal_admission(source,edition,section,capture_snapshot);
CREATE INDEX IF NOT EXISTS proposal_held_backlog
 ON proposal_admission(source,edition,section,inventory,capture_snapshot,first_seen,key)
 WHERE state='held_not_selected';
CREATE TABLE IF NOT EXISTS proposal_admission_plans(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,basis TEXT NOT NULL,
 PRIMARY KEY(source,edition,section));
CREATE TABLE IF NOT EXISTS proposal_waiting(
 target_key TEXT PRIMARY KEY, inventory TEXT NOT NULL,capture_snapshot TEXT,hold_snapshot TEXT,reason TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS proposal_targets_scope ON proposal_targets(source,edition,section,last_attempt);
"""


@dataclass
class Placement:
    case: dict
    item: dict
    reading: dict

    @property
    def target(self):
        return self.case['targetKey']

    @property
    def field(self):
        return self.case['field']

    @property
    def kind(self):
        return self.case['kind']

    @property
    def location(self):
        return self.case['sourceLocation']

    @property
    def language(self):
        return self.location.get('language')

    @property
    def identity(self):
        return protocol.digest(['capture-model-placement-v1',self.case['sourceId'],self.case['editionId'],
                                self.case['section'],self.location['accountingKey'],self.field])


def original_previews(item):
    original=item.get('originalSha256')
    return [r for r in item.get('evidence',[]) if r.get('kind')=='source-preview' and protocol.checksum(original) and
            r.get('originalSha256')==original and r.get('slot')==item.get('slot')]


def caption_gap(placement):
    lines=(placement.item.get('caption') or '').splitlines()
    line=placement.location.get('line')
    number=placement.case.get('number')
    if not protocol.slot(line) or line>len(lines) or not number:
        return 'numbered_caption_row_unavailable'
    marker=re.compile(r'^\s*'+re.escape(number)+r'[ \t]+',re.I)
    found=[i for i,text in enumerate(lines,1) if marker.match(text)]
    if found!=[line]:
        return 'numbered_caption_row_ambiguous' if len(found)>1 else 'numbered_caption_row_scope_mismatch'
    if placement.field=='captionName':
        content=marker.sub('',lines[line-1],count=1)
        name=content.split('\t',1)[0].strip()
        if re.fullmatch(r'(?:[?xX.\s-]+|proj(?:ect|eto)?\.?|unknown|unnamed)',name,re.I):
            return 'caption_name_printed_placeholder'
    return None


def evidence_gap(placement):
    item,field=placement.item,placement.field
    if placement.reading['reason']=='native_pdf_paragraph_exceeds_proposal_limit':
        return 'native_pdf_paragraph_exceeds_proposal_limit'
    if item['kind']=='sectionText':
        return 'no_place_scoped_field_observation'
    if field=='pageLiteral' and not placement.location.get('line'):
        return 'native_pdf_line_locator_unavailable'
    if item['kind']=='pdfPage' and field in protocol.PDF_FIELDS|{'pageLiteral'} and not any(
            r.get('kind')=='page-text' for r in item.get('evidence',[])):
        return 'native_pdf_page_text_not_retained'
    if field=='photoMembership' and len(original_previews(item))!=1:
        return 'visual_membership_original_not_retained'
    if field in ('captionName','photoMembership',line_protocol.FIELD) and isinstance(item.get('caption'),str):
        if gap:=caption_gap(placement):
            return gap
    if field in VISUAL and not any(r['kind'] in IMAGE_KINDS for r in item.get('evidence',[])):
        return 'visual_source_evidence_not_retained'
    if not item.get('evidence'):
        return 'source_evidence_not_retained'
    return None


def equivalent_question(placement):
    """Fingerprint only known, full-frame gallery questions with byte-identical captions."""
    item,case,loc=placement.item,placement.case,placement.location
    if (placement.field not in REUSABLE_FIELDS or item['kind']!='gallery' or item.get('status')!='captured'
            or not isinstance(placement.language,str) or not placement.language
            or not isinstance(item.get('caption'),str) or not item['caption'].strip()
            or case['slot']!=item.get('slot') or not protocol.slot(case['slot'])):
        return None
    originals=original_previews(item)
    blocks=[r for r in item['evidence'] if r['kind']=='capture-block']
    # Unproved crops, differing stored renditions or alternate primary selectors
    # never share a call, even if a publisher repeats a title or a route name.
    if len(originals)!=1 or len(blocks)!=1 or len(item['evidence'])!=2:
        return None
    rendition=originals[0].get('representation')
    if not isinstance(rendition,dict) or rendition.get('frame')!='full-original':
        return None
    question={key:case.get(key) for key in ('field','place','number','name','page','slot','panelId')}
    row={key:value for key,value in loc.items() if key not in ('language','captureItemKey','accountingKey','originalSha256')}
    if case['field'] in ('captionName','photoMembership',line_protocol.FIELD) and (
            not case.get('number') or not protocol.slot(row.get('line')) or row['line']>len(item['caption'].splitlines())):
        return None
    return protocol.digest(['same-authenticated-gallery-question-v1',case['sourceId'],case['editionId'],case['section'],
                            item['originalSha256'],item['caption'],item.get('binding'),item.get('slug'),rendition,question,row])


def prior_key_rows(db,row):
    rows=db.execute("""SELECT p.key,p.case_json,p.first_seen,p.runs,p.last_attempt,p.result_key,r.record,r.observed_at
        FROM proposal_targets p LEFT JOIN proposal_results r ON r.key=p.result_key
        WHERE (p.source,p.edition,p.section)=(?,?,?)""",scope(row))
    indexed=defaultdict(list)
    for result in rows:
        case=json.loads(result['case_json'])
        loc=case.get('sourceLocation',{})
        if loc.get('captureItemKey') and loc.get('accountingKey'):
            indexed[case['field'],loc['captureItemKey'],loc['accountingKey']].append(result)
    return indexed


def reused_result(placement,rows):
    """Respect old keys only when the receipt identifies today's exact scoped reads."""
    case,item=placement.case,placement.item
    loc=placement.location
    expected={s['id']:s for s in item['evidence'] if s['kind'] in ('capture-block','source-preview','page-text')}
    for row in sorted(rows,key=lambda row:(row['observed_at'] or 2**63-1,row['key'])):
        if not row['record']:
            continue
        result=json.loads(row['record'])
        old=result['case']
        oldloc=old.get('sourceLocation',{})
        if ((result.get('status') not in USABLE_RESULTS and not pdf_recheck.verified_derivation(result))
                or not (result.get('provider') or {}).get('attemptId')
                or any(old.get(k)!=case.get(k) for k in ('sourceId','editionId','editionSha256','section','field','place','number',
                                                         'name','page','slot','panelId'))
                or {k:v for k,v in oldloc.items() if k!='language'}!={k:v for k,v in loc.items() if k!='language'}):
            continue
        accepted=set()
        for read in result.get('evidence',[]):
            spec=expected.get(read.get('evidenceId'))
            if (not spec or read.get('itemKey')!=item['key'] or read.get('representation')!=spec['kind']
                    or not protocol.checksum(read.get('readSha256'))):
                continue
            if spec['kind']=='source-preview' and read.get('sourceSha256')!=item['originalSha256']:
                continue
            source=(spec.get('locator') or {}).get('sourceSha256')
            if source and source!=read.get('sourceSha256'):
                continue
            accepted.add(spec['kind'])
        required='page-text' if item['kind']=='pdfPage' else 'capture-block'
        if required in accepted and (case['field'] not in VISUAL or 'source-preview' in accepted):
            return row['key']
    return None


def empty_legacy_caption(row,placement):
    """Retry the old quote mismatch once the current placement has literal text."""
    if placement.field!='captionName' or not row['record']:
        return False
    result=json.loads(row['record'])
    return (result.get('status')=='evidence_unavailable' and not result.get('provider') and
            not result.get('attempts') and any(issue.get('reason')=='proposal_evidence_representation_empty'
                                               for issue in result.get('skippedEvidence',[])))


def unread_evidence(result):
    """Keep the original skip codes when the broker opened no usable evidence and paid for no model."""
    skips=result.get('skippedEvidence')
    if (result.get('status') not in UNAVAILABLE_RESULTS or result.get('provider') or result.get('attempts') or
            result.get('output') or not isinstance(skips,list) or not skips):
        return set()
    reasons=set()
    for skip in skips:
        reason=skip.get('reason') if isinstance(skip,dict) else None
        if not isinstance(reason,str) or not re.fullmatch(r'[a-z0-9_]{1,120}',reason):
            reason='proposal_evidence_reason_unavailable'
        reasons.add(reason)
    return reasons


def retry_unpaid(terminal,case,snapshot):
    if not terminal or not terminal['record'] or terminal['runs']>=MAX_TARGET_ATTEMPTS:
        return False
    result=json.loads(terminal['record'])
    failures=unread_evidence(result)
    if not failures or not failures<=REFRESHABLE_EVIDENCE or not protocol.checksum(snapshot):
        return False
    prior=result.get('case') or {}
    if not prior.get('inventoryId') or ({k:v for k,v in prior.items() if k!='inventoryId'}!=
                                        {k:v for k,v in case.items() if k!='inventoryId'}):
        return False
    old_snapshot=(result.get('readScope') or {}).get('captureSnapshot')
    # Old receipts retain their inventory. They cannot prove an earlier same-inventory snapshot.
    return (prior['inventoryId']!=case['inventoryId'] or
            protocol.checksum(old_snapshot) and old_snapshot!=snapshot)


def unread_reason(result,failures):
    return next(iter(failures)) if len(failures)==1 else result['status']


def ranked(placements,seed):
    return sorted(placements,key=lambda p:protocol.digest([seed,p.identity]))


def sample_choices(placements,seed,budget):
    """Share one per-section budget across different supported field families."""
    families=defaultdict(list)
    for choice in ranked(placements,seed):
        families[choice.field].append(choice)
    ordered=sorted(families,key=lambda field:protocol.digest([seed,field]))
    candidates=(choice for round_at in range(budget) for field in ordered
                for choice in families[field][round_at:round_at+1])
    return {p.identity for p in islice(candidates,budget)}


def refill(db,now,budget,enqueue,fields=None):
    """Release one section batch when its admitted held questions got attention."""
    selected=packed(sorted(fields)) if fields else None
    row=db.execute("""SELECT s.source,s.edition,s.section,s.inventory,c.complete_snapshot
        FROM sections s JOIN capture_scans c USING(source,edition,section)
        WHERE s.status='active' AND s.last_complete IS NOT NULL AND c.inventory=s.inventory
          AND EXISTS (SELECT 1 FROM proposal_admission b
              WHERE (b.source,b.edition,b.section,b.inventory,b.capture_snapshot)=
                    (s.source,s.edition,s.section,s.inventory,c.complete_snapshot) AND b.state='held_not_selected' AND (? IS NULL OR json_extract(b.case_json,'$.field') IN (SELECT value FROM json_each(?))))
          AND NOT EXISTS (SELECT 1 FROM proposal_admission a JOIN proposal_targets t ON t.key=a.target_key
              WHERE (a.source,a.edition,a.section,a.inventory,a.capture_snapshot)=
                    (s.source,s.edition,s.section,s.inventory,c.complete_snapshot) AND a.state='eligible'
                AND t.kind='held' AND t.runs=0 AND t.result_key IS NULL AND t.evidence_state IS NULL
                AND (? IS NULL OR json_extract(a.case_json,'$.field') IN (SELECT value FROM json_each(?))))
        ORDER BY s.source,s.edition,s.section LIMIT 1""",(selected,selected,selected,selected)).fetchone()
    if not row:
        return
    ready=db.execute("""SELECT key,case_json FROM proposal_admission
        WHERE (source,edition,section,inventory,capture_snapshot)=(?,?,?,?,?) AND state='held_not_selected'
        AND (? IS NULL OR json_extract(case_json,'$.field') IN (SELECT value FROM json_each(?)))
        ORDER BY first_seen,key LIMIT ?""",(*scope(row),row['inventory'],row['complete_snapshot'],selected,selected,max(1,budget))).fetchall()
    for placement in ready:
        enqueue(db,json.loads(placement['case_json']),now,capture_snapshot=row['complete_snapshot'])
        db.execute("""UPDATE proposal_admission SET state='eligible',reason='held_with_source_evidence'
                      WHERE key=?""",(placement['key'],))



def plan(db,row,placements,now,seed,samples,enqueue):
    previous=prior_key_rows(db,row)
    states,references,groups,representatives={}, {}, defaultdict(list), []
    for p in placements:
        if gap:=evidence_gap(p):
            states[p.identity]=('held_without_evidence',gap)
            continue
        if key:=equivalent_question(p):
            groups[key].append(p)
        else:
            representatives.append(p)

    for group in groups.values():
        by_language=Counter(p.language for p in group)
        if any(count>1 for count in by_language.values()):
            # Repeated placements in a language can hide an ambiguous row scope.
            representatives.extend(group)
            continue
        ready=[]
        for p in group:
            rows=previous[p.field,p.item['key'],p.location['accountingKey']]
            if key:=reused_result(p,rows):
                ready.append((p,key))
        if ready:
            representative,existing=sorted(ready,key=lambda entry:entry[0].identity)[0]
            for p in group:
                references[p.identity]=existing
                states[p.identity]=('prior_observation','same_placement_prior_result' if p==representative else
                                    'identical_caption_question_prior_result')
            continue
        representatives.append(representative:=min(group,key=lambda p:(p.kind!='held',p.identity)))
        for p in group:
            if p is representative:
                continue
            references[p.identity]=representative.target
            states[p.identity]=('identical_observation','identical_original_caption_slot_and_question')

    unfinished=[]
    reopen={}
    for p in representatives:
        rows=previous[p.field,p.item['key'],p.location['accountingKey']]
        terminal=next((old for old in rows if old['key']==p.target and old['result_key']),None)
        if terminal and empty_legacy_caption(terminal,p):
            reopen[p.identity]=terminal['result_key']
            unfinished.append(p)
        elif retry_unpaid(terminal,p.case,row['complete_snapshot']):
            unfinished.append(p)
        elif terminal:
            result=json.loads(terminal['record']) if terminal['record'] else {}
            failures=unread_evidence(result)
            states[p.identity]=('held_without_evidence',unread_reason(result,failures)) if failures else (
                'completed','retained_model_result')
        elif p.field in DIRECT_REUSE and not p.location.get('companionItemKeys') and (key:=reused_result(p,rows)):
            references[p.identity]=key
            states[p.identity]=('prior_observation','same_placement_prior_result')
        else:
            unfinished.append(p)
    selected=sample_choices([p for p in representatives if p.kind=='sample'],seed,samples)
    held_families=defaultdict(list)
    for p in ranked([p for p in unfinished if p.kind=='held'],seed):
        held_families[p.field].append(p)
    held={p.identity for field,items in held_families.items()
          for p in (items if field in protocol.SEMANTIC and field not in protocol.PDF_FIELDS else items[:max(1,samples)])}
    for p in unfinished:
        if p.identity in selected or p.identity in held:
            states[p.identity]=('eligible','sampled_supported_field' if p.kind=='sample' else 'held_with_source_evidence')
            enqueue(db,p.case,now,capture_snapshot=row['complete_snapshot'])
            if result:=reopen.get(p.identity):
                db.execute("""UPDATE proposal_targets SET result_key=NULL,runs=max(0,runs-1),last_attempt=NULL,
                              evidence_state=NULL,next_at=? WHERE key=? AND result_key=?""",(now,p.target,result))
        else:
            states[p.identity]=('sample_not_selected','section_sample_budget') if p.kind=='sample' else (
                'held_not_selected','held_field_budget')
    for p in placements:
        state,reason=states[p.identity]
        rows=previous[p.field,p.item['key'],p.location['accountingKey']]
        first=min((old['first_seen'] for old in rows),default=now)
        if p.item.get('sharedReviewScope'):
            age=db.execute("SELECT min(first_seen) FROM anonymous_face_members WHERE target_key=?",(p.target,)).fetchone()[0]
            if age is not None:
                first=min(first,age)
        db.execute("""INSERT INTO proposal_admission VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET inventory=excluded.inventory,capture_snapshot=excluded.capture_snapshot,
              case_json=excluded.case_json,state=excluded.state,reason=excluded.reason,source_reason=excluded.source_reason,
              target_key=excluded.target_key,reference_key=excluded.reference_key,
              first_seen=min(proposal_admission.first_seen,excluded.first_seen)
            WHERE (proposal_admission.inventory,proposal_admission.capture_snapshot,proposal_admission.case_json,
                   proposal_admission.state,proposal_admission.reason,proposal_admission.source_reason,
                   proposal_admission.target_key,proposal_admission.reference_key)
               IS NOT (excluded.inventory,excluded.capture_snapshot,excluded.case_json,excluded.state,excluded.reason,
                       excluded.source_reason,excluded.target_key,excluded.reference_key) OR proposal_admission.first_seen>excluded.first_seen""",
            (p.identity,*scope(row),row['inventory'],row['complete_snapshot'],packed(p.case),
             first,state,reason,p.reading['reason'],p.target,references.get(p.identity)))

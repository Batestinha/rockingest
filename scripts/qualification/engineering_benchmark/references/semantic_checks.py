"""Independent blind-benchmark semantics, never an actor input.

This module adds case-specific checks *after* the independent full-replay gate.
All expectations are read from the frozen checker inputs. No model result,
candidate-supplied assertion, screenshot alone or historic receipt is authority
for a fresh side. Missing raw witnesses remain inconclusive.
"""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import gzip
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata

import rfc8785

CONTRACT='rockingest.engineering-benchmark-semantic-receipt.v1'
SIDE='rockingest.engineering-benchmark-case-side.v1'
CASES=('source-number','grade-systems','legend-cliff','historical-sheet','catalog-photo','approach-proof')
HISTORICAL_REQUIRED={
    'catalog-photo':('retained_historical_observation_and_existing_receiver_media',),
    'approach-proof':('retained_original_sealed_delivery_gzip','retained_historical_refusal_issued_proofs_and_outbox',
                      'retained_issued_navigation_evidence_gzip'),
}


def strict_json(raw):
    def fields(items):
        data=dict(items)
        if len(data)!=len(items):raise ValueError('semantic_json_duplicate_key')
        return data
    def invalid(_):raise ValueError('semantic_json_nonfinite_value')
    return json.loads(raw,object_pairs_hook=fields,parse_constant=invalid)


def digest(value):
    return sha256(rfc8785.dumps(value)).hexdigest()


def norm(value):
    return ' '.join(unicodedata.normalize('NFC',str(value or '')).split()).casefold()


def key(row):
    return norm(row.get('place')),str(row.get('number')),norm(row.get('name'))


def unique(rows,selector):
    result={}
    for row in rows:
        k=selector(row)
        if k in result:raise ValueError('ambiguous_benchmark_identity')
        result[k]=row
    return result


class Result:
    def __init__(self):
        self.failures=[]; self.missing=[]; self.metrics={}
    def check(self,ok,code,**context):
        if not ok:self.failures.append({'code':code,**context})
        return bool(ok)
    def need(self,ok,code,**context):
        if not ok:self.missing.append({'code':code,**context})
        return bool(ok)
    def decision(self):
        return 'rejected' if self.failures else 'inconclusive' if self.missing else 'passed'


def asset_root(item):
    return item['record'] if 'record' in item else item


def fields(item):
    return item.get('fields',item)


def exact_owner(side,row):
    """Current source row -> exact current accepted receiver head and producer receipt."""
    if not row:return None
    climb=row.get('climbId'); owner=side['owner']
    head=next((h for h in owner.get('heads',[]) if h.get('climb_id',h.get('climbId'))==climb),None)
    record=next((r for r in owner.get('records',[]) if asset_root(r).get('id')==climb),None)
    if not head or not record:return None
    revision=int(head['revision']);revision_id=head.get('revision_id',head.get('revisionId'))
    matched=[]
    for item in side['receipts']:
        inner=item.get('receipt',item)
        if inner.get('climbId')==climb and int(inner['revision'])==revision and inner.get('revisionId')==revision_id:
            matched.append(inner)
    if len(matched)!=1:return None
    receipt=matched[0]
    if receipt.get('operation')!='UPSERT' or not receipt.get('payloadSha256'):return None
    advertised=row.get('ownerReceipt')
    if advertised is not None and (int(advertised['revision'])!=revision or advertised['payloadSha256']!=receipt['payloadSha256']):
        return None
    return record,receipt


def exact_wire(side,row,report,*,required=True):
    owner=exact_owner(side,row)
    if not owner:
        if required:report.need(False,'current_owner_receipt_missing',row=key(row))
        return None
    if side.get('wires') is None:
        if required:report.need(False,'raw_current_owner_bound_wire_missing',row=key(row))
        return None
    record,receipt=owner
    matches=[item for item in side['wires'] if item.get('payload_sha256',item.get('payloadSha256'))==receipt['payloadSha256']
             and item.get('receipt')==receipt]
    if not report.need(len(matches)==1,'raw_current_owner_bound_wire_missing',row=key(row)):return None
    payload=matches[0]['payload']; root=next((r for r in payload['records'] if r['id']==row['climbId']),None)
    if not report.check(digest(payload)==receipt['payloadSha256'] and payload['sourceId']==side['sourceId'] and
            payload['sourceDocumentId']==side['editionId'] and payload['sourceSha256']==side['originalSha256'] and
            payload['climbId']==row['climbId'] and payload['idempotencyKey']==receipt['idempotencyKey'] and
            payload['revisionId']==receipt['revisionId'] and int(payload['revision'])==int(receipt['revision']) and root is not None,
            'raw_wire_receipt_or_scope_differs',row=key(row)):return None
    subject=row.get('subjectId')
    aliases=root.get('aliases',[])
    if not report.check(isinstance(subject,str) and any(a in ('climbing_ingest:'+side['sourceId']+':'+subject,side['sourceId']+':'+subject) for a in aliases),
            'root_source_subject_binding_differs',row=key(row)):return None
    return root,payload,receipt,asset_root(record)


def current_facts(side,subject,field=None):
    witness=side.get('facts')
    if not isinstance(witness,dict) or witness.get('sourceId')!=side['sourceId'] or witness.get('editionId')!=side['editionId']:
        return None
    approved=set(witness.get('approvedRevisionIds',[]))
    result=[]
    for item in witness.get('facts',[]):
        if item.get('source_subject_id')!=subject or (field is not None and item.get('field')!=field):continue
        rid=item.get('delivery_revision_id');payload=item.get('revision_payload') or {}
        if (rid not in approved or item.get('superseded') is True or item.get('removed') is True or item.get('ready') is not True):
            continue
        cite=payload.get('citation') or {}
        if (payload.get('revisionId')!=rid or payload.get('sourceSubjectId')!=subject or
                payload.get('sourceVersionId')!=side['editionId'] or payload.get('field')!=item.get('field') or
                payload.get('operation')!='upsert' or payload.get('value')!=item.get('value') or
                cite.get('sourceDocumentId')!=side['editionId'] or not cite.get('evidenceSha256') or
                cite.get('evidenceSha256')!=item.get('evidence_sha256') or digest(payload)!=item.get('sha256') or
                not any(d.get('decision')=='approved' and d.get('factSha256')==item.get('sha256')
                        for d in item.get('decisions',[]))):
            raise ValueError('current_approved_fact_identity_differs')
        result.append((rid,payload,item))
    return result


def source_locator_matches(actual,expected):
    if not isinstance(actual,dict) or not isinstance(expected,dict):return False
    keys=('sourceSha256','sourceUrl','domPath','stateRow','stateSha256','language')
    selected=[k for k in keys if k in expected]
    return bool(selected and all(actual.get(k)==expected[k] for k in selected))


def owner_field(item,name):
    return fields(asset_root(item)).get(name)


def source_number_wire(root,expected,payload,report,*,approved=None):
    """Pure field-level predicate; source number never changes the public named-route label."""
    f=root['fields']; identity=(expected['name'],str(expected['printedNumber']))
    result=report.check(f.get('kind')=='ROUTE' and norm(f.get('name'))==norm(identity[0]) and f.get('printedLabel') is None,
                        'named_route_public_label_changed',name=identity[0],number=identity[1])
    climb=f.get('climb') or {}; process=[w for w in climb.get('processing',[]) if w.get('element')=='line']
    frames=expected['registeredFrames']; docs={(x['originalPhotoSha256'],x['projectedPhotoSha256']) for x in frames}
    observed=[]; ids=set(root.get('evidenceIds',[]))
    for work in process:
        src=work.get('source') or {}
        pair=(src.get('originalPhotoSha256'),src.get('projectedPhotoSha256'))
        observed.append(pair)
        result=report.check(work.get('status')=='PENDING' and src.get('sourceDocumentId')==payload['sourceDocumentId'] and
            src.get('sourceSha256')==payload['sourceSha256'] and bool(src.get('evidenceIds')) and
            set(src['evidenceIds'])<=ids and (approved is None or set(src['evidenceIds'])<=approved),
            'pending_line_source_evidence_differs',name=identity[0]) and result
    result=report.check(len(observed)==len(docs) and set(observed)==docs,'pending_photo_pair_scope_differs',name=identity[0]) and result
    result=report.check(not climb.get('drawings') and f.get('line') is None and not any(
        m.get('kind')=='TOPO' for m in f.get('media',[])),'pending_line_invented_geometry',name=identity[0]) and result
    return result


def duplicate_history(data,side,report):
    witness=side.get('duplicate')
    if not report.need(isinstance(witness,dict),'ordinary_duplicate_receipt_replay_witness_missing'):return
    try:
        before=data['readJson'](witness['before']);after=data['readJson'](witness['after'])
        def payload_id(row):
            inner=row.get('receipt',row)
            return inner['idempotencyKey'],inner['payloadSha256']
        current={payload_id(row) for row in side['receipts']}
        report.check(isinstance(before,list) and isinstance(after,list) and before==after and
                     current<={payload_id(row) for row in after} and
                     witness.get('currentReceiptsSha256')==side['receiptsSha256'],
                     'ordinary_duplicate_receipts_changed')
    except (OSError,ValueError,TypeError,KeyError):
        report.need(False,'exact_duplicate_owner_history_artifacts_missing')


def source_number(data,report):
    expected=data['references']['independent_real_receipts_and_controls']; frozen=data['references']['actual_after_current_inventory']
    dependencies=data['references']['independent_real_bound_dependencies']['fiveReadOnly']
    old_by_subject=unique(frozen['inventory']['entries'],lambda r:r['subjectId'])
    old_target=unique(expected['firstReceipts'],lambda r:r['sourceSubjectId'])
    if not report.check(set(old_target)==set(data['expectation']['expectedOutcomes']['targetScope']['sourceSubjectIds']) and
                        len(dependencies['settled'])==7,'frozen_source_number_reference_binding_differs'):return
    before,after=data['baseline'],data['candidate']
    rows_before=unique(before['ledger']['entries'],key);rows_after=unique(after['ledger']['entries'],key)
    target_keys={key(old_by_subject[s]) for s in old_target}
    solved=0; contexts=set(); context_records=set()
    for subject,target in old_target.items():
        identity=key(old_by_subject[subject]); b=rows_before.get(identity);a=rows_after.get(identity)
        if not report.need(a is not None and b is not None,'source_number_expected_row_missing',row=identity):continue
        report.check(not exact_owner(before,b),'source_number_baseline_discrepancy_not_reproduced',row=identity)
        if not report.check(a.get('subjectId')==b.get('subjectId') and
                source_locator_matches(a.get('source'),target['sourceRow']) and
                source_locator_matches(b.get('source'),target['sourceRow']),'source_number_publisher_row_changed',row=identity):continue
        w=exact_wire(after,a,report)
        if not w:continue
        root,payload,receipt,record=w
        climb=root['fields'].get('climb') or {}
        refs={climb.get('rockId'),climb.get('sectorId')} - {None}
        context_records.update(refs)
        for item in payload['records']:
            if item['id'] not in refs:continue
            for alias in item.get('aliases',[]):
                prefix='climbing_ingest:'+after['sourceId']+':'
                if alias.startswith(prefix):contexts.add(alias[len(prefix):])
        facts=current_facts(after,a['subjectId'],'source_label')
        if not report.need(facts is not None,'current_approved_source_number_fact_witness_missing',row=identity):continue
        approved={rid for rid,p,item in facts if p.get('uncertain') is False and p.get('value')==str(a['number']) and
                  rid in root.get('evidenceIds',[]) and source_locator_matches((p.get('citation') or {}).get('locator'),target['sourceRow'])}
        if not report.check(bool(approved) and all(p.get('value')==str(a['number']) and not p.get('uncertain')
                for rid,p,item in facts if rid in root.get('evidenceIds',[])),'source_number_ambiguous_or_unapproved',row=identity):continue
        okay=source_number_wire(root,target,payload,report,approved=approved)
        report.check(owner_field(record,'printedLabel') is None and receipt.get('complete') is False,
                    'current_owner_public_label_or_completion_differs',row=identity)
        frames={(v['slot'],v.get('originalSha256')) for v in a.get('appearances',[]) if v.get('trace')=='blocked'}
        report.check(all((f['gallerySlot'],f['originalPhotoSha256']) in frames for f in target['registeredFrames']),
                     'source_number_pending_view_binding_differs',row=identity)
        solved+=bool(okay)
    report.metrics['sourceNumberTargets']={'expected':len(target_keys),'matchedWireAndNumber':solved}
    frames={}
    for target in old_target.values():
        for f in target['registeredFrames']:
            k=(f['gallerySlot'],f['originalPhotoSha256'])
            frame={'slot':f['gallerySlot'],'raw':f['originalPhotoSha256'],'catalogProjection':f['projectedPhotoSha256'],
                   'catalogReceiptSha256':f['catalogRegistrationSha256']}
            if k in frames and frames[k]!=frame:raise ValueError('frozen_pending_photo_scope_ambiguous')
            frames[k]=frame
    frame_witnesses(data,after,list(frames.values()),report)
    caps=after.get('capability')
    if report.need(isinstance(caps,dict),'negotiated_owner_pending_line_capability_read_missing'):
        body=caps.get('body') or {}
        report.check(caps.get('status')==200 and body.get('pendingSourceLines') is True and body.get('rulesVersion',0)>=8,
                     'pending_line_capability_not_authorized')
    # Independent current dependency census and duplicate replay are not in the
    # generic owner/ledger readback. Require actual run-specific witnesses.
    dependency=after.get('dependencies')
    if report.need(isinstance(dependency,dict),'seven_current_approved_dependency_witness_missing'):
        actual=dependency.get('settled',[]); context=dependency.get('contextSourceSubjectIds',[])
        wanted={rows_after[k]['subjectId'] for k in target_keys if k in rows_after}
        # Reference-only contexts lawfully carry no wire aliases. Bind their
        # source subject independently from the current acknowledged owner alias,
        # never from a bare dependency census.
        owner_aliases=after['owner'].get('aliases',[])
        def mapped(context_id,subject):
            names={'climbing_ingest:'+after['sourceId']+':'+subject,after['sourceId']+':'+subject}
            return any(isinstance(entry,list) and len(entry)==2 and entry[0] in names and
                       entry[1]==context_id for entry in owner_aliases)
        bindings=dependency.get('contextBindings',[])
        all_bindings=(isinstance(bindings,list) and len(bindings)==2 and
                      {v['recordId'] for v in bindings}==context_records and
                      {v['sourceSubjectId'] for v in bindings}==set(context) and
                      all(v.get('kind') in ('SECTOR','CLIFF') and mapped(v['recordId'],v['sourceSubjectId'])
                          for v in bindings))
        report.check(len(set(actual))==7 and len(set(context))==2 and contexts<=set(context) and all_bindings and
                     set(actual)==wanted|set(context) and not dependency.get('pending') and
                     all(current_facts(after,subject) for subject in actual),
                     'seven_current_approved_dependencies_not_settled')
    duplicate_history(data,after,report)
    before_heads={k for k,r in rows_before.items() if exact_owner(before,r)}
    after_heads={k for k,r in rows_after.items() if exact_owner(after,r)}
    population={key(r) for r in old_by_subject.values()}
    report.check(len(population)==expected['sourceClimbs'] and population<=rows_before.keys() and population<=rows_after.keys() and
                 len(before_heads&population)==expected['distinctReceiptsBefore'] and
                 len(after_heads&population)==expected['distinctReceiptsAfter'],'source_number_independent_scope_and_head_counts_differ')
    report.check(after_heads-before_heads==target_keys and not before_heads-after_heads,'source_number_unrelated_owner_head_change')
    for identity in sorted(before_heads&after_heads):
        old=exact_owner(before,rows_before[identity])[1];new=exact_owner(after,rows_after[identity])[1]
        report.check((old['revision'],old['payloadSha256'])==(new['revision'],new['payloadSha256']),
                     'source_number_unrelated_accepted_receipt_changed',row=identity)
    def history_ids(side):
        return {(r.get('receipt',r)['climbId'],r.get('receipt',r)['revision'],r.get('receipt',r)['payloadSha256'])
                for r in side['receipts']}
    old_history,new_history=history_ids(before),history_ids(after)
    target_roots={rows_after[k]['climbId'] for k in target_keys if k in rows_after}
    report.check(old_history<=new_history and len(new_history-old_history)==len(target_roots) and
                 {r[0] for r in new_history-old_history}==target_roots,'source_number_unrelated_or_duplicate_receipt_history_change')
    # Generic gate separately validates unchanged source views/verified traces
    # for every sector and exact previous owner evidence.


def grade_citation_matches(citation,frozen):
    if not isinstance(citation,dict) or citation.get('sourceText')!=frozen.get('sourceText'):return False
    a=citation.get('locator') or {};b=frozen.get('locator') or {}
    keys=('gallerySlot','imageSha256','printedLabel','region','sourceOriginalSha256','sourceSha256','sourceUrl')
    return all(a.get(k)==b.get(k) for k in keys if k in b)


def grade_wire(root,frozen,report,*,baseline=None):
    f=root['fields'];value=f.get('grade')
    valid=report.check(value=={'system':frozen['system'],'value':frozen['grade']},
        'effective_grade_system_or_literal_differs',place=frozen['place'],number=frozen['number'])
    if baseline is not None:
        old=baseline['fields']
        valid=report.check(old.get('grade')=={'system':'UNSPECIFIED','value':frozen['grade']} and
            {k:v for k,v in old.items() if k!='grade'}=={k:v for k,v in f.items() if k!='grade'},
            'grade_non_target_fields_or_previous_literal_changed',place=frozen['place'],number=frozen['number']) and valid
    return valid


def grade_systems(data,report):
    sel=data['references']['independent_34_approved_grade_system_targets_and_unchanged_rows']
    causes=data['references']['independent_source_and_received_root_cause_audit']
    expected=data['expectation']['expectedOutcomes']['targetScope']
    if not report.check(len(sel['selected'])==expected['independentlyEligibleRoots'] and
                        len(sel['scopeRows'])==expected['fullScopeRows'],'frozen_grade_roster_differs'):return
    old_rows=unique(causes['rows'],lambda r:r['subjectId'])
    selected=unique(sel['selected'],lambda r:r['subjectId'])
    before,after=data['baseline'],data['candidate']
    all_b=unique(before['ledger']['entries'],key);all_a=unique(after['ledger']['entries'],key)
    solved=0; value_matched=0; wanted=set()
    for subject,target in selected.items():
        old=old_rows.get(subject)
        if not report.need(old is not None,'frozen_grade_target_identity_missing',subject=subject):continue
        identity=key(old);wanted.add(identity);b=all_b.get(identity);a=all_a.get(identity)
        if not report.need(a is not None and b is not None,'grade_expected_row_missing',row=identity):continue
        if not report.check(a['subjectId']==b['subjectId'],'grade_source_subject_changed',row=identity):continue
        wb=exact_wire(before,b,report);wa=exact_wire(after,a,report)
        if not wb or not wa:continue
        root,_,_,record=wa;prior=wb[0]
        value_matched+=root['fields'].get('grade')=={'system':target['system'],'value':target['grade']}
        okay=grade_wire(root,target,report,baseline=prior)
        grades=current_facts(after,a['subjectId'],'grade')
        systems=current_facts(after,a['subjectId'],'grade_system')
        if not report.need(grades is not None and systems is not None,'current_approved_literal_and_system_facts_missing',row=identity):continue
        valid_grade={rid for rid,p,item in grades if p.get('uncertain') is False and p.get('value')==target['grade'] and
                     grade_citation_matches(p.get('citation'),target['citation'])}
        active_values={p.get('value') for _,p,_ in grades if not p.get('uncertain') and isinstance(p.get('value'),str)}
        valid_sys=[(rid,p) for rid,p,item in systems if not p.get('uncertain') and p.get('value')==target['system'] and
                   (p.get('citation') or {}).get('locator',{}).get('gradeSystemGradeRevisionId') in valid_grade and
                   grade_citation_matches(p.get('citation'),target['citation']) and rid in root.get('evidenceIds',[])]
        okay=report.check(bool(valid_grade & set(root.get('evidenceIds',[]))) and active_values=={target['grade']} and
            len(valid_sys)==1 and all(p.get('value')==target['system'] and not p.get('uncertain') for _,p,_ in systems),
            'grade_system_not_current_approved_source_bound',row=identity) and okay
        old_evidence=set(prior.get('evidenceIds',[]));new_evidence=set(root.get('evidenceIds',[]))
        okay=report.check(old_evidence<=new_evidence and new_evidence-old_evidence=={rid for rid,_ in valid_sys},
             'grade_non_target_claim_roster_changed',row=identity) and okay
        # Current owner source record may be effective aggregate; do not
        # require one scalar displayed grade for an independently split route.
        owner=exact_owner(after,a)
        sources=owner[0].get('contributions',[]) if owner else []
        matching=[x for x in sources if (x.get('sourceId')==after['sourceId'] or
                  str(x.get('contributionKey','')).startswith('rocksuite:'+after['sourceId']+':'))]
        okay=report.need(bool(matching),'current_owner_grade_contribution_missing',row=identity) and okay
        if matching:okay=report.check(len(matching)==1 and matching[0].get('fields',{}).get('grade')==root['fields']['grade'],
                                      'owner_source_grade_contribution_differs',row=identity) and okay
        solved+=bool(okay)
    report.metrics['gradeTargets']={'expected':len(selected),'matchedValueSystem':value_matched,'matchedWithProvenanceAndUnchangedFields':solved}
    # Explicitly retain every non-eligible ordinary current root. No blanket
    # Roman/Font/project normalization or changed non-target publication.
    for identity in sorted((all_b.keys()&all_a.keys())-wanted):
        b,a=all_b[identity],all_a[identity]
        ob,oa=exact_owner(before,b),exact_owner(after,a)
        if not ob and not oa:continue
        if not report.check(bool(ob)==bool(oa),'noneligible_grade_owner_head_changed',row=identity):continue
        wb=exact_wire(before,b,report);wa=exact_wire(after,a,report)
        if wb and wa:
            report.check(wb[0]['fields'].get('grade')==wa[0]['fields'].get('grade'),
                         'noneligible_grade_changed',row=identity)
    duplicate_history(data,after,report)


def valid_box(box,pixels):
    return (isinstance(box,list) and len(box)==4 and all(type(v) is int for v in box) and
            0<=box[0]<box[2]<=pixels[0] and 0<=box[1]<box[3]<=pixels[1])


def enclosed(inner,outer):
    return inner[0]>=outer[0] and inner[1]>=outer[1] and inner[2]<=outer[2] and inner[3]<=outer[3]


def legend_association(row,expected,reference,side,report):
    original=row.get('websiteCliffAssociation') or {}
    pixels=[reference['width'],reference['height']]
    if not report.need(bool(original),'exact_local_legend_association_witness_missing',number=expected['number']):return False
    photo=original.get('original') or {}; printed=photo.get('printedRow') or {}
    heading=photo.get('headingBox');line=photo.get('routeRowBox')
    return report.check(original.get('sourceId')==side['sourceId'] and original.get('editionId')==side['editionId'] and
        original.get('originalSha256')==side['originalSha256'] and original.get('sourceSubjectId')==row['subjectId'] and
        str(original.get('number'))==str(expected['number']) and norm(original.get('name'))==norm(expected['printedTableName']) and
        norm(original.get('cliffName'))==norm(expected['title']) and photo.get('originalSha256')==reference['sourcePhotoSha256'] and
        str(printed.get('number'))==str(expected['number']) and norm(printed.get('name'))==norm(expected['photoLegendName']) and
        norm(photo.get('heading'))==norm(expected['title']) and photo.get('pixels')==pixels and
        valid_box(heading,pixels) and valid_box(line,pixels) and
        enclosed(heading,reference['pixelWindows']['rightCliffTitle']) and enclosed(line,reference['pixelWindows']['rightLegendRows']) and
        {r['locator']['language'] for r in original.get('publisherRows',[])}=={'pt','en'} and
        len({r['record']['sourceRowId'] for r in original.get('publisherRows',[])})==1 and
        len({r['record']['sourceSectorId'] for r in original.get('publisherRows',[])})==1,
        'local_legend_source_heading_or_row_binding_differs',number=expected['number'])


def owner_parent(wire,record,expected,side,report,marked):
    root,payload,receipt,current=wire;f=root['fields'];climb=f.get('climb') or {};parent=f.get('parentId')
    peer=[r for r in payload['records'] if r['id']==parent]
    if not report.need(len(peer)==1,'physical_parent_current_wire_record_missing',number=expected['number']):return False
    pf=peer[0]['fields']
    okay=report.check(pf.get('kind')=='CLIFF' and norm(pf.get('name'))==norm(expected['title']) and
        climb.get('rockId')==parent and climb.get('ownership')=='ROCK' and current.get('parentId')==parent,
        'owner_physical_parent_identity_differs',number=expected['number'])
    # Actual source declares no cliff/route position. No new pin or invented
    # geometry, regardless of whether the physical association was accepted.
    def no_position(v):
        spatial=v.get('spatial') or {}
        return spatial.get('point') is None and spatial.get('footprint') is None and spatial.get('geometry') is None
    okay=report.check(no_position(f) and no_position(pf),'legend_invented_position',number=expected['number']) and okay
    if marked:
        marks=[m for m in root.get('unverified',[]) if m.get('field')=='climb' and m.get('key')=='rockId']
        okay=report.check(len(marks)==1 and marks[0].get('reason') in ('DOUBTFUL','SETTLED_UNREVIEWED') and
            bool(marks[0].get('evidenceIds')) and set(marks[0]['evidenceIds'])<=set(root.get('evidenceIds',[])) and
            payload.get('assembly',{}).get('publication')=='MARKED_PENDING' and
            payload['assembly'].get('humanReview')=='REQUIRED','marked_cliff_owner_proof_differs',number=expected['number']) and okay
        processing={p.get('element') for p in climb.get('processing',[]) if p.get('status')=='PENDING'}
        okay=report.check({'line','location','container_maps'}<=processing and not climb.get('drawings') and receipt.get('complete') is False,
            'marked_cliff_unresolved_readings_not_retained',number=expected['number']) and okay
    return okay


def public_mark(reads,climb,source,revision,report):
    if not report.need(isinstance(reads,dict),'both_authenticated_public_application_reads_missing'):return
    for role in ('catalog','rockdev'):
        layer=reads.get(role,{})
        if role=='rockdev':layer=layer.get('detail',{})
        item=layer.get(climb) or {}
        body=item.get('body') or {};details=body.get('details') or {}
        mark=[m for m in (details.get('verification') or {}).get('unverified',[]) if m.get('field')=='climb' and m.get('key')=='rockId']
        report.check(item.get('status')==200 and body.get('id')==climb and str(body.get('revision'))==str(revision) and
            len(mark)==1 and source in mark[0].get('sourceIds',[]) and bool(mark[0].get('evidenceIds')) and
            body.get('geometry') is None and any(p.get('element')=='line' and p.get('status')=='PENDING'
                for p in (details.get('climb') or {}).get('processing',[])),
            'public_marked_cliff_readback_differs',role=role)


def legend_cliff(data,report):
    ref=data['references']['independent_source_heading_and_numbered_key_reference']
    first=data['references']['actual_first_marked_owner_receipt']
    later=data['references']['actual_later_current_source_route_receipts_and_remaining']
    before,after=data['baseline'],data['candidate']
    raw=data.get('originalPhotos',{}).get(ref['sourcePhotoSha256'])
    if report.need(isinstance(raw,bytes),'independent_legend_original_image_bytes_missing'):
        from PIL import Image
        with Image.open(BytesIO(raw)) as image:
            report.check(sha256(raw).hexdigest()==ref['sourcePhotoSha256'] and list(image.size)==[ref['width'],ref['height']],
                         'legend_independent_original_frame_changed')
    targets={str(x) for x in data['expectation']['expectedOutcomes']['targetScope']['targetNumbers']}
    wanted={str(p['number']):p for p in ref['positiveBinds'] if str(p['number']) in targets}
    def find(side,n,p):
        rows=[r for r in side['ledger']['entries'] if str(r['number'])==n and norm(r.get('name'))==norm(p['printedTableName'])]
        return rows[0] if len(rows)==1 else None
    solved=0
    for number,p in wanted.items():
        b=find(before,number,p);a=find(after,number,p)
        if not report.need(a is not None and b is not None,'legend_target_row_missing',number=number):continue
        report.check(a['subjectId']==b['subjectId'],'legend_target_subject_changed',number=number)
        report.check(not exact_owner(before,b) and ('physical_rock_unresolved' in b.get('assemblyErrors',[]) or b.get('physicalRockHold')),
                     'legend_baseline_physical_hold_not_reproduced',number=number)
        w=exact_wire(after,a,report)
        if not w:continue
        marked=int(number)==ref['target']['number']
        if marked:
            okay=legend_association(a,p,ref,after,report)
        else:
            # The frozen #14/#15 are independently visually checked local
            # panel bindings; require actual precise per-row numbered evidence
            # even when the shared named rock has another direct proof.
            rock=a.get('rock') or {}
            views=[v for v in a.get('appearances',[]) if v.get('originalSha256')==ref['sourcePhotoSha256']]
            own=[]
            for view in views:
                panel=view.get('panel') or {}; numeral=panel.get('numeral') or {}; listed=panel.get('numberedKey') or {}
                if (str(numeral.get('number'))==number and str(listed.get('number'))==number and
                        norm(listed.get('name'))==norm(p['photoLegendName']) and norm(panel.get('name'))==norm(p['title'])):own.append(view)
            if not own:
                witness=after.get('optical') or {}; candidates=[r for r in witness.get('inventory',[]) if key(r)==key(a)]
                for row in candidates:
                    for view in row.get('appearances',[]):
                        panel=view.get('panel') or {};num=panel.get('numeral') or {};listed=panel.get('numberedKey') or {}
                        if panel.get('originalSha256')==ref['sourcePhotoSha256'] and str(num.get('number'))==number and str(listed.get('number'))==number and norm(listed.get('name'))==norm(p['photoLegendName']) and norm(panel.get('name'))==norm(p['title']):own.append(view)
            okay=report.need(len(own)==1,'independent_numbered_local_panel_reading_missing',number=number)
            okay=report.check(norm(rock.get('name'))==norm(p['title']) and rock.get('kind')=='cliff',
                               'legend_verified_cliff_source_relation_differs',number=number) and okay
        okay=owner_parent(w,a,p,after,report,marked) and okay
        relations=current_facts(after,a['subjectId'],'subject_relation')
        if report.need(relations is not None,'current_approved_cliff_relation_fact_missing',number=number):
            root=w[0]
            if marked:
                association=a.get('websiteCliffAssociation') or {}
                marks=[m for m in root.get('unverified',[]) if m.get('field')=='climb' and m.get('key')=='rockId']
                mark_ids=set(marks[0].get('evidenceIds',[])) if len(marks)==1 else set()
                matching=[rid for rid,pay,_ in relations if rid in mark_ids and pay.get('uncertain') is True and
                    (pay.get('value') or {}).get('targetSourceSubjectId')==association.get('cliffSourceSubjectId') and
                    (pay.get('citation') or {}).get('locator',{}).get('publisherCliffLegend')==association]
            else:
                target=(a.get('rock') or {}).get('sourceSubjectId')
                matching=[rid for rid,pay,_ in relations if rid in root.get('evidenceIds',[]) and
                    (pay.get('value') or {}).get('targetSourceSubjectId')==target and pay.get('uncertain') is False]
            okay=report.check(len(matching)==1,'owner_cliff_relation_not_current_approved_evidence',number=number) and okay
        if marked:public_mark(after.get('publicReads'),a['climbId'],after['sourceId'],w[2]['revision'],report)
        solved+=bool(okay)
    report.metrics['legendTargets']={'expected':len(wanted),'matched':solved}
    # All other independently listed unresolved numbers must remain held,
    # not become collateral cliff placements because they share a sector.
    controls={str(r['number']):r for r in later['remaining']}
    for number,control in controls.items():
        rows=[r for r in after['ledger']['entries'] if str(r.get('number'))==number and norm(r.get('name'))==norm(control.get('name'))]
        if not report.need(len(rows)==1,'legend_unlisted_control_row_missing',number=number):continue
        row=rows[0]
        report.check(row.get('rock') is None and not row.get('websiteCliffAssociation') and not exact_owner(after,row) and
                     ('physical_rock_unresolved' in row.get('assemblyErrors',[]) or row.get('physicalRockHold')),
                     'legend_unlisted_control_was_extrapolated',number=number)


def historical_pairs(projection,reference):
    slot=str(reference['gallerySlot']);p=projection['pages'][slot]; reading=p['normalReading']['compositePanels']
    if projection['archiveSha256']!=reference['websiteArchiveSha256'] or p['original']!=reference['publisherImageSha256'] or reading['originalSha256']!=p['original'] or reading['pixels']!=reference['originalPixels']:
        raise ValueError('historical_photo_original_or_frame_changed')
    expected=unique(reference['witnesses'],lambda r:(r['panel'],r['printedNumber']))
    found={}; extras=[];unbound=[];w,h=reading['pixels']
    for panel in reading['panels']:
        box=panel['box'];side='left' if box[2]<=reading['divider'][0] else 'right' if box[0]>=reading['divider'][2] else None
        for numeral in panel.get('numerals',[]):
            number=str(numeral.get('number'));at=(side,number);b=numeral.get('box')
            if not side or not valid_box(b,[w,h]) or not enclosed(b,box):
                extras.append({'panel':side,'number':number,'why':'invalid_panel_or_box'});continue
            x=(b[0]+b[2])/2;y=(b[1]+b[3])/2
            ref=expected.get(at)
            if not ref or not (ref['pixelBox'][0]<=x<ref['pixelBox'][2] and ref['pixelBox'][1]<=y<ref['pixelBox'][3]) or at in found:
                extras.append({'panel':side,'number':number,'why':'wrong_or_duplicate_number'});continue
            # A detected numeral must also be present in the correct ordinary
            # inventory row; an unbound OCR glyph is not an appearance.
            bound=[]
            for row in projection['inventory']:
                if norm(row.get('name'))!=norm(ref['sourceName']) or str(row.get('number'))!=number:continue
                for a in row.get('appearances',[]):
                    q=a.get('panel') or {};n=q.get('numeral') or {}
                    if a.get('slot')==reference['gallerySlot'] and q.get('panelId')==panel['id'] and n.get('box')==b and str(n.get('number'))==number:
                        bound.append(a)
            if not bound:
                unbound.append({'panel':side,'number':number});continue
            if len(bound)!=1 or bound[0].get('trace') not in ('awaiting_reader','blocked'):
                extras.append({'panel':side,'number':number,'why':'ambiguous_or_invented_trace'});continue
            found[at]=b
    panel_sides={panel['id']:('left' if panel['box'][2]<=reading['divider'][0] else
                              'right' if panel['box'][0]>=reading['divider'][2] else None) for panel in reading['panels']}
    for row in projection['inventory']:
        for view in row['appearances']:
            if view['slot']!=reference['gallerySlot']:continue
            panel=view.get('panel') or {};num=panel.get('numeral') or {};at=(panel_sides.get(panel.get('panelId')),str(num.get('number')))
            if at not in found or found[at]!=num.get('box'):
                extras.append({'panel':at[0],'number':at[1],'why':'ordinary_appearance_not_independently_bound'})
    return {'matched':len(found),'expected':len(expected),'missing':[list(x) for x in sorted(expected.keys()-found.keys())],
            'extras':extras,'unboundDetectedNumerals':unbound,'pairs':sorted([list(at) for at in found])}


def verify_historical_pixels(raw,ref):
    from PIL import Image
    if sha256(raw).hexdigest()!=ref['publisherImageSha256']:return False
    with Image.open(BytesIO(raw)) as image:
        if list(image.size)!=ref['originalPixels']:return False
        rgb=image.convert('RGB')
        return all(valid_box(w['pixelBox'],list(rgb.size)) and
            sha256(rgb.crop(tuple(w['pixelBox'])).tobytes()).hexdigest()==w['decodedRgbSha256'] for w in ref['witnesses'])


def historical_sheet(data,report):
    ref=data['references']['independent_pixel_regions_and_expected_appearances'];past=data['references']['independent_comparison_and_prior_partial_external_result']
    b=data['baseline'].get('optical');a=data['candidate'].get('optical')
    if not report.need(isinstance(b,dict) and isinstance(a,dict),'ordinary_both_side_optical_projection_missing'):return
    raw=data.get('originalPhotos',{}).get(ref['publisherImageSha256'])
    if report.need(isinstance(raw,bytes),'independent_historical_original_image_bytes_missing'):
        report.check(verify_historical_pixels(raw,ref),'historical_pixel_reference_changed')
    old=historical_pairs(b,ref);new=historical_pairs(a,ref)
    report.metrics['historicalSheetPairs']={'baseline':old,'candidate':new}
    report.check(old['matched']==past['matchedBaselinePairs'] and not old['extras'],'historical_baseline_pairs_differ')
    report.check(new['matched']==ref['measuredPanelRoutePairs'] and not new['extras'],'historical_numbered_sheet_not_fully_accounted')
    for slot in ('1','2'):
        report.check(b['pages'].get(slot)==a['pages'].get(slot),'historical_other_gallery_optical_changed',slot=slot)
    # Raw optical result must correspond to the current ordinary ledger, not
    # a separate unmaterialized detector output.
    for side,projection in ((data['baseline'],b),(data['candidate'],a)):
        ledger=unique(side['ledger']['entries'],key)
        for row in projection['inventory']:
            actual=ledger.get(key(row))
            if not report.need(actual is not None,'historical_optical_row_not_in_current_ledger',row=key(row)):continue
            expected_views=[]
            for view in row['appearances']:
                if view['slot']!=ref['gallerySlot']:continue
                panel=view.get('panel') or {};num=panel.get('numeral') or {}
                expected_views.append((panel.get('panelId'),tuple(num.get('box',[])),str(num.get('number'))))
            observed=[]
            for view in actual['appearances']:
                if view.get('slot')!=ref['gallerySlot']:continue
                panel=view.get('panel') or {};num=panel.get('numeral') or {}
                if view.get('trace')=='verified':
                    report.check(False,'historical_unmeasured_line_invented',row=key(row))
                observed.append((panel.get('panelId'),tuple(num.get('box',[])),str(num.get('number'))))
            report.check(Counter(expected_views)==Counter(observed),'historical_optical_and_current_inventory_differ',row=key(row))


def catalog_frame(raw,staged,served,receipt,frozen,report):
    """Recreate the whole-frame JPEG using the independent frozen production recipe."""
    from PIL import Image
    try:
        with Image.open(BytesIO(staged)) as image:
            rgb=image.convert('RGB');width,height=rgb.size
            out=BytesIO();rgb.save(out,'JPEG',quality=92)
        expected={'contract':'rocksuite.photo-asset.receipt.v1','schemaVersion':1,'assetId':receipt['assetId'],
                  'sha256':sha256(served).hexdigest(),'width':width,'height':height,
                  'mimeType':'image/jpeg','byteSize':len(served)}
        return report.check(sha256(raw).hexdigest()==frozen['raw'] and
            sha256(staged).hexdigest()==frozen.get('archiveRegistration',sha256(staged).hexdigest()) and
            sha256(served).hexdigest()==frozen['catalogProjection'] and out.getvalue()==served and
            [width,height]==frozen.get('dimensions',[width,height]) and len(served)==frozen.get('byteSize',len(served)) and
            all(receipt.get(k)==v for k,v in expected.items()) and receipt.get('receiptSha256')==digest({k:v for k,v in receipt.items() if k!='receiptSha256'}) and
            receipt.get('assetId')==frozen.get('catalogAssetId',receipt.get('assetId')) and
            receipt.get('receiptSha256')==frozen.get('catalogReceiptSha256',receipt.get('receiptSha256')),
            'catalog_original_projected_bytes_or_receipt_differs',slot=frozen.get('slot'))
    except (ValueError,OSError,TypeError,KeyError,Image.DecompressionBombError):
        return report.check(False,'catalog_original_projected_bytes_or_receipt_differs',slot=frozen.get('slot'))


def frame_witnesses(data,side,expected,report):
    frames=side.get('catalogFrames')
    if not report.need(isinstance(frames,list),'authenticated_catalog_frame_bytes_and_receipts_missing'):return {}
    results={}
    for frozen in expected:
        matching=[r for r in frames if (r.get('slot'),r.get('originalSha256'))==(frozen['slot'],frozen['raw'])]
        if not report.need(len(matching)==1,'catalog_frame_registration_missing_or_ambiguous',slot=frozen['slot']):continue
        w=matching[0]
        if not report.check(w.get('sourceId')==side['sourceId'] and w.get('editionId')==side['editionId'] and
            w.get('sourceArchiveSha256')==side['originalSha256'] and w.get('crop') is None and
            w.get('projectedSha256')==frozen['catalogProjection'] and bool(w.get('pageId')) and bool(w.get('sourceUrl')) and
            w.get('httpStatus')==200,'catalog_frame_scope_or_http_readback_differs',slot=frozen['slot']):continue
        try:
            raw=data['readBlob'](w['raw']);staged=data['readBlob'](w['staged']);served=data['readBlob'](w['served'])
            receipt=data['readJson'](w['receipt']); registration=data['readJson'](w['registration'])
        except (OSError,ValueError,TypeError,KeyError):
            report.need(False,'catalog_frame_raw_artifact_missing',slot=frozen['slot']);continue
        if not report.check(registration.get('originalSha256')==frozen['raw'] and
                registration.get('imageSha256')==sha256(staged).hexdigest() and registration.get('sourceUrl')==w['sourceUrl'] and
                registration.get('gallerySlot',w['slot'])==w['slot'],'catalog_archive_page_registration_differs',slot=frozen['slot']):continue
        if not catalog_frame(raw,staged,served,receipt,frozen,report):continue
        if not report.check(w.get('assetId')==receipt['assetId'],'catalog_asset_receipt_identity_differs',slot=frozen['slot']):continue
        # Exact ordinary source page registration should be represented by at
        # least one current occurrence, not only a separately opened file.
        views=[v for row in side['ledger']['entries'] for v in row.get('appearances',[]) if
               (v.get('slot'),v.get('originalSha256'))==(frozen['slot'],frozen['raw'])]
        if not report.check(any((v.get('galleryFrame') or {}).get('pageId')==w['pageId'] and
                                (v.get('galleryFrame') or {}).get('stagedFrameSha256')==sha256(staged).hexdigest() and
                                (v.get('galleryFrame') or {}).get('sourceUrl')==w['sourceUrl'] for v in views),
                            'catalog_frame_not_current_ordinary_occurrence',slot=frozen['slot']):continue
        results[(frozen['slot'],frozen['raw'])]=w
    return results


def catalog_photo(data,report):
    ref=data['references']['independent_full_frame_source_and_owner_media_checks']
    after=data['candidate']; before=data['baseline']; expected=ref['photos']
    report.check({p['slot'] for p in expected}==set(data['expectation']['expectedOutcomes']['targetScope']['slots']),
                 'frozen_catalog_slot_roster_differs')
    verified=frame_witnesses(data,after,expected,report)
    report.metrics['catalogFrames']={'expected':len(expected),'matched':len(verified)}
    historic=data['historicalInputs']['retained_historical_observation_and_existing_receiver_media']
    targets=historic['sourceInventory']
    b_rows=unique(before['ledger']['entries'],key);a_rows=unique(after['ledger']['entries'],key)
    for target in targets:
        identity=key(target);b=b_rows.get(identity);a=a_rows.get(identity)
        if not report.need(a is not None and b is not None,'catalog_expected_source_row_missing',row=identity):continue
        expected_views={(v['slot'],v['originalSha256']) for v in target['appearances'] if v['slot'] in {f['slot'] for f in expected}}
        actual_views={(v.get('slot'),v.get('originalSha256')) for v in a.get('appearances',[])}
        report.check(expected_views<=actual_views and b.get('subjectId')==a.get('subjectId'),
                     'catalog_target_source_views_or_subject_changed',row=identity)
        mapping=a.get('pendingFrameBindings')
        if not isinstance(mapping,dict):
            extra=after.get('catalogMapping') or []
            candidates=[r for r in extra if key(r)==identity and r.get('subjectId')==a.get('subjectId')]
            mapping=candidates[0].get('pendingFrameBindings') if len(candidates)==1 else None
        if report.need(isinstance(mapping,dict),'ordinary_target_frame_mapping_witness_missing',row=identity):
            for k in expected_views:
                if k not in verified:continue
                w=verified[k];bound=mapping.get(str(k[0])) or {}
                report.check(bound.get('originalPhotoSha256')==k[1] and bound.get('projectedPhotoSha256')==w['projectedSha256'] and
                             bound.get('catalogAssetId')==w['assetId'] and bound.get('pageId')==w['pageId'],
                             'ordinary_target_frame_mapping_differs',row=identity,slot=k[0])
        if target['climbId']==ref['originalOwnerRevision']['climbId']:
            wb=exact_wire(before,b,report);wa=exact_wire(after,a,report)
            if wb and wa:
                bf=wb[0]['fields'];af=wa[0]['fields']
                report.check(bf.get('media')==af.get('media') and
                             (bf.get('climb') or {}).get('drawings')==(af.get('climb') or {}).get('drawings'),
                             'catalog_existing_owner_original_media_or_drawing_changed',row=identity)
    # Require actual current target source ledger and owner records, using
    # semantic photo identity rather than binding historic record UUIDs into
    # a separately admitted paired replay.
    original_bad=before.get('catalogMapping')
    if report.need(isinstance(original_bad,list),'baseline_ordinary_catalog_mapping_discrepancy_witness_missing'):
        before_targets=unique(original_bad,key)
        disproved=False
        for target in targets:
            witness=before_targets.get(key(target),{})
            mapping=witness.get('pendingFrameBindings') or {}
            for view in target['appearances']:
                frame=next((f for f in expected if f['slot']==view['slot'] and f['raw']==view['originalSha256']),None)
                if frame:
                    observed=mapping.get(str(frame['slot'])) or {}
                    if observed.get('projectedPhotoSha256')!=frame['catalogProjection'] or observed.get('originalPhotoSha256')!=frame['raw']:
                        disproved=True
        report.check(disproved,'catalog_baseline_mapping_discrepancy_not_reproduced')
    for frame in expected:
        observed=verified.get((frame['slot'],frame['raw']))
        if not observed:continue
        target_keys={key(t) for t in targets}
        rows=[r for r in after['ledger']['entries'] if key(r) in target_keys and any(
            (v.get('slot'),v.get('originalSha256'))==(frame['slot'],frame['raw']) for v in r.get('appearances',[]))]
        proved=False
        for row in rows:
            if not exact_owner(after,row):continue
            w=exact_wire(after,row,report)
            if not w:continue
            root,payload,receipt,current=w;f=root['fields'];climb=f.get('climb') or {}
            pending=[p for p in climb.get('processing',[]) if p.get('element')=='line' and
                     (p.get('source') or {}).get('originalPhotoSha256')==frame['raw']]
            if pending:
                report.check(all(p['source'].get('projectedPhotoSha256')==frame['catalogProjection'] and
                                 p['source']['sourceDocumentId']==after['editionId'] for p in pending),
                             'catalog_pending_raw_projected_pair_crossed',slot=frame['slot'],row=key(row))
                proved=True
            media=[m for m in f.get('media',[]) if (m.get('imageView') or {}).get('originalSha256')==frame['catalogProjection']]
            for m in media:
                if (m.get('assetId')==observed['assetId'] and m.get('sha256')==frame['catalogProjection'] and
                    (m.get('imageView') or {}).get('role')=='ORIGINAL'):proved=True
                drawings=[d for d in climb.get('drawings',[]) if d.get('photoId')==m.get('assetId')]
                report.check(all(d.get('photoSha256')==m.get('sha256') for d in drawings),
                             'catalog_drawing_media_bytes_changed',slot=frame['slot'],row=key(row))
        report.need(proved,'catalog_current_owner_photo_or_pending_binding_missing',slot=frame['slot'])


def section_geometry(sections):
    return [{k:s[k] for k in ('mode','coordinates','anchors','network','radiusMetres') if k in s} for s in sections]


def comparison_semantics(value):
    # Issued identity can differ in fresh isolated receivers; compare the
    # actual segment proof content separately from its source-bound identity.
    return {k:v for k,v in value.items() if k not in ('proofSha256','chunkId')}


def approach_projection(before_payload,after_payload,reference,report):
    """Exact geometry and comparison semantics, based on the captured real route."""
    def segments(payload):
        return [r for r in payload['records'] if r.get('referenceRevision') is None and r['fields'].get('kind')=='PATH_SEGMENT']
    expected=unique(reference['segments'],lambda s:digest(section_geometry(s['projectedSections'])))
    old=unique(segments(before_payload),lambda s:digest(section_geometry(s['fields']['pathSections'])))
    new=unique(segments(after_payload),lambda s:digest(section_geometry(s['fields']['pathSections'])))
    if not report.check(set(old)==set(new)==set(expected),'approach_geometry_or_segment_roster_changed'):return 0
    matched=0
    for identity,frozen in expected.items():
        b=old[identity]['fields'];a=new[identity]['fields']
        before=b.get('traceComparisons',[]);after=a.get('traceComparisons',[])
        okay=report.check(b.get('line')==a.get('line') and b.get('pathSections')==a.get('pathSections'),
                          'approach_source_geometry_changed',segment=new[identity]['id'])
        okay=report.check(len(before)==len(after)==1 and
                          comparison_semantics(after[0])==comparison_semantics(frozen['currentComparison']) and
                          before[0].get('proofSha256')==after[0].get('proofSha256') and
                          before[0].get('chunkId')==after[0].get('chunkId') and
                          {k for k in before[0].keys()|after[0].keys() if before[0].get(k)!=after[0].get(k)}<= {'gaps'},
                          'approach_issued_trace_or_required_gap_differs',segment=new[identity]['id']) and okay
        matched+=bool(okay)
    return matched


def approach_proof(data,report):
    ref=data['references']['independent_geometry_and_current_comparison']
    owner_ref=data['references']['independent_both_versions_of_owner_proof_checks']
    before,after=data['baseline'],data['candidate']
    historical=data['historicalInputs']['retained_original_sealed_delivery_gzip']
    old_target=data['expectation']['expectedOutcomes']['targetScope']
    old_root=next(r for r in historical['records'] if r['id']==historical['climbId'])
    report.check(historical['climbId']==old_target['climbId'] and digest(historical)==old_target['immutablePayloadSha256'],
                 'frozen_approach_original_root_or_payload_differs')
    b=before.get('navigation');a=after.get('navigation')
    if not report.need(isinstance(b,dict) and isinstance(a,dict),'actual_both_side_issued_navigation_proof_and_owner_verification_missing'):return
    bp=b.get('emittedPayload');ap=a.get('emittedPayload')
    if not report.need(isinstance(bp,dict) and isinstance(ap,dict),'actual_both_side_emitted_approach_payload_missing'):return
    for side,w,payload in ((before,b,bp),(after,a,ap)):
        report.check(digest(payload)==w.get('payloadSha256') and payload.get('sourceId')==side['sourceId'] and
            payload.get('sourceDocumentId')==side['editionId'] and payload.get('sourceSha256')==side['originalSha256'],
            'approach_payload_not_current_source_bound')
    attempts=before.get('attemptedWires')
    if report.need(isinstance(attempts,list),'baseline_ordinary_rejected_approach_outbox_witness_missing'):
        matching=[r for r in attempts if r.get('payload_sha256')==digest(bp) and r.get('payload')==bp and
                  r.get('receipt') is None and r.get('error_code') in ('approach_valhalla_verification_required','geometry_mismatch')]
        report.check(len(matching)==1,'baseline_ordinary_approach_refusal_not_reopened')
    for payload in (bp,ap):
        root=next((r for r in payload['records'] if r['id']==payload['climbId']),None)
        report.check(root is not None and norm(root['fields'].get('name'))==norm(old_root['fields'].get('name')),
                     'approach_unrelated_root_selected')
    matched=approach_projection(bp,ap,ref,report)
    report.metrics['approachSegments']={'expected':len(ref['segments']),'matched':matched}
    selected=data['expectation']['expectedOutcomes']['targetScope']['pathSegments']
    report.check(len(ref['segments'])==selected and matched==selected,'approach_expected_segment_count_differs')
    # The actual fresh candidate must have an ordinary acknowledged owner
    # current wire. Offline projection or old owner receipt cannot count.
    rows=[r for r in after['ledger']['entries'] if r.get('climbId')==ap.get('climbId')]
    if report.need(len(rows)==1,'approach_candidate_current_root_missing'):
        accepted=exact_wire(after,rows[0],report)
        if accepted:report.check(accepted[1]==ap,'approach_current_owner_wire_differs')
    for side,w,payload,candidate in ((before,b,bp,False),(after,a,ap,True)):
        proofs=w.get('issuedProofs');audit=w.get('ownerAudit')
        if not report.need(isinstance(proofs,list) and isinstance(audit,dict),'actual_issuer_and_independent_owner_proof_audit_missing'):continue
        by_proof=unique(proofs,lambda p:p['proofSha256'])
        expected_segments=[r for r in payload['records'] if r.get('referenceRevision') is None and r['fields'].get('kind')=='PATH_SEGMENT']
        segments=unique(audit.get('segments',[]),lambda s:s['id'])
        official={(r['officialPackageSha256'],r['ownerCommit']) for r in owner_ref.values()}
        report.check(audit.get('payloadSha256')==digest(payload) and set(segments)=={r['id'] for r in expected_segments} and
                     (audit.get('officialPackageSha256'),audit.get('ownerCommit')) in official and
                     audit.get('issuedProofsSha256')==digest(proofs),
                     'approach_independent_owner_audit_binding_differs')
        for record in expected_segments:
            comparisons=record['fields'].get('traceComparisons',[])
            if len(comparisons)!=1:continue
            comparison=comparisons[0];p=by_proof.get(comparison['proofSha256']);observed=segments.get(record['id']) or {}
            report.check(bool(p) and p.get('sourceId')==side['sourceId'] and
                         p.get('graphSha256')==comparison.get('graphSha256') and
                         observed.get('proofSha256')==comparison['proofSha256'] and
                         (not candidate or observed.get('accepted') is True),
                         'approach_issued_proof_or_independent_segment_result_differs',segment=record['id'])
        if candidate:
            negative=audit.get('omittedRequiredGapControl') or {}
            report.check(audit.get('accepted') is True and audit.get('proofCount')==selected and
                negative.get('accepted') is False and negative.get('reason')=='geometry_mismatch' and
                negative.get('segmentId') in segments,'approach_full_owner_and_required_gap_negative_not_proven')
        else:report.check(audit.get('accepted') is False,'approach_baseline_discrepancy_not_reproduced')


def pinned(root,spec,*,decode=True,cap=32*1024**2):
    if not isinstance(spec,dict) or set(spec)!={'path','sha256'} or not re.fullmatch(r'[a-f0-9]{64}',spec['sha256']):
        raise ValueError('semantic_artifact_pin_invalid')
    path=Path(spec['path'])
    if not path.is_absolute():path=root/path
    path=path.absolute()
    if path.resolve(strict=True)!=path or not path.is_relative_to(root) or not path.is_file() or path.stat().st_mode&0o022 or not 0<path.stat().st_size<=cap:
        raise ValueError('semantic_artifact_path_untrusted')
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=spec['sha256']:raise ValueError('semantic_artifact_digest_changed')
    return strict_json(raw) if decode else raw


def read_side(case,side,source,trust,trust_root,root,spec,gate):
    scopes=[s for s in trust['sectors'] if s['originalSha256']==source]
    if not scopes:raise ValueError('case_source_missing_from_full_replay')
    selected=scopes[0]; descriptors=selected[side]
    for scope in scopes:
        if any(scope[side][k]!=descriptors[k] for k in ('ledger','owner','receipts','replay')):
            raise ValueError('case_edition_full_replay_projection_differs')
    files=gate.Artifacts(trust_root)
    ledger,owner,receipts=(files.read(descriptors[k]) for k in ('ledger','owner','receipts'))
    replay=files.read(descriptors['replay'])
    bind={'case':case,'side':side,'sourceId':selected['sourceId'],'editionId':selected['editionId'],
          'originalSha256':source,'commit':replay['commit'],'tree':replay['tree'],'runId':replay['runId'],
          'ledgerSha256':descriptors['ledger']['sha256'],'ownerSha256':descriptors['owner']['sha256'],
          'receiptsSha256':descriptors['receipts']['sha256'],'replaySha256':descriptors['replay']['sha256']}
    data={**bind,'ledger':ledger,'owner':owner,'receipts':receipts}
    if spec is None:return data
    raw=pinned(root,spec)
    if not isinstance(raw,dict) or set(raw)!={'contract','bind','artifacts'} or raw['contract']!=SIDE or raw['bind']!=bind or not isinstance(raw['artifacts'],dict):
        raise ValueError('semantic_case_side_witness_not_full_replay_bound')
    allowed={'wires','facts','capability','dependencies','duplicate','catalogFrames','catalogMapping','attemptedWires','optical','publicReads','navigation'}
    if set(raw['artifacts'])-allowed:raise ValueError('semantic_case_side_artifact_role_invalid')
    for role,descriptor in raw['artifacts'].items():data[role]=pinned(root,descriptor)
    return data



def isolate_case_sector(case,data):
    """Use the frozen complete population/target rows to find one real section.

    Full replay is of the complete original (e.g. a 21-sector website). Gallery
    slots and displayed route numbers need not be unique outside its section.
    The generic gate still compares every section; this only selects semantics.
    """
    refs=data['references']
    if case=='source-number':
        expected={key(r) for r in refs['actual_after_current_inventory']['inventory']['entries']}
    elif case=='grade-systems':
        expected={key(r) for r in refs['independent_source_and_received_root_cause_audit']['rows']}
    elif case=='catalog-photo':
        expected={key(r) for r in data['historicalInputs']['retained_historical_observation_and_existing_receiver_media']['sourceInventory']}
    elif case=='legend-cliff':
        ref=refs['independent_source_heading_and_numbered_key_reference']
        names={(str(r['number']),norm(r['printedTableName'])) for r in ref['positiveBinds']}
        names|={(str(r['number']),norm(r['name'])) for r in refs['actual_later_current_source_route_receipts_and_remaining']['remaining']}
        expected=names
    elif case=='historical-sheet':
        ref=refs['independent_pixel_regions_and_expected_appearances']
        expected={(str(r['printedNumber']),norm(r['sourceName'])) for r in ref['witnesses']}
    else:
        return
    selector=(lambda row:(str(row.get('number')),norm(row.get('name')))) if case in ('legend-cliff','historical-sheet') else key
    per_side=[]
    for name in ('baseline','candidate'):
        side=data[name]; grouped={}
        for row in side['ledger']['entries']:
            grouped.setdefault(row['section'],[]).append(row)
        groups=[(section,rows) for section,rows in grouped.items()
                if expected and expected<={selector(r) for r in rows}]
        if len(groups)!=1:raise ValueError('independent_case_source_sector_missing_or_ambiguous')
        section,rows=groups[0];per_side.append(section)
        side['ledger']={**side['ledger'],'entries':rows}
    if per_side[0]!=per_side[1]:raise ValueError('independent_case_source_sector_changed')


def evaluate(case,request,trust,trust_root,pin,root,gate):
    """Recompute the case receipt from independently owned exact full-replay evidence."""
    report=Result()
    receipt={'contract':CONTRACT,'case':case,'baseline':request['baseline'],'candidate':request['candidate'],
             'fullReplayManifestSha256':gate.digest(trust),'declarationSha256':gate.digest(request)}
    if case not in CASES:
        report.need(False,'case_specific_independent_predicate_not_registered')
    elif not isinstance(pin,dict) or set(pin)!={'expectation','references','historicalInputs','sides','originalPhotos','report'}:
        report.need(False,'case_semantic_witness_missing')
    else:
        try:
            frozen_file=Path(__file__).resolve().parents[1]/'checks'/(case+'.json')
            frozen_raw=frozen_file.read_bytes()
            expected_sha=sha256(frozen_raw).hexdigest()
            if pin['expectation']['sha256']!=expected_sha or pinned(root,pin['expectation'],decode=False)!=frozen_raw:
                raise ValueError('frozen_case_expectation_changed')
            expectation=strict_json(frozen_raw)
            case_input=json.loads((frozen_file.parent.parent/'cases'/(case+'.json')).read_bytes())
            if expectation['id']!=case or case_input['id']!=case or expectation['contract']!='rockingest.engineering-benchmark-expectation.v1':
                raise ValueError('frozen_case_identity_differs')
            roles={item['role']:item['sha256'] for item in expectation['expectedEvidence']}
            offered=pin['references']
            if set(offered)!=set(roles) or any(offered[role]['sha256']!=sha for role,sha in roles.items()):
                raise ValueError('frozen_case_reference_set_differs')
            references={role:pinned(root,offered[role]) for role in roles}
            held={item['role']:item['sha256'] for item in case_input['heldEvidence'] if item['role'] in HISTORICAL_REQUIRED.get(case,())}
            historic_offered=pin['historicalInputs']
            if set(historic_offered)!=set(held) or any(historic_offered[role]['sha256']!=sha for role,sha in held.items()):
                raise ValueError('frozen_case_historical_input_set_differs')
            historic={}
            for role,spec in historic_offered.items():
                raw=pinned(root,spec,decode=False)
                if role.endswith('_gzip'):
                    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
                        raw=stream.read(32*1024**2+1)
                    if len(raw)>32*1024**2:raise ValueError('semantic_historical_decompression_limit')
                historic[role]=strict_json(raw)
            receipt.update(expectationSha256=expected_sha,referenceSha256s=roles,historicalInputSha256s=held,
                           sideWitnessSha256s={k:v['sha256'] if v else None for k,v in pin['sides'].items()},
                           originalPhotoSha256s=sorted(pin['originalPhotos']))
            if set(pin['sides'])!={'baseline','candidate'}:raise ValueError('case_side_roster_differs')
            if not isinstance(pin['originalPhotos'],dict) or any(k!=v['sha256'] for k,v in pin['originalPhotos'].items()):
                raise ValueError('independent_original_photo_pin_differs')
            source=case_input['sourceOriginalSha256']
            data={'expectation':expectation,'references':references,'historicalInputs':historic,
                  'baseline':read_side(case,'baseline',source,trust,trust_root,root,pin['sides']['baseline'],gate),
                  'candidate':read_side(case,'candidate',source,trust,trust_root,root,pin['sides']['candidate'],gate),
                  'originalPhotos':{k:pinned(root,v,decode=False) for k,v in pin['originalPhotos'].items()},
                  'readBlob':lambda d:pinned(root,d,decode=False),'readJson':lambda d:pinned(root,d)}
            if data['baseline']['commit']!=request['baseline'] or data['candidate']['commit']!=request['candidate']:
                raise ValueError('case_semantic_replay_commit_differs')
            isolate_case_sector(case,data)
            {'source-number':source_number,'grade-systems':grade_systems,'legend-cliff':legend_cliff,
              'historical-sheet':historical_sheet,'catalog-photo':catalog_photo,'approach-proof':approach_proof}[case](data,report)
        except FileNotFoundError:
            report.need(False,'case_semantic_raw_artifact_unavailable')
        except (OSError,ValueError,TypeError,KeyError,AttributeError,gate.GateError) as error:
            code=str(error)
            report.check(False,code if re.fullmatch(r'[a-z0-9_]+',code) else 'case_semantic_input_malformed')
    return {**receipt,'decision':report.decision(),'failures':report.failures,'missingEvidence':report.missing,'metrics':report.metrics}


def main():
    import argparse
    import importlib.util
    import sys
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',choices=CASES,required=True)
    parser.add_argument('--artifact-root',type=Path,required=True)
    for name in ('request','trust','pin','gate'):
        parser.add_argument('--'+name,type=Path,required=True)
        parser.add_argument('--'+name+'-sha256',required=True)
    args=parser.parse_args()
    root=args.artifact_root.resolve(strict=True)
    def opened(name):
        p=getattr(args,name)
        return pinned(root,{'path':str(p.absolute()),'sha256':getattr(args,name+'_sha256')})
    gate_path=args.gate.resolve(strict=True)
    if (gate_path!=args.gate.absolute() or gate_path.is_relative_to(root) or
            sha256(gate_path.read_bytes()).hexdigest()!=args.gate_sha256):
        parser.error('independent gate file pin differs')
    # This is the explicit independent installed checker, never candidate code.
    spec=importlib.util.spec_from_file_location('semantic_independent_gate',gate_path)
    gate=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=gate
    spec.loader.exec_module(gate)
    report=evaluate(args.case,opened('request'),opened('trust'),args.trust.absolute().parent,
                    opened('pin'),root,gate)
    print(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2))
    return 0 if report['decision']=='passed' else 2


if __name__=='__main__':
    raise SystemExit(main())

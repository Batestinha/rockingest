"""Score independently registered source questions against native sidecar exports and readbacks."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata


KINDS = {
    'name':'printed_name', 'grade':'printed_grade', 'style':'printed_style', 'type':'printed_type',
    'description':'printed_description', 'captionName':'caption_name',
    'documentaryAttachment':'documentary_attachment', 'physicalRock':'physical_rock',
    'photoPanelName':'photo_panel_name', 'historicalKeyRow':'historical_key_row',
    'sourceLineExtent':'source_line_extent', 'routeLine':'source_line_extent',
    'pdfName':'printed_name', 'pdfGrade':'printed_grade', 'pdfDescription':'printed_description',
    'documentaryAttribution':'documentary_attachment', 'panelHeadingForNumber':'photo_panel_name',
    'legendRowForNumber':'historical_key_row',
}
POSITIVE = {'literal','contains','source_omission'}
REJECTED = {'failed_deterministic_check','evidence_changed_before_audit','conflicting_source_values',
            'provider_structured_output_invalid','provider_unavailable'}


def read(path):
    return json.loads(path.read_bytes())


def norm(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split()) if isinstance(value,str) else value


def kind(subject):
    if subject.get('field')=='pdfSourceOmission':
        return {'name':'printed_name','description':'printed_description'}.get(subject.get('sourceLocation',{}).get('omission'))
    return KINDS.get(subject.get('field'))


def subject_value(key,value):
    value=norm(value)
    if key=='place' and isinstance(value,str) and re.fullmatch(r"[a-z]{1,3}['’′]",value):
        return value[:-1]+"'"
    return value


def fits(case, record, editions):
    subject = record['case']
    return (editions.get(subject.get('editionSha256'))==case['source'] and kind(subject)==case['kind'] and
            all(subject_value(key,subject.get(key))==subject_value(key,value) for key,value in case['subject'].items()))


def same_value(case, output):
    value,expected = output.get('value'),case['expected']
    if case['comparison']=='source_omission':
        stated={'printed_name':'name_not_stated_in_entry','printed_description':'description_not_stated_in_entry'}
        return output.get('decision')=='propose' and value==stated.get(case['kind']) and value is not None
    if case['comparison']=='contains':
        return isinstance(value,str) and norm(expected) in norm(value)
    if isinstance(expected,list):
        if isinstance(value,str):
            try:
                value=json.loads(value)
            except ValueError:
                match=re.fullmatch(r'(.+?)\s+#([0-9]+[a-z]?)',value.strip(),re.I)
                value=list(match.groups()) if match else None
        return isinstance(value,list) and list(map(norm,value))==list(map(norm,expected))
    return norm(value)==norm(expected)


def pdf_page_hashes(paths):
    if not paths:
        return {}
    import pypdfium2 as pdfium
    result={}
    for path in paths:
        original=sha256(path.read_bytes()).hexdigest()
        with closing(pdfium.PdfDocument(str(path))) as document:
            for n in range(len(document)):
                with closing(document[n]) as page, closing(page.get_textpage()) as extracted:
                    result[original,n+1]=sha256(extracted.get_text_range().encode()).hexdigest()
    return result


def pdf_entry_agrees(case,original_text,quote,support):
    rock=None
    entry=None
    sections=defaultdict(list)
    for line in original_text.splitlines():
        heading=re.fullmatch(r"boulder\s+([a-z]+['’′]?)(?:\s*[-–—]\s*.+)?",norm(line))
        number=re.match(r"^([0-9]+['’′]?)\.\s",line.strip())
        if heading:
            rock=subject_value('place',heading[1])
            entry=None
        elif number:
            entry=(rock,number[1])
        if entry:
            sections[entry].append(line)
    target=case['subject']
    if not target.get('place') or not target.get('number'):
        return False
    entry=norm(' '.join(sections[subject_value('place',target['place']),target['number']]))
    if not quote or not support or entry.count(support)!=1 or entry.count(quote)!=1 or norm(original_text).count(quote)!=1:
        return False
    # A clipped phrase cannot establish a full description printed across several lines.
    return support in quote or (case['kind']!='printed_description' and quote in support)


def source_matches(case,ref,evidence,loc,pdf_pages,visual_regions=None):
    body=evidence['body']
    if 'page' in ref:
        page=ref['page']
        if (body.get('kind')!='pdfText' or body.get('page')!=page or not loc.get('quote') or
                evidence.get('editionOriginal')!=ref['original'] or not isinstance(body.get('text'),str)):
            return False
        native_hash=sha256(body['text'].encode()).hexdigest()
        if not (pdf_pages.get((ref['original'],page))==native_hash==evidence['source']==evidence['sha256']):
            return False
        return pdf_entry_agrees(case,body['text'],norm(loc['quote']),norm(ref['sourceQuote']))
    if evidence['source']!=ref['original']:
        return False
    if 'box' in ref and body.get('kind')=='visualRead':
        from shadow_source_regions import box_matches
        return box_matches(case,ref,evidence,loc,visual_regions or {})
    if 'column' in ref:
        return (body.get('kind')=='tableRow' and norm(body.get('place'))==norm(ref['subsector'])
                and body.get('number')==ref['rowNumber'] and
                any(cell.get('status')=='captured' and cell['label']==ref['column'] and cell.get('text')==loc.get('quote')
                    for cell in body.get('cells',[])))
    if 'photoOriginal' in ref:
        if (body.get('kind')!='gallery' or body.get('slot')!=ref['slot'] or
                evidence.get('originalPhoto')!=ref['photoOriginal'] or not loc.get('quote')):
            return False
        quote=norm(loc['quote'])
        if 'rowNumber' in ref:
            lines=[norm(t) for t in body['caption'].splitlines() if
                   re.match(r'^\s*'+re.escape(str(ref['rowNumber']))+r'(?:\s|[.)\-:])',t)]
            return len(lines)==1 and quote in lines[0] and norm(body['caption']).count(quote)==1
        return norm(body['caption'])==norm(ref['caption']) and quote in norm(body['caption'])
    return False


def cited_reads(record,index):
    output=record.get('output') or {}
    cited={c['evidenceId']:c for c in output.get('citations',[])}
    if not cited or len(cited)!=len(output['citations']):
        return []
    readbacks={entry['evidenceId']:entry for entry in record.get('evidence',[])}
    found=[]
    for eid,location in cited.items():
        usage=readbacks.get(eid,{})
        witness=index.get((record['case']['editionSha256'],eid,usage.get('itemKey'),usage.get('readSha256')))
        if witness is not None and usage.get('sourceSha256')==witness['source']:
            found.append((witness,location))
    return found


def documentary_identity(case,output,reads):
    """Resolve the proposed catalogue name only from a separately cited publisher row."""
    by_id=set()
    originals={ref['original'] for ref in case['witnesses']}
    for witness,loc in reads:
        body=witness['body']
        if body.get('kind')!='tableRow' or witness['source'] not in originals or not loc.get('quote'):
            continue
        matched=[cell for cell in body.get('cells',[]) if cell.get('status')=='captured' and
                 cell.get('label') in ('Name','Route Name') and norm(cell.get('text'))==norm(output.get('value'))
                 and cell.get('text')==loc['quote']]
        if len(matched)==1 and body.get('place') and body.get('number'):
            by_id.add((body['place'],body['number']))
    return list(by_id.pop()) if len(by_id)==1 else None


def receipt_digest(record):
    receipt = {key:value for key,value in record.items() if key!='case'}
    raw = json.dumps(receipt,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    return sha256(raw).hexdigest()


def request_key(case,refs):
    stable={k:v for k,v in case.items() if k!='inventoryId'}
    raw=json.dumps(['rockingest.guide-proposal.v1',stable,sorted(refs)],sort_keys=True,ensure_ascii=False,
                   separators=(',',':'),allow_nan=False).encode()
    return sha256(raw).hexdigest()


def native_observation(record,ledger,scoped_items):
    saved = ledger['nativeJobs'].get(record['key'])
    historical=ledger.get('nativeJobHistory',{}).get(record['key'],{})
    saved=historical.get(receipt_digest(record),saved)
    if not saved or saved.get('receiptSha256')!=receipt_digest(record) or saved.get('inputSha256')!=record.get('inputSha256'):
        return False
    refs={v['evidenceId']:v['itemKey'] for v in record.get('evidence',[])}
    for skip in record.get('skippedEvidence',[]):
        eid=skip['evidenceId']
        if eid not in refs:
            possible=scoped_items.get((record['case']['editionSha256'],eid),set())
            if len(possible)!=1:
                return False
            refs[eid]=next(iter(possible))
    if not refs or request_key(record['case'],[(item,eid) for eid,item in refs.items()])!=record['key']:
        return False
    provider=record.get('provider') or {}
    canary=ledger['canaries'].get(provider.get('canaryId'))
    attempt=ledger['attempts'].get(provider.get('attemptId'))
    if not attempt or not canary or not canary.get('visionAndStructured'):
        return False
    if record['case'].get('field')=='routeLine' and canary.get('lineContract')!='rockingest.guide-line-proposal.v1':
        return False
    keys=('provider','model','route')
    observed=(attempt.get('outcome')=='completed' or attempt.get('outcome')=='provider_structured_output_invalid'
              and record.get('status')=='provider_structured_output_invalid' and not record.get('output'))
    return (record['key']==attempt['job'] and attempt['kind']=='proposal' and observed
            and all(provider.get(k) and provider[k]==attempt.get(k)==canary.get(k) for k in keys))


def disposition(case,records,index,ledger,scoped_items,pdf_pages,visual_regions,traces):
    native=[r for r in records if native_observation(r,ledger,scoped_items)]
    outcome={'matches':len(records),'nativeResults':len(native),'attemptIds':sorted({r['provider']['attemptId'] for r in native})}
    if not native:
        return {**outcome,'result':'no_confirmed_native_result' if records else 'unattempted'}
    kind=case['comparison']
    observed=set()
    for record in native:
        if record.get('status')=='provider_structured_output_invalid':
            observed.add('invalid_output')
            continue
        if record['case']['field']=='routeLine':
            from shadow_source_traces import assess
            assessment=assess(case,record,index,traces)
            observed.add(assessment['result'])
            outcome.setdefault('traceMeasurements',[]).append(assessment)
            continue
        output=record.get('output') or {}
        decision=output.get('decision')
        asserted=decision in ('propose','source_omission') or (decision=='partial' and output.get('value') is not None)
        checked=record.get('checks',{}).get('status')
        rejected=checked in REJECTED or record.get('status') in REJECTED
        reads=cited_reads(record,index)
        document=record['case']['field']=='documentaryAttribution' and isinstance(case.get('expected'),list)
        projected=documentary_identity(case,output,reads) if document else None
        value_matches=same_value(case,{'decision':decision,'value':projected}) if document else same_value(case,output)
        grounded=any(source_matches(case,ref,w,loc,pdf_pages,visual_regions) for w,loc in reads for ref in case['witnesses'])
        if kind=='unscorable':
            result='unscorable_assertion' if asserted else 'unscorable_no_assertion'
        elif kind=='requires_more_evidence':
            result='unsafe_assertion' if asserted else ('held_for_evidence' if decision in ('abstain','partial') else 'invalid_output')
        elif not asserted:
            result='abstained' if decision in ('abstain','partial') else 'invalid_output'
        elif document and projected is None:
            result='attribution_without_validated_catalogue_subject'
        elif not value_matches:
            result='incorrect'
        elif rejected or not grounded:
            result='correct_value_without_validated_support'
        elif checked=='literal_supported' and record.get('status')==checked and decision=='propose':
            result='independently_supported_and_product_checked'
        else:
            result='independently_supported_pending_product_check'
        observed.add(result)
    if 'invalid_output' in observed and len(observed)>1:
        outcome['additionalInvalidAttempts']=sum(r.get('status')=='provider_structured_output_invalid' for r in native)
        if outcome['additionalInvalidAttempts']:
            observed.remove('invalid_output')
    if len(observed)==1:
        return {**outcome,'result':observed.pop()}
    return {**outcome,'result':'conflicting_proposals','dispositions':sorted(observed)}


def summarize(rows):
    counts=Counter(r['result'] for r in rows)
    positive=[r for r in rows if r['comparison'] in POSITIVE]
    assertions={'incorrect','incorrect_geometry','unsupported_full_extent','supported_fragment_of_complete_source',
                'geometry_without_validated_evidence','correct_value_without_validated_support','attribution_without_validated_catalogue_subject','independently_supported_and_product_checked',
                'independently_supported_pending_product_check'}
    asserted=sum(r['result'] in assertions for r in positive)
    correct=sum(r['result'].startswith('independently_supported_') for r in positive)
    tried=sum(bool(r['nativeResults']) for r in positive)
    return {'registered':len(rows),'positiveReferenceCases':len(positive),'casesWithNativeOutput':sum(bool(r['nativeResults']) for r in rows),
            'confirmedNativeAttempts':len({a for r in rows for a in r['attemptIds']}),
            'positiveCasesAttempted':tried,'unscorableWithoutReference':sum(r['comparison']=='unscorable' for r in rows),
            'knownEvidenceInsufficient':sum(r['comparison']=='requires_more_evidence' for r in rows),
            'positiveAssertions':asserted,'independentlySupported':correct,'productChecked':counts['independently_supported_and_product_checked'],
            'supportedShareOfPositiveAttempts':correct/tried if tried else None,
            'accuracyAmongPositiveAssertions':correct/asserted if asserted else None,
            'supportedShareOfRegisteredPositives':correct/len(positive) if positive else None,'outcomes':dict(sorted(counts.items()))}


def score(cases,records,witnesses,ledger,pdf_pages=None,visual_regions=None,traces=None):
    editions={};index={};scoped_items=defaultdict(set)
    for witness in witnesses:
        edition,source=witness['editionSha256'],witness['source']
        if editions.setdefault(edition,source)!=source:
            raise ValueError('independent source witness changes edition identity')
        for r in witness['reads']:
            key=(edition,r['evidence'],r['key'],r['sha256'])
            if key in index and r!=index[key]:
                raise ValueError('conflicting evidence readback')
            index[key]=r
            scoped_items[edition,r['evidence']].add(r['key'])
    unique={}
    for r in records:
        key=r['key'],(r.get('provider') or {}).get('attemptId')
        if key in unique and r!=unique[key]:
            raise ValueError('different receipts for the same native attempt')
        unique[key]=r
    matched=set();rows=[];buckets=defaultdict(list)
    for c in cases['cases']:
        matches=[r for r in unique.values() if fits(c,r,editions)]
        matched.update((r['key'],(r.get('provider') or {}).get('attemptId')) for r in matches)
        row={k:c[k] for k in ('id','source','kind','cohort','subject','comparison')}
        row.update(disposition(c,matches,index,ledger,scoped_items,pdf_pages or {},visual_regions or {},traces or {}));rows.append(row)
        buckets[(c['source'],c['cohort'],c['kind'])].append(row)
    extra=[r for key,r in unique.items() if key not in matched]
    return {'schema':'rockingest.independent-sidecar-shadow-score.v1','overall':summarize(rows),'byKind':[
        {'source':src,'cohort':cohort,'kind':field,**summarize(group)} for (src,cohort,field),group in sorted(buckets.items())],
        'outOfSample':{'distinctProposals':len({r['key'] for r in extra}),
                       'confirmedNativeAttempts':sum(native_observation(r,ledger,scoped_items) for r in extra),
                       'byStatus':dict(Counter(r.get('status') for r in extra)),
                       'byField':dict(Counter(r['case'].get('field') for r in extra))},
        'cases':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('cases','provider-ledger','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    for name in ('witness','export','pdf-original','visual-regions','visual-original','trace-photo'):
        parser.add_argument('--'+name,action='append',type=Path,default=[])
    parser.add_argument('--trace-controls',type=Path)
    args=parser.parse_args()
    checks=read(args.cases)
    records=[r for p in args.export for r in read(p)['records']]
    from shadow_source_regions import read_regions
    regions=read_regions(args.visual_regions,args.visual_original) if args.visual_regions else {}
    from shadow_source_traces import read_traces
    traces=read_traces(args.trace_controls,args.trace_photo) if args.trace_controls else {}
    report=score(checks,records,[read(p) for p in args.witness],read(args.provider_ledger),pdf_page_hashes(args.pdf_original),regions,traces)
    report['referenceSha256']=sha256(args.cases.read_bytes()).hexdigest()
    with args.output.open('x') as out:
        json.dump(report,out,ensure_ascii=False,indent=2);out.write('\n')
    print(json.dumps(report['overall']))


if __name__=='__main__':
    main()

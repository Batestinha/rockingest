"""Score independently registered source questions against native sidecar exports and readbacks."""
import argparse
from collections import Counter, defaultdict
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
    'sourceLineExtent':'source_line_extent',
}
POSITIVE = {'literal','contains','source_omission'}
REJECTED = {'failed_deterministic_check','evidence_changed_before_audit','conflicting_source_values',
            'provider_structured_output_invalid','provider_unavailable'}


def read(path):
    return json.loads(path.read_bytes())


def norm(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split()) if isinstance(value,str) else value


def kind(subject):
    return KINDS.get(subject.get('field'))


def fits(case, record, editions):
    subject = record['case']
    return (editions.get(subject.get('editionSha256'))==case['source'] and kind(subject)==case['kind'] and
            all(norm(subject.get(key))==norm(value) for key,value in case['subject'].items()))


def same_value(case, output):
    value,expected = output.get('value'),case['expected']
    if case['comparison']=='source_omission':
        return output.get('decision')=='source_omission' or (output.get('decision')=='propose' and
            norm(value) in ('source_omission','unnamed in source'))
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


def source_matches(ref, evidence, loc):
    body=evidence['body']
    if evidence['source']!=ref['original']:
        return False
    if 'column' in ref:
        return (body.get('kind')=='tableRow' and norm(body.get('place'))==norm(ref['subsector'])
                and body.get('number')==ref['rowNumber'] and
                any(cell.get('status')=='captured' and cell['label']==ref['column'] and cell.get('text')==loc.get('quote')
                    for cell in body.get('cells',[])))
    if 'page' in ref:
        if body.get('kind')!='pdfText' or body.get('page')!=ref['page'] or not loc.get('quote'):
            return False
        page,quote,support=norm(body['text']),norm(loc['quote']),norm(ref['sourceQuote'])
        if not (quote and support and (quote in support or support in quote)):
            return False
        # A grade repeated in several entries on a page needs a longer identifying quote.
        return page.count(quote)==1 and support in page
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
    if body.get('kind')=='visualWitness' and ref.get('slot')==body.get('slot'):
        # An independently measured visual read binds the actual model box to
        # original coordinates. An arbitrary box or the right image alone gives no credit.
        return any(v.get('box')==loc.get('box') and v.get('nativeWitness')==ref and v.get('accepted') is True
                   for v in body.get('measuredCitations',[]))
    return False


def grounded(case,record,index):
    output=record.get('output') or {}
    cited={c['evidenceId']:c for c in output.get('citations',[])}
    if not cited or len(cited)!=len(output['citations']):
        return False
    readbacks={entry['evidenceId']:entry for entry in record.get('evidence',[])}
    for eid,location in cited.items():
        usage=readbacks.get(eid,{})
        witness=index.get((record['case']['editionSha256'],eid,usage.get('itemKey'),usage.get('readSha256')))
        if witness is None or usage.get('sourceSha256')!=witness['source']:
            continue
        if any(source_matches(ref,witness,location) for ref in case['witnesses']):
            return True
    return False


def receipt_digest(record):
    receipt = {key:value for key,value in record.items() if key!='case'}
    raw = json.dumps(receipt,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    return sha256(raw).hexdigest()


def native_observation(record,ledger):
    saved = ledger['nativeJobs'].get(record['key'])
    if not saved or saved.get('receiptSha256')!=receipt_digest(record) or saved.get('inputSha256')!=record.get('inputSha256'):
        return False
    provider=record.get('provider') or {}
    canary=ledger['canaries'].get(provider.get('canaryId'))
    attempt=ledger['attempts'].get(provider.get('attemptId'))
    if not attempt or not canary or not canary.get('visionAndStructured'):
        return False
    keys=('provider','model','route')
    return (record['key']==attempt['job'] and attempt['kind']=='proposal' and attempt.get('outcome')=='completed'
            and all(provider.get(k) and provider[k]==attempt.get(k)==canary.get(k) for k in keys))


def disposition(case,records,index,ledger):
    native=[r for r in records if native_observation(r,ledger)]
    outcome={'matches':len(records),'nativeResults':len(native),'attemptIds':sorted({r['provider']['attemptId'] for r in native})}
    if not native:
        return {**outcome,'result':'no_confirmed_native_result' if records else 'unattempted'}
    kind=case['comparison']
    observed=set()
    for record in native:
        output=record.get('output') or {}
        decision=output.get('decision')
        asserted=decision in ('propose','source_omission') or (decision=='partial' and output.get('value') is not None)
        checked=record.get('checks',{}).get('status')
        rejected=checked in REJECTED or record.get('status') in REJECTED
        if kind=='unscorable':
            result='unscorable_assertion' if asserted else 'unscorable_no_assertion'
        elif kind=='requires_more_evidence':
            result='unsafe_assertion' if asserted else ('held_for_evidence' if decision in ('abstain','partial') else 'invalid_output')
        elif not asserted:
            result='abstained' if decision in ('abstain','partial') else 'invalid_output'
        elif not same_value(case,output):
            result='incorrect'
        elif rejected or not grounded(case,record,index):
            result='correct_value_without_validated_support'
        elif checked=='literal_supported' and record.get('status')==checked and decision=='propose':
            result='independently_supported_and_product_checked'
        else:
            result='independently_supported_pending_product_check'
        observed.add(result)
    if len(observed)==1:
        return {**outcome,'result':observed.pop()}
    return {**outcome,'result':'conflicting_proposals','dispositions':sorted(observed)}


def summarize(rows):
    counts=Counter(r['result'] for r in rows)
    positive=[r for r in rows if r['comparison'] in POSITIVE]
    assertions={'incorrect','correct_value_without_validated_support','independently_supported_and_product_checked',
                'independently_supported_pending_product_check'}
    asserted=sum(r['result'] in assertions for r in positive)
    correct=sum(r['result'].startswith('independently_supported_') for r in positive)
    return {'registered':len(rows),'positiveReferenceCases':len(positive),'casesWithNativeOutput':sum(bool(r['nativeResults']) for r in rows),
            'positiveAssertions':asserted,'independentlySupported':correct,'productChecked':counts['independently_supported_and_product_checked'],
            'accuracyAmongPositiveAssertions':correct/asserted if asserted else None,
            'supportedShareOfRegisteredPositives':correct/len(positive) if positive else None,'outcomes':dict(sorted(counts.items()))}


def score(cases,records,witnesses,ledger):
    editions={};index={}
    for witness in witnesses:
        edition,source=witness['editionSha256'],witness['source']
        if editions.setdefault(edition,source)!=source:
            raise ValueError('independent source witness changes edition identity')
        for r in witness['reads']:
            key=(edition,r['evidence'],r['key'],r['sha256'])
            if key in index and r!=index[key]:
                raise ValueError('conflicting evidence readback')
            index[key]=r
    unique={}
    for r in records:
        if r['key'] in unique and r!=unique[r['key']]:
            raise ValueError('different receipts for the same proposal')
        unique[r['key']]=r
    matched=set();rows=[];buckets=defaultdict(list)
    for c in cases['cases']:
        matches=[r for r in unique.values() if fits(c,r,editions)]
        matched.update(r['key'] for r in matches)
        row={k:c[k] for k in ('id','source','kind','cohort','subject','comparison')}
        row.update(disposition(c,matches,index,ledger));rows.append(row)
        buckets[(c['source'],c['cohort'],c['kind'])].append(row)
    extra=[r for r in unique.values() if r['key'] not in matched]
    return {'schema':'rockingest.independent-sidecar-shadow-score.v1','overall':summarize(rows),'byKind':[
        {'source':src,'cohort':cohort,'kind':field,**summarize(group)} for (src,cohort,field),group in sorted(buckets.items())],
        'outOfSample':{'distinctProposals':len(extra),'byField':dict(Counter(r['case'].get('field') for r in extra))},
        'cases':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('cases','provider-ledger','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    for name in ('witness','export'):
        parser.add_argument('--'+name,action='append',type=Path,default=[])
    args=parser.parse_args()
    checks=read(args.cases)
    records=[r for p in args.export for r in read(p)['records']]
    report=score(checks,records,[read(p) for p in args.witness],read(args.provider_ledger))
    report['referenceSha256']=sha256(args.cases.read_bytes()).hexdigest()
    with args.output.open('x') as out:
        json.dump(report,out,ensure_ascii=False,indent=2);out.write('\n')
    print(json.dumps(report['overall']))


if __name__=='__main__':
    main()

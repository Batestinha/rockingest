"""Compare independent source witnesses with the current scoped output."""
from collections import Counter, defaultdict
import json
import re

from . import proposal_protocol as protocol
from .__main__ import packed, scope

KIND = 'independentReview'
CODE = 'independent_review_mismatch'
CONTRACT = 'rockingest.guide-sector-findings.v1'
POLICY = 'sector-output-comparison-v7'
GRADE_TEXT = r'(?:[3-9][abc][+-]?|[IVX]+[+-]?)'
GRADE = re.compile(GRADE_TEXT,re.I)
PITCH_NUMBER = r'(?:100|[1-9][0-9]?)'
PITCH_TOTAL = re.compile(rf'(?P<count>{PITCH_NUMBER})\s+(?:pitch(?:es)?|enfiadas?)(?:\s*:\s*(?P<grades>.+))?',re.I)
PITCH_GRADE = re.compile(rf'(?:P(?:itch)?|L)\s*(?P<ordinal>{PITCH_NUMBER})(?:\s*[:=]\s*|\s+)(?P<grade>{GRADE_TEXT})',re.I)
PLACEHOLDER = re.compile(r'(?:[-–—?]+|unknown|unnamed|sem nome|x{2,})', re.I)
PUBLISHER_INFORMATION = ('Opened by','Date','Bolt Conditions','Rebolted')
UNCERTAIN_INFORMATION = re.compile(r'\?|(?:^|\b)(?:unknown|uncertain|desconhecid[oa]|incert[oa]|undated|'
                                  r'circa|approx\.?|aprox\.?|maybe|talvez)(?:$|\b)|^c\.\s*\d|^(?:n/a|não sei)$',re.I)
INFORMATION_HOLDS = {'Opened by':'firstAscentCredit','Date':'firstAscentDate',
                     'Bolt Conditions':'equipment','Rebolted':'equipment'}
MAX_INFORMATION_LITERAL = 512
READING_ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_item_scans(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL, inventory TEXT NOT NULL,
 snapshot TEXT NOT NULL, original_sha TEXT NOT NULL, stage INTEGER, total INTEGER NOT NULL,
 PRIMARY KEY(source,edition,section));
CREATE TABLE IF NOT EXISTS review_plans(
 source TEXT NOT NULL, edition TEXT NOT NULL, section TEXT NOT NULL,
 inventory TEXT NOT NULL, capture_snapshot TEXT NOT NULL, output_snapshot TEXT NOT NULL,
 policy TEXT NOT NULL, proposal_rowid INTEGER NOT NULL, summary TEXT NOT NULL, PRIMARY KEY(source,edition,section));
CREATE TABLE IF NOT EXISTS review_findings(
 key TEXT PRIMARY KEY REFERENCES holds(key), basis TEXT NOT NULL, last_observed INTEGER NOT NULL);
"""


def record_scan(db,row,page):
    if page['nextOffset'] is None:
        db.execute("""INSERT INTO review_item_scans VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(source,edition,section) DO UPDATE SET inventory=excluded.inventory,
            snapshot=excluded.snapshot,original_sha=excluded.original_sha,stage=excluded.stage,total=excluded.total
            WHERE (inventory,snapshot,original_sha,stage,total) IS NOT
                (excluded.inventory,excluded.snapshot,excluded.original_sha,excluded.stage,excluded.total)""",
            (*scope(row),row['inventory'],page['snapshot'],page['originalSha256'],page.get('stage'),page['total']))


def clean(value):
    return protocol.normalized(value) if isinstance(value,str) else None


def identity(row):
    values = tuple(clean(row.get(k)) for k in ('place','number'))
    return values if all(values) else None


def bound_locator(capture, target):
    left = capture.get('locator') or {}
    right = target.get('source') or {}
    if left.get('pageId'):
        return left['pageId']==right['pageId'] if right.get('pageId') else left.get('page')==right.get('page')
    names = ('sourceUrl','sourceSha256','block')
    return all(left.get(k) and left[k]==right.get(k) for k in names)


def block_locator(source):
    keys = ('sourceUrl','sourceSha256','block')
    return tuple(source[k] for k in keys) if (
        source.get('sourceUrl') and protocol.checksum(source.get('sourceSha256')) and source.get('block')) else None


def native_locator(source):
    if not (source.get('sourceUrl') and protocol.checksum(source.get('sourceSha256')) and
            source.get('domPath') and protocol.checksum(source.get('stateSha256')) and type(source.get('stateRow')) is int):
        return None
    return tuple(source[k] for k in ('sourceUrl','sourceSha256','domPath','stateSha256','stateRow'))


def table_binding(item,by_block,by_native):
    source = item.get('locator') or {}
    witness = item.get('reviewRow')
    if witness:
        if witness.get('status')!='bound':
            return None,witness['status']
        identity = native_locator(source)
        loc = witness.get('ordinaryLocator') or {}
        proof = witness.get('publisherRecord')
        if (not identity or native_locator(loc)!=identity or not proof or proof!=item.get('publisherRecord') or
                not publisher_identity(item) or not proof.get('datasetShas') or
                not all(protocol.checksum(ref) for ref in proof['datasetShas'])):
            return None,'native_publisher_witness_unverified'
        matches = by_native.get(identity,[])
        if len(matches)==1 and witness.get('sourceSubjectId'):
            target, = matches
            if target.get('sourceSubjectId')==witness.get('sourceSubjectId') and block_locator(loc)==block_locator(target['source']):
                return target,{'check':'same_native_inventory_row_and_archived_publisher_identity',**witness}
        return None,'current_native_output_unverified'

    exact = by_block.get(block_locator(source),[])
    if len(exact)>1:
        return None,'ambiguous_output_row'
    if len(exact)==1:
        target, = exact
        if native_locator(source)==native_locator(target['source']):
            return target,{'check':'same_record_source_locator','ordinaryLocator':target['source']}
    return None,'exact_output_row_unverified'


def classification_binding(item,witness,by_native):
    proof = item.get('reviewClassifications') or {}
    name = item.get('name')
    if not isinstance(name,str) or not name.strip() or PLACEHOLDER.fullmatch(name.strip()):
        return None,{}
    return acknowledged_publisher_binding(item,witness,by_native,proof,'same_native_climb_and_archived_publisher_classification')


def acknowledged_publisher_binding(item,witness,by_native,proof,check):
    publisher = proof.get('publisherRecord') or {}
    source,ordinary = item['locator'],proof.get('ordinaryLocator') or {}
    native = native_locator(source)
    if (not witness or proof.get('status')!='bound' or not native or native_locator(ordinary)!=native or
            not publisher_identity({'publisherRecord':publisher}) or not publisher.get('datasetShas') or
            not all(protocol.checksum(ref) for ref in publisher['datasetShas'])):
        return None,{}
    matches = by_native.get(native,[])
    if len(matches)!=1:
        return None,{}
    target, = matches
    output = target.get('reviewOutput') or {}
    receipt = target.get('ownerReceipt')
    if (not identity(item) or identity(item)!=identity(target) or not target.get('climbId') or
            target['climbId']!=output.get('recordId') or not protocol.checksum(output.get('payloadSha256')) or
            not proof.get('sourceSubjectId') or target.get('sourceSubjectId')!=proof['sourceSubjectId'] or
            block_locator(ordinary)!=block_locator(target['source']) or not receipt or
            receipt!={key:output.get(key) for key in ('payloadSha256','revision')}):
        return None,{}
    return target,{'check':check,**proof}


def documentary_binding(anchors,by_block,by_native):
    publisher_ids = {publisher_identity(item) for item in anchors}
    if not anchors or len(publisher_ids)!=1 or None in publisher_ids:
        return None,None
    matched = {}
    for item in anchors:
        target,binding = table_binding(item,by_block,by_native)
        if target:
            matched[target['itemKey']] = (target,binding)
    return next(iter(matched.values())) if len(matched)==1 else (None,None)


def cite(item,kind):
    refs = [ref for ref in item.get('evidence',[]) if ref.get('kind')==kind and protocol.checksum(ref.get('id'))]
    return refs[0] if len(refs)==1 else None


def finding_key(row,item_key,field,placement):
    return protocol.digest([CONTRACT,*scope(row),row['original_sha'],item_key,field,placement])


def grade_assertion(data,expected):
    if 'printedGradeReadings' not in data:
        return None
    printed = data['printedGradeReadings']
    effective = data.get('grade')
    converted = data.get('sourceGrade')
    printed_match = any(clean(r['text'])==clean(expected) for r in printed)
    conversion_match = bool(converted and clean(converted)==clean(expected))
    effective_match = bool(effective and clean(effective)==clean(expected))
    result = {'value':list(dict.fromkeys([*[r['text'] for r in printed],*(v for v in (converted,effective) if v)])),
              'printedGradeReadings':printed,'effectiveGrade':data.get('effectiveGrade'),
              'gradeConversionSource':converted,'gradeFindings':data.get('gradeFindings',[]),
              'printedGradeCheck':('matches_archived_literal' if printed_match else
                                   'reading_evidence_unverified' if data.get('gradeReadingsUnverified') else
                                   'different_retained_literals' if printed else 'no_retained_printed_literal'),
              'effectiveGradeCheck':('converted_from_archived_literal' if conversion_match else
                                     'matches_archived_literal' if effective_match else
                                     'different_effective_value' if effective else 'effective_rating_unstated')}
    if printed_match or conversion_match or effective_match:
        return result,True
    if result['gradeFindings'] or data.get('gradeReadingsUnverified') or not GRADE.fullmatch(expected):
        return None
    # A recorded conversion or another rating scale cannot prove a wrong
    # literal unless its printed source value itself can be compared.
    reported = converted or effective
    if reported and (not GRADE.fullmatch(reported) or expected[0].isdigit()!=reported[0].isdigit()):
        return None
    return result,False


def explicit_pitch_evidence(value):
    raw = value.strip()
    declared = PITCH_TOTAL.fullmatch(raw)
    total = int(declared['count']) if declared else None
    text = (declared['grades'] or '') if declared else raw
    parts = re.split(r'[,;]',text)
    labelled = [PITCH_GRADE.fullmatch(part.strip()) for part in parts] if text else []
    ordinals = [int(m['ordinal']) for m in labelled if m]
    if total is not None and any(i>total for i in ordinals):
        return None,[]
    if len(labelled)!=len(ordinals) or len(set(ordinals))!=len(ordinals) or ordinals!=sorted(ordinals):
        return total,[]
    return total,[(int(m['ordinal']),m['grade']) for m in labelled]


def grade_doubt(item,ref,column,value,target,field,reason):
    observed = (target or {}).get('reviewOutput') or {}
    return {'field':field,'reason':reason,'scope':{'itemKey':item['key'],'column':column},
            'evidence':{'source':{'quote':value,'locator':item['locator'],'evidenceId':ref['id'] if ref else None},
                        'current':{k:observed[k] for k in ('recordId','revisionId','revision','payloadSha256','pitchCount',
                                    'effectiveGrade','printedGradeReadings','gradeFindings','linkedPitchContext') if k in observed}}}


def pitch_assessments(row,item,ref,column,printed,target,checks):
    total,assignments = explicit_pitch_evidence(printed)
    observed = (target or {}).get('reviewOutput') or {}
    conflicts = bool(observed.get('gradeFindings'))
    if total is not None:
        conflicts = conflicts or any(pitch>total for w in observed.get('linkedPitchContext',[])
                                     for pitch in w.get('printedOrdinals',[]))
    for field,offered in (('pitchCount',total),('pitchGrade',assignments)):
        if conflicts:
            yield grade_doubt(item,ref,column,printed,target,field,'conflicting_source_pitch_readings')
        elif not offered:
            reason = 'exact_total_pitch_count_unstated' if field=='pitchCount' else 'printed_grades_lack_exact_pitch_ordinals'
            yield grade_doubt(item,ref,column,printed,target,field,reason)
        elif not target or 'printedGradeReadings' not in observed:
            yield grade_doubt(item,ref,column,printed,target,field,'current_pitch_context_unverified')
        else:
            claims = [(field,total)] if field=='pitchCount' else [(f'pitchGrade:{ordinal}',grade) for ordinal,grade in assignments]
            for identity,expected in claims:
                scope_check = 'source_explicitly_states_total_pitch_count' if field=='pitchCount' else 'source_assigns_grade_to_explicit_pitch'
                yield assessment(row,item,ref,field=identity,placement=column,source_value=expected,target=target,
                                 checks=(*checks,scope_check)) or grade_doubt(
                                     item,ref,column,printed,target,identity,'current_output_pitch_value_unverified')


def current(target,field,expected):
    """Only fields advertised by the current record projection can be compared."""
    data = target.get('reviewOutput') or {}
    if not data or not protocol.checksum(data.get('payloadSha256')):
        return None
    witness = {k:data[k] for k in ('recordId','revision','revisionId','payloadSha256') if k in data}
    if field in ('style','type') and isinstance(data.get('classifications'),list):
        actual = [v['text'] for v in data['classifications'] if v.get('kind')==field.upper()]
        agrees = any(clean(value)==clean(expected) for value in actual)
    elif field=='grade':
        grade = grade_assertion(data,expected)
        return ({**witness,**grade[0]},grade[1]) if grade else None
    elif field=='pitchCount' and 'pitchCount' in data:
        actual = data['pitchCount']
        agrees = actual==expected
    elif field.startswith('pitchGrade:') and isinstance(data.get('pitches'),list):
        ordinal = int(field.split(':')[1])
        if ordinal>len(data['pitches']):
            return None
        pitch = data['pitches'][ordinal-1]
        grade = grade_assertion(pitch,expected)
        witness['pitch'] = {k:pitch[k] for k in ('recordId','revision','revisionId','payloadSha256') if k in pitch}
        return ({**witness,**grade[0]},grade[1]) if grade else None
    elif field=='documentaryPlacement' and isinstance(data.get('documentaryOriginals'),list):
        actual = data['documentaryOriginals']
        agrees = expected in actual
    elif field in ('name','description') and field in data:
        actual = data[field]
        agrees = clean(actual)==clean(expected)
    elif field=='rowPresence':
        actual = True
        agrees = True
    else:
        return None
    return {**witness,'value':actual},agrees


def assessment(row,item,witness,*,field,placement,source_value,target=None,absent=False,checks=(),appearance=None,
               additional_evidence=(),comparison=None):
    if not witness or item.get('editionSha256')!=row['original_sha'] or (
            target is not None and target.get('editionSha256')!=row['original_sha']):
        return None
    if absent:
        compared = ({'value':False,'reviewedOutputSnapshot':row['output_snapshot'],
                     'sectorInventoryStage':row['stage'],'entriesScanned':row['total']},False)
    elif target:
        compared = comparison if comparison is not None else current(target,field,source_value)
    else:
        compared = None
    if compared is None:
        return None
    assertion,agrees = compared
    locator = item.get('locator') or {}
    key = finding_key(row,item['key'],field,placement)
    review = {'findingKey':key,'field':field,'identity':placement,'policy':POLICY,
              'captureSnapshot':row['capture_snapshot'],'outputSnapshot':row['output_snapshot'],
              'sourceAssertion':{'value':source_value,'locator':locator,'evidenceId':witness['id'],
                                 'sourceSha256':locator.get('sourceSha256') or locator.get('expectedTextSha256'),
                                 'appearanceOriginalSha256':item.get('originalSha256')},
              'currentAssertion':assertion,'checks':list(checks),'result':'match' if agrees else 'mismatch'}
    document = {'itemKey':item['key'],'kind':item['kind'],'sourceSubjectId':(target or {}).get('sourceSubjectId'),
                'place':(target or item).get('place'),'number':(target or item).get('number'),
                'name':(target or item).get('name'),'editionSha256':row['original_sha'],
                'inventoryId':row['inventory'],'readerBasis':(target or {}).get('readerBasis'),
                'ownerReceipt':(target or {}).get('ownerReceipt'),'appearance':appearance,
                'hold':{'kind':KIND,'code':CODE,'locator':locator,'detail':review},'evidence':[witness,*additional_evidence]}
    return key, document


def table_assessments(row,item,possible_targets,by_block,by_native,primary,unique):
    ids = identity(item)
    witness = cite(item,'capture-block')
    target,binding = table_binding(item,by_block,by_native)
    if not witness or not publisher_identity(item):
        target,binding = None,'archived_publisher_identity_unverified'
    row_cells = item.get('cells',[])
    counts = Counter(c['label'] for c in row_cells)
    label = [c['text'] for c in row_cells if c['label']=='#']
    valid_row = (ids and label==[item['number']] and not PLACEHOLDER.fullmatch(item['number'])
                 and item.get('status')=='captured')
    # A unique captured row can be missing only in a complete final sector
    # with independent output. An ambiguous or parked inventory stays unknown.
    if target and valid_row:
        result = assessment(row,item,witness,field='rowPresence',placement='catalogueRow',source_value=True,
                            target=target,checks=('captured_publisher_row',binding,'acknowledged_output'))
        if result:
            yield result
        else:
            yield {'field':'rowPresence','reason':'acknowledged_output_unverified'}
    elif (primary and unique and valid_row and witness and not possible_targets and row['stage']==3 and row['received']
          and not by_block.get(block_locator(item['locator'])) and not by_native.get(native_locator(item['locator']))
          and binding in ('exact_output_row_unverified','native_output_row_unavailable')):
        yield assessment(row,item,witness,field='rowPresence',placement='catalogueRow',source_value=True,absent=True,
                         checks=('captured_publisher_row','unique_sector_subject','complete_sector_output_inventory'))
    elif primary:
        yield {'field':'rowPresence','reason':binding if isinstance(binding,str) else 'captured_row_unverified'}
    parked = set(binding.get('parkedFields',[])) if isinstance(binding,dict) else set()
    classification_target,classification = classification_binding(item,witness,by_native) if not target else (None,{})
    by_column={r.get('column'):r for r in item.get('accounting',[]) if r.get('column') is not None}
    by_label={c['label']:c['text'] for c in row_cells if counts[c['label']]==1 and c.get('status')=='captured'}
    for cell in row_cells:
        label,value,column = (cell[k] for k in ('label','text','column'))
        if label=='#' or label in PUBLISHER_INFORMATION:
            continue
        field = {'Route Name':'name','Name':'name','Style':'style','Type':'type','Grade':'grade'}.get(label,label or 'unlabelled')
        if not isinstance(value,str) or not value.strip() or PLACEHOLDER.fullmatch(value):
            continue
        if label not in by_label:
            yield {'field':field,'reason':'exact_archived_cell_unverified'}
            continue
        reading = by_column.get(column,{})
        source_reason = reading.get('reason')
        if reading.get('status')=='parked' or source_reason=='reading_row_subject_ambiguous':
            reason = source_reason or 'reported_current_field_hold'
            if field=='grade':
                for possible in ('grade','pitchCount','pitchGrade'):
                    yield grade_doubt(item,witness,column,value,target,possible,reason)
            else:
                yield {'field':field,'reason':reason}
            continue
        if field in parked:
            if field=='grade':
                for possible in ('grade','pitchCount','pitchGrade'):
                    yield grade_doubt(item,witness,column,value,target,possible,'reported_current_field_hold')
            else:
                yield {'field':field,'reason':'reported_current_field_hold'}
            continue
        if field not in ('name','style','type','grade'):
            yield {'field':field,'reason':'output_comparison_unsupported'}
            continue
        literal = {'column':column,'label':label,'quote':value}
        if (valid_row and classification_target and field in ('style','type') and
                literal in classification.get('columns',())):
            if field in classification.get('parkedFields',()):
                yield {'field':field,'reason':'reported_current_field_hold'}
                continue
            found = assessment(row,item,witness,field=field,placement=column,source_value=value,
                target=classification_target,checks=('exact_archived_cell',classification,'acknowledged_output',literal))
            yield found or {'field':field,'reason':'current_output_field_unverified'}
            continue
        checks=('exact_archived_cell',binding,'acknowledged_output',literal)
        if label=='Grade' and clean(by_label.get('Type'))=='multipitch':
            yield from pitch_assessments(row,item,witness,column,value,target if valid_row else None,checks)
        if not valid_row or not target:
            yield {'field':field,'reason':binding if isinstance(binding,str) else 'captured_row_unverified'}
            continue
        found = assessment(row,item,witness,field=field,placement=column,source_value=value,target=target,checks=checks)
        if found:
            yield found
        elif field=='grade':
            observed = target.get('reviewOutput') or {}
            reason = 'conflicting_published_grade_readings' if observed.get('gradeFindings') else 'published_grade_comparison_unverified'
            yield grade_doubt(item,witness,column,value,target,field,reason)
        else:
            yield {'field':field,'reason':'current_output_field_unverified'}


def unqualified_literal(value):
    if not isinstance(value,str) or len(value)>MAX_INFORMATION_LITERAL:
        return None
    text = ' '.join(value.split())
    if text and not PLACEHOLDER.fullmatch(text) and not UNCERTAIN_INFORMATION.search(text):
        return text


def information_comparison(output,column,expected,anchors):
    selected = (output.get('publisherInformation') or {}).get(column) or {}
    claims = selected.get('claims')
    if selected.get('complete') is not True or not isinstance(claims,list):
        return None,'accepted_information_evidence_unverified'
    values = []
    for claim in claims:
        actual = unqualified_literal(claim.get('value'))
        if not actual or not claim.get('citations'):
            return None,'accepted_information_value_unverified'
        for citation in claim['citations']:
            locator = native_locator(citation.get('locator') or {})
            publisher = citation.get('publisherRecord') or {}
            if not any(locator==native and publisher_identity(citation)==identity and
                       publisher.get('datasetSha256') in datasets for native,identity,datasets in anchors):
                return None,'accepted_information_citation_outside_publisher_cell'
            quote = unqualified_literal(citation.get('quote'))
            if not quote or actual==expected and quote!=expected:
                return None,'accepted_information_conflicts_with_cited_reading'
        values.append(actual)
    basis = {k:output[k] for k in ('recordId','revision','revisionId','payloadSha256') if k in output}
    return ({**basis,'value':values,'sourceOwnedClaims':claims},bool(values) and all(v==expected for v in values)),None


def publisher_cell_hold(peers,proofs,literals,column,subject):
    conflicts = False
    agreed = []
    for item,proof,literal in zip(peers,proofs,literals,strict=True):
        scoped = [reading for reading in item.get('accounting',()) if reading.get('column')==literal['column']]
        if INFORMATION_HOLDS[column] in proof.get('parkedFields',()) or any(
                reading.get('status')=='parked' or reading.get('reason')=='reading_row_subject_ambiguous' for reading in scoped):
            return 'reported_current_publisher_field_hold',[]
        if any(reading.get('reason')=='conflicting_current_cell_reading' for reading in scoped):
            equivalent = []
            for check in proof.get('equivalentCurrentReadings',()):
                refs = check.get('readingIds')
                if (subject and check.get('sourceSubjectId')==subject and
                        all(check.get(key)==value for key,value in literal.items()) and isinstance(refs,list)
                        and 2<=len(refs)<=8 and all(isinstance(ref,str) and READING_ID.fullmatch(ref) for ref in refs)
                        and len(set(refs))==len(refs)):
                    equivalent.append(check)
            if len(equivalent)!=1:
                conflicts = True
            else:
                agreed.append({'check':'equivalent_current_publisher_cell_readings','itemKey':item['key'],**equivalent[0]})
    return ('conflicting_current_publisher_cell_reading',[]) if conflicts else (None,agreed)


def publisher_information_assessments(row,siblings,by_native):
    if not any(cell['label'] in PUBLISHER_INFORMATION for item in siblings for cell in item.get('cells',())):
        return
    peers = sorted(siblings,key=lambda item:(item['locator'].get('sourceUrl')!=row['section'],item['key']))
    proofs = [item.get('reviewPublisherInformation') or {} for item in peers]
    publishers = {publisher_identity(proof) for proof in proofs}
    languages = {item['locator'].get('language') for item in peers}
    unambiguous = (len(publishers)==1 and None not in publishers and 1<=len(peers)<=4 and
                   len(languages)==len(peers) and None not in languages and
                   len({item['locator'].get('sourceUrl') for item in peers})==len(peers))
    witnesses = [cite(item,'capture-block') for item in peers]
    matched = [acknowledged_publisher_binding(item,witness,by_native,proof,'same_native_climb_and_archived_publisher_row')
               for item,witness,proof in zip(peers,witnesses,proofs,strict=True)] if unambiguous else []
    matched = [(target,check) for target,check in matched if target]
    targets = {target['itemKey'] for target,_ in matched}
    subjects = {proof.get('sourceSubjectId') for proof in proofs if proof.get('status')=='bound'}
    subject = next(iter(subjects)) if len(subjects)==1 else None
    for column in PUBLISHER_INFORMATION:
        cells = [[c for c in item.get('cells',()) if c['label']==column] for item in peers]
        if not any(cells):
            continue
        if not all(len(variants)==1 and variants[0]['status']=='captured' for variants in cells):
            yield {'field':column,'reason':'exact_archived_cell_unverified'}
            continue
        if not unambiguous or not all(witnesses) or any(proof.get('status') not in ('bound','native_output_row_unavailable')
                                                       for proof in proofs):
            yield {'field':column,'reason':'archived_publisher_information_unverified'}
            continue
        literals = [{'column':c['column'],'label':column,'quote':c['text']} for (c,) in cells]
        if not all(literal in proof.get('columns',()) for literal,proof in zip(literals,proofs,strict=True)):
            yield {'field':column,'reason':'exact_archived_cell_unverified'}
            continue
        if any(isinstance(literal['quote'],str) and len(literal['quote'])>MAX_INFORMATION_LITERAL for literal in literals):
            yield {'field':column,'reason':'source_cell_exceeds_comparison_limit'}
            continue
        values = {unqualified_literal(literal['quote']) for literal in literals}
        if None in values or len(values)!=1:
            yield {'field':column,'reason':'source_cell_blank_or_uncertain' if values=={None} else 'publisher_language_cells_disagree'}
            continue
        blocked,agreement = publisher_cell_hold(peers,proofs,literals,column,subject)
        if blocked:
            yield {'field':column,'reason':blocked}
            continue
        if len(targets)!=1 or len(subjects)!=1:
            yield {'field':column,'reason':'current_publisher_output_unverified'}
            continue
        anchors = [(native_locator(item['locator']),publisher_identity(proof),proof['publisherRecord'].get('datasetShas',()))
                   for item,proof in zip(peers,proofs,strict=True)]
        if any(not native or not datasets or not all(protocol.checksum(ds) for ds in datasets) or
               item.get('editionSha256')!=row['original_sha'] for (native,_,datasets),item in zip(anchors,peers,strict=True)):
            yield {'field':column,'reason':'archived_publisher_information_unverified'}
            continue
        target,binding = matched[0]
        expected, = values
        compared,reason = information_comparison(target['reviewOutput'],column,expected,anchors)
        if compared is None:
            yield {'field':column,'reason':reason}
            continue
        checks = [{**literal,'itemKey':item['key'],'locator':item['locator'],'evidenceId':witness['id']}
                  for literal,item,witness in zip(literals,peers,witnesses,strict=True)]
        found = assessment(row,peers[0],witnesses[0],field=column,placement=literals[0]['column'],
                source_value=literals[0]['quote'],target=target,checks=(binding,'exact_archived_publisher_cells',*checks,*agreement),
                additional_evidence=witnesses[1:],comparison=compared)
        yield found or {'field':column,'reason':'current_publisher_output_unverified'}


def persist(db,row,found,now):
    key,document = found
    review = document['hold']['detail']
    prior = db.execute("""SELECT f.basis,h.state,h.observation FROM review_findings f
        JOIN holds h USING(key) WHERE key=?""",(key,)).fetchone()
    state = 'resolved' if review['result']=='match' else 'open'
    if prior is None and state=='resolved':
        return
    observation = packed(document)
    basis = protocol.digest(document)
    if prior and prior['basis']==basis and prior['state']==state:
        return
    if prior is None:
        event = 'observed'
        db.execute("""INSERT INTO holds(key,source,edition,section,first_seen,last_progress,next_eligible,
          state,observation,seen_snapshot) VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (key,*scope(row),now,now,now,state,observation,row['capture_snapshot']))
        db.execute('INSERT INTO review_findings VALUES(?,?,?)',(key,basis,now))
    else:
        previous = json.loads(prior['observation'])['hold']['detail']
        substantive = lambda saved: {k:v for k,v in saved.items() if k not in ('captureSnapshot','outputSnapshot')}
        changed = substantive(previous)!=substantive(review)
        event = ('resolved' if state=='resolved' and prior['state']!=state else
                 'reopened' if state=='open' and prior['state']!=state else 'changed' if changed else 'reobserved')
        db.execute("""UPDATE holds SET state=?,observation=?,seen_snapshot=?,last_progress=CASE WHEN ? THEN ?
            ELSE last_progress END WHERE key=?""",
            (state,observation,row['capture_snapshot'],changed or prior['state']!=state,now,key))
        db.execute('UPDATE review_findings SET basis=?,last_observed=? WHERE key=?',(basis,now,key))
    db.execute('INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,?,?)',(key,now,event,observation))


def receipt_assessments(row,receipt,items,targets):
    if receipt.get('status')!='literal_supported' or receipt.get('skippedEvidence') or receipt.get('checks',{}).get(
            'status')!='literal_supported':
        return
    case = receipt['case']
    if (*scope(row),row['original_sha'])!=(case['sourceId'],case['editionId'],case['section'],case['editionSha256']):
        return
    location = case.get('sourceLocation') or {}
    item = items.get(location.get('captureItemKey'))
    field = case['field']
    if not item or not any(a['key']==location.get('accountingKey') and a['field']==field
                           for a in item.get('accounting',[])):
        return
    output = receipt.get('output') or {}
    value = output.get('value')
    if output.get('decision')!='propose' or not isinstance(value,str):
        return
    confirmed = []
    for check in receipt['checks'].get('citations',[]):
        cited = items.get(check.get('itemKey'))
        if not cited or not protocol.checksum(check.get('readSha256')) or not protocol.checksum(check.get('sourceSha256')):
            continue
        if not any(spec['id']==check.get('evidenceId') for spec in cited['evidence']):
            continue
        origin = cited.get('locator') or {}
        if check['sourceSha256']!=(origin.get('expectedTextSha256') or origin.get('sourceSha256')):
            continue
        confirmed.append(check)
    if field in ('pdfName','pdfGrade','pdfDescription'):
        literal = [a for a in confirmed if a['itemKey']==item['key'] and a['check']=='semantic_literal_bound'
                   and a.get('subject')=='matched' and a.get('byteSpan')==location.get('byteSpan')]
        matching = [r for r in targets.get(identity(case),[]) if bound_locator(item,r)]
        if (len(literal)!=1 or len(matching)!=1 or field=='pdfGrade' and not GRADE.fullmatch(value)
                or field=='pdfDescription' and not any(a.get('reviewLiteral') for a in item['accounting']
                                                     if a['key']==location['accountingKey'])):
            return
        witness = cite(item,'page-text')
        if not witness or witness['id']!=literal[0]['evidenceId']:
            return
        mapped = {'pdfName':'name','pdfGrade':'grade','pdfDescription':'description'}[field]
        yield assessment(row,item,witness,field=mapped,placement=location['accountingKey'],
                         source_value=' '.join(value.split()) if field=='pdfDescription' else value,
                         target=matching[0],checks=('reopened_native_pdf_literal','same_record_source_locator',literal[0]))
def publisher_identity(item):
    proof = item.get('publisherRecord') or {}
    value = tuple(proof.get(k) for k in ('collection','sourceSectorId','sourceRowId'))
    return value if all(value) else None


def pdf_assessments(row,item,targets):
    witness = cite(item,'page-text')
    for reading in item.get('accounting',[]):
        if not (literal:=reading.get('reviewLiteral')):
            continue
        matching = [r for r in targets.get(identity(reading['subject']),[]) if bound_locator(item,r)]
        if len(matching)!=1 or reading['status']=='parked':
            continue
        field = {'pdfName':'name','pdfGrade':'grade','pdfDescription':'description'}[reading['field']]
        value = literal['value']
        if field=='description':
            value = ' '.join(value.split())
        yield assessment(row,item,witness,field=field,placement=reading['key'],source_value=value,
                         target=matching[0],checks=('unique_native_pdf_entry_literal','same_record_source_locator',
                            {'quote':literal['quote'],'byteSpan':reading['byteSpan'],'line':reading['line']}))


def gallery_assessments(row,item,items,by_block,by_native,retained):
    proven = item.get('reviewSource')
    if not proven or proven['field']!='documentaryPlacement':
        return
    original = item.get('originalSha256')
    photo = cite(item,'source-preview')
    if not protocol.checksum(original) or not photo or photo.get('originalSha256')!=original:
        return
    checks,anchors,captions = [],[],[]
    for check in proven['checks']:
        cited = items.get(check['itemKey'])
        if not cited or not (witness:=cite(cited,'capture-block')) or cited.get('editionSha256')!=row['original_sha']:
            return
        if check.get('role')=='catalogue' and cited['kind']=='tableRow':
            anchors.append(cited)
        if check.get('role')=='caption' and cited['kind']=='gallery':
            captions.append(cited)
        checks.append({**check,'evidenceId':witness['id'],'locator':cited['locator']})
    if not captions:
        return
    placement = {'slot':item['slot'],'originalSha256':original}
    field = 'documentaryPlacement'
    # One physical placement can have two archived captions. Preserve any
    # prior finding identity and otherwise start on the primary sector page.
    previous = {peer['key'] for peer in captions if finding_key(row,peer['key'],field,placement) in retained}
    if previous:
        if item['key'] not in previous:
            return
    else:
        representative = min(captions,key=lambda peer:(peer['locator']['sourceUrl']!=row['section'],peer['key']))
        if item['key']!=representative['key']:
            return
    target,binding = documentary_binding(anchors,by_block,by_native)
    if not target:
        yield {'field':field,'reason':'catalogue_output_binding_unverified'}
        return
    appearance = {'key':protocol.digest([item['key'],placement]),**placement}
    yield assessment(row,item,cite(item,'capture-block'),field=field,placement=placement,
                     source_value=original,target=target,appearance=appearance,additional_evidence=(photo,),
                     checks=('verified_action_caption_and_unique_catalogue_subject','exact_archived_photo_original',binding,*checks))


def assess(db,row,now):
    docs = [json.loads(v['document']) for v in db.execute("""SELECT document FROM observed_items
        WHERE (source,edition,section,inventory,snapshot)=(?,?,?,?,?) AND kind='entry'""",
        (*scope(row),row['inventory'],row['output_snapshot']))]
    targets = defaultdict(list)
    by_block,by_native = defaultdict(list),defaultdict(list)
    for doc in docs:
        targets[identity(doc)].append(doc)
        loc = doc.get('source') or {}
        if key:=block_locator(loc):
            by_block[key].append(doc)
        if key:=native_locator(loc):
            by_native[key].append(doc)
    sources = defaultdict(list)
    items = {}
    for saved in db.execute("""SELECT item FROM capture_items
        WHERE (source,edition,section,inventory,snapshot)=(?,?,?,?,?) ORDER BY key""",
        (*scope(row),row['inventory'],row['capture_snapshot'])):
        item = json.loads(saved['item'])
        items[item['key']] = item
        if item['kind']=='tableRow':
            sources[identity(item)].append(item)
    row = {**dict(row),'received':any(doc.get('reviewOutput') for doc in docs)}
    findings = defaultdict(list)
    unverified = Counter()
    doubts = {}
    retained = {r['key'] for r in db.execute("""SELECT h.key FROM holds h JOIN review_findings f USING(key)
        WHERE (h.source,h.edition,h.section)=(?,?,?) AND json_extract(h.observation,'$.hold.detail.field')='documentaryPlacement'""",
        scope(row))}

    def collect(assessments):
        for found in assessments:
            if isinstance(found,dict):
                unverified[found['field'],found['reason']] += 1
                if where:=found.get('scope'):
                    doubts[where['itemKey'],where['column'],found['field']] = found
            elif found:
                findings[found[0]].append(found)
            else:
                unverified['other','comparison_unverified'] += 1

    for ids,siblings in sources.items():
        bindings = {publisher_identity(item) for item in siblings}
        languages = [(item.get('locator') or {}).get('language') for item in siblings]
        unique = (None not in bindings and len(bindings)==1 and all(languages) and len(languages)==len(set(languages))
                  and len({clean(item.get('name')) for item in siblings})==1)
        for index,item in enumerate(siblings):
            collect(table_assessments(row,item,targets[ids],by_block,by_native,not index,unique))
        collect(publisher_information_assessments(row,siblings,by_native))
    for item in items.values():
        if item['kind']=='pdfPage':
            collect(pdf_assessments(row,item,targets))
        elif item['kind']=='gallery':
            collect(gallery_assessments(row,item,items,by_block,by_native,retained))
    for saved in db.execute("""SELECT r.record FROM proposal_results r JOIN proposal_targets t ON t.key=r.target_key
        WHERE (t.source,t.edition,t.section)=(?,?,?) AND json_extract(r.record,'$.status')='literal_supported'
            AND json_extract(r.record,'$.case.field') IN ('pdfName','pdfGrade','pdfDescription')
        ORDER BY r.rowid""",scope(row)):
        collect(receipt_assessments(row,json.loads(saved['record']),items,targets))

    matched, mismatched = set(),set()
    fields=defaultdict(Counter)
    for key, observations in findings.items():
        values = {packed(doc['hold']['detail']['sourceAssertion']['value']) for _,doc in observations}
        if len(values)!=1:
            unverified[observations[0][1]['hold']['detail']['field'],'conflicting_source_assertions'] += 1
            continue
        found = observations[-1]
        field=found[1]['hold']['detail']['field']
        if found[1]['hold']['detail']['result']=='mismatch':
            mismatched.add(key);fields[field]['mismatch']+=1
        else:
            matched.add(key);fields[field]['match']+=1
        persist(db,row,found,now)
    disputed = db.execute("""SELECT h.key,h.state,h.observation FROM holds h JOIN review_findings f USING(key)
        WHERE (h.source,h.edition,h.section)=(?,?,?) AND h.state IN ('open','review_pending')""",scope(row)).fetchall()
    for hold in disputed:
        if hold['key'] in mismatched:
            continue
        document = json.loads(hold['observation'])
        detail = document['hold']['detail']
        placement = document['itemKey'],detail['identity']
        field = detail['field']
        doubt = None
        if type(placement[1]) is int:
            doubt = doubts.get((*placement,field)) or doubts.get((*placement,field.split(':')[0]))
        readback = document.get('currentReview',{})
        if hold['state']=='review_pending' and (not doubt or (readback.get('reason'),readback.get('evidence'))==(
                doubt['reason'],doubt['evidence'])):
            continue
        document['currentReview'] = {'inventoryId':row['inventory'],'captureSnapshot':row['capture_snapshot'],
                                     'outputSnapshot':row['output_snapshot'],
                                     'reason':doubt['reason'] if doubt else 'no_current_positive_comparison'}
        if doubt:
            document['currentReview']['evidence'] = doubt['evidence']
        db.execute("UPDATE holds SET state='review_pending',observation=? WHERE key=?",(packed(document),hold['key']))
        db.execute("INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,'disputed',?)",
                   (hold['key'],now,packed(document)))
    for (field,reason),count in unverified.items():fields[field]['unscored']+=count
    comparisons=[{'field':field,'deterministicMatches':counts['match'],'deterministicMismatches':counts['mismatch'],
                  'unscored':counts['unscored']} for field,counts in sorted(fields.items())]
    summary = {'capturedItems':len(items),'observedEntries':len(docs),'confirmedMismatches':len(mismatched),
               'fieldComparisons':comparisons,
               'unverifiedComparisons':sum(unverified.values()),'unverified':[
                   {'field':field,'reason':reason,'count':count} for (field,reason),count in sorted(unverified.items())],
               'confirmedMatches':len(matched),'state':'reviewed_comparisons' if findings else 'awaiting_comparable_evidence'}
    db.execute("""INSERT INTO review_plans VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(source,edition,section) DO UPDATE SET inventory=excluded.inventory,capture_snapshot=excluded.capture_snapshot,
        output_snapshot=excluded.output_snapshot,policy=excluded.policy,proposal_rowid=excluded.proposal_rowid,summary=excluded.summary""",
        (*scope(row),row['inventory'],row['capture_snapshot'],row['output_snapshot'],POLICY,row['proposal_rowid'],packed(summary)))


def step(db,now):
    row = db.execute("""WITH ready AS (
        SELECT s.source,s.edition,s.section,s.inventory,i.original_sha,i.stage,i.total,i.snapshot AS output_snapshot,
            c.complete_snapshot AS capture_snapshot,coalesce((SELECT max(r.rowid)
              FROM proposal_targets t JOIN proposal_results r ON r.target_key=t.key
              WHERE (t.source,t.edition,t.section)=(s.source,s.edition,s.section)
                AND json_extract(r.record,'$.status')='literal_supported'
                AND json_extract(r.record,'$.case.field') IN ('pdfName','pdfGrade','pdfDescription')),0) AS proposal_rowid
        FROM sections s JOIN capture_scans c USING(source,edition,section)
        JOIN review_item_scans i USING(source,edition,section)
        WHERE s.status='active' AND c.inventory=s.inventory AND i.inventory=s.inventory AND c.complete_snapshot IS NOT NULL
            AND s.cursor=0 AND c.cursor=0 AND s.error IS NULL AND c.error IS NULL)
        SELECT ready.* FROM ready LEFT JOIN review_plans p USING(source,edition,section)
        WHERE (ready.inventory,ready.capture_snapshot,ready.output_snapshot,ready.proposal_rowid,?) IS NOT
            (p.inventory,p.capture_snapshot,p.output_snapshot,p.proposal_rowid,p.policy)
            OR json_type(p.summary,'$.fieldComparisons') IS NULL
        ORDER BY ready.source,ready.edition,ready.section LIMIT 1""",(POLICY,)).fetchone()
    if row:
        assess(db,row,now)


def alarm(db,now,overdue):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='review_findings'").fetchone():
        return {'unresolved':0,'overdue':0,'disputed':0}
    return dict(db.execute("""SELECT count(*) FILTER(WHERE h.state IN ('open','review_pending')) AS unresolved,
          count(*) FILTER (WHERE h.state IN ('open','review_pending') AND h.first_seen<=?) AS overdue,
          count(*) FILTER (WHERE h.state='review_pending') AS disputed
          FROM review_findings f JOIN holds h USING(key)""",(now-overdue,)).fetchone())


def current_evidence(db,row,data):
    state = db.execute("""SELECT s.inventory,i.snapshot,c.complete_snapshot FROM sections s
        JOIN review_item_scans i USING(source,edition,section) JOIN capture_scans c USING(source,edition,section)
        WHERE (s.source,s.edition,s.section)=(?,?,?) AND s.status='active' AND s.cursor=0 AND c.cursor=0
        AND i.inventory=s.inventory AND c.inventory=s.inventory AND s.error IS NULL AND c.error IS NULL""",scope(row)).fetchone()
    return bool(state and tuple(state)==(data['inventoryId'],data['hold']['detail']['outputSnapshot'],row['seen_snapshot']))


def export(db,after,limit):
    exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='review_findings'").fetchone()
    if not exists:
        return {'contract':CONTRACT,'events':[],'nextAfter':after}
    rows = db.execute("""SELECT e.id,e.at,e.disposition,e.observation,h.key,h.source,h.edition,h.section,
        h.first_seen,h.state,f.last_observed FROM history e JOIN review_findings f ON f.key=e.hold_key
        JOIN holds h ON h.key=f.key WHERE e.id>? ORDER BY e.id LIMIT ?""",(after,limit)).fetchall()
    summary = dict(db.execute("""SELECT count(*) AS knownSections,count(p.summary) AS sectionsWithComparisons,
        coalesce(sum(json_extract(p.summary,'$.confirmedMatches')),0) AS confirmedMatches,
        coalesce(sum(json_extract(p.summary,'$.confirmedMismatches')),0) AS confirmedMismatches,
        coalesce(sum(json_extract(p.summary,'$.unverifiedComparisons')),0) AS unverifiedComparisons
        FROM sections s LEFT JOIN capture_scans c USING(source,edition,section)
        LEFT JOIN review_item_scans i USING(source,edition,section)
        LEFT JOIN review_plans p ON (p.source,p.edition,p.section,p.inventory)=(s.source,s.edition,s.section,s.inventory)
            AND c.inventory=s.inventory AND i.inventory=s.inventory AND c.complete_snapshot=p.capture_snapshot
            AND i.snapshot=p.output_snapshot AND s.cursor=0 AND c.cursor=0 AND s.error IS NULL AND c.error IS NULL
        WHERE s.status='active'""").fetchone())
    return {'contract':CONTRACT,'nextAfter':rows[-1]['id'] if rows else after,
            'coverage':summary,
            'events':[{'findingKey':r['key'],'at':r['at'],'event':r['disposition'],'currentState':r['state'],
                       'sourceId':r['source'],'editionId':r['edition'],'section':r['section'],'firstSeen':r['first_seen'],
                       'lastObserved':r['last_observed'],'observation':json.loads(r['observation'])} for r in rows]}

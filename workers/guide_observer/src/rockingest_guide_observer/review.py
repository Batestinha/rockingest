"""Compare independent source witnesses with the current scoped output."""
from collections import Counter, defaultdict
import json
import re

from . import proposal_protocol as protocol
from .__main__ import packed, scope

KIND = 'independentReview'
CODE = 'independent_review_mismatch'
CONTRACT = 'rockingest.guide-sector-findings.v1'
POLICY = 'sector-output-comparison-v3'
GRADE = re.compile(r'(?:[3-9][abc][+-]?|[IVX]+[+-]?)', re.I)
PLACEHOLDER = re.compile(r'(?:[-–—?]+|unknown|unnamed|sem nome|x{2,})', re.I)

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


def current(target,field,expected):
    """Only fields advertised by the current record projection can be compared."""
    data = target.get('reviewOutput') or {}
    if not data or not protocol.checksum(data.get('payloadSha256')):
        return None
    witness = {k:data[k] for k in ('recordId','revision','revisionId','payloadSha256') if k in data}
    if field in ('style','type') and isinstance(data.get('classifications'),list):
        actual = [v['text'] for v in data['classifications'] if v.get('kind')==field.upper()]
        agrees = any(clean(value)==clean(expected) for value in actual)
    elif field=='grade' and 'grade' in data:
        actual = [data[k] for k in ('grade','sourceGrade') if data.get(k)]
        if not actual and data.get('gradeDisputed'):
            return None
        agrees = any(clean(value)==clean(expected) for value in actual)
    elif field=='pitchCount' and 'pitchCount' in data:
        actual = data['pitchCount']
        agrees = actual==expected
    elif field.startswith('pitchGrade:') and isinstance(data.get('pitches'),list):
        ordinal = int(field.split(':')[1])
        if ordinal>len(data['pitches']):
            return None
        pitch = data['pitches'][ordinal-1]
        if 'grade' not in pitch:
            return None
        actual = [pitch[k] for k in ('grade','sourceGrade') if pitch.get(k)]
        witness['pitch'] = {k:pitch[k] for k in ('recordId','revision','revisionId','payloadSha256') if k in pitch}
        agrees = any(clean(value)==clean(expected) for value in actual)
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
               additional_evidence=()):
    if not witness or item.get('editionSha256')!=row['original_sha'] or (
            target is not None and target.get('editionSha256')!=row['original_sha']):
        return None
    if absent:
        compared = ({'value':False,'reviewedOutputSnapshot':row['output_snapshot'],
                     'sectorInventoryStage':row['stage'],'entriesScanned':row['total']},False)
    elif target:
        compared = current(target,field,source_value)
    else:
        compared = None
    if compared is None:
        return None
    assertion,agrees = compared
    locator = item.get('locator') or {}
    key = protocol.digest([CONTRACT,*scope(row),row['original_sha'],item['key'],field,placement])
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
    by_column={r.get('column'):r for r in item.get('accounting',[]) if r.get('column') is not None}
    by_label={c['label']:c['text'] for c in row_cells if counts[c['label']]==1 and c.get('status')=='captured'}
    for cell in row_cells:
        label,value,column = (cell[k] for k in ('label','text','column'))
        if label=='#':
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
            yield {'field':field,'reason':source_reason or 'reported_current_field_hold'}
            continue
        if field in parked:
            yield {'field':field,'reason':'reported_current_field_hold'}
            continue
        if field not in ('name','style','type','grade'):
            yield {'field':field,'reason':'output_comparison_unsupported'}
            continue
        if label!='Grade':
            expected = [(field,value)]
        else:
            parts = [part.strip() for part in re.split('[,;]',value)]
            multipitch = clean(by_label.get('Type'))=='multipitch'
            if multipitch and 2<=len(parts)<=12 and all(GRADE.fullmatch(p) for p in parts):
                expected = [('pitchCount',len(parts)),*((f'pitchGrade:{i}',grade) for i,grade in enumerate(parts,1))]
            elif not multipitch and GRADE.fullmatch(value):
                expected = [('grade',value)]
            else:
                yield {'field':'grade','reason':'printed_grade_comparison_unsupported'}
                continue
        for field,source_value in expected:
            if not valid_row or not target:
                yield {'field':field,'reason':binding if isinstance(binding,str) else 'captured_row_unverified'}
                continue
            checks=('exact_archived_cell',binding,'acknowledged_output',{'column':column,'label':label,'quote':value})
            if field.startswith('pitch'):
                checks = (*checks,'explicit_multipitch_ordered_grade_sequence')
            yield assessment(row,item,witness,field=field,placement=column,source_value=source_value,target=target,checks=checks) or {
                'field':field,'reason':'current_output_field_unverified'}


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


def receipt_assessments(row,receipt,items,targets,by_block,by_native):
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
    elif field=='documentaryAttribution':
        evidence = receipt['checks'].get('documentaryChecks',[])
        verified = {(r['evidenceId'],r['role']) for r in evidence if r.get('completeSourceCited')}
        exact = [r for r in confirmed if r['itemKey']==item['key'] and (r['evidenceId'],'caption') in verified]
        catalogue = [items[r['itemKey']] for r in confirmed if (r['evidenceId'],'catalogue') in verified and
                     items[r['itemKey']]['kind']=='tableRow' and clean(items[r['itemKey']].get('name'))==clean(value)]
        target,binding = documentary_binding(catalogue,by_block,by_native)
        original = item.get('originalSha256')
        preview = cite(item,'source-preview')
        witness = cite(item,'capture-block')
        if (len(exact)!=1 or not target or not preview or not witness
                or not protocol.checksum(original) or preview.get('originalSha256')!=original
                or witness['id']!=exact[0]['evidenceId']):
            return
        placement = {'slot':item['slot'],'originalSha256':original}
        appearance = {'key':protocol.digest([item['key'],placement]),**placement}
        yield assessment(row,item,witness,field='documentaryPlacement',placement=placement,source_value=original,
                         target=target,appearance=appearance,additional_evidence=(preview,),
                         checks=('verified_action_caption_and_unique_catalogue_subject','exact_archived_photo_original',binding,
                                 *[r for r in confirmed if r in exact or (r['evidenceId'],'catalogue') in verified]))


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


def gallery_assessments(row,item,items,by_block,by_native):
    proven = item.get('reviewSource')
    if not proven or proven['field']!='documentaryPlacement':
        return
    original = item.get('originalSha256')
    photo = cite(item,'source-preview')
    if not protocol.checksum(original) or not photo or photo.get('originalSha256')!=original:
        return
    checks,anchors = [],[]
    for check in proven['checks']:
        cited = items.get(check['itemKey'])
        if not cited or not (witness:=cite(cited,'capture-block')) or cited.get('editionSha256')!=row['original_sha']:
            return
        if check.get('role')=='catalogue' and cited['kind']=='tableRow':
            anchors.append(cited)
        checks.append({**check,'evidenceId':witness['id'],'locator':cited['locator']})
    target,binding = documentary_binding(anchors,by_block,by_native)
    if not target:
        yield {'field':'documentaryPlacement','reason':'catalogue_output_binding_unverified'}
        return
    placement = {'slot':item['slot'],'originalSha256':original}
    appearance = {'key':protocol.digest([item['key'],placement]),**placement}
    yield assessment(row,item,cite(item,'capture-block'),field='documentaryPlacement',placement=placement,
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

    def collect(assessments):
        for found in assessments:
            if isinstance(found,dict):
                unverified[found['field'],found['reason']] += 1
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
    for item in items.values():
        if item['kind']=='pdfPage':
            collect(pdf_assessments(row,item,targets))
        elif item['kind']=='gallery':
            collect(gallery_assessments(row,item,items,by_block,by_native))
    for saved in db.execute("""SELECT r.record FROM proposal_results r JOIN proposal_targets t ON t.key=r.target_key
        WHERE (t.source,t.edition,t.section)=(?,?,?) AND json_extract(r.record,'$.status')='literal_supported'
            AND json_extract(r.record,'$.case.field') IN ('pdfName','pdfGrade','pdfDescription','documentaryAttribution')
        ORDER BY r.rowid""",scope(row)):
        collect(receipt_assessments(row,json.loads(saved['record']),items,targets,by_block,by_native))

    matched, mismatched = set(),set()
    for key, observations in findings.items():
        values = {packed(doc['hold']['detail']['sourceAssertion']['value']) for _,doc in observations}
        if len(values)!=1:
            unverified[observations[0][1]['hold']['detail']['field'],'conflicting_source_assertions'] += 1
            continue
        found = observations[-1]
        if found[1]['hold']['detail']['result']=='mismatch':
            mismatched.add(key)
        else:
            matched.add(key)
        persist(db,row,found,now)
    disputed = db.execute("""SELECT h.key,h.observation FROM holds h JOIN review_findings f USING(key)
        WHERE (h.source,h.edition,h.section)=(?,?,?) AND h.state='open'""",scope(row)).fetchall()
    for hold in disputed:
        if hold['key'] in mismatched:
            continue
        document = json.loads(hold['observation'])
        document['currentReview'] = {'inventoryId':row['inventory'],'captureSnapshot':row['capture_snapshot'],
                                     'outputSnapshot':row['output_snapshot'],'reason':'no_current_positive_comparison'}
        db.execute("UPDATE holds SET state='review_pending',observation=? WHERE key=?",(packed(document),hold['key']))
        db.execute("INSERT INTO history(hold_key,at,disposition,observation) VALUES(?,?,'disputed',?)",
                   (hold['key'],now,packed(document)))
    summary = {'capturedItems':len(items),'observedEntries':len(docs),'confirmedMismatches':len(mismatched),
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
                AND json_extract(r.record,'$.case.field') IN ('pdfName','pdfGrade','pdfDescription','documentaryAttribution')),0) AS proposal_rowid
        FROM sections s JOIN capture_scans c USING(source,edition,section)
        JOIN review_item_scans i USING(source,edition,section)
        WHERE s.status='active' AND c.inventory=s.inventory AND i.inventory=s.inventory AND c.complete_snapshot IS NOT NULL
            AND s.cursor=0 AND c.cursor=0 AND s.error IS NULL AND c.error IS NULL)
        SELECT ready.* FROM ready LEFT JOIN review_plans p USING(source,edition,section)
        WHERE (ready.inventory,ready.capture_snapshot,ready.output_snapshot,ready.proposal_rowid,?) IS NOT
            (p.inventory,p.capture_snapshot,p.output_snapshot,p.proposal_rowid,p.policy)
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

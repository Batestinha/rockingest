"""Optional offline replay of retained publisher bytes and acknowledged owner heads."""
from collections import Counter, defaultdict
from hashlib import file_digest
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from rockingest_engine import guide_capture_accounting, guide_capture_coverage, guide_review_output
from rockingest_engine.db import digest
from rockingest_engine.fact_revisions import wire_digest
from rockingest_guide_observer import review
from test_guide_capture_accounting import fact, scoped


GUIDE = 'https://www.cabodaroca.pt/sectores/espinhaco'
EDITION = {'id':'a0a99ded-fd95-4997-97d9-8be0aeed98d5','source_id':'4f643465-c4a3-40e7-9366-c5afbcea65b8',
           'sha256':'9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b'}
FILES = {
    'archive.zip':'5bf76fa8dccfe1c2d41698938a472abe5f5f740d0f3b3225430e16cddcad6013',
    'old-ledger.json':'0379f196ad75e8436327211276cff412f2b3a31c26bdc250e7a25694624b60ee',
    'old-owner.json':'9d560f864a592a331742b569eb50dbccf1fd6567d0e571fd4eaa936767bcc0b3',
    'old-receipts.json':'87fd3ea3822415b3c34a188d123b87a22e4de9b334a35a2a21dd3a091ca26eb3',
    'new-ledger.json':'c4ac20121ddfc3383bfb9cb607739478e3d02a98115e3a5bed20e4c27fd0757e',
    'new-owner.json':'e070f9d8daea30599e4e6d31d4b4d2dc77bbdcde4d5c188206201e24df8a1dfa',
    'new-receipts.json':'d4fb4c964033574db4e25bb1bbd806cee439e883300852a1e23478d2653e6688',
    'facts.json':'10156bc6462ddac66acd17b413de4d3a5999ba5194dc9743045883fcbbc56439',
}
WHITESPACE_ROWS = {'10','14','16'}
PITCH_ROWS = {'7','11','13'}
INFORMATION_FIXTURE = 'history-equipment-receipt-projections.json'
INFORMATION_SHA = '6acfe9ebdb87be8c6da18807cfa0701daa713860a59948c5c097ed05b36f1f28'
ACCOUNTING_FIXTURE = 'equipment-facts.json'
ACCOUNTING_SHA = 'd0600a1eb258098665dedf6ca74cdc9288aea98d9ab87bf64225f6c3716685e1'


def input_json(path):
    return json.loads(path.read_bytes())


def accepted_view(directory,era):
    """Reproject retained source contributions joined to matching owner/importer receipts."""
    owner = input_json(directory/f'{era}-owner.json')
    ledger = input_json(directory/f'{era}-ledger.json')
    assert owner['sourceId']==EDITION['source_id'] and ledger['versionId']==EDITION['id']
    entries = ledger['entries']
    receipts = [row.get('receipt',row) for row in input_json(directory/f'{era}-receipts.json')]
    receipt_map = {(r['climbId'],r['revision'],r['payloadSha256']):r for r in receipts}
    heads = {head['climb_id']:head for head in owner['heads']}
    roots = {state['record']['id']:state['contributions'] for state in owner['records']}
    snapshots = {}
    for row in entries:
        record,ack = row.get('climbId'),row.get('ownerReceipt')
        if not record or not ack:
            continue
        receipt = receipt_map[record,ack['revision'],ack['payloadSha256']]
        head = heads[record]
        assert receipt['revisionId']==head['revision_id'] and receipt['operation']==head['operation']=='UPSERT'
        prefix = f"rocksuite:{EDITION['source_id']}:{record}"
        source_claim = [contribution for contribution in roots[record] if contribution['key']==prefix and not contribution['withdrawn']]
        if len(source_claim)!=1 or int(source_claim[0]['revision'])>receipt['revision']:
            continue
        snapshots[record] = {'climb_id':record,'revision':receipt['revision'],'revision_id':receipt['revisionId'],
            'payload_sha256':receipt['payloadSha256'],'root':{'fields':source_claim[0]['fields']}}
    # Reuse the normal owner projection with its database-record boundary
    # supplied by retained, acknowledged owner state. This does not emulate SQL.
    with patch.object(guide_review_output,'records',side_effect=lambda _db,_edition,ids:{
            record:snapshots[record] for record in ids if record in snapshots}):
        projected = guide_review_output.projected(None,EDITION,entries)
    documents = [{**row,'itemKey':row['climbId'],'editionSha256':EDITION['sha256'],'sourceSubjectId':row['subjectId'],
                  'reviewOutput':projected.get((row.get('climbId'),row['subjectId']))} for row in entries]
    return entries,documents


def replay(directory,era,facts,classification_witness=True):
    entries,documents = accepted_view(directory,era)
    path = str(directory/'archive.zip')
    found = guide_capture_coverage.website_capture(EDITION['id'],GUIDE,path,0,FILES['archive.zip'],(),False)
    tables = [item for item,_ in found if item['kind']=='tableRow']
    index = scoped(tables,{'entries':entries},facts)
    by_block,by_native = defaultdict(list),defaultdict(list)
    for doc in documents:
        by_block[review.block_locator(doc['source'])].append(doc)
        by_native[review.native_locator(doc['source'])].append(doc)
    scope = {'source':EDITION['source_id'],'edition':EDITION['id'],'section':GUIDE,'original_sha':EDITION['sha256'],
        'inventory':'retained-review-replay','capture_snapshot':'1'*64,'output_snapshot':'2'*64,'stage':3,'received':True}
    result = {}
    for raw,refs in found:
        if raw['kind']!='tableRow' or raw['locator']['sourceUrl']!=GUIDE:
            continue
        item = guide_capture_accounting.account(raw,index,False)
        if not classification_witness:
            item.pop('reviewClassifications',None)
        item.update(editionSha256=EDITION['sha256'],evidence=[{'id':digest([raw['key'],spec]),**spec} for spec in refs])
        attempts = review.table_assessments(scope,item,documents,by_block,by_native,True,False)
        for attempt in attempts:
            if isinstance(attempt,tuple):
                detail = attempt[1]['hold']['detail']
                if detail['field']=='style' and detail['sourceAssertion']['value']=='Adventure':
                    result[item['place'],item['number']] = detail['result']
    return result


def publisher_information_replay(directory, era, receipt_projection, tables, observed_equipment):
    entries = input_json(directory/f'{era}-ledger.json')['entries']
    owner = input_json(directory/f'{era}-owner.json')
    heads = {h['climb_id']:h for h in owner['heads']}
    by_climb = {row['climbId']:row for row in entries if row.get('ownerReceipt')}
    receipts = [row.get('receipt',row) for row in input_json(directory/f'{era}-receipts.json')]
    acks = {(r['climbId'],r['revision'],r['payloadSha256']):r for r in receipts}
    roots = {}
    for r in receipt_projection['roots']:
        if r['era']!=era:
            continue
        row = by_climb[r['climb']]
        ack = acks[r['climb'],r['rev'],r['payloadsha']]
        assert ack['operation']==heads[r['climb']]['operation']=='UPSERT'
        assert ack['revisionId']==heads[r['climb']]['revision_id']==r['rid']
        assert row['subjectId']==r['subject'] and row['ownerReceipt']=={'revision':r['rev'],'payloadSha256':r['payloadsha']}
        roots[r['climb']] = {'climb_id':r['climb'],'revision':r['rev'],'revision_id':r['rid'],'payload_sha256':r['payloadsha'],
            'root':{'evidenceIds':r['evidenceIds'],'fields':{'sources':r['sources'],
                'information':{key:r[key] for key in ('history','equipment')}}}}
    assert set(roots)==set(by_climb) and len(roots)=={'old':76,'new':88}[era]
    facts = {row['id']:row for row in receipt_projection['facts']}
    actual_rows = {row['publisher']['sourceRowId'] for row in observed_equipment.values()}
    current_source = []
    for accepted in facts.values():
        payload = accepted['payload']
        assert payload['revisionId']==accepted['id'] and wire_digest(payload)==accepted['sha256']
        assert payload['sourceSubjectId']==accepted['subjectId'] and accepted['sourceId']==EDITION['source_id']
        loc = payload['citation']['locator']
        if payload['field']=='equipment_condition' and loc['publisherRecord']['sourceRowId'] in actual_rows:
            continue
        current_source.append(fact(accepted['id'],payload['field'],payload['value'],block=loc.get('sourceBlock'),
                              subject=accepted['subjectId'],source_column=loc.get('sourceColumn'),
                              publisher=loc.get('publisherRecord'),kind=payload['subjectKind']))
    for row in observed_equipment.values():
        # The HTTP probe's native group proves this location independently of
        # the ordinary reader's local block number. Rebuild that exact index path.
        locator = {**row['sourceRow'],'block':'retained-native-row'}
        for group in row['candidatesBeforeEvaluation']:
            if group['basis']!='native_witness_current_cell_reading':
                continue
            for candidate in group['related']:
                current_source.append(fact(candidate['id'],candidate['field'],candidate['value'],block=locator,
                        subject=candidate['subject'],source_column=candidate['column'],publisher=candidate['publisher'],
                        kind=candidate['kind']))

    class ReadOnlyFacts:
        def execute(self,sql,params):
            ids,source,edition = params
            assert 'source_fact_revisions r' in sql and (source,edition)==(EDITION['source_id'],EDITION['id'])
            class Rows:
                def fetchall(self):
                    return [facts[ref] for ref in ids]
            return Rows()

    with patch.object(guide_review_output,'records',side_effect=lambda _db,_edition,ids:{v:roots[v] for v in ids if v in roots}):
        projected = guide_review_output.projected(ReadOnlyFacts(),{**EDITION,'media_type':'application/zip'},entries)
    by_native = defaultdict(list)
    for cid,row in by_climb.items():
        by_native[review.native_locator(row.get('source') or {})].append({**row,'itemKey':cid,
            'editionSha256':EDITION['sha256'],'sourceSubjectId':row['subjectId'],
            'reviewOutput':projected.get((cid,row['subjectId']))})
    index = scoped([item for item,_ in tables],{'entries':entries},current_source)
    groups = defaultdict(list)
    repeated = []
    absent_agreement = []
    for raw,refs in tables:
        item = guide_capture_accounting.account(raw,index,False)
        if raw['key'] in observed_equipment:
            proof = item['reviewPublisherInformation']
            checks = proof.get('equivalentCurrentReadings',())
            repeated.extend(checks)
            if len(checks)!=2:
                absent_agreement.append((item['number'],item['locator']['language'],proof['status'],
                                        [a['reason'] for a in item['accounting'] if a.get('label') in ('Bolt Conditions','Rebolted')]))
        item.update(editionSha256=EDITION['sha256'],evidence=[{'id':digest([raw['key'],spec]),**spec} for spec in refs])
        groups[review.identity(item)].append(item)
    assert len(repeated)==88 and all(len(cell['readingIds'])==2 for cell in repeated), (len(repeated),absent_agreement)
    scope = {'source':EDITION['source_id'],'edition':EDITION['id'],'section':GUIDE,'original_sha':EDITION['sha256'],
             'inventory':'retained-review-replay','capture_snapshot':'1'*64,'output_snapshot':'2'*64,'stage':3,'received':True}
    result,unverified = {},Counter()
    for peers in groups.values():
        for result_or_hold in review.publisher_information_assessments(scope,peers,by_native):
            if isinstance(result_or_hold,dict):
                unverified[result_or_hold['field'],result_or_hold['reason']] += 1
                continue
            _,doc = result_or_hold
            detail = doc['hold']['detail']
            result[doc['place'],doc['number'],detail['field']] = detail
    return result,unverified


@unittest.skipUnless(os.environ.get('ROCKINGEST_ACKNOWLEDGED_REPLAY_DIR'),'requires retained public-source and owner snapshots')
class AcknowledgedReplay(unittest.TestCase):
    def test_publisher_read_through_acknowledged_historical_and_corrected_owner_heads(self):
        directory = Path(os.environ['ROCKINGEST_ACKNOWLEDGED_REPLAY_DIR'])
        for name,expected in FILES.items():
            with (directory/name).open('rb') as fixture:
                self.assertEqual(file_digest(fixture,'sha256').hexdigest(),expected,name)
        evidence = input_json(directory/'facts.json')
        self.assertEqual((evidence['archive'],evidence['version']),(EDITION['sha256'],EDITION['id']))
        facts = [{**fact,'photo':None,'parent':fact['parent'] if fact['bound_subject']==fact['subject'] else None}
                 for fact in evidence['sourceRowRecords']['facts']]
        previous = replay(directory,'old',facts,classification_witness=False)
        historical,current = (replay(directory,era,facts) for era in ('old','new'))
        self.assertEqual(len(previous),11)
        self.assertEqual(set(previous.values()),{'mismatch'})
        self.assertEqual(len(historical),17)
        self.assertEqual(set(historical.values()),{'mismatch'})
        self.assertEqual(len(current),20)
        self.assertEqual(set(current.values()),{'match'})
        self.assertLessEqual(historical.keys(),current.keys())
        self.assertEqual(current.keys()-historical.keys(),{('Espinhaço',number) for number in ('5','12','20')})
        self.assertEqual(historical.keys()-previous.keys(),{('Espinhaço',number) for number in WHITESPACE_ROWS | PITCH_ROWS})
        for number in WHITESPACE_ROWS | PITCH_ROWS:
            self.assertEqual((historical['Espinhaço',number],current['Espinhaço',number]),('mismatch','match'))

    def test_publisher_history_and_equipment_on_genuine_receipt_epochs(self):
        directory = Path(os.environ['ROCKINGEST_ACKNOWLEDGED_REPLAY_DIR'])
        exported = directory/INFORMATION_FIXTURE
        inspected = directory/ACCOUNTING_FIXTURE
        if not exported.is_file() or not inspected.is_file():
            self.skipTest('requires exact receipt-bound revisions and ordinary source accounting')
        for name,expected in {**FILES,INFORMATION_FIXTURE:INFORMATION_SHA,ACCOUNTING_FIXTURE:ACCOUNTING_SHA}.items():
            with (directory/name).open('rb') as fixture:
                self.assertEqual(file_digest(fixture,'sha256').hexdigest(),expected,name)
        evidence = input_json(exported)
        self.assertEqual((evidence['sourceArchive'],evidence['sourceId'],evidence['edition']),
                         (EDITION['sha256'],EDITION['source_id'],EDITION['id']))
        self.assertEqual((len(evidence['facts']),evidence['missingFromSelectedFactFields']),(294,[]))
        found = guide_capture_coverage.website_capture(EDITION['id'],GUIDE,str(directory/'archive.zip'),
                                                        0,FILES['archive.zip'],(),False)
        tables = [(item,refs) for item,refs in found if item['kind']=='tableRow']
        self.assertEqual(Counter(item['locator']['language'] for item,_ in tables),{'pt':101,'en':101})
        observed = input_json(inspected)
        self.assertEqual((observed['sourceSha256'],observed['sourceId'],observed['edition']),
                         (EDITION['sha256'],EDITION['source_id'],EDITION['id']))
        latest = observed['rows']
        self.assertEqual(len(latest),44)
        self.assertLessEqual(latest.keys(),{item['key'] for item,_ in tables})
        self.assertTrue(all(not row['parkedFields'] and len(row['accounting'])==2 and all(
            c['reason']=='conflicting_current_cell_reading' for c in row['accounting']) for row in latest.values()))
        historical,old_unknown = publisher_information_replay(directory,'old',evidence,tables,latest)
        corrected,new_unknown = publisher_information_replay(directory,'new',evidence,tables,latest)
        missing = {key for key,detail in historical.items() if detail['result']=='mismatch'}
        self.assertEqual(missing,{('Moedinhas',number,column) for number in ('1','4','9','14','15','16','17','18','19')
                                  for column in ('Bolt Conditions','Rebolted')})
        self.assertEqual(len(historical)-len(missing),210)
        self.assertEqual(Counter(key[2] for key,detail in corrected.items() if detail['result']=='match'),
                         {'Opened by':64,'Date':43,'Bolt Conditions':72,'Rebolted':83})
        self.assertEqual(len(corrected),262)
        self.assertTrue(all(corrected[key]['result']=='match' for key in missing))
        self.assertTrue(all(len([check for check in historical[key]['checks'] if isinstance(check,dict) and
            check.get('check')=='equivalent_current_publisher_cell_readings'])==2 for key in missing))
        self.assertEqual((old_unknown.total(),new_unknown.total()),(176,142))
        raspador = corrected['Sector Baieta','2','Opened by']
        self.assertEqual(raspador['currentAssertion']['value'],['Fernando Pereira, Nuno Pinheiro'])
        self.assertTrue(raspador['currentAssertion']['sourceOwnedClaims'][0]['citations'][0]['factRevisionId'])

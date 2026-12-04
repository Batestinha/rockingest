"""Optional offline replay of retained publisher bytes and acknowledged owner heads."""
from collections import defaultdict
from hashlib import file_digest
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from rockingest_engine import guide_capture_accounting, guide_capture_coverage, guide_review_output
from rockingest_engine.db import digest
from rockingest_guide_observer import review
from test_guide_capture_accounting import scoped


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

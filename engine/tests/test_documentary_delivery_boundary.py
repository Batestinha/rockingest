"""Replay the eight retained action-photo failures through the normal delivery compiler."""
from copy import deepcopy
import gzip
import json
import os
from pathlib import Path
import subprocess
import unittest
from uuid import uuid4

from rockingest_engine import climb_assets

BUNDLE = os.environ.get('ROCKINGEST_DOCUMENTARY_ASSEMBLER')
AUDIT = os.environ.get('ROCKINGEST_DOCUMENTARY_AUDIT')
BASE = os.environ.get('ROCKINGEST_DOCUMENTARY_EXPECT_BASE') == '1'
REFERENCE = Path(__file__).resolve().parents[2] / 'scripts/qualification/gold/cabo-espinhaco-documentary-gallery-v1.json'


def command(operation, value):
    return subprocess.run(['node',BUNDLE],input=json.dumps({'operation':operation,'input':value}),text=True,
                          capture_output=True,timeout=10)


@unittest.skipUnless(BUNDLE and AUDIT,'requires normal assembler and retained action-photo evidence')
class RetainedDocumentaryDelivery(unittest.TestCase):
    def test_exact_captured_photos_use_same_records_and_preserve_geometries(self):
        path = Path(AUDIT)
        with gzip.open(path / 'failed-documentary-assemblies.json.gz','rt') as original:
            candidates = json.load(original)
        evidence = json.loads((path / 'action-photo-delivery-chain.json').read_bytes())
        snapshot = json.loads((path / 'after-owner.json').read_bytes())
        reference = {p['slot']:p for p in json.loads(REFERENCE.read_bytes())['photos']}
        old = {row['climb_id']:row['payload'] for row in candidates['previousAccepted']}
        plans = {row['climb_id']:row['candidate'] for row in candidates['candidates']}
        facts = {(r['sourceSubjectId'],r['value']['assetId']):r for r in evidence['approved']}
        count = 0
        for row in evidence['rows']:
            cid = row['climbId']
            packet = deepcopy(old[cid])
            head = next(h for h in snapshot['heads'] if h['climb_id']==cid)
            self.assertEqual((int(head['revision']),head['revision_id']),(packet['revision'],packet['revisionId']))
            packet.update(revision=packet['revision']+1, previousRevisionId=packet['revisionId'],
                          revisionId=str(uuid4()), idempotencyKey=str(uuid4()))
            before = next(record for record in packet['records'] if record['id']==cid)
            before['revision'] += 1
            candidate = next(record for record in plans[cid]['records'] if record['id']==cid)
            self.assertEqual(candidate['fields']['climb']['drawings'],before['fields']['climb']['drawings'])
            exempt = {photo['id']:photo for photo in candidate['fields']['media'] if photo['id'] in row['expected']}
            self.assertEqual(set(exempt),set(row['expected']))
            results = {}
            for asset,slot in row['expected'].items():
                photo = deepcopy(exempt[asset])
                fact = facts[row['subjectId'],asset]
                original = reference[slot]
                self.assertIn(fact['revisionId'],candidate['evidenceIds'])
                self.assertEqual(photo['sha256'],fact['value']['assetSha256'])
                self.assertEqual(photo['attribution'],original['captions']['pt']['caption'])
                if not BASE:
                    cite = {**fact['citation'],'sourceText':photo['attribution'],'locator':{'documentaryPhoto':{
                        'originalSha256':original['sha256'],'assetSha256':photo['sha256'],'sourceUrl':original['url']}}}
                    photo['documentaryPhoto'] = climb_assets.documentary_reference(fact,cite,packet['sourceId'])
                    self.assertIsNotNone(photo['documentaryPhoto'])
                before['evidenceIds'] = sorted(set(before['evidenceIds'])|{fact['revisionId']})
                before['fields']['media'].append(photo)
                results[asset] = photo
            for operation,value in (('validate',packet),('validateGraph',{'payload':packet,'snapshot':snapshot})):
                with self.subTest(climb=row['number'],operation=operation):
                    response = command(operation,value)
                    if BASE:
                        self.assertNotEqual(response.returncode,0)
                        self.assertIn('topo_preparation_required',response.stderr)
                    else:
                        self.assertEqual(response.returncode,0,response.stderr)
                        returned = next(r for r in json.loads(response.stdout)['records'] if r['id']==cid)['fields']
                        self.assertEqual({m['id']:m for m in returned['media'] if m.get('documentaryPhoto')},results)
                        self.assertEqual(returned['climb']['drawings'],candidate['fields']['climb']['drawings'])
            count += len(results)
        self.assertEqual((len(plans),count),(8,12))

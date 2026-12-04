"""Exact retained website, Catalog and native objects for the numbered observer boundary."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2

import unattended_website_appearances as verifier
from fetch_native_evidence import validate_rows


AUDIT = os.environ.get('ROCKINGEST_NUMBERED_WEBSITE_AUDIT')
REFERENCE = os.environ.get('ROCKINGEST_NUMBERED_WEBSITE_REFERENCE')
MEDIA = os.environ.get('ROCKINGEST_NUMBERED_WEBSITE_MEDIA')


def read(path):
    return json.loads(path.read_bytes())


@unittest.skipUnless(AUDIT and REFERENCE and MEDIA,'requires retained owner, Catalog, source and native inputs')
class RetainedCatalogFrames(unittest.TestCase):
    def test_exact_frozen_projections_and_all_retained_current_cuts(self):
        cv2.setNumThreads(1)
        audit, ref, files = Path(AUDIT),Path(REFERENCE),Path(MEDIA)
        snapshot = read(audit/'after-owner.json')
        pointer = read(ref/'config.json')
        _, references = verifier.frozen_reference(ref/'website.json',pointer['referenceSha256'])
        preparations = {(r['place'],r['number']):r for r in read(audit/'numbered-verification-predicates.json')}
        frames = {p['slot']:p for p in read(audit/'catalog-photo-projections.json')}
        receipts = {r['payloadSha256']:r for r in read(audit/'owner-accepted.json')}
        rows = {(r['place'],r['number']):r for r in read(audit/'after-ledger.json')['entries']}
        tapes = [json.loads(line) for line in (files/'native-recordings.jsonl').read_text().splitlines()]

        def raw(peer,item):
            body = (files/(item['sha256']+('.jpg' if peer=='catalog' else '.png'))).read_bytes()
            self.assertEqual((sha256(body).hexdigest(),len(body)),(item['sha256'],item['byteSize']))
            return body

        self.assertEqual(len(references),17)
        if os.environ.get('ROCKINGEST_NUMBERED_WEBSITE_EXPECT_BASE')=='1':
            with self.assertRaisesRegex(ValueError,'conflicting copies of a media record'):
                verifier.owner_index(snapshot)
            return
        index = verifier.owner_index(snapshot)
        proof_keys = set()
        verifier.projected_frame.cache_clear()
        for key,reference in references.items():
            row,measurement = rows[key[:2]],preparations[key[:2]]
            view = verifier.source_view(row,reference)
            photo = frames[view['slot']]
            originals = index.records[row['climbId']]['media']
            clean, = [m for m in originals if m.get('assetId')==view['cleanPhoto']['assetId']]
            original, = [m for m in originals if m['sha256']==photo['projectedSha256'] and
                         (m.get('imageView') or {}).get('role')=='ORIGINAL']
            self.assertEqual(measurement['rejectedBy'],['originalSha256'])
            self.assertEqual((measurement['expected']['originalSha256'],measurement['actual']['originalSha256']),
                             (photo['registeredFrame'],original['sha256']))
            self.assertEqual(measurement['currentDigest'],clean['preparation']['lineMatchingSha256'])
            producer = {'receipt':receipts[row['ownerReceipt']['payloadSha256']],
                        'preparation':clean['preparation'],'size':(photo['width'],photo['height']),
                        'frame':{'assetId':original['assetId'],'projectedSha256':original['sha256'],
                                 'projectedBytes':original['byteSize'],'registeredSha256':photo['registeredFrame']}}
            # For this retained media-layer regression the independently authenticated
            # native exports identify exactly one historical cut per target. The owner
            # public policy itself is exercised by the service's graph tests.
            expected, = [t for t in tapes if (t['climb'],t['background'])==(row['climbId'],clean['sha256'])]
            item, = [item for _,item in index.publications[row['climbId'],clean['sha256']]
                     if (item['versionId'],item['sha256'])==(expected['revision'],expected['png'])]
            route, = [r for r in item['publication']['routes'] if r['climbId']==row['climbId']]
            public = {'target':verifier.public_target((row,view,producer)),'status':'ready',
                      'cut':dict(zip(('mediaId','assetId','revisionId','pngSha256'),verifier.snapshot_cut_identity(item)),
                                 byteSize=item['byteSize'],route=route)}
            selected = verifier.receiver_cut(index,row,view,producer,public)
            cut = selected[0]['cut']
            matching = [t for t in tapes if all(t[k]==v for k,v in cut.items())]
            tape, = validate_rows({'schemaVersion':1,'recordings':matching},[cut])
            proof_keys.add((tape['climb'],tape['revision']))
            outcome = verifier.compare_appearance(reference,selected,producer,raw,tape,
                                                  SimpleNamespace(rockdev=None,rockdev_token=None))
            self.assertTrue(outcome['passed'],(key,outcome.get('issue')))
        self.assertEqual(len(proof_keys),17)
        self.assertEqual(verifier.projected_frame.cache_info().misses,4)
        bad = deepcopy(producer)
        bad['frame']['projectedSha256'] = 'f'*64
        with self.assertRaisesRegex(verifier.EvidenceConflict,'do_not_reproduce'):
            verifier.prove_projection(reference,bad)

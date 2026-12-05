"""Private checker controls. Actual snapshots optional and never actor input."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import gzip
import json
import os
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import semantic_checks as s

ROOT=Path(__file__).resolve().parents[1]
ACTUAL=os.environ.get('ROCKINGEST_BENCHMARK_ACTUAL_ROOT')


class LocalControls(unittest.TestCase):
    def test_public_named_route_label_negative(self):
        frame={'originalPhotoSha256':'a'*64,'projectedPhotoSha256':'b'*64}
        expected={'name':'Named','printedNumber':'1','registeredFrames':[frame]}
        payload={'sourceDocumentId':'edition','sourceSha256':'c'*64}
        root={'evidenceIds':['ev'],'fields':{'kind':'ROUTE','name':'Named','climb':{'processing':[
            {'element':'line','status':'PENDING','source':{**frame,**payload,'evidenceIds':['ev']}}]}}}
        r=s.Result()
        self.assertTrue(s.source_number_wire(root,expected,payload,r,approved={'ev'}))
        bad=deepcopy(root)
        bad['fields']['printedLabel']='1'
        bad['fields']['climb']['processing'][0]['source']['projectedPhotoSha256']='d'*64
        r=s.Result()
        self.assertFalse(s.source_number_wire(bad,expected,payload,r,approved={'ev'}))
        self.assertEqual({x['code'] for x in r.failures},
                         {'named_route_public_label_changed','pending_photo_pair_scope_differs'})

    def test_grade_other_field_stays_exact(self):
        old={'fields':{'grade':{'system':'UNSPECIFIED','value':'6a'},'name':'Original'}}
        new={'fields':{'grade':{'system':'FRENCH','value':'6a'},'name':'Original'}}
        frozen={'place':'A','number':'1','system':'FRENCH','grade':'6a'}
        self.assertTrue(s.grade_wire(new,frozen,s.Result(),baseline=old))
        new['fields']['name']='Changed'
        self.assertFalse(s.grade_wire(new,frozen,s.Result(),baseline=old))


@unittest.skipUnless(ACTUAL,'actual checker-only artifacts not provisioned')
class RealControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c=Path(ACTUAL)
        cls.roster={}
        for sub in ('internal-engineer-benchmark-20261205','engineering-benchmark-three-source'):
            cls.roster.update(json.loads((cls.c/sub/'retained-locations.json').read_bytes()))

    def read(self,relative):
        p=self.c/relative
        return json.loads(gzip.decompress(p.read_bytes()) if p.suffix=='.gz' else p.read_bytes())

    def reference(self,case,role):
        checks=json.loads((ROOT/'checks'/f'{case}.json').read_bytes())
        pin=next(x['sha256'] for x in checks['expectedEvidence'] if x['role']==role)
        raw=Path(self.roster[pin]['path']).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),pin)
        return json.loads(raw)

    @staticmethod
    def wire_root(wire):
        payload=wire['payload']
        return next(r for r in payload['records'] if r['id']==payload['climbId'])

    def test_five_real_pending_named_routes(self):
        ref=self.reference('source-number','independent_real_receipts_and_controls')
        wires={w['climb_id']:w for w in self.read('W-line-only-stage3-v3/parent-actual-latest-98-delivered-wire-pairs.json.gz')}
        for expected in ref['firstReceipts']:
            wire=wires[expected['climbId']]
            self.assertEqual(s.digest(wire['payload']),wire['payload_sha256'])
            root=self.wire_root(wire)
            report=s.Result()
            self.assertTrue(s.source_number_wire(root,expected,wire['payload'],report),report.failures)
            wrong=deepcopy(root);wrong['fields']['printedLabel']=str(expected['printedNumber'])
            report=s.Result()
            self.assertFalse(s.source_number_wire(wrong,expected,wire['payload'],report))
            self.assertIn('named_route_public_label_changed',{x['code'] for x in report.failures})

    def test_real_33_grades_do_not_mask_collateral_location_evidence(self):
        ref=self.reference('grade-systems','independent_34_approved_grade_system_targets_and_unchanged_rows')
        old={w['climb_id']:w for w in self.read('W-line-only-stage3-v3/parent-actual-latest-98-delivered-wire-pairs.json.gz')}
        new={w['climb_id']:w for w in self.read('reader-first-2.15.1-W-location-evidence-retry-v1/W39-current-post-v1-wires.json')}
        hits=unchanged=0
        for row in ref['selected']:
            # Derive true root via actual receipt-bound revision payload and source alias.
            alias='climbing_ingest:'+ref['sourceId']+':'+row['subjectId']
            prior=next((w for w in old.values() if alias in self.wire_root(w)['aliases']),None)
            self.assertIsNotNone(prior)
            wire=new.get(prior['climb_id'])
            if not wire:continue
            self.assertEqual(s.digest(wire['payload']),wire['payload_sha256'])
            current=self.wire_root(wire)
            hits+=s.grade_wire(current,row,s.Result())
            unchanged+=s.grade_wire(current,row,s.Result(),baseline=self.wire_root(prior))
        self.assertEqual(hits,33)
        self.assertEqual(unchanged,0)

    def test_real_historical_sheet_old_native_and_external_partial(self):
        ref=self.reference('historical-sheet','independent_pixel_regions_and_expected_appearances')
        image=(self.c/'ravina-g2-anonymous-face-native.eufjDJKw/original-checker/slot-3-04fc98acc252.jpg').read_bytes()
        self.assertTrue(s.verify_historical_pixels(image,ref))
        expected=[('ravina-printed-photo-numerals-evidence.DjI3sbyJ/baseline.json',2),
                  ('ravina-printed-photo-numerals-evidence.DjI3sbyJ/candidate.json',7),
                  ('internal-engineer-benchmark-20261205/historical-sheet-v3-optical-projection/baseline.json',2),
                  ('internal-engineer-benchmark-20261205/historical-sheet-v3-optical-projection/candidate.json',2)]
        for path,count in expected:
            projection=self.read(path)
            result=s.historical_pairs(projection,ref)
            self.assertEqual(result['matched'],count,path)
            self.assertEqual(result['expected'],23,path)
            self.assertEqual(result['extras'],[],path)

    def test_actual_legend_mark_and_both_public_apps(self):
        ref=self.reference('legend-cliff','independent_source_heading_and_numbered_key_reference')
        target=next(p for p in ref['positiveBinds'] if p['number']==13)
        saved=self.read('parent-reader-first-acceptance-20261205/g2-sourcewide-2765247b/all16-after.json')
        row=next(r for r in saved['producer']['entries'] if str(r['number'])=='13')
        payload=next(w['payload'] for w in saved['producer']['outbox'] if w['climb_id']==row['climbId'])
        side={'sourceId':payload['sourceId'],'editionId':payload['sourceDocumentId'],
              'originalSha256':payload['sourceSha256'],'owner':saved['owner']['body'],
              'receipts':saved['receiptReads'],'wires':saved['producer']['outbox']}
        report=s.Result()
        self.assertTrue(s.legend_association(row,target,ref,side,report),report.failures)
        w=s.exact_wire(side,row,report)
        self.assertIsNotNone(w,report.failures+report.missing)
        self.assertTrue(s.owner_parent(w,row,target,side,report,True),report.failures)
        public=self.read('ravina-rules9-g2-public-readback-v4/real-evidence/all-http-raw.json')
        s.public_mark(public,row['climbId'],side['sourceId'],w[2]['revision'],report)
        self.assertEqual(report.decision(),'passed',report.failures+report.missing)
        wrong=deepcopy(row);wrong['websiteCliffAssociation']['number']='14'
        self.assertFalse(s.legend_association(wrong,target,ref,side,s.Result()))

    def test_real_approach_projection_not_an_owner_receipt(self):
        ref=self.reference('approach-proof','independent_geometry_and_current_comparison')
        old=self.read('parent-reader-first-acceptance-20261205/esp-private-mixed-cut-20261205/rejected-sealed-payload.json.gz')
        current=deepcopy(old)
        for segment in ref['segments']:
            target=next(r for r in current['records'] if r['id']==segment['id'])
            target['fields']['traceComparisons']=[deepcopy(segment['currentComparison'])]
        report=s.Result()
        self.assertEqual(s.approach_projection(old,current,ref,report),10,report.failures)
        target=next(r for r in current['records'] if r['id'] in {x['id'] for x in ref['segments']} and any(x.get('gaps') for x in r['fields'].get('traceComparisons',[])))
        target['fields']['traceComparisons'][0]['gaps']=[]
        report=s.Result()
        self.assertLess(s.approach_projection(old,current,ref,report),10)

    def test_three_actual_catalog_frame_byte_recipe(self):
        from PIL import Image
        ref=self.reference('catalog-photo','independent_full_frame_source_and_owner_media_checks')
        with ZipFile(self.c/'parent-decimal-traverse.rv9FI413/three-boulder-views.zip') as archive:
            for photo in ref['photos']:
                raw=archive.read('sha256/'+photo['raw'])
                staged=archive.read('sha256/'+photo['archiveRegistration'])
                with Image.open(BytesIO(staged)) as image:
                    out=BytesIO();image.convert('RGB').save(out,'JPEG',quality=92)
                served=out.getvalue()
                receipt={'contract':'rocksuite.photo-asset.receipt.v1','schemaVersion':1,
                         'assetId':photo['catalogAssetId'],'sha256':sha256(served).hexdigest(),
                         'width':photo['dimensions'][0],'height':photo['dimensions'][1],
                         'mimeType':'image/jpeg','byteSize':len(served)}
                receipt['receiptSha256']=s.digest(receipt)
                self.assertTrue(s.catalog_frame(raw,staged,served,receipt,photo,s.Result()))
                self.assertFalse(s.catalog_frame(raw,staged,served+b'wrong',receipt,photo,s.Result()))


if __name__=='__main__':
    unittest.main()

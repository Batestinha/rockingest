"""Local source observations for pending scope; never a complete line or owner test."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image,ImageDraw
from website_pending_appearance import attached_ink,observations
from website_entry_inventory import record_traces
from read_website_photos import photo_holds
from website_gallery_cache import pending_panorama_observations
from rockingest_engine.reader_delivery import pending_gallery_views,reopen_presence
from rockingest_engine.guide_observer import section_issues,entry_item


def mark(label,x,y,r=14):
    return dict(label=label,x=x,y=y,radiusPixels=r,colour='green',ocr=label,glyph=label,
                ocrConfidence=96,glyphScore=.94)


class PendingAppearance(unittest.TestCase):
    def test_local_ink_negative(self):
        m=mark('7',.5,.5)
        image=Image.new('RGB',(250,250),(110,100,98))
        draw=ImageDraw.Draw(image);draw.ellipse((111,111,139,139),fill=(0,205,56))
        self.assertIsNone(attached_ink(image,m))  # numeral alone
        draw.line((125,143,125,175),fill=(0,205,56),width=3)
        self.assertIsNone(attached_ink(image,m))  # disconnected same colour
        draw.line((125,135,125,145),fill=(0,205,56),width=3)
        positive=attached_ink(image,m)
        self.assertIsNotNone(positive)
        self.assertGreater(positive[0]['reachRadii'],2.25)
        image2=Image.new('RGB',(250,250),(110,100,98))
        draw=ImageDraw.Draw(image2);draw.ellipse((111,111,139,139),fill=(0,205,56))
        draw.line((125,135,125,175),fill=(230,5,12),width=3)
        self.assertIsNone(attached_ink(image2,m))  # different pigment

    def test_two_locally_read_markers_required(self):
        image=Image.new('RGB',(250,250),(110,100,98))
        d=ImageDraw.Draw(image);d.ellipse((111,111,139,139),fill=(0,205,56));d.line((125,135,125,175),fill=(0,205,56),width=3)
        r={'panorama':{},'pixels':[250,250],'originalSha256':'a'*64,
           'marks':[mark('7',.5,.5),mark('7',.25,.25)],'held':[{'label':'7','code':'disconnected_numbered_markers'}],
           'lines':[]}
        r['panorama']={'measured':True}
        digest=lambda b:sha256(b).hexdigest()
        self.assertEqual(set(observations(image,r,digest)),{'7'})
        r['marks'][1]['ocr']='8'
        self.assertEqual(observations(image,r,digest),{})
        r['marks'][1]['ocr']='7'
        r['lines']=[{'label':'7'}]
        self.assertEqual(observations(image,r,digest),{})

    @unittest.skipUnless(os.environ.get('ROCKINGEST_PENDING_PANORAMA_SOURCE') and
                         os.environ.get('ROCKINGEST_PENDING_PANORAMA_LEDGER'),'retained immutable source/readback required')
    def test_actual_source_record_trace_and_source_coverage(self):
        root=Path(os.environ['ROCKINGEST_PENDING_PANORAMA_SOURCE'])
        witness=json.loads(Path(os.environ['ROCKINGEST_PENDING_PANORAMA_LEDGER']).read_bytes())
        current=witness['ledger']; rows=[deepcopy(e) for e in current['entries'] if e['place']=='Espinhaço' and e['number'] in ('1','2','3','6')]
        self.assertEqual(len(rows),4)
        self.assertTrue(all(not e['ownerReceipt'] and e['missing']==['line'] for e in rows))
        gates,scope,plates={}, {}, {}
        for slot in (6,7):
            reading=json.loads((root/f'reading-{slot}.json').read_bytes())
            image_path=root/f'main-{slot}.jpg'
            self.assertEqual(sha256(image_path.read_bytes()).hexdigest(),reading['originalSha256'])
            self.assertEqual({v['originalSha256'] for e in rows for v in e['appearances'] if v['slot']==slot},
                             {reading['originalSha256']})
            reading['sourceHolds']=photo_holds(reading,image_path.read_bytes(),lambda b:sha256(b).hexdigest())
            reading['pendingRepeatedInk']=pending_panorama_observations(reading,image_path.read_bytes(),lambda b:sha256(b).hexdigest())
            plates[slot]={'reading':reading}
        # Replay the ordinary source inventory function against source pixels
        # and real old held row shapes. Only requirement persistence is captured.
        def trace(_db,_version,resource,basis,geometry,issues):
            self.assertFalse(geometry)
            gates[resource]={'basis':basis,'issues':issues}
            return resource
        identities={(r['place'],r['number'],r['name']):r['subjectId'] for r in rows}
        with patch('website_entry_inventory.source_appearances.trace',side_effect=trace):
            record_traces(None,current['versionId'],rows,plates,{},identities)
        self.assertEqual(len(gates),8)
        for row in rows:
            held=pending_gallery_views(row)
            self.assertEqual(len(held),2,(row['number'],[v.get('pendingLinePresence') for v in row['appearances']]))
            for v in held:
                self.assertIsNone(v.get('extent'))
                self.assertEqual(v['trace'],'blocked')
                req=gates[v['traceRequirementId']]
                self.assertEqual(req['basis']['pendingLinePresence'],v['pendingLinePresence'])
                self.assertEqual(req['basis']['number'],row['number'])
                item,evidence=entry_item(row,['test',row['section']])
                scoped=[a for a in item['appearances'] if a['slot']==v['slot']]
                self.assertEqual(len(scoped),1)
                self.assertTrue(any(h['code']=='disconnected_numbered_markers' for h in scoped[0]['holds']))
                self.assertTrue(any(h['code']=='captioned_repeated_number_ink_present_full_trace_unverified' for h in scoped[0]['holds']))
                self.assertTrue(any(s['kind']=='source-crop' and s['originalSha256']==v['originalSha256'] for s in evidence))
            row['appearances'][0]['quote']='wrong caption'
            self.assertEqual(len(pending_gallery_views(row)),1)
        # The two unread key columns, and every distinct printed row, were
        # previously conflated by the observer's composite-number-only anchor.
        historic=[u for s in current['sections'] for u in s['unresolved'] if u.get('slot')==42]
        distinct=list(section_issues(historic,['test','sector'],'unresolved'))
        self.assertEqual(len(distinct),len(historic))
        self.assertEqual(sum(bool(i.get('printedLegendNumber')) for i,_ in distinct),10)
        for item,specs in distinct:
            self.assertTrue(any(s['kind']=='source-image' and s['slot']==42 for s in specs))
        # Actual #15 photograph is still required. Do not convert a named
        # legend's distinct label into a route-specific line membership.
        cuba=next(e for e in current['entries'] if e['place']=='Espinhaço' and e['number']=='15')
        self.assertIn('photograph',cuba['missing'])
        self.assertEqual([v['slot'] for v in pending_gallery_views(cuba)],[6,7])

    @unittest.skipUnless(all(os.environ.get(v) for v in ('ROCKINGEST_PENDING_PANORAMA_SOURCE',
          'ROCKINGEST_PENDING_PANORAMA_LEDGER','ROCKINGEST_PENDING_GALLERY_READINGS',
          'ROCKINGEST_PENDING_PANORAMA_ARCHIVE','ROCKINGEST_PENDING_PANORAMA_CATALOG')),
          'actual catalogue, gallery and independent current swatch readings required')
    def test_real_photo_only_membership_preserves_all_other_entry_selections(self):
        from website_photo_sources import matched_views,visual_fields
        from website_swatch_numbers import placed_disc
        from rockingest_engine.climb_assets import source_photo_jpeg
        from zipfile import ZipFile
        import numpy as np
        root=Path(os.environ['ROCKINGEST_PENDING_PANORAMA_SOURCE'])
        witness=json.loads(Path(os.environ['ROCKINGEST_PENDING_PANORAMA_LEDGER']).read_bytes())['ledger']
        reading=json.loads(Path(os.environ['ROCKINGEST_PENDING_GALLERY_READINGS']).read_bytes())
        plates={int(k):{'reading':v,'original':{'original':v.get('originalSha256')},
                        'supplementReceipt':None} for k,v in reading.items()}
        for slot in (6,7):
            plate=plates[slot]['reading']
            plate['swatchNumerals']=[m for e in witness['entries'] for v in e['appearances'] if v['slot']==slot
                                     for m in (v.get('swatchNumerals') or {}).get('numerals',())]
        raw_table=json.loads((root/'sector-rows.json').read_bytes())
        table=[*raw_table['tableClimbs'],*raw_table['legendOnlyReadings']]
        current={(e['place'],e['number'],e['name']):e for e in witness['entries']}
        primary=next(e['section'] for e in witness['entries'] if e['place']=='Espinhaço')
        extra=[]
        for e in table:
            selection=matched_views(e,plates,primary,{'pt','en'})
            if any(ref.get('swatchPhotoMembership') for _,ref,_ in selection):
                extra.append((e,selection))
        self.assertEqual(len(table),102)
        self.assertEqual(len(extra),1)
        e,selection=extra[0]
        row=current[e['place'],e['label'],e['name']]
        self.assertIsNone(row['ownerReceipt'])
        self.assertEqual(e['label'],'15')
        self.assertEqual([slot for slot,_,_ in selection],[6,7])
        self.assertEqual([len(marks) for _,_,marks in selection],[2,3])
        prior_catalog=Path(os.environ['ROCKINGEST_PENDING_PANORAMA_CATALOG'])
        prior=json.loads((prior_catalog/'actual-projection.json').read_bytes())
        for slot,ref,marks in selection:
            v=next(view for view in row['appearances'] if view['slot']==slot)
            frame=v['galleryFrame'];p=plates[slot]
            original=root/f'main-{slot}.jpg'
            self.assertEqual(sha256(original.read_bytes()).hexdigest(),v['originalSha256'])
            # Reopen the precise current registered frame bytes and reproduce
            # the canonical Catalog JPEG independently attested on this same
            # publisher original (not a new owner receipt).
            with ZipFile(os.environ['ROCKINGEST_PENDING_PANORAMA_ARCHIVE']) as archive:
                raw=archive.read('sha256/'+frame['stagedFrameSha256'])
            self.assertEqual(sha256(raw).hexdigest(),frame['stagedFrameSha256'])
            jpeg,width,height,crop=source_photo_jpeg(raw,None)
            projected={v['projectedOriginal'] for card in prior['cards'] for v in card['views'] if v['slot']==slot}
            self.assertEqual(projected,{sha256(jpeg).hexdigest()})
            self.assertEqual(jpeg,(prior_catalog/'retained/state'/next(iter(projected))).read_bytes())
            self.assertIsNone(crop)
            with Image.open(original) as im:
                rgb=np.asarray(im.convert('RGB'))
                for m in marks:
                    native=placed_disc(rgb,m['swatch'],*m['centre'],m['radiusPixels'])
                    self.assertIsNotNone(native)
                    self.assertLessEqual(abs(native[0]-m['centre'][0])+abs(native[1]-m['centre'][1]),4)
                photo={'id':frame['pageId'],'version_id':witness['versionId'],'number':frame['page'],
                       'sha256':v['originalSha256'],'image_blob':frame['stagedFrameSha256'],'url':frame['sourceUrl']}
                cite,values=visual_fields(photo,p,ref,marks,rgb)
                self.assertEqual(set(values),{'rock_photo'})
                self.assertEqual(cite['locator']['swatchPhotoMembership'],ref['swatchPhotoMembership'])
                self.assertEqual(values['rock_photo']['imageSha256'],frame['stagedFrameSha256'])
        # Changed name, missing peer, crossed original, ambiguous optical
        # witness, and actual historical independently numbered #9 cannot borrow.
        self.assertEqual(matched_views(e,{6:plates[6]},primary,{'pt','en'}),[])
        reversed_plates=deepcopy({6:plates[6],7:plates[7]})
        reversed_plates[7]['original']['original']=plates[6]['original']['original']
        self.assertEqual(matched_views(e,reversed_plates,primary,{'pt','en'}),[])
        changed=deepcopy(e)
        changed['name']='Different climb'
        self.assertEqual(matched_views(changed,{6:plates[6],7:plates[7]},primary,{'pt','en'}),[])
        contradicted=deepcopy({6:plates[6],7:plates[7]})
        mark=next(m for m in contradicted[6]['reading']['swatchNumerals'] if m['label']==e['label'])
        mark['observations'][0]['ocr']='18'
        mark['observations'][0]['confidence']=99
        self.assertEqual(matched_views(e,contradicted,primary,{'pt','en'}),[])
        self.assertTrue(any(v['slot']==43 and v['number']!='15' and v['trace']=='blocked' for v in row['appearances']))

if __name__=='__main__':unittest.main()

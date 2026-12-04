from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image

import numbered_photo_lines
from read_sector_website import captured
from rockingest_engine import blobs, website_map_capture
from rockingest_engine.db import canonical
from rockingest_engine.web_sector_reading import read_sector
from website_authored_cliff import authored_cliffs, rock_samples, wall_descriptions
from website_entry_inventory import inventory_composite_panels, inventory_rows
from website_linked_map import MapEvidenceError, check_map, read_map
from website_photo_sources import checked_plates
from website_unlocated import location_evidence


class RockSurfaceTests(unittest.TestCase):
    def test_sky_gap_and_flat_artwork_cannot_corroborate_a_rock_surface(self):
        rng = np.random.default_rng(42)
        gray = rng.integers(30, 200, (420,480), dtype=np.uint8)
        photo = np.repeat(gray[:,:,None],3,axis=2)
        line = [[.45,.95],[.42,.82],[.50,.65],[.55,.47],[.53,.1]]
        self.assertEqual(len(rock_samples(photo,line,16)),4)
        # Both sides of the route must be rock. A broad region crossed by
        # the pictured climb may instead be an open sky gap or flat artwork.
        split = photo.copy()
        split[145:315,:] = [44,137,231]
        self.assertLess(len(rock_samples(split,line,16)),3)
        artwork = np.full_like(photo,190)
        self.assertEqual(rock_samples(artwork,line,16),[])


@unittest.skipUnless(environ.get('ROCKINGEST_AUTHORED_CLIFF_SOURCE') and environ.get('ROCKINGEST_AUTHORED_CLIFF_MAP'),
                     'requires the Ravina publisher archive and validated companion')
class PublisherCliffArchiveTests(unittest.TestCase):
    def test_real_numbered_cliff_and_role_scoped_map_survive_ordinary_reading(self):
        cv2.setNumThreads(1)
        root = Path(environ['ROCKINGEST_AUTHORED_CLIFF_SOURCE'])
        source = root/'composite-audit/ravina-section.zip'
        version = {'id':'test-edition','sha256':sha256(source.read_bytes()).hexdigest()}
        with (TemporaryDirectory(prefix='rockingest-authored-cliff-') as scratch,
              patch.dict(environ, {'ENGINE_EVIDENCE_DIR': scratch}),
              patch.object(numbered_photo_lines, 'Path', return_value=root/'rock-audit/receiver-fonts'),
              ZipFile(source) as locked):
            manifest_bytes = locked.read('manifest.json')
            manifest = json.loads(manifest_bytes)
            documents = [captured(locked,rec) for rec in manifest['documents']]
            primary = next(doc for doc in documents if doc['language']=='pt')
            numbered_documents = list(enumerate(documents,1))
            read = read_sector(documents)
            entries = read['tableClimbs']
            rows = inventory_rows(read,primary['url'])
            gallery = checked_plates(None,(sha256(manifest_bytes).hexdigest(),manifest),primary,archive=locked,entries=entries)
            modern = {slot:p for slot,p in gallery.items() if not p['reading'].get('compositePanels')}
            historical = {slot:p for slot,p in gallery.items() if p['reading'].get('compositePanels')}
            inventory_composite_panels(rows,entries,historical,documents,primary['url'])

            def rgb(slot):
                original = gallery[slot]['original']['original']
                raw = locked.read('sha256/'+original)
                self.assertEqual(sha256(raw).hexdigest(),original)
                with Image.open(BytesIO(raw)) as photo:
                    return np.asarray(photo.convert('RGB'))

            placed = {row['number']:[(v['slot'],v.get('panel',{}).get('panelId'),v['trace']) for v in row['appearances']]
                      for row in rows}
            rocks = authored_cliffs(documents,entries,rows,modern,historical,primary['url'],rgb)
            rock, = rocks
            self.assertEqual((rock['kind'],rock['name'],rock['routes']),('cliff','Placa do ricochete',['1']))
            self.assertEqual(rock['panel']['slot'],2)
            self.assertEqual(rock['panel']['heading']['box'],[8,458,224,478])
            self.assertEqual(len(rock['rows']['1']['photo']['rockSamples']),4)
            self.assertGreaterEqual(rock['rows']['1']['photo']['inkCoverage'],.98)
            self.assertEqual(len(rock['rows']['1']['tableCitations']),2)
            self.assertEqual(placed,{row['number']:[(v['slot'],v.get('panel',{}).get('panelId'),v['trace']) for v in row['appearances']]
                                    for row in rows})
            other, = [row for row in rows if row['number']=='15']
            hold = other['physicalRockHold']
            self.assertEqual(hold['code'],'photographed_cliff_local_name_unverified')
            self.assertEqual(hold['panels'][0]['name'],'Sultão')
            self.assertNotEqual(hold['panels'][0]['panelId'],rock['panel']['panelId'])

            # Keep the actual original and key. A conflicting authored current
            # caption no longer warrants the historical panel's physical identity.
            changed, changed_modern = deepcopy(documents), deepcopy(modern)
            changed_modern[1]['gallery']['title'] = 'Another photographed wall'
            for doc in changed:
                for block in doc['blocks']:
                    if block.get('galleryItem',{}).get('index')==0:
                        block['galleryItem']['title'] = 'Another photographed wall'
            self.assertFalse(authored_cliffs(changed,entries,deepcopy(rows),changed_modern,historical,primary['url'],rgb))
            uncertain = deepcopy(documents)
            for doc in uncertain:
                if doc['language']=='en':
                    next(b for b in doc['blocks'] if 'The routes begin midway' in (b.get('text') or ''))['text'] = (
                        'The routes start on two separate walls.')
            self.assertIsNone(wall_descriptions(uncertain))

            original_map = Path(environ['ROCKINGEST_AUTHORED_CLIFF_MAP'])
            with self.assertRaises(MapEvidenceError) as off_edition:
                check_map(original_map,version,locked,numbered_documents,primary['url'],'Ravina do Abrigo',entries,
                          allow_sector_access=True)
            self.assertEqual(off_edition.exception.code,'linked_map_edition_mismatch')
            with ZipFile(original_map) as companion:
                historical_receipt = json.loads(companion.read('manifest.json'))
                raw = companion.read('sha256/'+historical_receipt['sha256'])
            capture, = website_map_capture.candidates(manifest['documents'],version['id'])
            self.assertEqual(capture['mapId'],historical_receipt['mapId'])
            capture.update({key:historical_receipt[key] for key in ('downloadUrl','finalUrl','capturedAt')})
            freeze = {**capture,'schema':website_map_capture.SCHEMA,'sourceArchiveSha256':version['sha256']}

            def companion_for(content):
                checksum = blobs.put(content)
                return blobs.path(blobs.bundle(canonical({**freeze,'sha256':checksum,'bytes':len(content)}),[checksum]))

            current = companion_for(raw)
            with self.assertRaises(MapEvidenceError):
                check_map(current,version,locked,numbered_documents,primary['url'],'Ravina do Abrigo',entries)
            checked = check_map(current,version,locked,numbered_documents,primary['url'],'Ravina do Abrigo',entries,
                                allow_sector_access=True)
            self.assertEqual(checked[1]['scope'],'sector_access')
            sector = {'key':'sector','kind':'sector','name':'Ravina do Abrigo','sourceSubjectId':'sector subject','parent_key':None}
            db = Mock()
            db.execute.return_value.fetchall.return_value = []
            geo, audit = read_map(current,version,locked,numbered_documents,{'url':primary['url'],'number':1,'id':'page'},
                                  {'sector':sector,'mainCliff':None,'rocks':{}},entries,db,checked=checked)
            self.assertEqual(audit['positions'],[{'sourceName':'Ravina do Abrigo','place':'Ravina do Abrigo',
                                                 'kind':'sector','point':[-9.490703,38.794778]}])
            self.assertTrue(audit['approaches'])
            self.assertTrue(audit['parkings'])
            self.assertTrue(all(place==sector for place, _, _, _, _ in geo))
            omitted = location_evidence(numbered_documents,{},current,authored=rocks,checked_map=checked)
            self.assertEqual(set(omitted),{('Ravina do Abrigo','1')})
            self.assertEqual(omitted['Ravina do Abrigo','1']['rockName'],'Placa do ricochete')
            self.assertFalse(location_evidence(numbered_documents,{},current,authored=rocks))
            opposite = raw.replace(b'<name>Ravina do Abrigo</name>', b'<name>Parking for a different wall</name>',1)
            self.assertNotEqual(raw,opposite)
            with self.assertRaises(MapEvidenceError) as invalid:
                check_map(companion_for(opposite),version,locked,numbered_documents,primary['url'],'Ravina do Abrigo',entries,
                          allow_sector_access=True)
            self.assertEqual(invalid.exception.code,'linked_map_places_uncorroborated')

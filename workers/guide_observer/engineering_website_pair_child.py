#!/usr/bin/env python3
"""Read an identical frozen website sector within each private pair namespace."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import patch
from zipfile import ZipFile


def measure(archive, selection):
    import numpy as np
    from PIL import Image

    from read_sector_website import captured
    from read_website_photos import body
    from rockingest_engine.db import digest
    from rockingest_engine import source_appearances
    from rockingest_engine.web_sector_reading import read_sector
    from website_embedded_legend import bind_keys, register_scans
    from website_entry_inventory import (inventory_composite_panels, inventory_overlaid_keys, inventory_rows,
                                         inventory_side_legends, inventory_swatch_numerals, record_traces)
    from website_photo_sources import checked_plates

    raw_manifest = archive.read('manifest.json')
    manifest = json.loads(raw_manifest)
    wanted = {doc['url'] for doc in selection['documents']}
    docs = [captured(archive,doc) for doc in manifest['documents'] if not doc.get('alias') and doc['url'] in wanted]
    primary = selection['primaryUrl']
    document, = [doc for doc in docs if doc['url']==primary]
    catalogue = read_sector(docs,[])
    # Same ordinary eligibility predicate as the current website importer.
    checked = [entry for entry in catalogue['tableClimbs'] if not entry.get('identityHold') and
               len(entry['table'])==len(docs) and all(row.get('publisherRecord') for row in entry['table']) and
               len({(row['publisherRecord']['sourceRowId'],digest(row['fields'])) for row in entry['table']})==1]
    photos = checked_plates(None,(sha256(raw_manifest).hexdigest(),manifest),document,archive=archive,entries=checked)
    plates = {slot:plate for slot,plate in photos.items() if not plate['reading'].get('compositePanels')}
    composites = {slot:plate for slot,plate in photos.items() if slot not in plates}

    def original(slot):
        with Image.open(BytesIO(body(archive,photos[slot]['original']['original']))) as image:
            return np.asarray(image.convert('RGB'))

    holds = bind_keys(docs,checked,plates,original)
    register_scans(checked,plates,original)
    inventory = inventory_rows(catalogue,primary)
    holds.extend(inventory_composite_panels(inventory,checked,composites,docs,primary))
    holds.extend(inventory_overlaid_keys(inventory,checked,plates,docs,primary))
    holds.extend(inventory_side_legends(inventory,checked,plates,docs,primary))
    inventory_swatch_numerals(inventory,checked,plates)
    # These ordinary historical branches compute located issues without a
    # staged stroke. Do not assess branches whose raw reader supplied a path.
    historical = [{**row,'appearances':[view for view in row['appearances'] if
                    view.get('overlaidKey') or view.get('sideLegend') or
                    (view.get('panel') and not view['panel'].get('solidStroke'))]} for row in inventory]

    def no_ledger(_db,_version,_key,_basis,geometry,issues):
        if geometry is not None or not issues:
            raise ValueError('raw historical view unexpectedly attempted a geometry verification')

    with patch.object(source_appearances,'trace',no_ledger):
        record_traces(None,None,historical,plates,{}, {})
    for row in historical:
        for view in row['appearances']:
            view.pop('traceRequirementId',None)
            if prep:=view.get('photoHold'):
                prep.pop('inputSha256',None)
    # Unavailable originals are explicit even for placements for which the
    # catalogue could not establish any route association.
    gallery = [{'slot':item['index']+1,'slug':item['slug'],'assetUrl':item['assetUrl'],
                'originalUrl':plate['original']['url'] if (plate:=photos.get(item['index']+1)) else None,
                'originalSha256':plate['original']['original'] if plate else None}
               for block in document['blocks'] if (item:=block.get('galleryItem'))]
    return {'catalogue':catalogue,'photos':[photos[slot]['reading'] for slot in sorted(photos)],
            'placements':sorted(gallery,key=lambda item:item['slot']),'inventory':inventory,'appearanceHolds':holds}


if __name__=='__main__':
    sys.path.insert(0,'/app/scripts/qualification')
    selection = json.loads(Path('/source/selection.json').read_bytes())
    with ZipFile('/source/edition.zip') as archive, redirect_stdout(sys.stderr):
        result = measure(archive,selection)
    print(json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False))

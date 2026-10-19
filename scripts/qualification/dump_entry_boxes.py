"""Dump model and text-layer entry boxes for chosen PDF pages (read-only), for visual checks."""
import json
import sys

from rockingest_engine import blobs, entry_boxes
from rockingest_engine.db import connect

source, numbers = sys.argv[1], {int(n) for n in sys.argv[2].split(',')}
out = []
with connect() as db:
    for row in db.execute('''SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id AND v.current
            JOIN sources s ON s.id=v.source_id WHERE s.display_name=%s AND i.revision_id IS NOT NULL''', (source,)).fetchall():
        if int(row['source_key'].split(':')[1]) not in numbers:
            continue
        packet = json.loads(blobs.read(row['evidence_blob']))
        graph = json.loads(blobs.read(db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s', (row['revision_id'],)).fetchone()['graph_blob']))
        page_ids = list({a['pageId'] for a in packet['anchors'] if a['id'] in packet['targets']})
        pages = {str(p['id']): p for p in db.execute('SELECT id,geometry,width,height,image_blob FROM pages WHERE id=ANY(%s::uuid[])', (page_ids,)).fetchall()}
        bare = json.loads(json.dumps(graph))
        annotations = {f['id'] for f in bare['features'] if f['kind'] == 'annotation'}
        bare['features'] = [f for f in bare['features'] if f['kind'] != 'annotation']
        for claim in bare['claims']:
            if claim['featureId'] in annotations:
                claim['featureId'] = None
        snapped, _ = entry_boxes.apply(graph, packet, pages)
        created, _ = entry_boxes.apply(bare, packet, pages)
        image = next(a for a in packet['anchors'] if a['id'] in packet['targets'] and a['kind'] == 'image')
        out.append({'page': row['source_key'], 'image': image['imageSha256'],
                    'model': [f['geometry'] for f in graph['features'] if f['kind'] == 'annotation'],
                    'snapped': [f['geometry'] for f in snapped['features'] if f['kind'] == 'annotation'],
                    'created': [{'label': f['label'], 'geometry': f['geometry']} for f in created['features'] if f['id'].startswith('entry-')]})
print(json.dumps(out))

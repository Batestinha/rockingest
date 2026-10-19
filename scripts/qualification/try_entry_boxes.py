"""Apply entry_boxes to every current Baía root graph and compare validation (read-only)."""
import collections
import json
import sys

from rockingest_engine import blobs, entry_boxes, knowledge as k
from rockingest_engine.db import connect

source = sys.argv[1] if len(sys.argv) > 1 else 'Baia do Mexilhoeiro'
totals = collections.Counter()
examples = []
with connect() as db:
    roots = db.execute('''SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id AND v.current
        JOIN sources s ON s.id=v.source_id WHERE s.display_name=%s AND i.revision_id IS NOT NULL ORDER BY i.ordinal''', (source,)).fetchall()
    for row in roots:
        packet = json.loads(blobs.read(row['evidence_blob']))
        graph = json.loads(blobs.read(db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s', (row['revision_id'],)).fetchone()['graph_blob']))
        page_ids = list({a['pageId'] for a in packet['anchors'] if a['id'] in packet['targets']})
        pages = {str(p['id']): p for p in db.execute('SELECT id,geometry,width,height,image_blob FROM pages WHERE id=ANY(%s::uuid[])', (page_ids,)).fetchall()}
        # Strip featureIds/annotations to see what creation alone recovers.
        bare = json.loads(json.dumps(graph))
        annotations = {f['id'] for f in bare['features'] if f['kind'] == 'annotation'}
        bare['features'] = [f for f in bare['features'] if f['kind'] != 'annotation']
        for claim in bare['claims']:
            if claim['featureId'] in annotations:
                claim['featureId'] = None
        snapped, receipt = entry_boxes.apply(graph, packet, pages)
        created, receipt2 = entry_boxes.apply(bare, packet, pages)
        count = lambda g: sum(i['code'] == 'unlocated_printed_attribute' for i in k.validate(g, packet))
        totals['roots'] += 1
        totals['annotations'] += len(annotations)
        totals['snapped'] += receipt['snapped']
        totals['createdFromBare'] += receipt2['created']
        totals['unlocatedBefore'] += count(graph)
        totals['unlocatedAfterSnap'] += count(snapped)
        totals['unlocatedBare'] += count(bare)
        totals['unlocatedBareAfterCreate'] += count(created)
        before = {f['id']: f for f in graph['features']}
        for feature in snapped['features']:
            if feature['kind'] == 'annotation' and feature['geometry'] != before[feature['id']]['geometry'] and len(examples) < 6:
                examples.append({'root': row['source_key'], 'id': feature['id'], 'before': before[feature['id']]['geometry'],
                                 'after': feature['geometry']})
print(json.dumps({'totals': totals, 'examples': examples}, indent=1))

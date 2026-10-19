"""Show features that failed geometry validation in a root's revisions (read-only)."""
import json
import sys

from rockingest_engine import blobs, knowledge as k
from rockingest_engine.db import connect

key = sys.argv[1]
with connect() as db:
    row = db.execute('SELECT * FROM interpretation_units WHERE source_key=%s', (key,)).fetchone()
    packet = json.loads(blobs.read(row['evidence_blob']))
    sizes = {a['id']: (a.get('width'), a.get('height')) for a in packet['anchors'] if a['kind'] == 'image'}
    shown = 0
    for revision in db.execute('SELECT graph_blob FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY created_at', (row['id'],)).fetchall():
        graph = json.loads(blobs.read(revision['graph_blob']))
        for feature in graph['features']:
            try:
                k.geometry_bounds(feature['geometry'])
            except (ValueError, KeyError, TypeError):
                if shown < 8:
                    print(json.dumps({'kind': feature['kind'], 'size': sizes.get(feature['anchorId']),
                                      'geometry': feature['geometry']})[:400])
                shown += 1
    print('invalid features across revisions:', shown)

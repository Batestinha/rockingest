"""Size of each prompt component in recent interpretation calls (read-only).

Usage: engine_fresh_run.py script --run ID --image IMAGE prompt_anatomy.py [SOURCE_NAME] [LIMIT]
"""
import collections
import json
import sys

from rockingest_engine import blobs
from rockingest_engine.db import connect

source = sys.argv[1] if len(sys.argv) > 1 else None
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 60
sizes = collections.defaultdict(lambda: collections.defaultdict(list))
with connect() as db:
    rows = db.execute('''SELECT a.request_blob, u.kind FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE u.kind IN ('understand','review_interpretation','repair_interpretation') AND a.request_blob IS NOT NULL
        AND (%s::text IS NULL OR s.display_name=%s) ORDER BY a.created_at DESC LIMIT %s''', (source, source, limit)).fetchall()
    for row in rows:
        request = json.loads(blobs.read(row['request_blob']))
        prompt = request['prompt']
        head, _, body = prompt.partition('\nINPUT:\n')
        entry = sizes[row['kind']]
        entry['instructions'].append(len(head))
        entry['total'].append(len(prompt))
        try:
            payload = json.loads(body)
        except ValueError:
            continue
        for key, value in payload.items():
            if key == 'source':
                for part, item in value.items():
                    entry['source.' + part].append(len(json.dumps(item, ensure_ascii=False)))
            else:
                entry[key].append(len(json.dumps(value, ensure_ascii=False)))
        entry['images'].append(len(request.get('images') or []))
report = {}
for kind, entry in sizes.items():
    median = lambda values: sorted(values)[len(values) // 2]
    report[kind] = dict(sorted(((part, median(values)) for part, values in entry.items()), key=lambda item: -item[1])[:16])
print(json.dumps(report, indent=1))

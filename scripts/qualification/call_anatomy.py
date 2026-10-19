"""Where the turns and tokens of native agent calls go (read-only).

Usage: engine_fresh_run.py script --run ID --image IMAGE call_anatomy.py [SOURCE_NAME] [LIMIT]
Parses the retained official-client event streams (Codex JSONL) for a sample of
recent interpretation attempts and reports, per unit kind, turns per call, tool
calls by category and the input tokens of each turn.
"""
import collections
import json
import re
import sys

from rockingest_engine import blobs
from rockingest_engine.db import connect

source = sys.argv[1] if len(sys.argv) > 1 else None
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 120


def category(command):
    text = command if isinstance(command, str) else json.dumps(command)
    if 'native_finish' in text:
        return 'native_finish'
    if re.search(r'crop|resize|Image\.open|PIL', text):
        return 'image_crop'
    if 'task-input.json' in text:
        return 'read_task_input'
    if re.search(r'\bcat\b|\bsed\b|\bhead\b|\bjq\b|json\.load', text):
        return 'read_file'
    return 'other_shell'


with connect() as db:
    rows = db.execute('''SELECT a.id, u.kind, a.model, a.usage, extract(epoch FROM a.finished_at-a.created_at) AS seconds
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE a.provider='openai' AND u.kind IN ('understand','review_interpretation','repair_interpretation','diagnose_interpretation')
        AND a.state='succeeded' AND (%s::text IS NULL OR s.display_name=%s)
        ORDER BY a.created_at DESC LIMIT %s''', (source, source, limit)).fetchall()
    report = collections.defaultdict(lambda: {'calls': 0, 'turns': [], 'tools': collections.Counter(), 'views': 0,
                                              'input': [], 'cached': [], 'seconds': [], 'promptChars': []})
    for row in rows:
        stream = b''.join(blobs.read(e['blob']) for e in db.execute(
            'SELECT blob FROM inference_events WHERE attempt_id=%s ORDER BY ordinal', (row['id'],)).fetchall())
        turns = 0
        entry = report[row['kind']]
        for line in stream.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get('type', '')
            item = event.get('item') or {}
            if kind == 'turn.completed':
                turns += 1
            if kind == 'item.completed' and item.get('type') == 'command_execution':
                entry['tools'][category(item.get('command', ''))] += 1
            if kind == 'item.completed' and item.get('type') in ('mcp_tool_call', 'image_view', 'view_image'):
                entry['views'] += 1
            if kind == 'item.completed' and 'view_image' in json.dumps(item)[:300]:
                entry['tools']['view_image'] += 1
        usage = row['usage'] or {}
        entry['calls'] += 1
        entry['turns'].append(turns)
        entry['input'].append(usage.get('input_tokens', 0))
        entry['cached'].append(usage.get('cached_input_tokens', 0))
        entry['seconds'].append(float(row['seconds'] or 0))


def median(values):
    values = sorted(values)
    return values[len(values) // 2] if values else None


print(json.dumps({kind: {'calls': e['calls'], 'turnsMedian': median(e['turns']), 'turnsMax': max(e['turns'], default=0),
                         'toolsPerCall': {k: round(v / e['calls'], 1) for k, v in e['tools'].most_common()},
                         'inputMedian': median(e['input']), 'cachedMedian': median(e['cached']),
                         'secondsMedian': round(median(e['seconds']) or 0)}
                  for kind, e in report.items()}, indent=1))

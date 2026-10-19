"""One-off drafter: Baía page text -> reference facts (JSONL) for human spot-check.

Input: pages exported with engine_fresh_run.py sql (number, text, image) for the current Baía version.
"""
import json
import re
import sys

pages = json.load(open(sys.argv[1]))
out = []
AREA = 'area:baía do mexilhoeiro'
PLACEHOLDER_NAMES = {'?', '??', 'xxx', 'xxxx'}
PLACEHOLDER_TEXT = {'ddfdfsdfsd'}


def add(page, path, field, value, evidence, **extra):
    out.append({'id': f'baia-{len(out) + 1:04d}', 'source': 'Baia do Mexilhoeiro', 'page': page, 'path': path,
                'field': field, 'value': value, 'evidence': evidence, 'status': 'draft', **extra})


boulder = None
boulder_names = {}
problem = None
for page in pages:
    lines = [line.strip() for line in (page['text'] or '').replace('\r', '').split('\n')]
    for line in lines:
        if not line or line.startswith('DRAFT / NOT FOR DISTRIBUTION'):
            continue
        heading = re.fullmatch(r"Boulder ([A-Z][’']?)(?:\s*-\s*(.+))?", line)
        if heading:
            label = heading.group(1).replace('’', "'").lower()
            boulder = f'boulder:{label}'
            if heading.group(2) and boulder not in boulder_names:
                boulder_names[boulder] = heading.group(2).strip()
                add(page['n'], [AREA, boulder], 'name', heading.group(2).strip(), line, note='named boulder')
            if boulder not in {item['path'][1] for item in out if len(item['path']) == 2 and item['field'] == 'parent'}:
                add(page['n'], [AREA, boulder], 'parent', AREA, line)
            problem = None
            continue
        entry = re.fullmatch(r"(\d+[’']?)\.\s*(.*?)\s*(?:[-–]\s*(\S+))?\s*(\*{1,3})?", line)
        if entry and boulder and (entry.group(3) or entry.group(4) or 'Proj' in line):
            number, name, grade, stars = entry.groups()
            number = number.replace('’', "'")
            path = [AREA, boulder, f'problem:{number}']
            problem = {'path': path, 'page': page['n'], 'description': []}
            add(page['n'], path, 'parent', boulder, line)
            if name in PLACEHOLDER_NAMES or name.startswith('Proj') or not name:
                add(page['n'], path, 'name', None, line, expect='absent', note='placeholder or unnamed entry')
            else:
                add(page['n'], path, 'name', name, line)
            if grade in (None, '??') or 'Proj' in line:
                add(page['n'], path, 'grade', None, line, expect='absent', note='no usable grade printed')
            else:
                add(page['n'], path, 'grade', grade, line)
            if stars:
                add(page['n'], path, 'quality', stars, line)
            continue
        if problem is not None:
            problem['description'].append(line)
            text = ' '.join(problem['description'])
            # Replace the running description with the latest full text.
            out[:] = [item for item in out if not (item['path'] == problem['path'] and item['field'] in ('description', 'hazard'))]
            if text.lower() not in PLACEHOLDER_TEXT:
                add(problem['page'], problem['path'], 'description', text, text, match='contains')
            else:
                add(problem['page'], problem['path'], 'description', None, text, expect='absent', note='placeholder text')
            if 'EXPO!' in text:
                add(problem['page'], problem['path'], 'hazard', 'EXPO!', text, safety=True, match='present')
for index, item in enumerate(out):
    item['id'] = f'baia-{index + 1:04d}'
sys.stdout.write(''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in out))

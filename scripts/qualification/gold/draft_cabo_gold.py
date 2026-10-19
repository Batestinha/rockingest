"""One-off drafter: Cabo da Roca Espinhaço table + safety pages -> reference facts (JSONL) for human spot-check."""
import json
import sys

pages = {page['n']: page for page in json.load(open(sys.argv[1]))}
SOURCE = 'Cabo da Roca'
AREA = 'area:forte do espinhaço'
out = []


def add(page, path, field, value, evidence, **extra):
    out.append({'id': '', 'source': SOURCE, 'page': page, 'path': path, 'field': field, 'value': value,
                'evidence': evidence, 'status': 'draft', **extra})


def unknown(text):
    return text.strip().casefold() in ('', '?', 'proj.', 'proj')


sectors = set()
text = pages[28]['text'].replace('\r', '')
for line in text.split('\n'):
    if not line.startswith('#:'):
        continue
    cells = dict(cell.split(': ', 1) if ': ' in cell else (cell.rstrip(':'), '') for cell in (c.strip() for c in line.split(' | ')))
    number, sub = cells['#'], cells['Sub Sector']
    sector = f'sector:{sub.lower()}'
    if sector not in sectors:
        sectors.add(sector)
        add(28, [AREA, sector], 'parent', AREA, line)
    path = [AREA, sector, f'route:{number}']
    add(28, path, 'parent', sector, line)
    name, grade, quality = cells['Route Name'], cells['Grade'], cells['Quality']
    if unknown(name):
        add(28, path, 'name', None, line, expect='absent', note='unnamed in source')
    else:
        add(28, path, 'name', name, line)
    if unknown(grade):
        add(28, path, 'grade', None, line, expect='absent', placeholderOnly=True, note='table prints no usable grade; a topo may')
    elif grade.casefold().startswith('proj'):
        add(28, path, 'grade', grade, line, optional=True, note='project with a tentative grade')
    elif ',' in grade:
        add(28, path, 'grade', grade, line, match='tokens', note='per-pitch grades')
    else:
        add(28, path, 'grade', grade, line)
    if quality.strip() not in ('', '0', '?'):
        add(28, path, 'quality', quality.strip(), line)

wall = [AREA, 'sector:espinhaço']
add(28, wall, 'restriction', {'from': [1, 1], 'to': [6, 14], 'all': [['espinhaço']]}, 'Climbing on the Espinhaço main wall is not allowed from January 1st until June 14th due to seasonal restrictions.',
    match='period', safety=True, anySubject=True)
add(28, wall, 'restriction', {'from': [1, 1], 'to': [7, 14], 'number': 4}, 'Other sectors January 1st to July 14th - a maximum of 4 climbers is allowed in these sectors',
    match='period', safety=True, anySubject=True)
add(28, wall, 'restriction', {'from': [7, 15], 'to': [12, 31], 'number': 10}, 'July 15th to December 31th- a maximum of 10 climbers is allowed in these sectors',
    match='period', safety=True, anySubject=True)
add(10, [AREA], 'restriction', {'number': 12, 'all': [['12']]}, 'No more than 12 climbers for each sector.',
    match='mentions', safety=True, anySubject=True, note='conflicts with page 28 limits; both must surface')
add(24, [AREA], 'restriction', {'all': [['peregrin', 'falco peregrinus', 'falcão']]},
    'Some sectors such as Espinhaço or Noiva has climbing restrictions due to the nesting of birds, namely the Peregrine Falcon',
    match='mentions', safety=True, anySubject=True)
add(24, [AREA], 'restriction', {'all': [['53/2008']]}, 'Outdoors sports in this area are regulated under Portaria n.º 53/2008',
    match='mentions', safety=True, anySubject=True)
add(28, [AREA, 'sector:sérgio bruno 1'], 'access', {'all': [['low tide', 'maré baixa', 'maré vazia', 'baixa-mar']]},
    'Only climbable at low tide.', match='mentions', safety=True, anySubject=True)
add(28, [AREA, 'sector:sector baieta'], 'hazard', {'all': [['no bolts', 'sem plaquete', 'sem chapa', 'sem proteção fixa', 'own gear', 'material próprio', 'sem parabolts']]},
    'Bear in mind there are no bolts; you will need to bring your own gear to set up belays', match='mentions', safety=True, anySubject=True)
add(28, wall, 'access', {'all': [['50'], ['rappel', 'rapel', 'rapp', 'abseil']]},
    'use two 50-meter double ropes to rappel from the anchors at the top of the Via Direita route', match='mentions', safety=True, anySubject=True)
add(28, [AREA, 'sector:bloco superior'], 'description', 'excellent routes for learning to place cams and wires',
    'This sector includes excellent routes for learning to place cams and wires, such as Fendinha and Diedro.', match='present')
LETTERS = {'força na verga': 'a', 'bloco superior': 'b', 'espinhaço': 'c', 'moedinhas': 'd', 'sector perdido': 'e',
           'vale de ordes': 'f', 'sérgio bruno 1': 'g', 'sérgio bruno 2': 'g', 'sector baieta': 'h'}
for item in out:
    container = item['path'][-2] if len(item['path']) >= 3 else None
    if container and container.split(':', 1)[1] in LETTERS:
        item['containerAliases'] = [LETTERS[container.split(':', 1)[1]]]  # printed "A / FORÇA NA VERGA" ... "H / BAIETA"
        item['aliasRoots'] = [AREA, 'area:espinhaço']
ROOTS = [AREA, 'sector:espinhaço', 'area:cabo da roca']
for item in out:
    if item['field'] == 'parent':
        item['roots'] = ROOTS  # placed anywhere under the area, the Espinhaço sector or the site, but not orphaned
for index, item in enumerate(out):
    item['id'] = f'cabo-{index + 1:04d}'
sys.stdout.write(''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in out))

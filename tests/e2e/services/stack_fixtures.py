"""Deterministic climbing evidence and an external model HTTP fixture.

Runs only on the qualification network. It does not import worker code, write
application tables, create review receipts, or make human approval decisions.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import json
import os
import threading
import sys
from PIL import Image, ImageDraw, ImageFont

ROOT = Path('/fixtures')
ROUTES = [('1', 'Moonlit Arete', '6a'), ('2', 'Sunlit Slab', '6b')]
# One dense climbing page crosses the production eight-evidence-item review
# boundary. All other pages retain the small fixture for bounded soak cost.
DENSE_WEB_ROUTES = ROUTES + [
    ('3', 'Granite Gate', '6c'), ('4', 'Ocean Traverse', '7a'),
    ('5', 'West Ridge', '5c'), ('6', 'Salt Corner', '6a+'),
    ('7', 'Tidal Crack', '6b+'), ('8', 'Wind Wall', '7b'),
    ('9', 'Harbour Steps', '5b'), ('10', 'Evening Pillar', '6c+'),
]
HEADERS = ['No.', 'Name', 'Grade', 'Style', 'Type', 'Sub Sector']
SOAK = os.environ.get('QUALIFICATION_SOAK_REPLAY') == '1'
WEB_PAGES = 121 if SOAK else 2
PDFS = [('qualification-topo.pdf', 20 if SOAK else 3)] + (
    [('linked-topo.pdf', 57), ('ursa-topo.pdf', 13), ('espinhaco-topo.pdf', 8),
     ('anchors-topo.pdf', 7), ('coastal-topo.pdf', 16), ('cliff-topo.pdf', 2)] if SOAK else [('linked-topo.pdf', 1)])
state = {'calls': 0, 'nextFault': None, 'sourceVersion': 1, 'requests': [], 'faults': [], 'faultsObserved': []}
lock = threading.Lock()


def generate():
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader

    ROOT.mkdir(exist_ok=True)
    (ROOT / 'expected-pages.json').write_text(json.dumps({'website': WEB_PAGES, 'pdfs': dict(PDFS)}))
    for filename, pages in PDFS:
        canvas = Canvas(str(ROOT / filename), pagesize=(600, 800), invariant=1)
        for page in range(1, pages+1):
            if pages > 1 and page == 2:
                # Deliberate scan-only climbing page exercises OCR, rather than
                # allowing every fixture to bypass preparation through native text.
                scan=Image.new('RGB',(1500,2000),'white')
                draw=ImageDraw.Draw(scan)
                font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',42)
                draw.text((110,90),f'SECTOR {page}: TEST CRAG {page}',font=font,fill='black')
                for row,(label,name,grade) in enumerate(ROUTES):
                    for x,text in [(110,label),(250,name),(1000,grade)]:
                        draw.text((x,250+row*70),text,font=font,fill='black')
                canvas.drawImage(ImageReader(scan),0,0,width=600,height=800)
                canvas.showPage()
                continue
            canvas.setFont('Helvetica', 16)
            canvas.drawString(45, 750, f'SECTOR {page}: TEST CRAG {page}')
            canvas.setFont('Helvetica', 12)
            for row, (label, name, grade) in enumerate(ROUTES):
                for x, text in [(45, label), (100, name), (335, grade)]:
                    canvas.drawString(x, 695-row*28, text)
            canvas.showPage()
        canvas.save()
    import pypdfium2
    with pypdfium2.PdfDocument(ROOT/'qualification-topo.pdf') as document:
        document[0].render(scale=1).to_pil().save(ROOT/'qualification-page.png')


def document(path):
    if path == '/robots.txt':
        return b'User-agent: *\nAllow: /\n', 'text/plain'
    if path == '/sitemap.xml':
        paths = ['/guide', '/sector'] + [f'/sector-{n:03d}' for n in range(3, WEB_PAGES+1)]
        return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
            f'<url><loc>http://fixture.rockingest.test{url}</loc></url>' for url in paths) + '</urlset>').encode(), 'application/xml'
    if path.lstrip('/') in dict(PDFS[1:]):
        return (ROOT / path.lstrip('/')).read_bytes(), 'application/pdf'
    if path == '/flora.pdf':
        # A request for this path is a relevance-filter regression.
        return b'%PDF-irrelevant-fixture', 'application/pdf'
    if path not in ['/guide', '/sector'] + [f'/sector-{n:03d}' for n in range(3, WEB_PAGES+1)]:
        return None
    rows = ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in
        [label, name, grade, 'Sport', 'Single', 'TEST CRAG']) + '</tr>'
        for label, name, grade in (DENSE_WEB_ROUTES if path == '/guide' else ROUTES))
    table = '<table><thead><tr>' + ''.join(f'<th>{h}</th>' for h in HEADERS) + '</tr></thead><tbody>' + rows + '</tbody></table>'
    downloads = ''.join(f'<a href="/{name}">Download the climbing topo and route list: {name}</a>' for name, _ in PDFS[1:])
    html = f'''<!doctype html><html lang="en"><head><title>Qualification climbing guide</title></head>
      <body><main><h1>TEST CRAG</h1><h2>Climbing routes</h2>{table}
      <nav><a href="/sector">Climbing sector</a><a href="/guide">Climbing guide</a></nav>
      <section><h2>Climbing topos</h2>{downloads}
      <a href="/linked-topo.pdf#duplicate">Same climbing topo</a></section>
      <section><h2>Botanical publications</h2><a href="/flora.pdf">Red list of vascular flora of Portugal</a></section>
      <footer>Climbing page {path}; fixture version {state['sourceVersion']}</footer></main></body></html>'''
    return html.encode(), 'text/html; charset=utf-8'


def fill(value, spec, root):
    while '$ref' in spec or 'anyOf' in spec:
        if '$ref' in spec:
            spec = root['$defs'][spec['$ref'].rsplit('/', 1)[-1]]
        else:
            if value is None and any(v.get('type') == 'null' for v in spec['anyOf']):
                return None
            spec = next(v for v in spec['anyOf'] if v.get('type') != 'null')
    if isinstance(value, dict):
        return {key: fill(value.get(key), field, root) for key, field in spec.get('properties', {}).items()}
    if isinstance(value, list):
        return [fill(item, spec['items'], root) for item in value]
    return value


def provider(payload):
    content = payload['messages'][-1]['content']
    prompt = content if isinstance(content, str) else '\n'.join(x['text'] for x in content if x['type'] == 'text')
    schema = payload.get('response_format', {}).get('json_schema', {}).get('schema')
    if schema and 'digit' in schema.get('properties', {}):
        return {'digit': 7}
    if '\nContext JSON:\n' in prompt:
        context, _ = json.JSONDecoder().raw_decode(prompt.split('\nContext JSON:\n', 1)[1])
        if 'candidates' in context:
            decisions = []
            for candidate in context['candidates']:
                expected={name for _,name,_ in DENSE_WEB_ROUTES}|{f'TEST CRAG {number}' for number in range(1,58)}
                assert candidate['displayName'] in expected,repr(candidate['displayName'])
                assert any(candidate['displayName'] in (cite.get('sourceText') or '') for cite in candidate['sourceCitations']),repr(candidate['sourceCitations'])
                decisions.append({'candidateId': candidate['id'], 'decision': 'approved',
                    'rationale': 'The named climbing fixture and its source citation agree.',
                    'checkedCitations': True, 'riskClass': 'medium', 'requiresHuman': True, 'confidence': 1})
            return {'schemaVersion': 'codex-candidate-decisions-v1', 'decisions': decisions}
        page = context['contexts'][0]
        count = page.get('deterministicCandidateCount', 0)
        actions = []
        for region in (page.get('pageArtifact', {}).get('ocrRegionSet') or {}).get('regions', []):
            action={'action': 'retain', 'regionId': region['regionId'], 'cropSha256': region['cropSha256'],
                'reason': 'The admitted text matches the deterministic climbing fixture.'}
            box=region['boundingBox']
            # Known pixels, not the parser's route inventory, determine the
            # visual transcript. The narrow crop must contain the printed row.
            if page.get('pageNumber')==2 and box['x']<.09 and box['x']+box['width']>.68:
                rows=[row for index,row in enumerate(ROUTES)
                    if box['y']<(.134+index*.035)<box['y']+box['height']]
                if rows:
                    action.update(action='ai_transcription',role='text',boundingBox=box,
                        text='\n'.join('  '.join(row) for row in rows),
                        reason='Read the known printed climbing rows from their source crop, preserving columns.')
            if not region.get('ordinaryProse'):
                heading=f'SECTOR {page.get("pageNumber")}: TEST CRAG {page.get("pageNumber")}'
                matching=next((item for item in region.get('hypotheses',[]) if item['text'].strip()==heading),None)
                if matching:
                    action.update(action='select_hypothesis',hypothesisId=matching['hypothesisId'],
                        reason='The selected OCR hypothesis agrees with the printed fixture heading.')
            actions.append(action)
        result = {'summary': {'overallAssessment': 'Climbing fixture matches its evidence.'},
            'findings': [], 'deterministicFeedback': [], 'warnings': [], 'passRecommendation': 'pass',
            'ocrActions': actions, 'visualReadings': [], 'mustReviewCandidateIds': [], 'confidence': 1,
            'candidateAudit': {'reviewedCandidateCount': count, 'acceptedCandidateCount': count,
                'suspectCandidateCount': 0, 'rejectedCandidateCount': 0},
            'checklist': {key: True for key in ['checkedEveryCandidate', 'checkedPageImage', 'checkedFalsePositiveRoutes',
                'checkedWrongGrades', 'checkedMalformedOcr', 'checkedMissingRows', 'checkedPlaceholderRows']}}
        result['checklist']['notes'] = []
        return fill(result, schema, schema)
    # Topo passes put their closed source context on its own final line.
    context = next(json.loads(line) for line in prompt.splitlines() if line.startswith('{"pageNumber":'))
    regions = [{'regionKey': region['regionKey'], 'decision': 'no_route_labels', 'labels': []}
               for region in context['imageRegions']]
    semantics = [{'sourceUnitKey': unit['key'], 'contextKind': 'none', 'notes': []} for unit in context.get('textUnits', [])]
    web = bool(context.get('sourceUrl'))
    page_routes = DENSE_WEB_ROUTES if web and context['pageNumber'] == 1 else ROUTES
    def fields(index):
        label, name, grade = page_routes[index]
        if web:
            return {'areaName': 'TEST CRAG', 'sectorName': 'TEST CRAG', 'sourceScope': '',
                'sourceColumns': [{'columnIndex': i, 'header': h, 'rawValue': v} for i, (h, v) in enumerate(zip(
                    HEADERS, [label, name, grade, 'Sport', 'Single', 'TEST CRAG']))]}
        return {'name': name, 'nameState': 'printed', 'grade': grade, 'label': label, 'gradeState': 'printed',
            'firstAscentState': 'absent', 'descriptionState': 'absent', 'labelState': 'printed',
            'sitStart': False, 'classification': '', 'description': '', 'firstAscent': '',
            'sectorName': f'TEST CRAG {context["pageNumber"]}', 'safetyWarnings': []}
    if context.get('units') is None:
        result = {'rows': [{'ordinal': i, 'fields': {'routeKind': 'sport_route' if web else 'boulder_problem', **fields(i)}}
            for i in range(len(page_routes))], 'headings': ['TEST CRAG','Climbing routes','Climbing topos','Botanical publications'] if web else [f'SECTOR {context["pageNumber"]}: TEST CRAG {context["pageNumber"]}'],
            'notes': [], 'imageRegions': regions}
    else:
        observations = []
        for unit in context['units']:
            if unit['kind'] == 'route_row':
                index = next(i for i, (_, name, _) in enumerate(page_routes) if name in unit['rawText'])
                observations.append({'sourceUnitKey': unit['key'], 'kind': 'sport_route' if web else 'boulder_problem',
                                     'fields': fields(index)})
            elif unit['kind'] == 'place_heading' and unit.get('fieldHints', {}).get('placeKind'):
                hints = unit['fieldHints']
                observations.append({'sourceUnitKey': unit['key'], 'kind': hints['placeKind'],
                    'fields': {'name': hints.get('name') or unit['rawText'],
                        **({'sectorNumber': hints['sectorNumber']} if 'sectorNumber' in hints else {})}})
        result = {'observations': observations, 'imageRegions': regions}
    if web:
        result['semantics'] = semantics
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/__state':
            return self.respond(state)
        if self.path == '/v1/models':
            return self.respond({'data': [{'id': 'qualification-climbing-model'}]})
        with lock:
            state['requests'].append(self.path)
        result = document(self.path.split('?', 1)[0])
        if not result:
            return self.respond({'error': 'not_found'}, 404)
        data, media = result
        self.send_response(200)
        self.send_header('Content-Type', media)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length < 32*1024*1024:
            return self.respond({'error': 'bounded_fixture_request_required'}, 400)
        payload = json.loads(self.rfile.read(length))
        if self.path == '/__control':
            with lock:
                state.update({k: v for k, v in payload.items() if k in ('nextFault', 'sourceVersion', 'faults')})
            return self.respond({'ok': True})
        if self.path != '/v1/chat/completions':
            return self.respond({'error': 'not_found'}, 404)
        with lock:
            state['calls'] += 1
            fault, state['nextFault'] = state['nextFault'], None
            if not fault and state['faults']:
                fault = state['faults'].pop(0)
            if fault:
                state['faultsObserved'].append({'fault': fault, 'call': state['calls']})
        if fault in ('rate_limit', 'unavailable', 'authentication'):
            return self.respond({'error': fault}, {'rate_limit': 429, 'unavailable': 503, 'authentication': 401}[fault])
        try:
            result = provider(payload)
            content = '{broken' if fault == 'malformed' else json.dumps(result)
            return self.respond({'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 100, 'total_tokens': 200}})
        except Exception as error:
            print(json.dumps({'fixtureError': type(error).__name__, 'message': str(error)[:500]}), flush=True)
            return self.respond({'error': 'unsupported_fixture_request'}, 500)


if __name__ == '__main__':
    generate()
    if '--generate-only' in sys.argv:
        raise SystemExit(0)
    threading.Thread(target=ThreadingHTTPServer(('0.0.0.0', 80), Handler).serve_forever, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()

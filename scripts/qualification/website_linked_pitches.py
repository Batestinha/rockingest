"""Read cited pitch prose from a website edition's sealed publisher PDFs."""
from collections import Counter, defaultdict
from hashlib import sha256
import math
import re
import resource
import subprocess
from tempfile import TemporaryFile
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile

from rockingest_engine import blobs
from rockingest_engine.web_sector_reading import normalized
from rockingest_engine.website_pitch_capture import MAX_BYTES, MAX_PAGES, owned_route_links, verified_route_records


RECIPE = 'publisher-numbered-pitch-prose-v1'
MAX_LAYOUT = 4 * 1024 * 1024
MAX_LINES = 4_000
NS = '{http://www.w3.org/1999/xhtml}'
HEADING = re.compile(r'^(\d{1,3}(?:\.[\da-z]+)?)\s*/\s+(.+)$', re.I)
PITCH = re.compile(r'^P\s*([1-9]\d?)[.:]\s*(.*)$', re.I)
JOINT = re.compile(r'^(?:and|e)\s+P\s*([1-9]\d?)[.:]\s*(.*)$', re.I)
GRADE = re.compile(r'^(?P<grade>[^\s].{0,47}?)\s+[-–—]\s+(?P<body>\S.*)$')
GRADE_WORDS = re.compile(r'[\dIVXABCabcасАВС/Oo?+\-() ,;.]+', re.I)
SUMMARY = re.compile(r'^(?:[1-9][abcас]?|[IVX]{1,4}|A[0-5])(?:[+?\-/]|\s*;)', re.I)
VARIANT = re.compile(r'^variante?\s+(?:[a-z]|\d+\.[\da-z]+)\b', re.I)
OTHER = re.compile(r'^(?:route development|história da via|gear:)\s*', re.I)
MOVEMENT = re.compile(r'\b(?:traverse\s+(?:to\s+the\s+)?(?:left|right)(?:\s*\(\d+(?:[.,]\d+)?\s*m\))?|straight\s+up|(?:move|go)\s+(?:to\s+the\s+)?(?:left|right)|finishing\s+on\s+a\s+slab(?:\s+to\s+the\s+top)?)(?!\w)', re.I)
PITCH_NAME = re.compile(r'\b(?:this|the) pitch (?:is )?(?:called|named|known as)\b|\b(?:lance|enfiada) (?:chamad[oa]|denominad[oa])\b', re.I)
INSTRUCTION = re.compile(
    r'^(?:start(?:s|ing)?|climb(?:s|ing)?|go|leave|follow|join(?:s)?|traverse|you can|begin(?:s)?|'
    r'from the|abseil|descend|this pitch|a rack with)\b', re.I)
ORDINAL_WORDS = ('first','second','third','fourth','fifth','sixth','seventh','eighth','ninth','tenth')
WRITTEN_ORDINAL = '|'.join(ORDINAL_WORDS)
ROUTE_NAME = r'(?P<name>[^,.;()]{2,100}?)'
END_NAME = r'(?=\s*[,.;()]|$)'
PITCH_NUMBER = r'P\s*(?P<pitch>[1-9]\d?)\b'
NON_ASSERTION = re.compile(r"\b(?:may|might|could|would|optionally|optional|if|unless|never|not|doesn['’]t)\b", re.I)
NAMED_RELATIONS = (
    ('shared_start', r'\bshares? the same start with\s+'+ROUTE_NAME+END_NAME, 'start', 'start'),
    ('shared_belay', r'\b(?:finishes? at|shares?) the same (?:bolted )?belay (?:of|with)\s+'+
     ROUTE_NAME+r'(?:\s+'+PITCH_NUMBER+r')?'+END_NAME, 'belay', 'belay'),
    ('finishes_at_belay', r"\bfinish(?:es|ing) at\s+"+ROUTE_NAME+r"['’]s\s+"+PITCH_NUMBER+r'\s+belay\b',
     'belay', 'belay'),
    ('joins_at_pitch_end', r'\bjoins? at the end of\s+'+ROUTE_NAME+r"(?:['’]s)?\s+(?P<ordinal>"+
     WRITTEN_ORDINAL+r') pitch(?:\s*\((?P<common>[^()]{0,80}\bcommon part)\))?', 'during_pitch', 'end'),
    ('joins_pitch', r'\b(?:join(?:s|ing)?)(?:\s+with)?\s+'+PITCH_NUMBER+r'\s+of\s+'+ROUTE_NAME+END_NAME, 'during_pitch', None),
    ('joins_pitch', r'\bjoin(?:s|ing)?\s+with\s+'+ROUTE_NAME+r'\s+'+PITCH_NUMBER+END_NAME, 'during_pitch', None),
    ('joins_after_pitch', r'\bjoins?\s+'+ROUTE_NAME+r'\s+after this pitch\b', 'after_pitch', None),
    ('uses_bolt', r'\bmaking use of the (?P<bolt>'+WRITTEN_ORDINAL+r') bolt of the (?P<ordinal>'+WRITTEN_ORDINAL+
     r') pitch of\s+'+ROUTE_NAME+r'(?=\s+and\b|\s*[,.;()]|$)', 'belay', 'bolt'),
    ('crosses_pitch', r'\bcrosses\s+'+ROUTE_NAME+r"(?:['’]s)?\s+(?:last|final) pitch\b", 'during_pitch', 'final_pitch'),
)


class PitchReadError(ValueError):
    pass


def bound_pdf_text():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_LAYOUT, MAX_LAYOUT))
    resource.setrlimit(resource.RLIMIT_AS, (400_000_000, 400_000_000))


def text_layout(raw, pages):
    if not raw.startswith(b'%PDF-') or not raw.rstrip().endswith(b'%%EOF'):
        raise PitchReadError('linked_pitch_document_incomplete_pdf')
    with TemporaryFile() as output:
        try:
            measured = subprocess.run(['pdftotext', '-bbox-layout', '-enc', 'UTF-8', '-f', '1',
                                       '-l', str(MAX_PAGES + 1), '-', '-'], input=raw, stdout=output,
                                      stderr=subprocess.DEVNULL, timeout=16, preexec_fn=bound_pdf_text)
        except subprocess.TimeoutExpired as error:
            raise PitchReadError('linked_pitch_text_deadline') from error
        if measured.returncode or output.tell() >= MAX_LAYOUT:
            raise PitchReadError('linked_pitch_document_unreadable')
        output.seek(0)
        try:
            tree = ElementTree.fromstring(output.read(MAX_LAYOUT))
        except ElementTree.ParseError as error:
            raise PitchReadError('linked_pitch_text_layout_invalid') from error
    frames = list(tree.iter(NS+'page'))
    if len(frames) != pages or not 1 <= pages <= MAX_PAGES:
        raise PitchReadError('linked_pitch_document_page_count_mismatch')
    lines = []
    for page, frame in enumerate(frames, 1):
        size = [float(frame.attrib[key]) for key in ('width', 'height')]
        if not all(math.isfinite(value) and 0 < value <= 20_000 for value in size):
            raise PitchReadError('linked_pitch_text_layout_limit')
        for line in frame.iter(NS+'line'):
            text = ' '.join(word.text or '' for word in line.findall(NS+'word')).strip()
            if not text:
                continue
            coords = [float(line.attrib[key]) for key in ('xMin', 'yMin', 'xMax', 'yMax')]
            if not all(map(math.isfinite, coords)) or len(lines) >= MAX_LINES or len(text) > 1024:
                raise PitchReadError('linked_pitch_text_layout_limit')
            lines.append({'page': page, 'pageSizePoints': [round(p, 3) for p in size],
                          'boxPoints': [round(p, 3) for p in coords], 'text': text})
    title = tree.findtext(f'{NS}head/{NS}title') or ''
    if len(title) > 400:
        raise PitchReadError('linked_pitch_text_layout_limit')
    return title, lines


def chapters(lines):
    boundaries = [(index, match) for index, line in enumerate(lines) if (match := HEADING.fullmatch(line['text']))]
    for position, (start, heading) in enumerate(boundaries):
        stop = boundaries[position+1][0] if position+1 < len(boundaries) else len(lines)
        end = start+1
        # A long all-caps heading may wrap inside its own printed text block.
        if end < stop and lines[end]['page'] == lines[start]['page'] and lines[end]['text'].isupper() and re.fullmatch(
                r'[^\W\d_]+(?:[ -][^\W\d_]+)*', lines[end]['text']):
            end += 1
        name = ' '.join([heading[2], *(line['text'] for line in lines[start+1:end])])
        body = lines[end:stop]
        prose_end = next((i for i, line in enumerate(body) if VARIANT.match(line['text']) or
                          (OTHER.match(line['text']) and not line['text'].casefold().startswith('gear:'))), len(body))
        prose = body[:prose_end]
        markers = [(i, match) for i, line in enumerate(prose) if (match := PITCH.fullmatch(line['text']))]
        if not markers:
            continue
        groups = [((int(marker[1]), int(join[1])) if (join := JOINT.fullmatch(marker[2])) else (int(marker[1]),))
                  for _, marker in markers]
        counts = Counter(number for group in groups for number in group)
        pitches = []
        joint = []
        for i, (offset, marker) in enumerate(markers):
            ordinals = groups[i]
            if any(counts[number] != 1 for number in ordinals):
                continue
            end_of_pitch = markers[i+1][0] if i+1 < len(markers) else len(prose)
            source = prose[offset:end_of_pitch]
            if len(source) > 16 or sum(len(line['text'])+1 for line in source)>16_000:
                continue
            if len(ordinals) == 2:
                if ordinals[1] > ordinals[0]:
                    joint.append({'ordinals':list(ordinals),'text':' '.join(line['text'] for line in source),'lines':source})
                continue
            grade = GRADE.fullmatch(marker[2])
            printed = grade['grade'] if grade and GRADE_WORDS.fullmatch(grade['grade']) else None
            text = ' '.join([grade['body'] if printed else marker[2], *(line['text'] for line in source[1:])]).strip()
            if text:
                pitches.append({'ordinal': ordinals[0], 'grade': printed, 'text': text, 'lines': source,
                                'movementQuotes': [move[0] for move in MOVEMENT.finditer(text)]})
        summaries = [line for line in prose[:markers[0][0]] if SUMMARY.match(line['text']) and ';' in line['text']]
        if pitches or joint:
            yield {'number': heading[1].casefold(), 'name': name, 'heading': lines[start:end],
                   'summaryGradeLines': summaries, 'pitches': sorted(pitches, key=lambda p:p['ordinal']),
                   'jointPitches':joint,'printedPitchOrdinals':[number for group in groups for number in group]}


def named_peers(peers):
    result = defaultdict(list)
    for entry in peers:
        if entry['name']:
            result[normalized(entry['name'])].append(entry)
    return result


def target_citation(entry):
    return {'number':entry['label'],'name':entry['name'],
            'catalogueCitations':[row['citation'] for row in entry['table']]}


def qualified_clause(text, found):
    prefix = re.split(r'[.;!?]', text[:found.start()])[-1]
    following = text[found.end():].lstrip()
    return not NON_ASSERTION.search(prefix) and not re.match(r',?\s*(?:if|unless)\b', following,re.I)


def source_relationships(text, peers):
    """Preserve only explicit relations and uniquely named neighbours in this scope."""
    phrases = (
        ('shared_final_pitch', r'\bcommon final pitch with\s+([^.;]+)'),
        ('shared_part_with_exception', r'\bshares (?:de|the) same line as\s+([^,.;]+),\s*(except\b[^.]+)'),
        ('exit_alternatives', r'\bexit (?:the wall )?(?:via|by)\s+([^.]+)'),
    )
    possible = named_peers(peers)
    relations = []
    for kind, grammar in phrases:
        found = re.search(grammar, text, re.I)
        if not found:
            continue
        target = normalized(found[1])
        if kind == 'exit_alternatives':
            matches = []
            for option in re.split(r',\s*|\s+or\s+', found[1], flags=re.I):
                wording = re.fullmatch(r'(.+?)(?:\s*\(([^()]+)\))?', option.strip())
                choices = possible.get(normalized(wording[1]), []) if wording else []
                if len(choices) != 1:
                    matches = []
                    break
                matches.append((choices[0], wording[2]))
        else:
            choices = possible.get(target, [])
            if len(choices) != 1 or not qualified_clause(text,found):
                continue
            matches = [(choices[0], None)]
        if matches:
            relations.append((found.start(), {'kind': kind, 'quote': found[0],
                              'targets': [{**target_citation(entry),**({'printedGrade':grade} if grade else {})}
                                          for entry,grade in matches],
                              **({'exceptionQuote':found[2]} if kind=='shared_part_with_exception' else {}),
                              **({'targetPosition':'final_pitch'} if kind=='shared_final_pitch' else {})}))
    for kind, grammar, source_position, target_position in NAMED_RELATIONS:
        for found in re.finditer(grammar,text,re.I):
            candidates = possible.get(normalized(found['name']),[])
            if len(candidates)!=1 or not qualified_clause(text,found):
                continue
            named, = candidates
            details = found.groupdict()
            target = target_citation(named)
            if ordinal := details.get('ordinal'):
                target['pitchOrdinal'] = ORDINAL_WORDS.index(ordinal.casefold())+1
            if details.get('pitch'):
                target['pitchOrdinal'] = int(details['pitch'])
            if bolt := details.get('bolt'):
                target['boltOrdinal'] = ORDINAL_WORDS.index(bolt.casefold())+1
            relations.append((found.start(),{'kind':kind,'quote':found[0],'sourcePosition':source_position,
                'targets':[target],**({'targetPosition':target_position} if target_position else {}),
                **({'sharedSection':True} if details.get('common') else {})}))
    return [relation for _,relation in sorted(relations,key=lambda item:item[0])]


def joint_relationship(group, peers):
    found = re.fullmatch(r'P\s*[1-9]\d?[.:]\s+(?:and|e)\s+P\s*[1-9]\d?[.:]\s+are common with\s+'+ROUTE_NAME+r'\.?',
                         group['text'],re.I)
    choices = named_peers(peers).get(normalized(found['name']), []) if found else []
    if len(choices)!=1:
        return []
    target, = choices
    return [{'kind':'shared_pitches','quote':found[0],'sourcePitchOrdinals':group['ordinals'],
             'targets':[target_citation(target)]}]


def ordinal_without_name(pitch):
    if PITCH_NAME.search(pitch['text']):
        return False
    if 'ordinals' in pitch:
        return any(relation['kind']=='shared_pitches' for relation in pitch['relationships'])
    return bool(INSTRUCTION.match(pitch['text']))


def document_bytes(archive, item):
    sha, size, pages = (item.get(key) for key in ('sha256', 'sizeBytes', 'pages'))
    final_url = item.get('finalUrl')
    try:
        final = urlsplit(final_url if isinstance(final_url, str) else '')
    except ValueError as error:
        raise PitchReadError('linked_pitch_document_receipt_invalid') from error
    if (not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha) or type(size) is not int or
            not 0 < size <= MAX_BYTES or type(pages) is not int or not 1 <= pages <= MAX_PAGES or
            final.scheme not in ('http', 'https') or not final.hostname or final.username or final.password):
        raise PitchReadError('linked_pitch_document_receipt_invalid')
    try:
        member = archive.getinfo('sha256/'+sha)
    except KeyError as error:
        raise PitchReadError('linked_pitch_document_bytes_missing') from error
    if member.file_size != size:
        raise PitchReadError('linked_pitch_document_size_mismatch')
    try:
        raw = archive.read(member)
    except (BadZipFile, RuntimeError) as error:
        raise PitchReadError('linked_pitch_document_unreadable_member') from error
    if sha256(raw).hexdigest() != sha:
        raise PitchReadError('linked_pitch_document_digest_mismatch')
    return raw


def chapter_key(number, name):
    words = normalized(name)
    if '.' in number:
        variant = re.fullmatch(r'(.+?) (?:free variant|variante livre|variant|variante)', words)
        if variant:
            words = variant[1] + ' variant'
    return number.casefold(), words


def bind_document(title, readings, entries, direct, document_urls):
    by_heading = defaultdict(list)
    for section in readings:
        by_heading[chapter_key(section['number'], section['name'])].append(section)
    scope = defaultdict(list)
    for witness in direct:
        key = witness['place'], witness['collection'], witness['sourceSectorId']
        if witness['name'] and len(by_heading[chapter_key(witness['number'], witness['name'])]) == 1:
            scope[key].append(witness)
    if not scope:
        return []
    result = []
    peers_by_scope = defaultdict(list)
    for entry in entries:
        if not entry['name'] or not (records := verified_route_records(entry, document_urls)):
            continue
        record = records[0]
        peers_by_scope[entry['place'], record['collection'], record['sourceSectorId']].append((entry, record['sourceRowId']))
    for key, witnesses in scope.items():
        peers = peers_by_scope[key]
        catalogue = [entry for entry, _ in peers]
        headings = Counter(chapter_key(peer['label'], peer['name']) for peer in catalogue)
        indirect = len(scope) == 1 and len(witnesses) >= 2 and f' {normalized(key[0])} ' in f' {normalized(title)} '
        for entry, row_id in peers:
            own = [ref for ref in witnesses if ref['sourceRowId'] == row_id]
            heading = chapter_key(entry['label'], entry['name'])
            if (not own and not indirect) or len(by_heading[heading]) != 1 or headings[heading] != 1:
                continue
            chapter, = by_heading[heading]
            other_routes = [peer for peer in catalogue if peer is not entry]
            pitches = [{**pitch, 'relationships': source_relationships(pitch['text'], other_routes)} for pitch in chapter['pitches']]
            joint = [{**group,'relationships':joint_relationship(group,other_routes)} for group in chapter['jointPitches']]
            result.append((entry, {**chapter, 'pitches': pitches, 'title': title,
                                   'jointPitches':joint,'routeIdentity':{'number':entry['label'],'name':entry['name'],
                                       'place':entry['place'],'collection':key[1],'sourceSectorId':key[2],'sourceRowId':row_id},
                                   'binding': 'direct_publisher_row_link' if own else 'same_named_sector_and_unique_chapter',
                                   'publisherLinks': own or witnesses[:2], 'catalogueCitations': [row['citation'] for row in entry['table']]}))
    return result


def corroborate_continuation(readings, photographic_hold, frame):
    """Use a PDF's ordered words to describe a held photo fork without sealing it."""
    if len(readings) != 1 or photographic_hold.get('code') != 'unresolved_traverse_continuation':
        return None
    prefix = photographic_hold.get('pitchSegments', [])
    ordinal = len(prefix)
    if not ordinal or ordinal not in photographic_hold.get('traversePitches', []):
        return None
    reading, = readings
    pitches = {pitch['ordinal']: pitch for pitch in reading['pitches']}
    before, after = pitches.get(ordinal), pitches.get(ordinal+1)
    if not before or not after or not any(word.lower() == (pitches.get(i, {}).get('grade') or '').lower()
            for i, word in enumerate(photographic_hold.get('gradeWitnesses', []), 1) if word):
        return None
    traverse = next((quote for quote in before['movementQuotes'] if quote.lower().startswith('traverse left')), None)
    expected = [quote.lower() for quote in after['movementQuotes']]
    if (not traverse or prefix[-1][0][0] <= prefix[-1][-1][0] or len(expected) < 3 or expected[:2] != ['straight up', 'move left'] or
            not expected[2].startswith('finishing on a slab')):
        return None
    width, height = frame
    compatible = []
    for i, path in enumerate(photographic_hold.get('possibleContinuations', [])):
        if len(path) < 2 or path[0] != prefix[-1][-1]:
            continue
        x, y = path[0]
        for u, v in path[1:]:
            rise = (y-v)*height
            drift = abs(u-x)*width
            if rise >= .02*height or drift >= .02*height:
                if rise >= .02*height and drift <= .4*rise:
                    compatible.append(i)
                break
    return {'code': 'linked_pitch_final_turn_and_finish_unverified',
            'photoOriginalSha256': photographic_hold['originalSha256'],
            'documentSha256': reading['document']['sha256'], 'afterPhotographedPitch': ordinal,
            'linkedTraverseQuote': traverse, 'linkedNextPitch': after,
            'initialAscentCandidateIndices': compatible}


def read_linked_pitches(archive, manifest, documents, entries, *, layouts=None):
    links = owned_route_links(documents, entries)
    for entry in entries:
        entry.pop('linkedPitchReadings', None)
        entry.pop('linkedPitchHolds', None)
        entry.pop('linkedHistoryReadings', None)
        entry.pop('linkedHistoryHolds', None)
    if not links:
        return []
    assets = defaultdict(list)
    for item in manifest.get('linkedPitchDocuments', []):
        if isinstance(item, dict) and isinstance(url := item.get('requestedUrl'), str) and url in links:
            assets[url].append(item)
    holds = []
    for url, direct in links.items():
        candidates = assets[url]
        try:
            if not candidates:
                raise PitchReadError('linked_pitch_document_bytes_missing')
            if len(candidates) != 1:
                raise PitchReadError('linked_pitch_document_receipt_ambiguous')
            item, = candidates
            if item.get('code') in ('linked_pitch_document_capture_limit', 'linked_pitch_document_capture_failed'):
                raise PitchReadError(item['code'])
            raw = document_bytes(archive, item)
            title, lines = text_layout(raw, item['pages'])
            if not lines:
                raise PitchReadError('linked_pitch_document_no_text_layer')
            bound = bind_document(title, list(chapters(lines)), entries, direct, {doc['url'] for doc in documents})
            if not bound:
                raise PitchReadError('linked_pitch_numbered_chapter_unverified')
        except PitchReadError as error:
            hold = {'code': str(error), 'requestedUrl': url}
            reason = candidates[0].get('reason') if candidates else None
            if isinstance(reason, str) and re.fullmatch(r'[a-zA-Z0-9_]{1,70}', reason):
                hold['captureReason'] = reason
            holds.append({**hold, 'publisherRows': direct})
            by_row = {(row['place'], row['number'], row['name']): row for row in direct}
            for entry in entries:
                if reference := by_row.get((entry['place'], entry['label'], entry['name'])):
                    entry.setdefault('linkedPitchHolds', []).append({**hold, 'publisherLinks': reference['links']})
            continue
        reference = {key: item[key] for key in ('requestedUrl', 'finalUrl', 'sha256', 'sizeBytes', 'pages')}
        if item.get('supplementSha256'):
            reference.update({key:item[key] for key in ('supplementSha256','httpStatus','capturedAt')})

        if layouts is not None and reference['sha256'] not in layouts:
            if blobs.put(raw)!=reference['sha256']:
                raise ValueError('linked_pitch_document_storage_digest_mismatch')
            by_page = defaultdict(list)
            for line in lines:
                by_page[line['page']].append(line['text'])
            layouts[reference['sha256']] = {'title':title,'pageText':{page:'\n'.join(text) for page,text in by_page.items()}}
        for entry, proof in bound:
            entry.setdefault('linkedPitchReadings', []).append({'recipe': RECIPE, 'document': reference, **proof})
        from website_linked_history import observations as development_observations
        for entry,proof,verified in development_observations(lines,bound):
            entry.setdefault('linkedHistoryReadings' if verified else 'linkedHistoryHolds',[]).append(
                {'recipe':'publisher-route-development-v1','document':reference,**proof})
    return holds

"""One grade per climb: a printed variant with its own grade is its own climb, linked to the main line.

Guides print a line's alternatives beside its grade: "Sit start … Stand start swinging from crimps is 7a+" (Karma da
Serra, Peninha p18), a CS grade column, "Straight exit is 6b+", "7b without using the pocket". The readers state every
printed grade as a grade claim of the one problem, and the owner kept one of them, so Karma da Serra showed its stand
start's 7a+ instead of the line's 7c (user report 2026-11-10). User decisions 2026-11-10:

- the problem keeps the main line's grade; each printed variant with its own grade becomes a problem of its own, named
  "<name> (<printed qualifier>)", in the same boulder, linked to the main problem as its variant;
- the detailed entry wins over an overview page that lists a different grade; the overview's grade is kept as a finding;
- "CS" printed in a grade cell is the sit-start note, not part of the grade;
- a grade the cited text does not print is a misreading: it is withdrawn and recorded, not guessed;
- what the page does not settle (two grades and no printed qualifier) shows no grade and is recorded for review.

Nothing a person decided is touched. The plan is a pure function of the claims, so a dry run lists every change.
"""
import re

FINDING_FIELD = 'source_grade_finding'
VARIANT_NOTE = "A variant the guide prints beside this climb's line, with its own grade: a climb of its own, linked to the line."
MOVED_REASON = "The guide prints this grade for a variant of the climb, not for its line; the variant is now a climb of its own."
FORMAT_REASON = 'The guide prints the sit-start note in the grade cell; the grade is the value without it.'
OVERVIEW_REASON = "An overview page lists another grade; the climb's detailed entry wins and the overview's grade is kept as a finding."
MISREAD_REASON = 'The cited text does not print this grade: a misreading, withdrawn and kept as a finding.'
UNCLEAR_REASON = 'The guide prints several grades for this climb without saying which line each belongs to; no grade until reviewed.'
RESOLVED_REASON = "The guide's grades for this climb are now each filed under the line they belong to."
# The variant's link to its main climb, as a source claim naming the main climb's source subject. The owner reads it
# as PROBLEM.variantOfId (same boulder, no chains; sidecar-da, schema 14).
VARIANT_FIELD = 'source_variant_of'
# An overview record names the overview or list it compares with ("The sector overview lists…", "A lista indica…").
OVERVIEW = r'\boverview\b|vis[aã]o geral|\ba lista indica|\bthe list\b'

GRADE = r'(?:[3-9][abcABC]\+?(?:/[abcABC]?\d?[abcABC]\+?)?|[3-9]\+?|V\d{1,2}\+?|V[+-]?|VI{0,3}\+?|IV\+?|I{1,3}\+?)'
_TOKEN = re.compile(rf'^{GRADE}$')
_NOTE = re.compile(r'^\s*(?:CS|SS|C\.S\.)\s+(.+?)\s*$', re.I)
_SENTENCES = re.compile(r'(?<=[.!?])\s+|\n+')
_IS = re.compile(rf'^(?P<q>.+?)\s+(?:is|é|=)\s+(?:a\s+)?(?P<g>{GRADE})\s*[.!]*$', re.I)
_PAREN = re.compile(rf'(?P<q>[^.,;()]+?)\s*\((?P<g>{GRADE})\)', re.I)
_LEAD = re.compile(rf'^(?P<g>{GRADE})\s+(?P<q>(?:without|with|using|sem|com|se)\b.+?)\s*[.!]*$', re.I)
_CS_TEXT = re.compile(rf'\b(?:CS|SS|C\.S\.)\s+(?P<g>{GRADE})(?![\w+?])', re.I)
START_LABELS = ((r'\b(stand|standing|em p[ée]|de p[ée])\b', 'stand start'), (r'\b(sit|sentad[oa]|cs)\b', 'sit start'),
                (r'\b(crouch|agachad[oa])\b', 'crouch start'), (r'\b(low|lower|baix[oa]s?|bottom)\b', 'low start'),
                (r'\bstatic\b', 'static start'))
START_PHRASES = ((r'\bstand(ing)? start|in[ií]cio em p[ée]', 'stand start'), (r'\bsit start|in[ií]cio sentado|come[cç]\w* sentado', 'sit start'),
                 (r'\bcrouch start|in[ií]cio agachado', 'crouch start'), (r'\blow(er)? start|in[ií]cio (mais )?baixo', 'low start'),
                 (r'\bstatic start', 'static start'))
_TARGET_LABELS = ((r'stand', 'stand start'), (r'(^|[^a-z])(sit|cs)|cs\d|grau-cs|csgrade|gradecs|-cs$|cs$', 'sit start'),
                  (r'baixas|low', 'low start'), (r'crouch', 'crouch start'))


def bare(value):
    """The grade without a sit-start note printed in its cell, and whether there was one."""
    value = re.sub(r'[º°]$', '', (value or '').strip())
    match = _NOTE.match(value)
    if match and _TOKEN.match(match.group(1).strip()):
        return match.group(1).strip(), True
    return value, False


def _same(a, b):
    return a.strip().casefold() == b.strip().casefold()


def label_of(qualifier):
    """How the variant is named: the start it names, or the printed qualifier."""
    text = ' '.join(qualifier.split()).strip(' ,;:-')
    for pattern, label in START_PHRASES:
        if re.search(pattern, text, re.I):
            return label
    head = re.split(r'\b(with|from|on|com|na|no|swinging|using|without)\b', text, maxsplit=1, flags=re.I)[0]
    if re.search(r'\bstart\b|in[ií]cio|come[cç]', head, re.I) or len(head.split()) <= 2:
        for pattern, label in START_LABELS:
            if re.search(pattern, head, re.I):
                return label
    text = re.sub(r'^(possível|possible)\s+', '', text, flags=re.I)
    return (text[:1].lower() + text[1:])[:60]


def printed_variants(description):
    """(grade, qualifier, sentence) for every sentence that gives a variant its own grade."""
    found = []
    for sentence in _SENTENCES.split(description or ''):
        sentence = sentence.strip()
        if not sentence:
            continue
        for pattern in (_IS, _LEAD):
            match = pattern.match(sentence)
            if match:
                found.append((match.group('g'), match.group('q'), sentence))
                break
        else:
            for match in _PAREN.finditer(sentence):
                found.append((match.group('g'), match.group('q'), sentence))
    return found


def _plain_index(text):
    import unicodedata
    chars, index = [], []
    for position, char in enumerate(text or ''):
        for part in unicodedata.normalize('NFD', char):
            if part.isalnum():
                chars.append(part.lower()); index.append(position)
    return ''.join(chars), index


def printed_after_name(text, name):
    """Exact grade tokens in this entry; OCR character substitutions need an image reading."""
    entry = _entry_text(text, name)
    if entry is None:
        return None
    return {match.group(0).casefold() for match in re.finditer(rf'(?<![\w+]){GRADE}(?![\w])', entry)}


def _entry_text(text, name):
    """Only this named entry can assign a start qualifier, never the next climb's CS grade.

    The printed text can contain a whole catalogue paragraph. Image-reading notes
    already belong to one claim and are handled separately, without OCR repair.
    """
    plain, index = _plain_index(text)
    wanted, _ = _plain_index(name)
    at = plain.find(wanted) if len(wanted) >= 4 else -1
    if at < 0:
        return None
    end = index[at + len(wanted) - 1] + 1
    return re.split(r'(?:^|[\s.])\d{1,3}\.\s*(?=\S)', text[end:], maxsplit=1)[0][:300]


def plan(claims, description='', alternatives=(), name=''):
    """claims: [{id, value, page, target, text}] of one problem's current string grades; alternatives: its
    source_alternatives grade facts [{id, explanation, values, page}]. Returns what each fact becomes."""
    out = {'format': [], 'misread': [], 'overview': [], 'variants': [], 'moved': [], 'unclear': [], 'redundant': [], 'deferred': [], 'main': None}
    claims = [{**claim, 'bare': bare(claim['value'])[0], 'noted': bare(claim['value'])[1]} for claim in claims]
    for claim in claims:
        if claim['noted']:
            out['format'].append(claim)
    # A grade the cited line does not print, where it prints other grades after the climb's name, is a misreading.
    kept = []
    for claim in claims:
        printed = printed_after_name(claim.get('text') or '', name or '')
        described = any(_same(grade, claim['bare']) for grade, _, _ in printed_variants(description))
        mismatch = printed and not described and claim['bare'].casefold() not in printed and claim['value'].casefold() not in printed
        locator = (claim.get('citation') or {}).get('locator') or {}
        visual = locator.get('evidenceKind') == 'visual' or locator.get('imageSha256')
        garbled_v = re.fullmatch(r'V\d{1,2}\+?', claim['bare'], re.I) and re.search(
            r'\bV[OISE]\b', _entry_text(claim.get('text') or '', name) or '', re.I)
        if garbled_v or mismatch and (visual or claim.get('verification_note')):
            # An OCR paragraph cannot disprove a separate native image reading.
            # Missing/garbled evidence is a reread task, not permission to erase
            # a claim or to select another printed number as its replacement.
            out['deferred'].append(claim)
        elif mismatch:
            out['misread'].append(claim)
        else:
            kept.append(claim)
    if out['deferred']:
        out.update(format=[], misread=[], deferred=claims)
        return out
    if not kept:
        return out
    pages = {}
    for claim in kept:
        pages.setdefault(claim['page'], []).append(claim)
    values = {c['bare'].casefold() for c in kept}
    complete = [page for page, members in pages.items() if {c['bare'].casefold() for c in members} == values]
    if not complete:
        # Retained facts do not declare reliable caption/detail provenance. No
        # number of duplicate caption claims or page order establishes priority.
        # A future image interpretation can resolve it under the source policy.
        out.update(format=[], deferred=kept)
        return out
    entry_page = complete[0]
    entry = pages[entry_page]
    variants = {}  # bare grade (casefold) -> (label, sentence)
    for grade, qualifier, sentence in printed_variants(description):
        if any(_same(c['bare'], grade) for c in entry):
            variants.setdefault(grade.casefold(), (label_of(qualifier), sentence))
    if not variants:
        for claim in entry:
            target = (claim.get('target') or '').lower().rsplit(':', 1)[-1]
            for pattern, label in _TARGET_LABELS:
                if re.search(pattern, target):
                    variants.setdefault(claim['bare'].casefold(), (label, None))
                    break
    if not variants:
        for claim in entry:
            if claim['noted']:
                variants.setdefault(claim['bare'].casefold(), ('sit start', claim['value']))
            # A scoped native image reading can retain the literal CS clause in
            # its note even when sourceText is only the printed problem number.
            # Move only an existing grade claim equal to that clause; never
            # manufacture the grade from a note or turn VS/VO/VE into digits.
            for match in _CS_TEXT.finditer('' if claim.get('uncertain') else claim.get('verification_note') or ''):
                if _same(claim['bare'], match.group('g')):
                    variants.setdefault(claim['bare'].casefold(), ('sit start', match.group(0)))
    if not variants:
        for claim in kept:
            for match in _CS_TEXT.finditer(_entry_text(claim.get('text') or '', name) or ''):
                if any(_same(c['bare'], match.group('g')) for c in entry):
                    variants.setdefault(match.group('g').casefold(), ('sit start', match.group(0)))
    values = {c['bare'].casefold() for c in entry}
    if len(values) == 1:
        variants = {}
    mains = values - set(variants)
    if len(values) > 1 and (len(mains) != 1 or not variants):
        out['unclear'] = list(kept)
        return out
    main = next(iter(mains)) if mains else None
    if main is None:
        out['unclear'] = list(kept)
        return out
    out['main'] = main
    labels = {}
    for grade, (label, sentence) in variants.items():
        labels.setdefault(label, []).append(grade)
    for grade, (label, sentence) in sorted(variants.items()):
        if len(labels[label]) > 1:  # two variants that start alike: name each by what it prints
            printed = [q for g, q, s in printed_variants(description) if g.casefold() == grade]
            label = label_of(printed[0]) if printed else f'{label} {grade}'
            if len([1 for l in labels if l == label]) > 1 or label in [v['label'] for v in out['variants']]:
                label = f'{label} ({grade})'
        members = [c for c in entry if c['bare'].casefold() == grade]
        out['variants'].append({'grade': members[0]['bare'], 'label': label, 'sentence': sentence, 'claims': members})
        out['moved'].extend(members)
    # A noted grade moved to its variant must not also be copied back to the
    # main line by the grade-cell formatting pass.
    moved = {claim['id'] for claim in out['moved']}
    out['format'] = [claim for claim in out['format'] if claim['id'] not in moved]
    for page, page_claims in pages.items():
        if page == entry_page:
            continue
        for claim in page_claims:
            if claim['bare'].casefold() != main and claim['bare'].casefold() not in variants:
                out['overview'].append(claim)
    known = values | {c['bare'].casefold() for c in kept}
    for alternative in alternatives:
        explanation = alternative.get('explanation') or ''
        printed = [v for v in alternative.get('values') or [] if v]
        if re.search(OVERVIEW, explanation, re.I) and alternative.get('page') != entry_page:
            out['overview'].append({**alternative, 'value': '/'.join(printed), 'bare': '/'.join(printed), 'alternative': True})
        elif printed and all(bare(v)[0].casefold() in known for v in printed):
            out['redundant'].append(alternative)
    return out


def _alternatives(db, version_id, key):
    rows = db.execute("""SELECT f.*,(f.citation->>'pageNumber')::int AS page FROM facts f WHERE f.version_id=%s AND f.subject_key=%s
        AND f.field='grade' AND jsonb_typeof(f.value)='object' AND NOT f.superseded AND NOT f.removed""", (version_id, key)).fetchall()
    return [{**row, 'explanation': row['value'].get('explanation'),
             'values': [a.get('value') for a in row['value'].get('alternatives') or [] if isinstance(a, dict)]} for row in rows]


def candidates(db, version):
    """Each problem with two or more distinct current string grades, or an overview conflict record, and its plan."""
    rows = db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS subject_id,(f.citation->>'pageNumber')::int AS page,
            f.citation->'locator'->>'target' AS target,f.citation->>'sourceText' AS text,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') AS delivered
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND f.field='grade' AND f.subject_kind IN ('problem','route') AND jsonb_typeof(f.value)='string'
        AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
        ORDER BY f.subject_key,f.id""", (version['id'],)).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row['subject_key'], []).append({**row, 'value': row['value']})
    for key, claims in grouped.items():
        alternatives = _alternatives(db, version['id'], key)
        distinct = {bare(c['value'])[0].casefold() for c in claims}
        noted = any(bare(c['value'])[1] for c in claims)
        if len(distinct) < 2 and not noted and not any(re.search(OVERVIEW, a['explanation'] or '', re.I) for a in alternatives):
            continue
        description = db.execute("""SELECT string_agg(value#>>'{}',' ') AS text FROM facts WHERE version_id=%s AND subject_key=%s
            AND field='description' AND NOT superseded AND NOT removed""", (version['id'], key)).fetchone()['text'] or ''
        yield key, claims, plan(claims, description, alternatives, claims[0]['subject_name'])


def _variant_entity(db, version, main, label):
    from psycopg.types.json import Jsonb
    from . import fact_revisions
    from .db import stable_id
    name = f"{main['name']} ({label})"
    key = stable_id(version['id'], 'grade-variant', main['key'], label)
    path = [*(main['identity_path'] or [])[:-1], 'problem:' + name.casefold()]
    db.execute('''INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
        VALUES(%s,%s,%s,%s,'',%s,%s,%s) ON CONFLICT DO NOTHING''',
               (key, version['id'], main['kind'], name, main['parent_key'], Jsonb(path), Jsonb(main['citation'])))
    fact_revisions.bind_subject(db, str(version['source_id']), {'key': key})
    from .source_integrity import _subject_of
    return _subject_of(db, key)


def _finding(db, version, entity, fact, kind, extra):
    from .source_integrity import _copy_fact
    value = {'schemaVersion': 1, 'kind': kind, 'printed': fact.get('value'), 'page': fact.get('page'), **extra}
    return _copy_fact(db, version, {**fact, 'field': FINDING_FIELD, 'value': value}, entity, f'grade-finding:{kind}:{fact["id"]}',
                      {'overview': OVERVIEW_REASON, 'misread': MISREAD_REASON, 'unclear': UNCLEAR_REASON}[kind])


def apply(db, version):
    """Carry out every plan; returns the changed fact ids (delivered in batches)."""
    from .source_integrity import _copy_fact, _deliver_batches, _subject_of, _withdraw_fact, NAME_NOTE_FIELD
    changed = []
    for key, claims, result in list(candidates(db, version)):
        if result['deferred']:
            continue
        main = _subject_of(db, key)
        if not main:
            continue
        # Only what Rockexplorer holds is sent: a problem none of whose grades was delivered (a source not yet
        # published) is corrected here and goes out as it now stands when its source is published. The owner
        # refuses a withdrawal for a record it never had (2026-11-10, desertos and tubarão).
        held = any(claim['delivered'] for claim in claims)
        mark = len(changed)
        observation = {c['id']: c for c in claims}
        for claim in result['format']:
            changed.append(_copy_fact(db, version, {**claim, 'value': claim['bare']}, main, f'grade-format:{claim["id"]}', FORMAT_REASON))
            note = {'schemaVersion': 1, 'printed': 'CS', 'meaning': 'sit start', 'characteristic': 'SIT_START', 'printedGrade': claim['value']}
            changed.append(_copy_fact(db, version, {**claim, 'field': NAME_NOTE_FIELD, 'value': note}, main,
                                      f'grade-format-note:{claim["id"]}', FORMAT_REASON))
            changed.append(_withdraw_fact(db, observation[claim['id']], main['subject_id'], FORMAT_REASON))
        for claim in result['misread']:
            changed.append(_finding(db, version, main, claim, 'misread', {'citedText': (claim.get('text') or '')[:500]}))
            changed.append(_withdraw_fact(db, observation[claim['id']], main['subject_id'], MISREAD_REASON))
        for claim in result['unclear']:
            changed.append(_finding(db, version, main, claim, 'unclear', {}))
            changed.append(_withdraw_fact(db, observation[claim['id']], main['subject_id'], UNCLEAR_REASON))
        for claim in result['overview']:
            source = claim if claim.get('alternative') else observation[claim['id']]
            changed.append(_finding(db, version, main, {**claim, 'value': claim['bare']}, 'overview', {'entryGrade': result['main']}))
            if claim.get('alternative'):
                row = db.execute('SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.id=%s',
                                 (claim['id'],)).fetchone()
                if row:
                    changed.append(_withdraw_fact(db, row, main['subject_id'], OVERVIEW_REASON))
            elif not source.get('removed'):
                changed.append(_withdraw_fact(db, source, main['subject_id'], OVERVIEW_REASON))
        for alternative in result['redundant']:
            row = db.execute('SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.id=%s',
                             (alternative['id'],)).fetchone()
            if row:
                changed.append(_withdraw_fact(db, row, main['subject_id'], RESOLVED_REASON))
        if result['variants']:
            relation = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND field='subject_relation'
                AND value->>'relation'='parent' AND NOT superseded AND NOT removed ORDER BY id LIMIT 1""", (version['id'], key)).fetchone()
            name_fact = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND field='name' AND NOT superseded
                AND NOT removed ORDER BY id LIMIT 1""", (version['id'], key)).fetchone()
            for variant in result['variants']:
                entity = _variant_entity(db, version, main, variant['label'])
                origin = f'grade-variant:{key}:{variant["label"]}'
                template = variant['claims'][0]
                changed.append(_copy_fact(db, version, {**(name_fact or template), 'field': 'name', 'value': entity['name']}, entity,
                                          origin + ':name', VARIANT_NOTE))
                changed.append(_copy_fact(db, version, {**template, 'value': variant['grade']}, entity, origin + ':grade', VARIANT_NOTE))
                if variant['sentence']:
                    changed.append(_copy_fact(db, version, {**template, 'field': 'description', 'value': variant['sentence']}, entity,
                                              origin + ':description', VARIANT_NOTE))
                if relation:
                    changed.append(_copy_fact(db, version, relation, entity, origin + ':parent', VARIANT_NOTE))
                link = {'schemaVersion': 1, 'mainSourceSubjectId': str(main['subject_id']), 'qualifier': variant['label'],
                        'printed': variant['sentence']}
                changed.append(_copy_fact(db, version, {**template, 'field': VARIANT_FIELD, 'value': link}, entity,
                                          origin + ':variant-of', VARIANT_NOTE))
                for claim in variant['claims']:
                    changed.append(_withdraw_fact(db, observation[claim['id']], main['subject_id'], MOVED_REASON))
        if not held:
            del changed[mark:]
    changed.extend(kept_mains(db, version))
    changed.extend(restore_variant_names(db, version))
    if changed:
        _deliver_batches(db, version, changed)
    return changed


def kept_mains(db, version):
    """The main grade of a problem whose variant grade was moved off it, where only the variant had been delivered.

    Rockexplorer then held no grade for the line (Incha: its 6b stand start had been delivered, its 8a+ never was).
    The line's grade the guide prints goes with the move. Nothing a person decided is touched."""
    return [row['id'] for row in db.execute("""SELECT g.id FROM facts g WHERE g.version_id=%s AND g.field='grade'
        AND g.subject_kind IN ('problem','route') AND jsonb_typeof(g.value)='string' AND NOT g.removed AND NOT g.superseded
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=g.id)
        AND EXISTS(SELECT 1 FROM facts m WHERE m.version_id=g.version_id AND m.subject_key=g.subject_key AND m.field='grade'
            AND m.removed AND m.verification_note=%s AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=m.id AND d.decision='approved'))
        AND NOT EXISTS(SELECT 1 FROM facts o WHERE o.version_id=g.version_id AND o.subject_key=g.subject_key AND o.field='grade'
            AND NOT o.removed AND NOT o.superseded AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=o.id AND d.fact_sha256=o.fact_sha256
            AND d.decision='approved'))
        ORDER BY g.id""", (version['id'], MOVED_REASON)).fetchall()]


RESTORED_REASON = "A variant's printed qualifier is part of its name: the name it was given is restored."


def restore_variant_names(db, version):
    """A variant's name lost its qualifier to the name-notes pass ("Fritadeira (sit start)" read as "Fritadeira" plus a
    sit-start note; 2026-11-10, 28 variants). The variant's own name comes back; the copies made from it go."""
    from . import fact_revisions
    from .source_integrity import NAME_NOTE_KEPT, NAME_NOTE_REASON, _subject_of, _withdraw_fact
    changed = []
    for fact in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.version_id=%s AND f.field='name' AND f.removed AND f.verification_note=%s
            AND EXISTS(SELECT 1 FROM facts v WHERE v.subject_key=f.subject_key AND v.field=%s AND NOT v.removed)
            ORDER BY f.id""", (version['id'], NAME_NOTE_REASON, VARIANT_FIELD)).fetchall():
        entity = _subject_of(db, fact['subject_key'])
        if not entity:
            continue
        copies = db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.version_id=%s AND f.subject_key=%s AND NOT f.removed AND NOT f.superseded
            AND ((f.field='name' AND f.verification_note=%s) OR (f.field='source_name_note' AND f.value->>'printedName'=%s))""",
            (version['id'], fact['subject_key'], NAME_NOTE_KEPT, fact['value'])).fetchall()
        db.execute('UPDATE facts SET removed=false,verification_note=%s WHERE id=%s', (VARIANT_NOTE, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': False, 'verification_note': VARIANT_NOTE}, subject_id=str(entity['subject_id']),
                                   observation=str(fact['observation_id']), visibility='MEMBERS', successor=True, reason=RESTORED_REASON)
        changed.append(str(fact['id']))
        for copy in copies:
            changed.append(_withdraw_fact(db, copy, entity['subject_id'], RESTORED_REASON))
        db.execute('UPDATE entities SET name=%s WHERE key=%s', (fact['value'], fact['subject_key']))
    held = {row['id'] for row in db.execute("""SELECT f.id::text AS id FROM facts f WHERE f.id::text=ANY(%s) AND EXISTS(SELECT 1 FROM facts o
        WHERE o.subject_key=f.subject_key AND o.field='name' AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=o.id AND d.decision='approved'
        AND d.note LIKE 'Automatic:%%' AND d.created_at < now()))""", (changed,)).fetchall()} if changed else set()
    return [identifier for identifier in changed if identifier in held]

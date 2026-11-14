"""Withdraw retired automatic guesses through the ordinary revision ledger.

Original facts, approvals and evidence stay immutable. Only identifiable system
derivations are withdrawn; exact human decisions are left for source review.
"""
from . import fact_revisions

REASON = 'Import integrity repair: no source evidence for the guessed position or parent.'
OPERATIONS = ('its own place', 'its place within the sector is not known',
              'the boulders the guide locates beside it',
              'the map the guide links to, which places others in this sector')
# Every retired proximity rule, including the first one, which stated no target in its origin.
PARENT_ORIGINS = ('guide:subject_relation:sector:', 'guide:subject_relation:tree:', 'guide:subject_relation:current:',
                  'guide:subject_relation:nearby-sector')


def unsupported(fact):
    origin = fact['origin_key']
    if fact['recipe'] == 'source-guide-v1' and fact['field'] == 'subject_relation':
        return origin.startswith(PARENT_ORIGINS)
    if fact['recipe'] != 'source-sketch-georeference-v1' or fact['field'] != 'spatial_observation':
        return False
    operation = (fact['value'].get('normalization') or {}).get('operation') or ''
    return any(text in operation for text in OPERATIONS)


SECTOR_REASON = 'A place the guide files boulders under is a sector.'


def places_holding_boulders(db, version):
    """A reading can call a sector a place (a picnic park, a hillside) while filing the guide's boulders under it.

    What has boulders of the guide filed under it is a sector of the guide, whatever the page looks like,
    unless it is itself a boulder with climbs. Its kind is corrected the way label readings correct kinds.
    """
    from .label_nature import _become
    changed = []
    for entity in db.execute("""SELECT e.*,o.id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN source_subject_identities o ON o.id=b.source_subject_id
        WHERE e.version_id=%s AND e.kind='place'
        AND EXISTS(SELECT 1 FROM entities child WHERE child.parent_key=e.key AND child.kind='boulder')
        AND NOT EXISTS(SELECT 1 FROM entities climb WHERE climb.parent_key=e.key AND climb.kind IN ('problem','route','pitch'))""",
        (version['id'],)).fetchall():
        changed += _become(db, entity, 'sector', SECTOR_REASON)
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


MERGED_NOTE = 'The same boulder, read from its topo page; its facts now belong to the boulder the sketch marks.'
MERGED_REASON = 'Merged with the boulder of the same label that the sketch marks.'
REFERENCE_REASON = 'Drawn on this overview as a reference to the boulder of another part of the guide.'
NAMED_SECTOR_ORIGIN = 'named-sector:'


def _plain(text):
    import unicodedata
    plain = unicodedata.normalize('NFD', text or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def _copy_fact(db, version, fact, entity, origin, note):
    """The same statement, filed under another subject, as a fact of its own with its own revision."""
    from psycopg.types.json import Jsonb
    from .db import stable_id
    from .source_guides import _subject
    identifier = stable_id(version['id'], entity['key'], 'copied', str(fact['id']), origin)
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return identifier
    value = fact['value']
    if isinstance(value, dict) and isinstance(value.get('subject'), dict):
        value = {**value, 'subject': {**value['subject'], 'sourceSubjectId': str(_subject(db, entity['key'])), 'kind': entity['kind']}}
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
        evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)''',
               (identifier, version['id'], fact['page_id'], fact['unit_id'], entity['key'], entity['kind'], entity['name'], fact['field'], Jsonb(value),
                Jsonb(fact['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, fact['evidence_sha256'], fact['uncertain'], note, fact['recipe']))
    copied = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    subject = str(_subject(db, entity['key']))
    observation = fact_revisions.observation_id(db, str(version['source_id']), subject, 'copied:' + fact['field'] + ':' + origin)
    fact_revisions.materialize(db, copied, subject_id=subject, observation=str(observation), visibility='MEMBERS')
    return identifier


def _reparent(db, version, child, parent, origin):
    """A child goes under another parent, stated as a source relation so the catalogue follows."""
    from .source_guides import _subject, _system_fact
    db.execute('UPDATE entities SET parent_key=%s WHERE key=%s', (parent['key'], child['key']))
    template = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
        ORDER BY field='subject_relation' DESC LIMIT 1""", (version['id'], child['key'])).fetchone()
    if template and db.execute('SELECT 1 FROM source_entity_bindings WHERE entity_key=%s', (child['key'],)).fetchone():
        relation = {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1, 'targetSourceSubjectId': str(_subject(db, parent['key']))}
        return _system_fact(db, version, child, 'subject_relation', relation, template, 'MEMBERS', origin)
    return None


def merge_lettered_duplicates(db, version):
    """One lettered boulder read twice: from the sketch under its sector, and from the topo pages under the chapter heading.

    The sketch's copy has the place; the topo's copy has the name and the climbs. Where a heading stands over
    the sector and the label is unique there, the topo's statements and climbs move to the sketch's boulder,
    and the duplicate is withdrawn.
    """
    from .interpretation_publish import sector_headings
    from .label_nature import _withdraw
    headings = sector_headings(db, version['id'])
    if not headings:
        return []
    changed, moved = [], []
    for heading, parts in headings.items():
        for twin in db.execute("""SELECT e.*,o.id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
            JOIN source_subject_identities o ON o.id=b.source_subject_id
            WHERE e.version_id=%s AND e.kind='boulder' AND e.parent_key=%s AND e.source_label<>''
            AND NOT EXISTS(SELECT 1 FROM facts m WHERE m.subject_key=e.key AND m.field='map_position' AND NOT m.superseded AND NOT m.removed)""",
            (version['id'], heading)).fetchall():
            marked = db.execute("""SELECT e.* FROM entities e WHERE e.version_id=%s AND e.kind='boulder' AND e.parent_key=ANY(%s)
                AND lower(e.source_label)=lower(%s) AND e.key<>%s
                AND EXISTS(SELECT 1 FROM facts m WHERE m.subject_key=e.key AND m.field='map_position' AND NOT m.superseded AND NOT m.removed)""",
                (version['id'], sorted(parts), twin['source_label'], twin['key'])).fetchall()
            if len(marked) != 1:
                continue
            target = marked[0]
            for child in db.execute("SELECT * FROM entities WHERE parent_key=%s", (twin['key'],)).fetchall():
                created = _reparent(db, version, child, target, 'merged:' + twin['key'])
                if created:
                    changed.append(created)
                moved.append(child['key'])
            for fact in db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
                AND field NOT IN ('subject_relation','source_label') ORDER BY id""", (version['id'], twin['key'])).fetchall():
                if fact['field'] == 'name' and db.execute("SELECT 1 FROM facts WHERE subject_key=%s AND field='name' AND NOT superseded AND NOT removed LIMIT 1", (target['key'],)).fetchone():
                    continue
                changed.append(_copy_fact(db, version, fact, target, 'merged:' + twin['key'], MERGED_NOTE))
            changed += _withdraw(db, twin, MERGED_REASON)
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


def cross_part_references(db, version):
    """A boulder another part of the guide describes, drawn on this part's overview, is a reference to it, not a boulder of this part."""
    from .label_nature import _withdraw
    from .source_guides import part_of
    part = part_of(db, version['id'])
    if not part:
        return []
    others = db.execute('''SELECT v.id FROM source_guide_parts p JOIN versions v ON v.source_id=p.source_id AND v.current
        WHERE p.guide_id=%s AND p.source_id<>%s''', (part['guide_id'], part['source_id'])).fetchall()
    if not others:
        return []
    described = {}
    for row in db.execute("""SELECT n.value#>>'{}' AS name FROM entities e JOIN facts n ON n.subject_key=e.key AND n.field='name'
        AND jsonb_typeof(n.value)='string' AND NOT n.superseded AND NOT n.removed
        WHERE e.version_id=ANY(%s) AND e.kind='boulder' AND EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key AND c.kind IN ('problem','route'))""",
        ([other['id'] for other in others],)).fetchall():
        described[_plain(row['name'])] = row['name']
    changed = []
    for entity in db.execute("""SELECT e.*,o.id AS subject_id,n.value#>>'{}' AS printed FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN source_subject_identities o ON o.id=b.source_subject_id
        JOIN facts n ON n.subject_key=e.key AND n.field='name' AND jsonb_typeof(n.value)='string' AND NOT n.superseded AND NOT n.removed
        WHERE e.version_id=%s AND e.kind='boulder'
        AND NOT EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
        AND NOT EXISTS(SELECT 1 FROM facts t WHERE t.subject_key=e.key AND t.field IN ('topo_feature','topo_reference','climb_reference') AND NOT t.superseded AND NOT t.removed)
        -- Drawn on an overview: a page that marks sectors, not a sector's own sketch.
        AND EXISTS(SELECT 1 FROM facts m JOIN facts s ON s.page_id=m.page_id AND s.field='map_position' AND s.subject_kind='sector' AND NOT s.superseded AND NOT s.removed
            WHERE m.subject_key=e.key AND m.field='map_position' AND NOT m.superseded AND NOT m.removed)""",
        (version['id'],)).fetchall():
        if _plain(entity['printed']) in described:
            changed += _withdraw(db, entity, REFERENCE_REASON)
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


def boulders_of_the_named_sector(db, version):
    """An area and its one sector share a name (Altos Picos): boulders filed under the area are in that sector."""
    changed, moved = [], []
    for area in db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='area'", (version['id'],)).fetchall():
        sectors = db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='sector' AND parent_key=%s", (version['id'], area['key'])).fetchall()
        named = [sector for sector in sectors if _plain(sector['name']) == _plain(area['name'])]
        if len(named) != 1:
            continue
        for boulder in db.execute("SELECT * FROM entities WHERE version_id=%s AND kind='boulder' AND parent_key=%s", (version['id'], area['key'])).fetchall():
            created = _reparent(db, version, boulder, named[0], NAMED_SECTOR_ORIGIN + named[0]['key'])
            if created:
                changed.append(created)
            moved.append(boulder['key'])
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


AREA_REASON = 'A sector the guide divides into sectors is an area.'
EMPTY_AREA_REASON = 'Only stood over an area of the guide; the region holds that area now.'
SHARED_APPROACH_REASON = "The guide's approach reaches several of the area's sectors; a full approach belongs to one sector."
OWNER_LEVELS_ORIGIN = 'owner-levels:'
SAME_PLACE_REASON = 'The only thing in its area, holding sectors: the area is that level and holds its sectors.'


def _subject_of(db, key):
    return db.execute("""SELECT e.*,b.source_subject_id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.key=%s""", (key,)).fetchone()


def _region_above(db, entity):
    seen, at = set(), entity['parent_key']
    while at and at not in seen:
        seen.add(at)
        row = db.execute('SELECT key,kind,name,parent_key FROM entities WHERE key=%s', (at,)).fetchone()
        if not row:
            return None
        if row['kind'] == 'region':
            return _subject_of(db, row['key'])
        at = row['parent_key']
    return None


def _withdraw_fact(db, fact, subject_id, reason):
    db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (reason, fact['id']))
    fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': reason}, subject_id=str(subject_id),
                               observation=str(fact['observation_id']), visibility='MEMBERS', successor=True, reason=reason)
    return str(fact['id'])


def _move_under(db, version, child, parent):
    """A new parent relation for the child, replacing the one it had rather than standing beside it."""
    if not child:
        return []
    created = _reparent(db, version, child, parent, OWNER_LEVELS_ORIGIN + parent['key'])
    changed = [created] if created else []
    for fact in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.subject_key=%s AND f.field='subject_relation' AND f.value->>'relation'='parent'
        AND f.value->>'targetSourceSubjectId' IS DISTINCT FROM %s AND NOT f.superseded AND NOT f.removed""",
            (child['key'], str(parent['subject_id']))).fetchall():
        changed.append(_withdraw_fact(db, fact, child['subject_id'], AREA_REASON))
    return changed


def sectors_holding_sectors(db, version):
    """Translate a guide's nesting into the owner's levels: region, area, sector, boulder.

    A guide may file sectors under a sector ("sectors A, B and C of Mito Alentejano"). The owner has no
    sector inside a sector: what holds sectors is an area, and an area sits directly under its region.
    So the holding sector becomes an area under the nearest region above it. Statements an area cannot
    hold go to its sectors: parking serves each of them; an approach goes to its one sector, or is
    withdrawn when several share it, since a full approach belongs to one sector. Where the holding sector
    is the only thing in its area, the two are one level: the area takes its sectors and what it does not
    yet say (its name too, if it has none), and the sector is withdrawn. A guide with four levels (an area
    holding other things and a group of sectors) keeps the group as an area beside the outer one. A
    container left between that holds nothing and says nothing of its own is withdrawn. A sector that also
    holds boulders of its own stays a sector, and so does one holding cliffs or routes of its own: the owner
    files a cliff only under a sector and a route only under a sector or cliff, so as an area it would lose
    them (Cabo da Roca, 2026-11-12). Names never decide anything: places of every level may share one.
    """
    from .climbing_core import validate_claim
    from .interpretation_publish import sector_headings
    from .label_nature import _become, _deliver_changes, _withdraw
    changed = []
    # A chapter heading that only joins its sectors' names ("PRISON, FORTALEZA & TERRAÇO") is how the page is
    # set out, not a place: it never becomes an area.
    headings = set(sector_headings(db, version['id']))
    for holder in db.execute("""SELECT e.*,b.source_subject_id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND ((e.kind='sector'
            AND EXISTS(SELECT 1 FROM entities s WHERE s.parent_key=e.key AND s.kind='sector' AND EXISTS(SELECT 1 FROM facts lf WHERE lf.subject_key=s.key AND NOT lf.superseded AND NOT lf.removed))
            AND NOT EXISTS(SELECT 1 FROM entities r WHERE r.parent_key=e.key AND r.kind IN ('boulder','cliff','route')))
          -- An area filed inside an area is the same question, whatever made it so.
          OR (e.kind='area' AND EXISTS(SELECT 1 FROM entities p WHERE p.key=e.parent_key AND p.kind='area')))
        ORDER BY e.key""", (version['id'],)).fetchall():
        if holder['key'] in headings:
            continue
        sectors = [_subject_of(db, row['key']) for row in db.execute(
            "SELECT key FROM entities s WHERE parent_key=%s AND kind='sector' AND EXISTS(SELECT 1 FROM facts lf WHERE lf.subject_key=s.key AND NOT lf.superseded AND NOT lf.removed) ORDER BY key", (holder['key'],)).fetchall()]
        sectors = [sector for sector in sectors if sector]
        parent = _subject_of(db, holder['parent_key']) if holder['parent_key'] else None
        # The only thing in its area is that area's level: the area takes the sectors. Names decide nothing;
        # a boulder, sector, area and region may all share one.
        same_place = bool(parent and parent['kind'] == 'area' and not db.execute(
            'SELECT 1 FROM entities o WHERE parent_key=%s AND key<>%s AND EXISTS(SELECT 1 FROM facts lf WHERE lf.subject_key=o.key AND NOT lf.superseded AND NOT lf.removed) LIMIT 1', (parent['key'], holder['key'])).fetchone())
        area_fields = {row['field'] for row in db.execute(
            'SELECT DISTINCT field FROM facts WHERE subject_key=%s AND NOT superseded AND NOT removed', (parent['key'],)).fetchall()} if same_place else set()
        for fact in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.subject_key=%s AND NOT f.superseded AND NOT f.removed ORDER BY f.id""", (holder['key'],)).fetchall():
            try:
                validate_claim('area', fact['field'], fact['value'])
                if same_place and fact['field'] not in area_fields and fact['field'] not in ('subject_relation', 'spatial_observation', 'map_position'):
                    changed.append(_copy_fact(db, version, fact, parent, OWNER_LEVELS_ORIGIN + holder['key'], SAME_PLACE_REASON))
                continue
            except Exception:
                pass
            # A full approach has one owning sector; a parking or characteristic may serve each of them.
            targets = sectors if fact['field'] != 'approach_route' or len(sectors) == 1 else []
            for sector in targets:
                changed.append(_copy_fact(db, version, fact, sector, OWNER_LEVELS_ORIGIN + holder['key'], AREA_REASON))
            changed.append(_withdraw_fact(db, fact, holder['subject_id'], AREA_REASON if targets else SHARED_APPROACH_REASON))
        if same_place:
            for child in db.execute('SELECT key FROM entities WHERE parent_key=%s ORDER BY key', (holder['key'],)).fetchall():
                changed += _move_under(db, version, _subject_of(db, child['key']), parent)
            changed += _withdraw(db, holder, SAME_PLACE_REASON)
            continue
        if holder['kind'] != 'area':
            changed += _become(db, holder, 'area', AREA_REASON)
        holder = _subject_of(db, holder['key'])
        region = _region_above(db, holder)
        old_parent = holder['parent_key']
        if not region and old_parent:
            # Nothing above to hang it on: it stands as an area of its own rather than inside another area.
            for fact in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
                WHERE f.subject_key=%s AND f.field='subject_relation' AND f.value->>'relation'='parent' AND NOT f.superseded AND NOT f.removed""",
                    (holder['key'],)).fetchall():
                changed.append(_withdraw_fact(db, fact, holder['subject_id'], AREA_REASON))
            db.execute('UPDATE entities SET parent_key=NULL WHERE key=%s', (holder['key'],))
        if region and old_parent != region['key']:
            changed += _move_under(db, version, holder, region)
            between = _subject_of(db, old_parent) if old_parent else None
            # A container left holding nothing, that says nothing of its own, only stood over this one.
            if between and between['kind'] in ('area', 'sector') and not db.execute(
                    'SELECT 1 FROM entities WHERE parent_key=%s LIMIT 1', (between['key'],)).fetchone() and not db.execute(
                    """SELECT 1 FROM facts WHERE subject_key=%s AND NOT superseded AND NOT removed
                    AND field NOT IN ('name','source_label','subject_relation','spatial_observation','map_position') LIMIT 1""",
                    (between['key'],)).fetchone():
                changed += _withdraw(db, between, EMPTY_AREA_REASON)
    if changed:
        _deliver_changes(db, version, [item for item in changed if item])
    return [item for item in changed if item]


def withdrawn_names_hold_nothing(db, version):
    """A name the guide uses for a rock, the ground or the document stopped being a sector, but what was under it
    was pulled back by its old parent statement. It moves up now, and what the name still says goes with it."""
    from .label_nature import DOCUMENT_REASON, NO_SECTION_REASON, REASON, ROCK_REASON, _deliver_changes, _move_children_up, _withdraw
    reasons = (ROCK_REASON, NO_SECTION_REASON, DOCUMENT_REASON, REASON)
    changed = []
    for entity in db.execute("""SELECT e.*,b.source_subject_id AS subject_id,
            (SELECT f.verification_note FROM facts f WHERE f.subject_key=e.key AND f.field='name' AND f.removed AND f.verification_note=ANY(%s)
             ORDER BY f.id LIMIT 1) AS reason
        FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND e.kind='sector'
        AND EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
        AND NOT EXISTS(SELECT 1 FROM facts n WHERE n.subject_key=e.key AND n.field='name' AND NOT n.superseded AND NOT n.removed)
        AND EXISTS(SELECT 1 FROM facts n WHERE n.subject_key=e.key AND n.field='name' AND n.removed AND n.verification_note=ANY(%s))
        ORDER BY e.key""", (list(reasons), version['id'], list(reasons))).fetchall():
        changed += _move_children_up(db, version, entity, entity['reason'])
        changed += _withdraw(db, entity, entity['reason'])
    if changed:
        _deliver_changes(db, version, changed)
    return changed


ONE_PARENT_REASON = 'Readings filed this climb under different boulders; the topo it is drawn on says which one.'
SAME_BOULDER_REASON = 'Two readings of the same boulder: the climb keeps one parent relation.'
_LABEL_LETTERS = __import__('re').compile(r'^\s*([A-Za-z]{1,3})\s*[-.]?\s*\d')
_LAST_WORD = __import__('re').compile(r'(?:^|[^A-Za-z])([A-Za-z]{1,3})\s*$')


def _letters(label):
    match = _LABEL_LETTERS.match(label or '')
    return match.group(1).lower() if match else None


def _boulder_letter(claim):
    if _plain(claim['target_label']):
        return _plain(claim['target_label'])
    match = _LAST_WORD.search(claim['target_name'] or '')
    return match.group(1).lower() if match else None


def _boulder_identity(claim):
    """Which boulder of the guide a claim names: its printed letter (Boulder J and the boulder a reading named
    "Piano" are one rock when both carry the label J), else its name. A placeholder name says nothing."""
    letter = _boulder_letter(claim)
    if letter:
        return 'label:' + letter
    name = _plain(claim['target_name'])
    if not name or name.startswith('unnamed') or name in ('boulder', 'bloco', 'rock'):
        return 'target:' + str(claim['target_key'])
    return 'name:' + name


def choose_parent(claims, labels=(), photo_parents=None):
    """The one boulder a climb with several parent claims is on, or None when the source does not say.

    ``claims`` are the climb's parent statements, each with the boulder it names (``target_key``, ``target_name``,
    ``target_label``, ``target_children``) and whether it is the parent the engine currently holds (``current``).
    Readings that name the same boulder twice (two readings each minted their own "Boulder F", or one called
    boulder J "Piano") are one boulder:
    the one the engine already uses, else the one holding most climbs. Readings that name different boulders are
    decided by the topo: a line labelled "J2" is problem 2 of boulder J, wherever the photo shows it; otherwise
    the boulder the other climbs drawn on the same photos are filed under (``photo_parents``: plain boulder name
    to count). Nothing is decided from order, recency or which reading came first.
    """
    groups = {}
    for claim in claims:
        groups.setdefault(_boulder_identity(claim), []).append(claim)
    if len(groups) > 1:
        wanted = {letters for letters in (_letters(label) for label in labels) if letters}
        chosen = [key for key, group in groups.items() if any(_boulder_letter(c) == w for c in group for w in wanted)] if wanted else []
        if len(chosen) != 1:
            counts = {key: sum((photo_parents or {}).get(_plain(c['target_name']), 0) for c in {c['target_key']: c for c in group}.values())
                      for key, group in groups.items()}
            best = max(counts.values(), default=0)
            chosen = [key for key, count in counts.items() if count == best] if best else []
        if len(chosen) != 1:
            return None
        group = groups[chosen[0]]
    else:
        group = next(iter(groups.values()))
    targets = {claim['target_key']: claim for claim in group}
    if len(targets) == 1:
        return next(iter(targets))
    current = [key for key, claim in targets.items() if claim.get('current')]
    if len(current) == 1:
        return current[0]
    most = max(claim['target_children'] for claim in targets.values())
    fullest = [key for key, claim in targets.items() if claim['target_children'] == most]
    return fullest[0] if len(fullest) == 1 else None


TWIN_NOTE = 'The same boulder, read twice; what this reading said of it now belongs to the copy that holds its climbs.'
TWIN_REASON = 'A second copy of a boulder another reading of the guide also made; its climbs are on that copy.'


def _retire_emptied_twins(db, version, twins):
    """A boulder copy left with no climbs and nothing standing on it is the same rock as the copy its climbs moved
    to: what only it says goes to that copy, then it is withdrawn, so the owner keeps one boulder (and the apps put
    its photos there)."""
    from .label_nature import _withdraw
    changed = []
    for twin_key, survivor_key in sorted(twins.items()):
        twin, survivor = _subject_of(db, twin_key), _subject_of(db, survivor_key)
        if not twin or not survivor or twin['kind'] != 'boulder':
            continue
        if db.execute("SELECT 1 FROM entities WHERE parent_key=%s LIMIT 1", (twin_key,)).fetchone() or db.execute(
                """SELECT 1 FROM facts WHERE field='subject_relation' AND value->>'relation'='parent' AND value->>'targetSourceSubjectId'=%s
                AND NOT superseded AND NOT removed LIMIT 1""", (str(twin['subject_id']),)).fetchone():
            continue
        held = {row['field'] for row in db.execute(
            'SELECT DISTINCT field FROM facts WHERE subject_key=%s AND NOT superseded AND NOT removed', (survivor_key,)).fetchall()}
        for fact in db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
                AND field NOT IN ('subject_relation','source_label','name') ORDER BY id""", (version['id'], twin_key)).fetchall():
            if fact['field'] not in held:
                changed.append(_copy_fact(db, version, fact, survivor, 'twin:' + twin_key, TWIN_NOTE))
                held.add(fact['field'])
        changed += _withdraw(db, twin, TWIN_REASON)
    return changed


def one_parent_each(db, version):
    """A climb two readings file under different boulders gets the one its topo shows; the other claim is withdrawn.

    The owner gives a climb no parent while its source states two, which leaves the climb off its boulder and the
    boulder's topo numbering stuck. Claims a person decided are left for review.
    """
    rows = db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS climb_subject,
            t.key AS target_key,t.name AS target_name,coalesce(t.source_label,'') AS target_label,t.kind AS target_kind,
            t.key IS NOT DISTINCT FROM e.parent_key AS current,
            (SELECT count(*) FROM entities c WHERE c.parent_key=t.key) AS target_children
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN entities e ON e.key=f.subject_key JOIN source_entity_bindings b ON b.entity_key=e.key
        LEFT JOIN source_entity_bindings tb ON tb.source_subject_id::text=f.value->>'targetSourceSubjectId'
        LEFT JOIN entities t ON t.key=tb.entity_key
        WHERE f.version_id=%s AND f.field='subject_relation' AND f.value->>'relation'='parent'
        AND f.subject_kind IN ('problem','route') AND NOT f.superseded AND NOT f.removed
        AND f.subject_key IN (SELECT g.subject_key FROM facts g WHERE g.version_id=%s AND g.field='subject_relation'
            AND g.value->>'relation'='parent' AND NOT g.superseded AND NOT g.removed
            GROUP BY g.subject_key HAVING count(DISTINCT g.value->>'targetSourceSubjectId')>1)
        ORDER BY f.subject_key,f.id""", (version['id'], version['id'])).fetchall()
    climbs = {}
    for row in rows:
        climbs.setdefault(row['subject_key'], []).append(row)
    changed, moved, twins = [], [], {}
    for climb, claims in climbs.items():
        if any(claim['target_kind'] != 'boulder' for claim in claims):
            continue
        if db.execute("""SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.subject_key=%s AND f.field='subject_relation'
                AND coalesce(d.note,'') NOT LIKE 'Automatic:%%' LIMIT 1""", (climb,)).fetchone():
            continue
        lines = db.execute("""SELECT value->>'label' AS label,value->>'imageSha256' AS image FROM facts
            WHERE subject_key=%s AND field='topo_line' AND NOT superseded AND NOT removed""", (climb,)).fetchall()
        images = sorted({line['image'] for line in lines if line['image']})
        photo_parents = {}
        if images:
            for other in db.execute("""SELECT p.name,count(DISTINCT o.key) AS n FROM facts l JOIN entities o ON o.key=l.subject_key
                    JOIN entities p ON p.key=o.parent_key AND p.kind='boulder'
                    WHERE l.version_id=%s AND l.field='topo_line' AND NOT l.superseded AND NOT l.removed
                    AND l.value->>'imageSha256'=ANY(%s) AND o.key<>%s GROUP BY p.name""", (version['id'], images, climb)).fetchall():
                photo_parents[_plain(other['name'])] = photo_parents.get(_plain(other['name']), 0) + other['n']
        winner = choose_parent(claims, [line['label'] for line in lines], photo_parents)
        if not winner:
            continue
        same = len({_boulder_identity(claim) for claim in claims}) == 1
        survivor = next(claim for claim in claims if claim['target_key'] == winner)
        for claim in claims:
            if claim['target_key'] != winner:
                changed.append(_withdraw_fact(db, claim, claim['climb_subject'], SAME_BOULDER_REASON if same else ONE_PARENT_REASON))
                if _boulder_identity(claim) == _boulder_identity(survivor):
                    twins[claim['target_key']] = winner
        moved.append(climb)
    if moved:
        from .interpretation_publish import refresh_parent_projections
        refresh_parent_projections(db, version['id'], moved)
    changed += _retire_emptied_twins(db, version, twins)
    if changed:
        from .label_nature import _deliver_changes
        _deliver_changes(db, version, changed)
    return changed


MENTION_REASON = 'Only a photo caption names this climb; the guide catalogues it elsewhere, so it is not a climb of its own here.'


def caption_mentions(db, version):
    """Climbs an earlier reading made from a photo caption alone are withdrawn; the caption stays in the source."""
    from .interpretation_publish import caption_mention
    from .label_nature import _deliver_changes, _withdraw
    changed = []
    for entity in db.execute("""SELECT e.*,b.source_subject_id AS subject_id,array_agg(DISTINCT f.field) AS fields
            FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
            JOIN facts f ON f.subject_key=e.key AND NOT f.superseded AND NOT f.removed
            WHERE e.version_id=%s AND e.kind IN ('problem','route') AND e.parent_key IS NULL
            AND NOT EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
            AND NOT EXISTS(SELECT 1 FROM facts h JOIN decisions d ON d.fact_id=h.id WHERE h.subject_key=e.key
                AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
            GROUP BY e.key,b.source_subject_id ORDER BY e.key""", (version['id'],)).fetchall():
        if caption_mention(entity['kind'], entity['fields'], labelled=bool((entity['source_label'] or '').strip())):
            changed += _withdraw(db, entity, MENTION_REASON)
    if changed:
        _deliver_changes(db, version, changed)
    return changed


MARKER_NOTE = 'The numbered marker the guide prints for this climb on its boulder.'
MARKER_REASON = 'A numbered marker of a climb the guide catalogues on the same boulder; the marker now belongs to that climb.'


def problem_markers(db, version):
    """A reading can make a climb of its own from a numbered marker ("2" on boulder G of a sketch) with nothing but the
    marker. The marker names its boulder; where exactly one climb of that boulder carries the same number, the marker
    is that climb's and the empty copy is withdrawn. A marker naming no boulder, or a number no climb there carries,
    stays as it is."""
    from .label_nature import _deliver_changes, _withdraw
    changed = []
    for fragment in db.execute("""SELECT e.*,b.source_subject_id AS subject_id,
            (SELECT array_agg(DISTINCT boulder.key) FROM facts x CROSS JOIN LATERAL jsonb_array_elements_text(x.value->'subjectKeys') k
             JOIN entities boulder ON boulder.key=k AND boulder.kind IN ('boulder')
             WHERE x.subject_key=e.key AND x.field='topo_feature' AND NOT x.superseded AND NOT x.removed) AS boulders
        FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND e.kind IN ('problem','route') AND e.parent_key IS NULL AND trim(coalesce(e.source_label,''))<>''
        AND NOT EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
        AND EXISTS(SELECT 1 FROM facts x WHERE x.subject_key=e.key AND x.field='topo_feature' AND NOT x.superseded AND NOT x.removed)
        AND NOT EXISTS(SELECT 1 FROM facts x WHERE x.subject_key=e.key AND x.field<>'topo_feature' AND NOT x.superseded AND NOT x.removed)
        AND NOT EXISTS(SELECT 1 FROM facts h JOIN decisions d ON d.fact_id=h.id WHERE h.subject_key=e.key
            AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
        ORDER BY e.key""", (version['id'],)).fetchall():
        if not fragment['boulders'] or len(fragment['boulders']) != 1:
            continue
        climbs = db.execute("""SELECT key FROM entities WHERE parent_key=%s AND kind=%s AND key<>%s
            AND lower(trim(source_label))=lower(trim(%s))""", (fragment['boulders'][0], fragment['kind'], fragment['key'], fragment['source_label'])).fetchall()
        if len(climbs) != 1:
            continue
        climb = _subject_of(db, climbs[0]['key'])
        if not climb:
            continue
        for fact in db.execute("""SELECT * FROM facts WHERE subject_key=%s AND field='topo_feature' AND NOT superseded AND NOT removed
                ORDER BY id""", (fragment['key'],)).fetchall():
            value = dict(fact['value'])
            value['subjectKeys'] = [climb['key'] if key == fragment['key'] else key for key in value.get('subjectKeys') or []]
            changed.append(_copy_fact(db, version, {**fact, 'value': value}, climb, 'marker:' + fragment['key'], MARKER_NOTE))
        changed += _withdraw(db, fragment, MARKER_REASON)
    if changed:
        _deliver_changes(db, version, changed)
    return changed


DELIVERY_BATCH = 100  # rockingest.approved-facts.v2 carries at most 100 facts per delivery


def _deliver_batches(db, version, changed):
    """Deliver many changed facts as several deliveries of at most DELIVERY_BATCH (the envelope's limit)."""
    from .label_nature import _deliver_changes
    ordered = list(dict.fromkeys(str(item) for item in changed if item))
    for start in range(0, len(ordered), DELIVERY_BATCH):
        _deliver_changes(db, version, ordered[start:start + DELIVERY_BATCH])


NAME_NOTE_KEPT = "The guide's name for this climb, without the note printed after it."
NAME_NOTE_FIELD = 'source_name_note'
NAME_NOTE_REASON = "A printed note after the name (sit start, traverse, ...) is not part of the climb's name; it is kept as its own statement."


from .grade_variants import VARIANT_NOTE  # a variant's "(sit start)" is its name, not a note after it


def name_notes(db, version):
    """A problem's printed name loses the notes the guide prints after it ("Tou a ver CS"): the clean name replaces it,
    each note is kept as a statement of its own with the printed text as evidence, and nothing a person decided is
    touched. User decision 2026-11-10, for every guide."""
    from psycopg.types.json import Jsonb
    from .label_nature import _deliver_changes
    from .name_notes import split_name_notes
    changed = []
    for fact in db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS subject_id FROM facts f
            JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE f.version_id=%s AND f.field='name' AND f.subject_kind IN ('problem','route') AND jsonb_typeof(f.value)='string'
            AND NOT f.superseded AND NOT f.removed AND coalesce(f.verification_note,'')<>%s
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
            ORDER BY f.id""", (version['id'], VARIANT_NOTE)).fetchall():
        clean, notes = split_name_notes(fact['value'])
        if clean == fact['value'] or not clean:
            continue
        entity = _subject_of(db, fact['subject_key'])
        if not entity:
            continue
        origin = 'name-notes:' + str(fact['id'])
        changed.append(_copy_fact(db, version, {**fact, 'value': clean}, {**entity, 'name': clean}, origin, NAME_NOTE_KEPT))
        for index, note in enumerate(notes):
            value = {'schemaVersion': 1, 'printed': note['printed'], 'meaning': note['meaning'],
                     'characteristic': note['characteristic'], 'printedName': fact['value']}
            changed.append(_copy_fact(db, version, {**fact, 'field': NAME_NOTE_FIELD, 'value': value}, {**entity, 'name': clean},
                                      f'{origin}:{index}', NAME_NOTE_REASON))
        changed.append(_withdraw_fact(db, fact, entity['subject_id'], NAME_NOTE_REASON))
        db.execute('UPDATE entities SET name=%s WHERE key=%s AND name=%s', (clean, entity['key'], fact['value']))
    if changed:
        _deliver_batches(db, version, changed)
    return changed


TABLE_TWIN_NOTE = "Read from the guide's problem table; the table names this climb, the map or topo page places it on its boulder."
TABLE_TWIN_REASON = ("The same climb read twice: from the guide's numbered problem table and from the facing map or topo page "
                     "under the same sector and label; it is now one climb on the boulder the page places it on.")
TABLE_TWIN_KEPT = ("The guide's problem table names this climb; this reading's name, from a page that prints only its number, "
                   "gives way to the table's.")


def _label(text):
    return ' '.join((text or '').split()).lower()


def table_twin_pairs(climbs, with_children=frozenset()):
    """The pairing rule of plan_table_map_twins, on climbs already read (pure)."""
    sides = {}
    for climb in climbs:
        sector = climb['parent_key'] if climb['parent_kind'] == 'sector' else climb['grandparent_key']
        side = 'table' if climb['parent_kind'] == 'sector' else 'placed'
        sides.setdefault((sector, climb['kind'], _label(climb['source_label'])), {'table': [], 'placed': []})[side].append(climb)
    pairs = []
    for (sector, kind, label), side in sorted(sides.items(), key=lambda item: tuple(str(v) for v in item[0])):
        if len(side['table']) != 1 or len(side['placed']) != 1:
            continue
        table, placed = side['table'][0], side['placed'][0]
        if table['decided'] or placed['decided'] or not table['pages'] or not placed['pages']:
            continue
        if set(table['pages']) & set(placed['pages']) or table['key'] in with_children:
            continue
        pairs.append({'sector': sector, 'kind': kind, 'label': label, 'table': table['key'], 'tableName': table['name'],
                      'placed': placed['key'], 'placedName': placed['name'], 'boulder': placed['parent_key']})
    return pairs


def placeholder_name(value):
    return bool(PLACEHOLDER_NAME.match(str(value.get('value', '') if isinstance(value, dict) else value or '').strip(' "')))


def plan_table_map_twins(db, version):
    """Pairs (table copy, placed copy) that are one climb: a homeless climb filed under a sector by the guide's
    numbered table, and the climb the facing map or topo page placed on one of that sector's boulders, with the same
    printed label. A label must be unique on each side within the sector (pages that print 1-9 twice match nothing),
    the copies must come from different pages, and nothing a person decided is touched. Read-only."""
    climbs = db.execute("""WITH source_facts AS MATERIALIZED (
            SELECT f.id,f.subject_key,f.page_id,f.superseded,f.removed FROM facts f WHERE f.version_id=%s
        ), observations AS MATERIALIZED (
            SELECT f.subject_key,
                array_agg(DISTINCT f.page_id::text) FILTER(WHERE f.page_id IS NOT NULL AND NOT f.superseded AND NOT f.removed) pages,
                bool_or(NOT f.superseded AND NOT f.removed) active,
                bool_or(d.fact_id IS NOT NULL AND coalesce(d.note,'') NOT LIKE 'Automatic:%%') decided
            FROM source_facts f LEFT JOIN decisions d ON d.fact_id=f.id GROUP BY f.subject_key
        ) SELECT e.key,e.kind,e.name,e.parent_key,e.source_label,parent.kind AS parent_kind,parent.parent_key AS grandparent_key,
            b.source_subject_id AS subject_id,coalesce(o.pages,ARRAY[]::text[]) pages,o.decided
        FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key JOIN entities parent ON parent.key=e.parent_key
        JOIN observations o ON o.subject_key=e.key AND o.active
        WHERE e.version_id=%s AND e.kind IN ('problem','route') AND trim(coalesce(e.source_label,''))<>''
          AND (parent.kind='sector' OR parent.kind IN ('boulder') AND EXISTS(
                SELECT 1 FROM entities s WHERE s.key=parent.parent_key AND s.kind='sector'))
        ORDER BY e.key""", (version['id'],version['id'])).fetchall()
    with_children = {row['parent_key'] for row in db.execute("""SELECT DISTINCT parent_key FROM entities
        WHERE version_id=%s AND parent_key=ANY(%s)""", (version['id'], [c['key'] for c in climbs])).fetchall()}
    pairs = table_twin_pairs(climbs, with_children)
    return pairs


def table_map_twins(db, version):
    """One climb read from the guide's problem table and again from its map or topo page becomes one climb: the
    table's statements (its name above all) move to the placed copy, which keeps its boulder and position, and the
    table's copy is withdrawn. See plan_table_map_twins for which pairs qualify."""
    from .label_nature import _deliver_changes, _withdraw
    changed = []
    for pair in plan_table_map_twins(db, version):
        table, placed = _subject_of(db, pair['table']), _subject_of(db, pair['placed'])
        if not table or not placed:
            continue
        facts = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
            AND field NOT IN ('subject_relation','source_label') ORDER BY id""", (version['id'], table['key'])).fetchall()
        # A placeholder ("Problem 11") never replaces a printed name.
        facts = [fact for fact in facts if not (fact['field'] == 'name' and placeholder_name(fact['value']))]
        # Notes are off both names by now (name_notes runs first): the same name needs no replacing.
        placed_name = db.execute("""SELECT value#>>'{}' AS name FROM facts WHERE subject_key=%s AND field='name' AND NOT superseded AND NOT removed
            ORDER BY id LIMIT 1""", (placed['key'],)).fetchone()
        facts = [fact for fact in facts if not (fact['field'] == 'name' and placed_name and _label(str(fact['value'])) == _label(placed_name['name'] or ''))]
        if any(fact['field'] == 'name' for fact in facts):
            # The table prints the name; the page that placed this copy printed only its number.
            for name in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
                    WHERE f.subject_key=%s AND f.field='name' AND NOT f.superseded AND NOT f.removed""", (placed['key'],)).fetchall():
                changed.append(_withdraw_fact(db, name, placed['subject_id'], TABLE_TWIN_KEPT))
        for fact in facts:
            changed.append(_copy_fact(db, version, fact, placed, 'table:' + table['key'], TABLE_TWIN_NOTE))
        changed += _withdraw(db, table, TABLE_TWIN_REASON)
    if changed:
        _deliver_batches(db, version, changed)
    return changed


DOT_NOTE = 'Where the guide\'s map places this climb.'
DOT_REASON = 'A map dot of a climb the guide catalogues under the same name; the dot now belongs to that climb.'
PLACEHOLDER_NAME = __import__('re').compile(r'^(problem|route|unnamed)\b', __import__('re').I)


def named_map_dots(db, version):
    """A reading can make a climb of its own from a named dot on a map, beside the climb it catalogues under that name.
    Where exactly one placed climb of the guide has that name, the dot is its position and the empty copy is
    withdrawn. Placeholder names ("Problem 3") never match."""
    from .label_nature import _deliver_changes, _withdraw
    changed = []
    for dot in db.execute("""SELECT e.*,b.source_subject_id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        WHERE e.version_id=%s AND e.kind IN ('problem','route') AND e.parent_key IS NULL
        AND NOT EXISTS(SELECT 1 FROM entities c WHERE c.parent_key=e.key)
        AND EXISTS(SELECT 1 FROM facts x WHERE x.subject_key=e.key AND x.field='map_position' AND NOT x.superseded AND NOT x.removed)
        AND NOT EXISTS(SELECT 1 FROM facts x WHERE x.subject_key=e.key AND x.field NOT IN ('map_position','name','source_label') AND NOT x.superseded AND NOT x.removed)
        AND NOT EXISTS(SELECT 1 FROM facts h JOIN decisions d ON d.fact_id=h.id WHERE h.subject_key=e.key AND coalesce(d.note,'') NOT LIKE 'Automatic:%%')
        ORDER BY e.key""", (version['id'],)).fetchall():
        if not (dot['name'] or '').strip() or PLACEHOLDER_NAME.match(dot['name'].strip()):
            continue
        namesakes = db.execute("""SELECT key FROM entities WHERE version_id=%s AND kind=%s AND key<>%s AND parent_key IS NOT NULL
            AND lower(trim(name))=lower(trim(%s))""", (version['id'], dot['kind'], dot['key'], dot['name'])).fetchall()
        if len(namesakes) != 1:
            continue
        climb = _subject_of(db, namesakes[0]['key'])
        if not climb:
            continue
        if not db.execute("SELECT 1 FROM facts WHERE subject_key=%s AND field='map_position' AND NOT superseded AND NOT removed LIMIT 1", (climb['key'],)).fetchone():
            for fact in db.execute("SELECT * FROM facts WHERE subject_key=%s AND field='map_position' AND NOT superseded AND NOT removed ORDER BY id",
                                   (dot['key'],)).fetchall():
                changed.append(_copy_fact(db, version, fact, climb, 'dot:' + dot['key'], DOT_NOTE))
        changed += _withdraw(db, dot, DOT_REASON)
    if changed:
        _deliver_changes(db, version, changed)
    return changed


def repair(db, version):
    places_holding_boulders(db, version)
    withdrawn_names_hold_nothing(db, version)
    sectors_holding_sectors(db, version)
    merge_lettered_duplicates(db, version)
    cross_part_references(db, version)
    boulders_of_the_named_sector(db, version)
    one_parent_each(db, version)
    caption_mentions(db, version)
    problem_markers(db, version)
    name_notes(db, version)
    from .grade_variants import apply as grade_variants
    grade_variants(db, version)
    from .project_grades import apply as project_grades
    project_grades(db, version)
    from .roped_grades import apply as roped_grades
    roped_grades(db, version)
    table_map_twins(db, version)
    named_map_dots(db, version)
    rows = db.execute('''SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id,o.origin_key
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        JOIN source_observation_identities o ON o.id=r.observation_id
        WHERE f.version_id=%s AND f.recipe IN ('source-guide-v1','source-sketch-georeference-v1')
        AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256
            AND coalesce(d.note,'') NOT LIKE 'Automatic:%%') ORDER BY f.id LIMIT 10001''', (version['id'],)).fetchall()
    if len(rows) > 10000:
        raise ValueError('source_integrity_repair_bound')
    changed = []
    for fact in [row for row in rows if unsupported(row)][:100]:
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (REASON, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': REASON},
            subject_id=fact['source_subject_id'], observation=str(fact['observation_id']),
            visibility='MEMBERS', successor=True, reason=REASON)
        if fact['field'] == 'subject_relation':
            changed.append(fact['subject_key'])
    if changed:
        from .interpretation_publish import refresh_parent_projections
        refresh_parent_projections(db, version['id'], changed)
    pending = db.execute('''SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%s AND f.removed AND f.verification_note=%s AND r.previous_revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256)
        ORDER BY f.id LIMIT 100''', (version['id'], REASON)).fetchall()
    if pending:
        from .place_positions import deliver
        deliver(db, version, pending, REASON)


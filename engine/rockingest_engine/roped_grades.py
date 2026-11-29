"""What a roped climb's printed grade says about its grade scale (user decision 2026-11-12, decision 5).

A route or pitch grade printed in French notation, a number with a, b or c (6a, 7b+, 6c/6c+, 7a/+), is a French
route grade even where the source never names its scale. Font does not apply to roped climbs, so the letter does
not decide between scales here. The scale is recorded as a statement of its own, derived from the printed notation
and saying so, so the reviewer sees and decides it like any other fact. Nothing is converted: Rockexplorer converts
from the stated grade and its scale.

Roman numerals (IV+, V) stay unresolved. UIAA and the Iberian habit of writing low French grades in Roman
numerals read them differently, so the notation alone does not settle the scale. Plain digits (5, 6-) are shared
by several scales and also stay unresolved.

A grade cell that prints only an aid grade (A0 to A5) states the climb's aid grade, not a free grade: the aid
grade is stated as such and the free-grade reading is withdrawn. A cell that prints exactly one free grade and one
aid grade ("6b/A1", "A0/7a", "6c (A0)") states both: the free grade and the aid grade become statements of their
own, citing the printed cell, and the combined reading is withdrawn. Anything more in the cell (a qualifier, a
third grade, a question mark) keeps its reading as printed.

Roman numerals alone never settle a scale. Where a source's reviewer states its convention (Cabo da Roca,
2026-11-12: "it's almost certainly just a habit. it's almost certainly french"), recorded as a
`source.grade_convention_stated` audit row, grades written only in Roman numerals (III to V+, "IVº") are that
scale's, cited as the reviewer's statement; the core reads them as French grades below 6.

Only what the reading recorded is used. A statement a person decided is never withdrawn, and a change is
delivered only where the statement it comes from has already been delivered.

A derived statement carries the recipe of the reading it comes from. On 2026-11-12 the first release gave them a
recipe of their own, and a finished reading supersedes every fact of another recipe that nobody decided: all 297
derived statements of Cabo da Roca were superseded within the hour, and the seven aid-only routes were left with
neither grade. `restore` brings those statements back as they were.
"""
import re

from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import stable_id

RECIPE = 'roped-grade-notation-v1'
SYSTEM = 'FRENCH'
FREE = r'(?:[3-9][abc]\+?|(?:XI{0,2}|IX|VI{0,3}|IV|I{1,3})[+-]?)'
FRENCH = re.compile(r'^[3-9][abc]\+?(?:\s*/\s*(?:[3-9]?[abc]\+?|\+))?$')
AID = re.compile(r'^A[0-5][+-]?$')
ROMAN = re.compile(r'^(?:I{1,3}|IV|V)\+?º?(?:\s*/\s*(?:I{1,3}|IV|V)\+?º?)?$')
CONVENTION = 'source.grade_convention_stated'
ROMAN_NOTE = ('Derived from the printed grade «{printed}»: this source writes French grades below 6 in Roman numerals, '
              'as its reviewer stated on {stated}.')
AID_GRADE = r'A[0-5][+-]?'
FREE_AID = (re.compile(rf'^(?P<free>{FREE})\s*/\s*(?P<aid>{AID_GRADE})$'),
            re.compile(rf'^(?P<aid>{AID_GRADE})\s*/\s*(?P<free>{FREE})$'),
            re.compile(rf'^(?P<aid>{AID_GRADE})\s*\(\s*(?P<free>{FREE})\s*\)$'),
            re.compile(rf'^(?P<free>{FREE})\s*\(\s*(?P<aid>{AID_GRADE})\s*\)$'))
SYSTEM_NOTE = ('Derived from the printed grade «{printed}»: a number with a, b or c is a French route grade. '
               'The source does not name its grade scale.')
AID_NOTE = 'The grade cell prints an aid grade («{printed}»): it is the climb\'s aid grade, not a free grade.'
SPLIT_NOTE = ('The grade cell prints a free grade and an aid grade («{printed}»): {free} is the climb\'s free grade '
              'and {aid} its aid grade.')


def printed_values(value):
    """The grades a reading recorded: one printed grade, or the alternatives the source gives."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict) and value.get('type') == 'source_alternatives':
        return [item['value'].strip() for item in value.get('alternatives') or []
                if isinstance(item, dict) and isinstance(item.get('value'), str) and item['value'].strip()]
    return []


def roman(value):
    return isinstance(value, str) and bool(ROMAN.match(value.strip()))


def stated_convention(db, version):
    """The latest convention a person stated for this source's Roman numerals, if it names a scale."""
    row = db.execute('''SELECT details,created_at FROM audit WHERE action=%s AND resource_id=%s
        ORDER BY created_at DESC LIMIT 1''', (CONVENTION, version['source_id'])).fetchone()
    if row and (row['details'] or {}).get('romanNumerals') == SYSTEM:
        return row
    return None


def french(values):
    """Every printed value is a French route grade by its notation."""
    return bool(values) and all(FRENCH.match(value) for value in values)


def aid_only(value):
    return isinstance(value, str) and bool(AID.match(value.strip()))


def free_and_aid(value):
    """(free, aid) for a cell printing exactly one free grade and one aid grade, else None."""
    if not isinstance(value, str):
        return None
    for pattern in FREE_AID:
        found = pattern.match(value.strip())
        if found:
            return found['free'], found['aid']
    return None


def candidates(db, version):
    """Grades of roped climbs that state no scale of their own, with whether each was delivered or decided by a person,
    and whether its climb already states an aid grade."""
    return db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS subject_id,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') AS delivered,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND coalesce(d.note,'') NOT LIKE 'Automatic:%%') AS decided,
            EXISTS(SELECT 1 FROM facts a WHERE a.version_id=f.version_id AND a.subject_key=f.subject_key AND a.field='aid_grade'
                AND NOT a.superseded AND NOT a.removed) AS has_aid
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND f.field='grade' AND f.subject_kind IN ('route','pitch') AND f.ready AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM facts s WHERE s.version_id=f.version_id AND s.subject_key=f.subject_key
            AND s.field='grade_system' AND NOT s.superseded AND NOT s.removed)
        ORDER BY f.subject_key,f.id""", (version['id'],)).fetchall()


def _stated(db, version, grade, field, value, note, part=None):
    """A statement of its own about the grade's subject, citing what the grade cites, under the reading's recipe."""
    identifier = stable_id(version['id'], grade['subject_key'], RECIPE, field, str(grade['id']), *([part] if part else []))
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return None
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
        evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
               (identifier, version['id'], grade['page_id'], grade['unit_id'], grade['subject_key'], grade['subject_kind'], grade['subject_name'],
                field, Jsonb(value), Jsonb(grade['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, grade['evidence_sha256'],
                note, grade['recipe']))
    fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    subject = str(grade['subject_id'])
    observation = fact_revisions.observation_id(db, str(version['source_id']), subject, f'{RECIPE}:{field}:{grade["id"]}' + (f':{part}' if part else ''))
    fact_revisions.materialize(db, fact, subject_id=subject, observation=str(observation), visibility=visibility)
    return identifier


def restore(db, version):
    """Bring back the derived statements a finished reading superseded because they carried a recipe of their own.

    Only statements nobody decided, whose climb has no current statement of that field, come back, under the
    recipe of the reading of the climb's grade. Their revisions never changed, so nothing is delivered."""
    from .knowledge import RECIPE as READING
    restored = db.execute("""UPDATE facts f SET superseded=false,ready=true,recipe=coalesce((SELECT g.recipe FROM facts g
            WHERE g.version_id=f.version_id AND g.subject_key=f.subject_key AND g.field='grade' AND g.recipe<>%s
            ORDER BY g.removed,g.superseded LIMIT 1),%s)
        WHERE f.version_id=%s AND f.recipe=%s AND f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
        AND NOT EXISTS(SELECT 1 FROM facts o WHERE o.version_id=f.version_id AND o.subject_key=f.subject_key AND o.field=f.field
            AND o.id<>f.id AND NOT o.superseded AND NOT o.removed)
        RETURNING f.id""", (RECIPE, READING, version['id'], RECIPE)).fetchall()
    return [str(row['id']) for row in restored]


def scale_note(free, convention):
    """(note, the grade it cites) stating one climb's grade scale from its free-grade readings, or (None, None).

    A climb with certain readings is judged on them: an uncertain alternative is a doubt about the value, not about the
    scale. Cabo da Roca's Diedro mentiroso (2026-11-22): the text table prints "Grade V+" and the image an unexplained
    "V+I"; the alternative kept the source's stated Roman-numeral convention from its V+, so it was delivered unscaled and
    Rockexplorer showed no grade. A climb whose readings are all uncertain is judged on all of them, as before."""
    judged = [grade for grade in free if not grade.get('uncertain')] or free
    values = [value for grade in judged for value in printed_values(grade['value'])]
    complete = bool(judged) and len(values) == sum(len(printed_values(grade['value'])) or 1 for grade in judged)
    printed = ' / '.join(dict.fromkeys(values))
    if complete and french(values):
        return SYSTEM_NOTE.format(printed=printed), judged[0]
    if complete and convention and all(french([value]) or roman(value) for value in values):
        return ROMAN_NOTE.format(printed=printed, stated=convention['created_at'].date().isoformat()), judged[0]
    return None, None


def apply(db, version):
    """State the scale of French-notation roped grades and the aid grade of aid cells; deliver only what left before."""
    from .source_integrity import _deliver_batches, _withdraw_fact
    restore(db, version)
    convention = stated_convention(db, version)
    by_subject = {}
    for grade in candidates(db, version):
        by_subject.setdefault(grade['subject_key'], []).append(grade)
    changed = []
    for grades in by_subject.values():
        free = []
        for grade in grades:
            split = free_and_aid(grade['value'])
            if aid_only(grade['value']) and not grade['decided'] and not grade['has_aid']:
                printed = grade['value'].strip()
                made = [_stated(db, version, grade, 'aid_grade', printed, AID_NOTE.format(printed=printed)),
                        _withdraw_fact(db, grade, grade['subject_id'], AID_NOTE.format(printed=printed))]
                if grade['delivered']:
                    changed.extend(item for item in made if item)
            elif split and not grade['decided'] and not grade['has_aid']:
                printed, (grade_value, aid) = grade['value'].strip(), split
                note = SPLIT_NOTE.format(printed=printed, free=grade_value, aid=aid)
                made = [_stated(db, version, grade, 'grade', grade_value, note, 'free'),
                        _stated(db, version, grade, 'aid_grade', aid, note)]
                if french([grade_value]):
                    made.append(_stated(db, version, grade, 'grade_system', SYSTEM, SYSTEM_NOTE.format(printed=grade_value)))
                made.append(_withdraw_fact(db, grade, grade['subject_id'], note))
                if grade['delivered']:
                    changed.extend(item for item in made if item)
            else:
                free.append(grade)
        note, cited = scale_note(free, convention)
        if note:
            made = _stated(db, version, cited, 'grade_system', SYSTEM, note)
            if made and any(grade['delivered'] for grade in free):
                changed.append(made)
    if changed:
        _deliver_batches(db, version, changed)
    return changed

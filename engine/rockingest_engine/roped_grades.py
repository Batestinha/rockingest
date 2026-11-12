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
grade is stated as such and the free-grade reading is withdrawn. A free/aid pair ("6b/A1") keeps its reading.

Only what the reading recorded is used. A statement a person decided is never withdrawn, and a change is
delivered only where the statement it comes from has already been delivered.
"""
import re

from psycopg.types.json import Jsonb

from . import fact_revisions
from .db import stable_id

RECIPE = 'roped-grade-notation-v1'
SYSTEM = 'FRENCH'
FRENCH = re.compile(r'^[3-9][abc]\+?(?:\s*/\s*(?:[3-9]?[abc]\+?|\+))?$')
AID = re.compile(r'^A[0-5][+-]?$')
SYSTEM_NOTE = ('Derived from the printed grade «{printed}»: a number with a, b or c is a French route grade. '
               'The source does not name its grade scale.')
AID_NOTE = 'The grade cell prints an aid grade («{printed}»): it is the climb\'s aid grade, not a free grade.'


def printed_values(value):
    """The grades a reading recorded: one printed grade, or the alternatives the source gives."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict) and value.get('type') == 'source_alternatives':
        return [item['value'].strip() for item in value.get('alternatives') or []
                if isinstance(item, dict) and isinstance(item.get('value'), str) and item['value'].strip()]
    return []


def french(values):
    """Every printed value is a French route grade by its notation."""
    return bool(values) and all(FRENCH.match(value) for value in values)


def aid_only(value):
    return isinstance(value, str) and bool(AID.match(value.strip()))


def candidates(db, version):
    """Grades of roped climbs that state no scale of their own, with whether each was delivered or decided by a person."""
    return db.execute("""SELECT f.*,r.observation_id,b.source_subject_id AS subject_id,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') AS delivered,
            EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND coalesce(d.note,'') NOT LIKE 'Automatic:%%') AS decided
        FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND f.field='grade' AND f.subject_kind IN ('route','pitch') AND f.ready AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM facts s WHERE s.version_id=f.version_id AND s.subject_key=f.subject_key
            AND s.field IN ('grade_system','aid_grade') AND NOT s.superseded AND NOT s.removed)
        ORDER BY f.subject_key,f.id""", (version['id'],)).fetchall()


def _stated(db, version, grade, field, value, note):
    """A statement of its own about the grade's subject, citing what the grade cites."""
    identifier = stable_id(version['id'], grade['subject_key'], RECIPE, field, str(grade['id']))
    if db.execute('SELECT 1 FROM facts WHERE id=%s', (identifier,)).fetchone():
        return None
    db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
        evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
               (identifier, version['id'], grade['page_id'], grade['unit_id'], grade['subject_key'], grade['subject_kind'], grade['subject_name'],
                field, Jsonb(value), Jsonb(grade['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, grade['evidence_sha256'],
                note, RECIPE))
    fact = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    subject = str(grade['subject_id'])
    observation = fact_revisions.observation_id(db, str(version['source_id']), subject, f'{RECIPE}:{field}:{grade["id"]}')
    fact_revisions.materialize(db, fact, subject_id=subject, observation=str(observation), visibility=visibility)
    return identifier


def apply(db, version):
    """State the scale of French-notation roped grades and the aid grade of aid-only cells; deliver only what left before."""
    from .source_integrity import _deliver_batches, _withdraw_fact
    by_subject = {}
    for grade in candidates(db, version):
        by_subject.setdefault(grade['subject_key'], []).append(grade)
    changed = []
    for grades in by_subject.values():
        free = []
        for grade in grades:
            if aid_only(grade['value']) and not grade['decided']:
                printed = grade['value'].strip()
                made = [_stated(db, version, grade, 'aid_grade', printed, AID_NOTE.format(printed=printed)),
                        _withdraw_fact(db, grade, grade['subject_id'], AID_NOTE.format(printed=printed))]
                if grade['delivered']:
                    changed.extend(item for item in made if item)
            else:
                free.append(grade)
        values = [value for grade in free for value in printed_values(grade['value'])]
        if free and french(values) and len(values) == sum(len(printed_values(grade['value'])) or 1 for grade in free):
            made = _stated(db, version, free[0], 'grade_system', SYSTEM, SYSTEM_NOTE.format(printed=' / '.join(dict.fromkeys(values))))
            if made and any(grade['delivered'] for grade in free):
                changed.append(made)
    if changed:
        _deliver_batches(db, version, changed)
    return changed

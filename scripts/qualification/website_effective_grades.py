"""Carry the existing French-notation rule into the scoped website foreground.

Only derive the grade's system, from a current already-approved photographic
reading of the same row. A table cell on its own is evidence of the literal
publisher statement, not authority to make an effective grade.
"""
from collections import defaultdict
import math

from rockingest_engine import climb_assembly, roped_grades

RECIPE = 'website-publisher-row-v1'
MAX_FACTS = 10000


def source_grade(entry, entity, version, row, plates):
    """Return the scale derivation for a positive, exact edition/row/plate reading."""
    if (entity['kind'] != 'route' or row['subject_key'] != entity['key'] or row['recipe'] != RECIPE or
            str(row['version_id']) != str(version['id']) or row['subject_kind'] != 'route' or
            row['field'] != 'grade' or not row['ready'] or row['removed'] or row['superseded'] or row['uncertain']):
        return None
    value = row['value']
    if not isinstance(value, str) or not roped_grades.french([value]):
        return None
    citation = row['citation']
    loc = citation.get('locator') or {}
    slot = loc.get('gallerySlot')
    plate = plates.get(slot)
    if (str(citation.get('sourceDocumentId')) != str(version['id']) or not plate or
            not isinstance(citation.get('sourceText'), str) or citation['sourceText'].strip().casefold() != value or
            not isinstance(slot, int) or isinstance(slot, bool) or loc.get('evidenceKind') != 'visual'):
        return None
    original = plate['original']['original']
    if (loc.get('sourceOriginalSha256') != original or loc.get('sourceSha256') != original or
            row['page_sha256'] != original or plate['reading'].get('originalSha256') != original or
            str(citation.get('pageId')) != str(row['page_id']) or
            loc.get('imageSha256') != plate['original'].get('image') or
            loc.get('sourceUrl') != plate['original'].get('url')):
        return None
    region = loc.get('region') or {}
    values = [region.get(key) for key in ('x','y','width','height')]
    if (not all(isinstance(v, (int,float)) and not isinstance(v, bool) and math.isfinite(v) for v in values) or
            min(values[:2]) < 0 or min(values[2:]) <= 0 or values[0]+values[2] > 1.000001 or
            values[1]+values[3] > 1.000001 or values[2]*values[3] > .8):
        return None
    table = entry.get('table') or []
    publisher = entity['citation']['locator'].get('publisherRecord') or {}
    languages = {t['citation']['language'] for t in table}
    if (not publisher or not table or len(languages) != len(table) or
            any(t['fields']['Grade'].strip() != value or
                t['fields']['Type'].strip().casefold() not in ('single','multipitch') or
                (t['fields']['#'],t['fields']['Sub Sector']) != (entry['label'],entry['place']) or
                any(t['publisherRecord'].get(k) != publisher.get(k) or not publisher.get(k)
                    for k in ('collection','sourceSectorId','sourceRowId')) for t in table)):
        return None
    # A known competing caption may not be turned into a verified grade by
    # choosing the convenient view. This test never interprets comma lists.
    if any((ref.get('printedGrade') or ref.get('grade') or '').strip().casefold() != value for ref in entry.get('legends', [])):
        return None
    if loc.get('crossViewWall'):
        # This older W reader does not implement the independent scalar wall
        # grade proof. Preserve such readings until that reader is admitted.
        return None
    else:
        refs = [ref for ref in entry.get('legends', []) if ref['slot']==slot and
                ref['label']==loc.get('printedLabel') and ref['slug']==plate['gallery']['slug']]
        if len(refs)!=len(languages) or {ref['citation']['language'] for ref in refs}!=languages:
            return None
    return roped_grades.SYSTEM


def selected(rows, approved, entries, entities, version, plates):
    """One deterministic eligible prior/current source fact per subject."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[str(row['source_subject_id'])].append(row)
    selected = {}
    for subject, group in grouped.items():
        if subject not in entries or subject not in entities:
            continue
        # Preserve all existing scale decisions, and never race a disputed
        # grade or a currently visible competing grade/finding.
        if any(r['field']=='grade_system' for r in group):
            continue
        active = [r for r in group if r['ready'] and not r['removed'] and not r['superseded']]
        if any(r['field']=='source_grade_finding' and isinstance(r['value'], dict) and
               r['value'].get('kind')=='unclear' for r in active):
            continue
        grades = [r for r in active if r['field']=='grade']
        if (not grades or any(r['uncertain'] or r['human_rejected'] or not isinstance(r['value'],str)
                              for r in grades) or len({r['value'] for r in grades}) != 1):
            continue
        for row in grades:
            revision = str(row['delivery_revision_id'])
            if (revision not in approved or row['revision_sha256'] != row['fact_sha256'] or
                    row['revision_operation'] != 'upsert' or str(row['revision_subject']) != subject or
                    str(row['revision_version']) != str(version['id']) or row['revision_value'] != row['value'] or
                    row['revision_citation'] != row['citation'] or row['revision_field'] != 'grade' or
                    row['revision_kind'] != 'route' or row['revision_uncertain'] is not False):
                continue
            if system := source_grade(entries[subject],entities[subject],version,row,plates):
                selected[subject]=(row,system)
                break
    return selected


def stage(db, version, entries, entities, plates, counts, fields_for):
    subjects = sorted(entries)
    if not subjects:
        return []
    if len(subjects) > MAX_FACTS:
        raise ValueError('website_grade_scope_limit')
    # Existing reviewed-input selection (including revocations and retired
    # reviewer authority) identifies the same revisions the compiler uses,
    # without fetching the whole fact payload for every image.
    approved = {str(r['revision_id']) for r in climb_assembly.approved_rows(
        db, version['id'], subjects, revision_ids=True)}
    if not approved:
        return []
    from rockingest_engine.current_publications import active_sql
    rows=db.execute(f"""SELECT f.*,p.sha256 AS page_sha256,b.source_subject_id,
         r.sha256 AS revision_sha256,r.payload->>'operation' AS revision_operation,
         r.payload->>'sourceSubjectId' AS revision_subject,r.payload->>'sourceVersionId' AS revision_version,
         r.payload->'value' AS revision_value,r.payload->'citation' AS revision_citation,
         r.payload->>'field' AS revision_field,r.payload->>'subjectKind' AS revision_kind,
         r.payload->'uncertain' AS revision_uncertain,
         EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id
             WHERE d.fact_id=f.id AND d.decision IN ('rejected','corrected') AND NOT(q.input ? 'system')) AS human_rejected
      FROM facts f JOIN pages p ON p.id=f.page_id AND p.version_id=f.version_id
      JOIN source_entity_bindings b ON b.entity_key=f.subject_key
      JOIN source_subject_identities si ON si.id=b.source_subject_id AND si.source_id=%s
      LEFT JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
      WHERE f.version_id=%s AND b.source_subject_id=ANY(%s::uuid[])
       AND f.field IN ('grade','grade_system','source_grade_finding')
       AND (f.field='grade_system' OR ((NOT f.superseded AND NOT f.removed) AND {active_sql()}))
      ORDER BY b.source_subject_id,f.created_at,f.id LIMIT %s""",(version['source_id'],version['id'],subjects,MAX_FACTS+1)).fetchall()
    if len(rows)>MAX_FACTS:
        raise ValueError('website_grade_scope_facts_limit')
    result=[]
    for subject,(row,system) in selected(rows,approved,entries,entities,version,plates).items():
        citation={**row['citation'],'locator':{**row['citation']['locator'],
            'gradeSystemMethod':roped_grades.RECIPE,'gradeSystemGradeRevisionId':str(row['delivery_revision_id'])}}
        # The ordinary website fact writer and its normal automatic gate,
        # not an owner mutation nor a special approval, publish the scale.
        fields_for(db,version,row['unit_id'],entities[subject],subject,citation,{'grade_system':system},counts)
        result.append({'sourceSubjectId':subject,'system':system,'grade':row['value'],
                       'gradeRevisionId':str(row['delivery_revision_id'])})
    return result

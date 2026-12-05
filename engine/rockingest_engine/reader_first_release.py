"""Ordinary bounded reassessment of the two Rules 9 website hold classes after release."""
import os

from .db import digest

BATCH=4
POLICY='reader_first_source_assessment_recheck_v1'


def potential_marked_cliff(entry,scope,source_id,edition_id):
    """Only an already retained ordinary source-panel association can wake a new reader.

    This is admission, not a placement election or approval. The ordinary
    reader reconstructs the exact panel, current inventory and Raw Fact, then
    the normal marked-review/assessment and owner gates still decide.
    """
    errors=entry.get('assemblyErrors') or []
    if (not isinstance(errors,list) or entry.get('ownerReceipt') or entry.get('rock') or
            not any(e in ('physical_rock_unresolved','pending_work:location','pending_work:line','awaiting_unverified_marking') for e in errors)):
        return False
    proof=entry.get('websiteCliffAssociation')
    if not isinstance(proof,dict):
        return False
    try:
        original=proof['original']
        if ((proof['sourceId'],proof['editionId'],proof['originalSha256'],proof['section'])!=
                (str(source_id),str(edition_id),scope['originalSha256'],scope['section']) or
                (proof['sourceSubjectId'],proof['number'],proof['name'])!=(entry['subjectId'],entry['number'],entry['name']) or
                not proof['cliffSourceSubjectId'] or not proof['cliffName'] or original['heading']!=proof['cliffName'] or
                original['printedRow']['number']!=proof['number'] or not original['panelId'] or
                not original['traceRequirementId'] or original['trace']!='blocked'):
            return False
        pages={(page['url'],page['sha256']):page.get('language') for page in scope['pages']}
        publisher=[p['locator'] for p in proof['publisherRows']]
        gallery=original['galleryCitations']
        return (len(publisher)==2 and len({p['record']['sourceRowId'] for p in proof['publisherRows']})==1 and
                len(gallery)==2 and {p['language'] for p in publisher}=={'pt','en'} and {p['language'] for p in gallery}=={'pt','en'} and
                all(pages.get((p['sourceUrl'],p['sourceSha256']))==p['language'] for p in [*publisher,*gallery]) and
                sum((image['url'],image['sha256'])==(original['imageUrl'],original['originalSha256']) for image in scope['images'])==1)
    except (KeyError,IndexError,TypeError,AttributeError):
        return False


def held(entry,scope,*,marked=False,local_panel=False,source_id=None,edition_id=None):
    """Only ordinary independently bound location/map work becomes re-assessable."""
    errors=entry.get('assemblyErrors') or []
    proof=entry.get('websiteLocationProof') or {}
    if not isinstance(errors,list) or not isinstance(proof,dict):
        return False
    if ('pending_work:location' in errors and any(isinstance(e,str) and e.startswith('container_map_assessment_pending:') for e in errors)
            and entry.get('subjectId') and proof.get('scopeSha256')==scope['evidenceSha256'] and
            proof.get('proofSha256')==digest({k:v for k,v in proof.items() if k!='proofSha256'})):
        return True
    if local_panel and not entry.get('ownerReceipt') and 'pending_work:location' in errors and not proof:
        from .reader_local_cliff_pending import panel_source
        if panel_source(scope,entry,edition_id):
            return True
    return marked and potential_marked_cliff(entry,scope,source_id,edition_id)


def eligible(row,installed,*,marked=False,local_panel=False):
    """No change, no job; a missing/incomplete original remains held."""
    data=row['inventory'];source=row['source_sha'];scope=data.get('captureScope') or {}
    if (row['input'].get('reader')==installed or row['input'].get('readerApproval') or
            row['input'].get('section')!=row['section'] or row['input'].get('sha256')!=source or
            row['input'].get('readerFirstAssessmentRecheck',{}).get('candidateReader')==installed or
            scope.get('complete') is not True or scope.get('holds') or scope.get('section')!=row['section'] or
            scope.get('originalSha256')!=source or scope.get('evidenceSha256')!=digest({k:v for k,v in scope.items() if k!='evidenceSha256'}) or
            data.get('stage')!=3):
        return False
    return any(held(entry,scope,marked=marked,local_panel=local_panel,source_id=row.get('source_id'),edition_id=row['version_id']) for entry in data.get('entries',()))


def admit(db,*,commissioned=None,marked_commissioned=False,local_panel_commissioned=False):
    """Only one compatible current job per sector; never write a verdict or a receipt."""
    from . import reader_delivery_capabilities as caps,source_imports
    if commissioned is None:
        if os.environ.get(caps.OPT_IN_ASSESSMENTS)!='1':
            return []
        flags=caps.available()
        commissioned=caps.ASSESSMENT_FLAG in flags
        marked_commissioned=commissioned and caps.FLAGS<=flags
        local_panel_commissioned=commissioned and 'pendingSourceLines' in flags
    if not commissioned:
        return []
    source_imports.check_lane(db)
    if not db.execute('SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked',(source_imports.WORKER_LOCK,)).fetchone()['locked']:
        return []
    if not db.execute("SELECT 1 FROM settings WHERE id=1 AND NOT paused AND operation_mode='automatic' FOR SHARE").fetchone():
        return []
    installed=source_imports.reader_revision('application/zip')
    scope=os.environ.get('ROCKINGEST_QUALIFICATION_SOURCE_EDITION')
    section=os.environ.get('ROCKINGEST_QUALIFICATION_SECTION')
    # Current pointer + held ordinary job, never retired/incomplete records or a global source walk. The
    # bounded existence filter uses only current section inventories carrying the applicable proof.
    rows=db.execute("""SELECT j.id,j.version_id,j.input,j.basis,v.sha256 AS source_sha,v.source_id,
                           s.section,s.inventory_id,u.input AS inventory
        FROM source_import_sections s JOIN versions v ON v.id=s.version_id AND v.current
        JOIN sources src ON src.id=v.source_id AND src.retired_at IS NULL
        JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id AND u.kind='source_entry_inventory'
        JOIN source_import_runs j ON j.version_id=v.id AND j.input->>'step'='website:'||s.section
         AND j.state='blocked' AND j.due_at IS NULL AND j.input->>'reader' IS DISTINCT FROM %s
         AND j.outcome->>'reason'='source_requirements_outstanding'
        WHERE v.media_type='application/zip' AND NOT v.capture_closed AND v.sha256=v.original_blob
         AND (%s::text IS NULL OR v.id::text=%s) AND (%s::text IS NULL OR s.section=%s)
         AND u.input->>'stage'='3' AND u.input#>>'{captureScope,complete}'='true'
         AND NOT j.input ? 'readerApproval'
         AND EXISTS (SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(u.input->'entries')='array' THEN u.input->'entries' ELSE '[]'::jsonb END) AS entry
                     WHERE (entry ? 'websiteLocationProof' AND entry->'assemblyErrors' ? 'pending_work:location'
                       AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof(entry->'assemblyErrors')='array' THEN entry->'assemblyErrors' ELSE '[]'::jsonb END) error
                                   WHERE starts_with(error,'container_map_assessment_pending:')))
                       OR (%s AND entry ? 'websiteCliffAssociation' AND entry->'assemblyErrors' ?|
                            ARRAY['physical_rock_unresolved','pending_work:location','pending_work:line','awaiting_unverified_marking'])
                       OR (%s AND entry#>>'{rock,citation,locator,photographedCliff,recipe}'='publisher-described-numbered-cliff-v1'
                            AND entry->'assemblyErrors' ? 'pending_work:location'))
         AND NOT EXISTS (SELECT 1 FROM source_import_runs competing WHERE competing.version_id=j.version_id
                         AND competing.input->>'step'=j.input->>'step' AND competing.id<>j.id
                         AND competing.state<>'superseded')
        ORDER BY j.updated_at,j.id LIMIT %s""",
        (installed,scope,scope,section,section,marked_commissioned,local_panel_commissioned,BATCH)).fetchall()
    result=[]
    for row in rows:
        cut=str(row['version_id'])+row['input']['step']
        if not db.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS locked',(cut,)).fetchone()['locked']:
            continue
        # Same lock order as ordinary companion registration; confirm no concurrent intake moved the source.
        now=db.execute("""SELECT j.input,j.basis,u.input AS inventory FROM source_import_runs j
            JOIN source_import_sections s ON s.version_id=j.version_id AND s.section=%s AND s.inventory_id=%s
            JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id
            JOIN versions v ON v.id=j.version_id AND v.current AND v.sha256=%s
            WHERE j.id=%s AND j.state='blocked' AND j.due_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM source_import_runs rival WHERE rival.version_id=j.version_id
                       AND rival.input->>'step'=j.input->>'step' AND rival.id<>j.id AND rival.state<>'superseded')
            FOR UPDATE OF j""",(row['section'],row['inventory_id'],row['source_sha'],row['id'])).fetchone()
        if not now or any(now[key]!=row[key] for key in ('input','basis','inventory')) or not eligible(row,installed,marked=marked_commissioned,local_panel=local_panel_commissioned):
            continue
        inputs={k:v for k,v in row['input'].items() if k not in ('step','reader','sha256','readerFirstAssessmentRecheck')}
        admission={'policy':POLICY,'candidateReader':installed,'baselineReader':row['input']['reader'],
                   'baselineJobId':str(row['id']),'inventoryId':str(row['inventory_id']),
                   'scopeSha256':row['inventory']['captureScope']['evidenceSha256']}
        job=source_imports.submit(db,row['version_id'],row['input']['step'],**inputs,readerFirstAssessmentRecheck=admission)
        result.append({'jobId':job,'baselineJobId':str(row['id'])})
    return result

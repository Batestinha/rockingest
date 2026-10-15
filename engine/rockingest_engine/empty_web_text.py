"""Image-only pages need visual interpretation, not an empty text agent call."""
from psycopg.types.json import Jsonb

from . import semantics
from .db import audit, schedule_next

RECIPE = 'web-image-only-v1'
ELIGIBLE = r'''u.kind='extract' AND u.receipt IS NULL AND u.workflow_id IS NULL
    AND u.input->>'evidenceScope'='text' AND u.input ? 'webEvidence'
    AND btrim(u.input->>'text', E' \t\r\n')='' AND btrim(u.input->>'fullText', E' \t\r\n')=''
    AND NOT (u.input ?| array['targetIds','feedbackId'])
    AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
    AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.unit_id=u.id)'''
CANDIDATES = '''WITH empty_units AS MATERIALIZED (
    SELECT u.id,u.version_id,u.ordinal,(u.input->>'pageId')::uuid page_id,u.input->>'webEvidence' manifest
    FROM units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
    WHERE v.current AND s.retired_at IS NULL AND ''' + ELIGIBLE + '''),
    visual_pages AS MATERIALIZED (
    SELECT DISTINCT u.version_id,(u.input->>'pageId')::uuid page_id,u.input->>'webEvidence' manifest
    FROM units u JOIN versions v ON v.id=u.version_id
    WHERE v.current AND u.kind='extract' AND u.input->>'evidenceScope'='image' AND u.input_key LIKE 'web-image:%')
    SELECT u.id,u.version_id FROM empty_units u JOIN pages p ON p.id=u.page_id
    JOIN visual_pages i ON i.version_id=u.version_id AND i.page_id=u.page_id AND i.manifest=u.manifest
    WHERE p.web_evidence->>'manifestSha256'=u.manifest
      AND p.geometry->'layers' IS NOT NULL
      AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p.geometry->'layers') layer
          WHERE btrim(layer->>'text', E' \\t\\r\\n')<>'')
    ORDER BY u.ordinal LIMIT 64'''


def image_regions(page):
    return [(index, image) for index, image in enumerate((page.get('web_evidence') or {}).get('imageRegions', []))
            if image['boundingBox']['width'] * page['width'] >= 100
            and image['boundingBox']['height'] * page['height'] >= 100]


def retire_pending(db):
    """Retire only never-started empty work with existing visual obligations.

    Preserve all original inputs and agent receipts. This technical receipt is
    not an AI assessment; native image interpretation and review remain pending.
    """
    rows = db.execute(CANDIDATES).fetchall()
    for version_id in sorted({row['version_id'] for row in rows}, key=str):
        # Match source arbitration's lock order before touching any queued work.
        if not db.execute('SELECT id FROM versions WHERE id=%s AND current FOR NO KEY UPDATE SKIP LOCKED',
                          (version_id,)).fetchone():
            continue
        changed = False
        for row in (row for row in rows if row['version_id'] == version_id):
            unit = db.execute('SELECT u.* FROM units u WHERE u.id=%s AND ' + ELIGIBLE, (row['id'],)).fetchone()
            if not unit:
                continue
            page = db.execute('SELECT * FROM pages WHERE id=%s AND version_id=%s',
                              (unit['input']['pageId'], version_id)).fetchone()
            if not page or not page.get('web_evidence'):
                continue
            try:
                semantics.check_evidence_binding(unit['input'], page)
                if semantics.evidence_text(page).strip():
                    continue
            except ValueError:
                continue  # Changed/invalid evidence still needs normal recovery.
            keys = [f"web-image:{page['id']}:{unit['input']['webEvidence']}:{index}"
                    for index, _ in image_regions(page)]
            images = db.execute('SELECT id,receipt FROM units WHERE version_id=%s AND kind=\'extract\' AND input_key=ANY(%s)',
                                (version_id, keys)).fetchall() if keys else []
            if not images or len(images) != len(keys) or any(
                    any(key.startswith(('replacedBy', 'supersededBy')) for key in (image['receipt'] or {})) for image in images):
                continue
            receipt = {'skippedEmptyText': RECIPE, 'imageUnits': [str(image['id']) for image in images],
                       'reason': 'No written evidence. Native image interpretation and independent review remain required.'}
            db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
                       (Jsonb(receipt), unit['id']))
            audit(db, None, 'interpretation.empty_text_skipped', unit['id'], receipt)
            changed = True
        if changed:
            schedule_next(db, version_id)

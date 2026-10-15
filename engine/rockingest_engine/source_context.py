"""Bind interpretation to a captured website and retire replaced proposals.

This module schedules native interpretation/review work. It never assigns a
subject name, parent, attribute or approval on behalf of an agent or reviewer.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from . import blobs, semantics
from .db import add_unit, audit, digest, schedule_next

RECIPE = 'captured-source-context-v2'

# Materialization is intentional: only units owning live unreviewed facts can
# need retirement. Do not compare every constructed page with the entire work
# backlog (whose inputs include large, immutable context snapshots).
DISCONNECTED = '''WITH live_units AS MATERIALIZED (
        SELECT DISTINCT f.unit_id FROM facts f JOIN versions v ON v.id=f.version_id
        JOIN sources s ON s.id=v.source_id
        WHERE v.current AND v.capture_closed AND s.retired_at IS NULL
        AND f.ready AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
    ), unit_pages AS MATERIALIZED (
        SELECT u.id,u.input->>'pageId' AS page_id,u.input->>'webEvidence' AS manifest
        FROM live_units l JOIN units u ON u.id=l.unit_id
    ), disconnected AS MATERIALIZED (
        SELECT u.id,p.id AS page_id,p.version_id,p.web_evidence->>'manifestSha256' AS manifest
        FROM unit_pages u JOIN pages original ON original.id=u.page_id::uuid
        JOIN pages p ON p.id=coalesce(original.container_page_id,original.id)
        WHERE p.web_evidence IS NOT NULL
        AND u.manifest IS DISTINCT FROM p.web_evidence->>'manifestSha256'
    )
    SELECT d.* FROM disconnected d WHERE EXISTS(
        SELECT 1 FROM units current WHERE current.version_id=d.version_id
        AND current.input->>'pageId'=d.page_id::text
        AND current.input->>'webEvidence'=d.manifest)
    ORDER BY d.id LIMIT 30'''

CONTEXT_UPGRADES = '''WITH candidates AS MATERIALIZED (
        SELECT u.id,u.ordinal,u.input->>'pageId' AS page_id,u.input->>'webEvidence' AS manifest,
            u.input->>'evidenceScope' AS scope
        FROM units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE v.current AND v.capture_closed AND s.retired_at IS NULL
        AND u.kind IN ('extract','correct','verify') AND NOT (u.input ? 'feedbackId')
        AND (u.receipt IS NULL OR (u.kind='verify' AND u.receipt->'assessment'->>'accepted'='true'))
        AND (u.input->>'sourceContextRecipe' IS DISTINCT FROM %s OR
            (u.receipt IS NOT NULL AND u.receipt->>'semanticReviewRecipe' IS DISTINCT FROM %s))
        AND NOT EXISTS(SELECT 1 FROM units replacement WHERE replacement.version_id=u.version_id
            AND replacement.input_key='context:'||u.id::text||':'||%s)
        AND NOT EXISTS(SELECT 1 FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id AND w.status='PENDING')
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.attempt=u.attempt AND a.state='running')
    )
    SELECT u.* FROM candidates c JOIN pages p ON p.id=c.page_id::uuid JOIN units u ON u.id=c.id
    WHERE p.web_evidence IS NOT NULL AND p.geometry ? 'layers'
    AND c.manifest=p.web_evidence->>'manifestSha256'
    ORDER BY CASE WHEN c.scope='text' THEN 0 ELSE 1 END,c.ordinal
    LIMIT 30 FOR UPDATE OF u SKIP LOCKED'''


def snapshot(page):
    result = {key: str(page[key]) if key in ('id', 'version_id') else page[key]
              for key in ('id', 'version_id', 'number', 'text', 'title', 'url', 'sha256', 'image_blob')}
    if page.get('web_evidence'):
        result.update(web_evidence={'manifestSha256': page['web_evidence']['manifestSha256']},
                      geometry={'layers': [{'text': semantics.evidence_text(page)}]})
    if page.get('section') is not None:
        result['guidebookSection'] = {key: page['section'][key] for key in ('path', 'role')}
    return result


def guidebook_context_order(rows, page, section, ordinal):
    """Retrieve named sections and their ancestors before nearby filler.

    The independently reviewed outline is a retrieval index, not a substitute
    for cited source text or an instruction to create entities. Keep every
    matching path when a name occurs in several places so the native agents
    can resolve the ambiguity from the original evidence.
    """
    by_path = defaultdict(list)
    for row in rows:
        if row['has_text'] and str(row['id']) != str(page['id']):
            by_path[tuple(row['section']['path'])].append(row)
    target_path = tuple(section['path'])
    text = semantics.identity(semantics.evidence_text(page))
    # An image-only section can still identify the location mentioned in an
    # overview. Its containing sections supply the textual identity evidence.
    all_paths = {tuple(row['section']['path']) for row in rows}
    mentioned = [path for path in all_paths if path and len(path[-1].strip()) >= 3
                 and re.search(r'(?<!\w)' + re.escape(semantics.identity(path[-1])) + r'(?!\w)', text)]
    anchors = {}

    def include(row):
        anchors.setdefault(str(row['id']), len(anchors))

    welcome = sorted((r for r in rows if r['has_text'] and r['section']['role'] == 'welcome'
                      and str(r['id']) != str(page['id'])), key=lambda r: r['ordinal'])
    for row in welcome[:2]:
        include(row)
    for path in [target_path, *sorted(set(mentioned))]:
        for length in range(1, len(path) + 1):
            for row in sorted(by_path.get(path[:length], []), key=lambda r: r['ordinal'])[:2]:
                include(row)

    def priority(row):
        key = str(row['id'])
        if key in anchors:
            return 0, anchors[key], row['ordinal']
        same = tuple(row['section']['path']) == target_path
        return 1 if same else 2, abs(row['ordinal'] - ordinal), row['ordinal']

    return sorted((r for r in rows if r['has_text'] and str(r['id']) != str(page['id'])), key=priority)


def website_context(db, page):
    """Bounded, immutable neighbouring evidence, with named pages preferred.

    A single article must not invent a different root or lose the enclosing
    geography merely because its extract starts below the site navigation.
    Names here select evidence only; agents still determine all relationships.
    """
    document=db.execute('SELECT document_id,section,ordinal FROM review_document_pages WHERE page_id=%s',(page['id'],)).fetchone()
    if document:
        index=db.execute('''SELECT p.id,r.ordinal,r.section,length(trim(p.text))>0 AS has_text
            FROM review_document_pages r JOIN pages p ON p.id=r.page_id
            WHERE r.document_id=%s ORDER BY r.ordinal''', (document['document_id'],)).fetchall()
        ordered=guidebook_context_order(index,page,document['section'],document['ordinal'])
        pages=db.execute('''SELECT p.id,p.version_id,p.number,p.text,p.title,p.url,p.sha256,p.image_blob,r.section,
            jsonb_build_object('manifestSha256',p.web_evidence->>'manifestSha256') AS web_evidence,
            jsonb_build_object('layers',jsonb_build_array(jsonb_build_object('text',p.text))) AS geometry
            FROM review_document_pages r JOIN pages p ON p.id=r.page_id
            WHERE r.document_id=%s AND p.id=ANY(%s::uuid[])''',
            (document['document_id'],[str(r['id']) for r in ordered[:80]])).fetchall()
        by_id={str(p['id']):p for p in pages}
        selected=[];budget=48000
        for row in ordered[:80]:
            other=by_id[str(row['id'])]
            size=len(semantics.evidence_text(other))
            if size<=budget:selected.append(snapshot(other));budget-=size
        return selected
    pages = db.execute('''SELECT p.* FROM pages p WHERE p.version_id=%s AND p.id<>%s
        AND p.container_page_id IS NULL AND p.web_evidence IS NOT NULL AND p.geometry ? 'layers'
        ORDER BY p.number LIMIT 100''', (page['version_id'], page['id'])).fetchall()
    target = semantics.identity(semantics.evidence_text(page))

    def priority(other):
        title = semantics.identity(other['title'].split('|', 1)[0].strip())
        path = urlsplit(other.get('url') or '').path.strip('/').split('/')
        home = len(path) <= 1 or title in ('home', 'inicio', 'início')
        mentioned = len(title) >= 4 and title in target
        return (0 if home else 1 if mentioned else 2, len(semantics.evidence_text(other)), other['number'])

    selected, budget = [], 32000
    for other in sorted(pages, key=priority):
        size = len(semantics.evidence_text(other))
        if size <= budget:
            selected.append(snapshot(other))
            budget -= size
    return selected


def retire_unreviewed(db, unit_id):
    return [str(row['id']) for row in db.execute('''UPDATE facts f SET ready=false,superseded=true
        WHERE f.unit_id=%s AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id OR d.id=f.inherited_decision_id)
        RETURNING f.id''', (unit_id,)).fetchall()]


def bind_cited_context(db, unit):
    """Resolve candidate citations only within this immutable captured version.

    Required evidence outranks optional neighbouring pages in the size budget.
    This derives a prompt input without changing the stored unit, candidate or
    source. It cannot make a claim ready: compilation and independent semantic
    review still have to succeed with the actual retrieved evidence.
    """
    data = unit['input']
    if not data.get('webEvidence') or not data.get('candidateBlob'):
        return unit
    raw = json.loads(blobs.read(data['candidateBlob']))
    if not isinstance(raw, dict):
        return unit
    needed = set()
    for key in ('entities', 'references'):
        for item in raw.get(key, []) if isinstance(raw.get(key, []), list) else []:
            cite = item.get('citation') if isinstance(item, dict) else None
            number = cite.get('pageNumber') if isinstance(cite, dict) else None
            if type(number) is int and number > 0:
                needed.add(number)
    target = db.execute('SELECT number FROM pages WHERE id=%s AND version_id=%s',
                        (data['pageId'], unit['version_id'])).fetchone()
    if target:
        needed.discard(target['number'])
    context = data.get('context', [])
    missing = needed - {page['number'] for page in context}
    if not missing:
        return unit
    captured = db.execute('''SELECT * FROM pages WHERE version_id=%s AND number=ANY(%s)
        ORDER BY number''', (unit['version_id'], sorted(missing))).fetchall()
    if not captured:
        return unit  # The normal check rejects nonexistent citation pages.
    required = [page for page in context if page['number'] in needed] + [snapshot(page) for page in captured]
    size = sum(len(semantics.evidence_text(page)) for page in required)
    if size > 120000:
        raise RuntimeError('agent_context_too_large')
    result = list(required)
    for page in context:
        if page['number'] not in needed and size + len(semantics.evidence_text(page)) <= 32000:
            result.append(page)
            size += len(semantics.evidence_text(page))
    return {**unit, 'input': {**data, 'context': result,
        'resolvedContextPages': [str(page['id']) for page in captured], 'resolvedContextSha256': digest(result)}}


def misretired_citation_units(db, version_id=None):
    """Locate current verified work retired by the former citation-page join.

    Recovery schedules a new native verification, never reinstates fact values
    or changes a human decision. The original retirement receipt stays intact.
    """
    return db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id JOIN pages p ON p.id::text=u.input->>'pageId'
        WHERE v.current AND s.retired_at IS NULL AND (%s::uuid IS NULL OR u.version_id=%s)
        AND u.kind='verify' AND u.receipt->'assessment'->>'accepted'='true'
        AND u.input->>'sourceContextRecipe'=%s AND u.receipt->>'semanticReviewRecipe'=%s
        AND u.input->>'webEvidence'=p.web_evidence->>'manifestSha256' AND NOT (u.input ? 'feedbackId')
        AND EXISTS(SELECT 1 FROM audit a JOIN facts f ON f.unit_id=u.id
            AND a.details->'facts' ? f.id::text
            WHERE a.resource_id=u.id AND a.action='source_context.retire_disconnected'
            AND a.details->>'pageId'<>u.input->>'pageId' AND f.superseded AND NOT f.ready)
        AND NOT EXISTS(SELECT 1 FROM facts f JOIN decisions d ON d.fact_id=f.id OR d.id=f.inherited_decision_id
            WHERE f.unit_id=u.id)
        AND NOT EXISTS(SELECT 1 FROM units replacement WHERE replacement.version_id=u.version_id
            AND replacement.input_key='citation-recovery:'||u.id::text||':owned-page-v1')
        ORDER BY u.ordinal LIMIT 30''', (version_id, version_id, RECIPE, semantics.REVIEW_RECIPE)).fetchall()


def pending_refresh(db, version_id):
    # A completed old verifier is not completion of the new source-context
    # contract. Count the replacement obligation even between maintenance ticks.
    return len(misretired_citation_units(db, version_id)) + db.execute('''SELECT count(*) AS n FROM units u JOIN pages p ON p.id::text=u.input->>'pageId'
        WHERE u.version_id=%s AND p.web_evidence IS NOT NULL AND u.kind='verify'
        AND u.input->>'webEvidence'=p.web_evidence->>'manifestSha256'
        AND u.receipt->'assessment'->>'accepted'='true' AND NOT (u.input ? 'feedbackId')
        AND (u.input->>'sourceContextRecipe' IS DISTINCT FROM %s
             OR u.receipt->>'semanticReviewRecipe' IS DISTINCT FROM %s)
        AND NOT EXISTS(SELECT 1 FROM units replacement WHERE replacement.version_id=u.version_id
            AND replacement.input_key='context:'||u.id::text||':'||%s)''',
        (version_id, RECIPE, semantics.REVIEW_RECIPE, RECIPE)).fetchone()['n']


def refresh(db):
    """Upgrade old website work once, with replacement work in the same commit.

    Legacy disconnected facts are superseded only after the constructed page
    has durable interpretation work. Accepted current candidates are sent back
    to independent review; rejected candidates follow the ordinary correction
    and subdivision machinery. Original candidates and receipts remain intact.
    """
    for unit in misretired_citation_units(db):
        data = {key: value for key, value in unit['input'].items() if key != 'targetIds'}
        child = add_unit(db, unit['version_id'], 'verify', f"citation-recovery:{unit['id']}:owned-page-v1", data)
        audit(db, None, 'source_context.recover_citations', unit['id'], {'childUnit': child})
        schedule_next(db, unit['version_id'])

    # Compare the presentation processed by the unit, not each fact's citation.
    # A valid result can cite identity/parent evidence on other captured pages.
    legacy = db.execute(DISCONNECTED).fetchall()
    for unit in legacy:
        retired = retire_unreviewed(db, unit['id'])
        audit(db, None, 'source_context.retire_disconnected', unit['id'],
              {'recipe': RECIPE, 'pageId': str(unit['page_id']),
               'manifestSha256': unit['manifest'], 'facts': retired})

    units = db.execute(CONTEXT_UPGRADES, (RECIPE, semantics.REVIEW_RECIPE, RECIPE)).fetchall()
    for unit in units:
        page = db.execute('SELECT * FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()
        data = {**unit['input'], 'context': website_context(db, page), 'sourceContextRecipe': RECIPE}
        # This is an interpretation upgrade, not a user correction. Retired
        # proposals remain in history while each replacement scope is verified.
        if unit['receipt'] is not None:
            data.pop('targetIds', None)
        try:
            data = bind_cited_context(db, {**unit, 'input': data})['input']
        except RuntimeError as error:
            if str(error) != 'agent_context_too_large':
                raise
            # The queued attempt owns subdivision. A large candidate must not
            # prevent maintenance of unrelated sources.
        child = add_unit(db, unit['version_id'], unit['kind'], f"context:{unit['id']}:{RECIPE}", data)
        retired = retire_unreviewed(db, unit['id'])
        if unit['receipt'] is None:
            db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s''',
                       (Jsonb({'replacedBySourceContext': RECIPE, 'childUnits': [child]}), unit['id']))
        audit(db, None, 'source_context.revalidate', unit['id'],
              {'recipe': RECIPE, 'childUnit': child, 'facts': retired, 'contextSha256': digest(data['context'])})
        schedule_next(db, unit['version_id'])

"""Deterministic review coverage and immutable receipts for completed units."""
from __future__ import annotations

from . import workflow

import copy
import hashlib
from typing import Any

from .evidence import canonical_json
from .review_response import ReviewResponseError

POLICY = 'source-review-units-v1'
MAX_REGIONS = 8
MAX_CANDIDATES = 32


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def partition(context: dict, *, post_adjudication: bool = False) -> list[dict]:
    artifact = context.get('pageArtifact') or {}
    regions = (artifact.get('ocrRegionSet') or {}).get('regions', [])
    tables = artifact.get('tables', [])
    segments = (artifact.get('webSnapshot') or {}).get('contentSegments', [])
    evidence = [('ocr', i, 0) for i in range(len(regions))]
    evidence += [('table', i, j) for i, table in enumerate(tables) for j in range(len(table.get('rows', [])))]
    evidence += [('text', i, 0) for i in range(len(segments))]
    candidates = context.get('deterministicCandidates', [])
    count = max(1, (len(evidence)+MAX_REGIONS-1)//MAX_REGIONS,
                (len(candidates)+MAX_CANDIDATES-1)//MAX_CANDIDATES)
    if count == 1:
        return [context]
    units = []
    for ordinal in range(count):
        unit = copy.deepcopy(context)
        selected = evidence[ordinal*MAX_REGIONS:(ordinal+1)*MAX_REGIONS]
        selected_candidates = candidates[ordinal*MAX_CANDIDATES:(ordinal+1)*MAX_CANDIDATES]
        unit['deterministicCandidates'] = copy.deepcopy(selected_candidates)
        unit['deterministicCandidateCount'] = len(selected_candidates)
        # Full candidate index prevents an omission claim for a candidate owned
        # by another unit. Only selected candidates contribute to this audit.
        unit['pageCandidates'] = copy.deepcopy(candidates)
        scoped = unit.setdefault('pageArtifact', {})
        if 'ocrRegionSet' in scoped:
            scoped['ocrRegionSet']['regions'] = [regions[i] for kind, i, _ in selected if kind == 'ocr']
        scoped['tables'] = [{**table, 'rows': [table['rows'][j] for kind, i, j in selected
                                            if kind == 'table' and i == index]}
                            for index, table in enumerate(tables)
                            if any(kind == 'table' and i == index for kind, i, _ in selected)]
        if 'webSnapshot' in scoped:
            scoped['webSnapshot']['contentSegments'] = [segments[i] for kind, i, _ in selected if kind == 'text']
        # These whole-page hints are not a unit's acceptance decision. The full
        # source and candidate index remain available for cross-unit context.
        for name in ('sourceRouteTableAudit', 'sourcePdfRouteLabelAudit'):
            if name in unit:
                unit['pageOverview' + name[0].upper() + name[1:]] = unit.pop(name)
        unit['reviewUnit'] = {'policyVersion': POLICY, 'ordinal': ordinal, 'total': count,
            'evidence': selected, 'candidateIds': [item['id'] for item in selected_candidates],
            'postAdjudicationReview': post_adjudication}
        unit['reviewUnit']['id'] = digest(unit)
        units.append(unit)
    return units


def manifest_digest(units: list[dict], input_sha256: str) -> str:
    return digest({'policy': POLICY, 'inputSha256': input_sha256,
                   'units': [unit['reviewUnit']['id'] for unit in units]})


def load_receipts(database_url: str, page_id: str, input_sha256: str, manifest: str) -> dict:
    import psycopg
    from psycopg.rows import dict_row
    with workflow.connection(database_url, row_factory=dict_row) as conn:
        rows = conn.execute("""SELECT unit_id,result_json,context_sha256 FROM runtime_review_unit_receipts
            WHERE source_page_id=%s AND input_sha256=%s AND manifest_sha256=%s""",
            [page_id, input_sha256, manifest]).fetchall()
    return {row['unit_id']: row for row in rows}


def select_unit(database_url: str, job_id: str, unit: dict, manifest: str, completed: int) -> None:
    import psycopg
    with workflow.connection(database_url) as conn:
        changed = conn.execute("""UPDATE codex_jobs SET input_json=input_json || jsonb_build_object(
            'reviewUnitId',%s::text,'reviewUnitManifest',%s::text,'reviewUnitsComplete',%s::int,'reviewUnitsTotal',%s::int,
            'reviewModelCalls',CASE WHEN input_json->>'reviewUnitId'=%s THEN
              COALESCE(input_json->'reviewModelCalls','0'::jsonb) ELSE '0'::jsonb END,
            'automaticOutputRetry',CASE WHEN input_json->>'reviewUnitId'=%s THEN
              COALESCE(input_json->'automaticOutputRetry','0'::jsonb) ELSE '0'::jsonb END,
            'automaticTimeoutRetry',CASE WHEN input_json->>'reviewUnitId'=%s THEN
              COALESCE(input_json->'automaticTimeoutRetry','0'::jsonb) ELSE '0'::jsonb END),updated_at=now()
            WHERE id=%s AND state='running'""",
            [unit['id'],manifest,completed,unit['total'],unit['id'],unit['id'],unit['id'],job_id])
        if changed.rowcount != 1:
            raise RuntimeError('Review unit lost its native job claim')


def save_receipt(database_url: str, job, *, input_sha256: str, manifest: str,
                  unit_id: str, record: dict, context_sha256: str) -> None:
    import psycopg
    from psycopg.types.json import Jsonb
    with workflow.connection(database_url) as conn, conn.transaction():
        current = conn.execute("""SELECT id FROM codex_jobs WHERE id=%s AND state='running'
            AND rockingest_review_input_sha256(resource_id)=%s FOR UPDATE""", [job.id,input_sha256]).fetchone()
        if current is None:
            raise ReviewResponseError('Review evidence changed before saving its unit')
        conn.execute("""INSERT INTO runtime_review_unit_receipts(source_page_id,input_sha256,
            manifest_sha256,unit_id,job_id,result_json,context_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(source_page_id,input_sha256,manifest_sha256,unit_id) DO NOTHING""",
            [job.resource_id,input_sha256,manifest,unit_id,job.id,Jsonb(record),context_sha256])
        job.workflow_claim.checkpoint(conn,'review-unit:'+manifest+':'+unit_id,{
            'sourcePageId':job.resource_id,'inputSha256':input_sha256,'manifestSha256':manifest,
            'unitId':unit_id,'recordSha256':digest(record),'contextSha256':context_sha256})


def yield_job(database_url: str, job, *, completed: int, total: int) -> None:
    import psycopg
    from .codex_jobs import _insert_event
    with workflow.connection(database_url) as conn, conn.transaction():
        changed = conn.execute("""UPDATE codex_jobs SET state='queued',started_at=NULL,available_at=now(),
            input_json=(input_json-'reviewModelCallInFlight')||jsonb_build_object(
              'reviewUnitsComplete',%s::int,'reviewUnitsTotal',%s::int,'reviewContinuation',true),
            updated_at=now() WHERE id=%s AND state='running'""", [completed,total,job.id])
        if changed.rowcount != 1:
            raise RuntimeError('Review unit checkpoint lost its native job claim')
        _insert_event(conn, workload=job.workload,job_id=job.id,run_id=job.resource_id,
            event_type='checkpoint',status='waiting',details={'stage':'review_units',
                'completed':completed,'total':total,'policyVersion':POLICY})
        job.workflow_claim.defer(conn,'quantum_complete')
    from .codex_jobs import release_job
    release_job(job)


def aggregate(units: list[dict], receipts: dict, full_context: dict) -> tuple[list[dict], str]:
    ids = [unit['reviewUnit']['id'] for unit in units]
    if set(ids) != set(receipts) or len(ids) != len(set(ids)):
        raise ReviewResponseError('Review unit coverage is incomplete or ambiguous')
    selected = [candidate for unit in units for candidate in unit['reviewUnit']['candidateIds']]
    expected = [candidate['id'] for candidate in full_context.get('deterministicCandidates', [])]
    if sorted(selected) != sorted(expected) or len(set(selected)) != len(selected):
        raise ReviewResponseError('Review units did not cover every candidate exactly once')
    records = [receipts[key]['result_json'] for key in ids]
    if any(record['sourcePageId'] != full_context['sourcePageId'] for record in records):
        raise ReviewResponseError('Review unit belongs to another source page')
    merged = copy.deepcopy(records[0])
    results = [record['result'] for record in records]
    result = merged['result']
    result['summary'] = {'overallAssessment': '\n'.join(
        f'Unit {index+1}: {value["summary"]["overallAssessment"]}' for index, value in enumerate(results))}
    for name in ('findings', 'deterministicFeedback', 'warnings', 'mustReviewCandidateIds', 'visualReadings'):
        unique = {digest(item): item for value in results for item in value.get(name, [])}
        result[name] = list(unique.values())
    result['ocrActions'] = [item for value in results for item in value.get('ocrActions', [])]
    result['candidateAudit'] = {key: sum(value['candidateAudit'][key] for value in results)
        for key in ('reviewedCandidateCount','acceptedCandidateCount','suspectCandidateCount','rejectedCandidateCount')}
    result['candidateAudit']['deterministicCandidateCount'] = len(expected)
    if result['candidateAudit']['reviewedCandidateCount'] != len(expected):
        raise ReviewResponseError('Aggregated review did not inspect every candidate')
    severity = {'pass':0,'pass_with_manual_review':1,'fail':2}
    result['passRecommendation'] = max((value['passRecommendation'] for value in results),key=severity.__getitem__)
    confidences = [value['confidence'] for value in results if value.get('confidence') is not None]
    result['confidence'] = min(confidences) if confidences else None
    result['checklist'] = {key: all(value['checklist'][key] for value in results)
        for key in results[0]['checklist'] if key != 'notes'}
    result['checklist']['notes'] = [note for value in results for note in value['checklist'].get('notes', [])]
    merged['deterministicCandidateCount'] = len(expected)
    return [merged], digest({'units':[receipts[key]['context_sha256'] for key in ids]})

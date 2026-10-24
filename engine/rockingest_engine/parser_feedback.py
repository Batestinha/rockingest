"""Verified v3 interpretation feeds immutable deterministic-parser fixtures."""
from __future__ import annotations

import json
import re

from psycopg.types.json import Jsonb

from . import blobs, parser_candidates as parser
from .db import canonical, digest, stable_id, audit
from .parser_evaluation import citations_valid, matches, text_case


def enabled(db):
    return db.execute('SELECT parser_improvement_enabled FROM settings WHERE id=1').fetchone()['parser_improvement_enabled']


def prepare(db, row, packet):
    if not enabled(db) or 'reconciliation' in packet:
        return None
    from .parser_visual import prepare as prepare_visual
    visual = prepare_visual(db, row, packet)
    if visual['pending']:
        return {'pending': True}
    pages = {str(p['id']): p for p in db.execute('SELECT * FROM pages WHERE id=ANY(%s::uuid[])',
              (list({a['pageId'] for a in packet['anchors']}),)).fetchall()}
    source = db.execute('''SELECT s.id FROM sources s JOIN versions v ON v.source_id=s.id
        WHERE v.id=%s FOR KEY SHARE OF s''', (row['version_id'],)).fetchone()['id']
    values = parser.inputs(packet, pages, source, row['version_id'])
    identity = parser.parser_identity()
    active = db.execute('SELECT code_sha256 FROM parser_releases WHERE retired_at IS NULL').fetchone()
    if not active or active['code_sha256'] != identity['codeSha256']:
        raise ValueError('parser_release_not_commissioned')
    input_blob = blobs.put(canonical(values))
    identifier = stable_id('parser-extraction-v1', row['id'], identity['codeSha256'], input_blob)
    saved = db.execute('SELECT output_blob FROM parser_extractions WHERE id=%s', (identifier,)).fetchone()
    if saved:
        snapshot = json.loads(blobs.read(saved['output_blob']))
    else:
        snapshot = parser.extract_snapshot(values)
        output_blob = blobs.put(canonical(snapshot))
        db.execute('''INSERT INTO parser_extractions(id,interpretation_id,version_id,parser_version,
          parser_code_sha256,input_blob,output_blob,candidate_count) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT DO NOTHING''', (identifier, row['id'], row['version_id'], identity['version'],
              identity['codeSha256'], input_blob, output_blob, len(snapshot['records'])))
        audit(db, None, 'parser.extracted', identifier, {'parser': identity, 'candidateCount': len(snapshot['records']),
                                                     'inputBlob': input_blob, 'outputBlob': output_blob})
    return {'extractionId': identifier, **parser.hints(snapshot, maximum_bytes=12000 if visual['records'] or visual.get('failures') else 24000),
            **({'visual': visual} if visual['records'] or visual.get('failures') else {})}


def normalized(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip().casefold()


def candidate_value(candidate, field):
    value = candidate.get('raw_payload', {}).get(field)
    return value.get('value') if isinstance(value, dict) else value


def compare(snapshot, values, expected, rejected_anchors=()):
    """Conservative attribution: absence alone never rejects a candidate."""
    records = snapshot['records']
    outcomes = {r['id']: 'unresolved' for r in records}
    fixtures, regressions = [], []
    missed = 0
    for value in values:
        items = [r for r in records if r['inputSha256'] == digest(value)]
        positive = [r for r in expected if r['inputSha256'] == digest(value)]
        wanted, negatives = [], []
        for expectation in positive:
            peers = [r for r in items if normalized(r['candidate']['display_name']) == normalized(expectation['displayName'])]
            literal = {key: expectation[key] for key in ('entityType', 'displayName', 'grade')}
            value_matches = [r for r in peers if matches(r['candidate'], literal)]
            matching = [r for r in value_matches if matches(r['candidate'], expectation)
                        and citations_valid(value, r['candidate'])]
            for record in peers:
                outcomes[record['id']] = 'unchanged' if record in matching else 'corrected'
                # Bad evidence does not make the same correctly supported
                # name/grade a forbidden value in the repair fixture.
                if record not in value_matches and candidate_value(record['candidate'],'grade'):
                    negatives.append({'entityType':record['candidate']['entity_type'],
                        'displayName':record['candidate']['display_name'],'grade':candidate_value(record['candidate'],'grade')})
            if not matching:
                missed += not peers
                wanted.append({k: expectation[k] for k in ('entityType', 'displayName', 'grade', 'sourceTextContains')})
        if value['anchorId'] in rejected_anchors:
            for record in items:
                if outcomes[record['id']] != 'unresolved':
                    continue
                candidate = record['candidate']
                outcomes[record['id']] = 'rejected'
                negatives.append({'entityType': candidate['entity_type'], 'displayName': candidate['display_name']})
        if wanted or negatives:
            expectations = {'mustInclude': [{k:e[k] for k in ('entityType','displayName','grade','sourceTextContains')}
                                             for e in positive], 'mustNotInclude': negatives}
            fixtures.append(parser.fixture(value, expectations, identifier=stable_id('parser-fixture-v1', digest(value), digest(expectations))))
        elif positive:
            expectations = {'mustInclude': [{k: e[k] for k in ('entityType','displayName','grade','sourceTextContains')}
                                            for e in positive], 'mustNotInclude': []}
            fixture = parser.fixture(value, expectations,
                identifier=stable_id('parser-regression-v1',digest(value),digest(expectations)), partition='held_out')
            if text_case(fixture, [r['candidate'] for r in items])['ok']:
                regressions.append(fixture)
            else:
                fixtures.append(parser.fixture(value, expectations,
                    identifier=stable_id('parser-fixture-v1',digest(value),digest(expectations))))
    return {'outcomes': outcomes, 'counts': {**{status: sum(v == status for v in outcomes.values())
             for status in ('unchanged', 'corrected', 'rejected', 'unresolved')}, 'missed': missed},
             'fixtures': fixtures, 'regressions': regressions}


def verified_expectations(graph, packet, values, verified):
    """Only independently accepted, directly cited literal route records qualify.

    Missing pixels, ambiguity, unsupported types and insufficient text remain
    outside training truth. This function never authors a native check.
    """
    anchors = {a['id']: a for a in packet['anchors']}
    entities = {e['id']: e for e in graph['entities']}
    result = []
    for claim in graph['claims']:
        entity = entities.get(claim['subjectId'])
        if (claim['field'] != 'grade' or claim.get('uncertain') or claim.get('alternatives')
                or not isinstance(claim['value'], str) or not entity
                or entity['kind'] not in ('problem', 'route') or not entity.get('name')
                or 'entity:' + entity['id'] not in verified or 'claim:' + claim['id'] not in verified):
            continue
        pages = {anchors[a]['pageId'] for a in claim['evidence'] if a in anchors}
        for value in values:
            if value['page']['sourcePageId'] not in pages:
                continue
            text = normalized(value['page']['text'])
            name, grade = entity['name'], claim['value']
            if normalized(name) not in text or normalized(grade) not in text:
                continue
            # A whole-page PDF input is valid; a web input must be this exact
            # cited row/span, not a similarly named climb elsewhere on the page.
            if value['mediaType'] != 'application/pdf' and value['anchorId'] not in claim['evidence']:
                continue
            result.append({'inputSha256': digest(value), 'entityType': 'boulder_problem' if entity['kind'] == 'problem' else 'sport_route',
                           'displayName': name, 'grade': grade, 'sourceTextContains': name})
    return result


def observe(db, row, graph, packet, checks, blocked):
    if not enabled(db) or not row.get('revision_id') or row.get('settled_revision_id') or 'reconciliation' in packet:
        return
    from .interpretation_publish import verification_closure
    def accepted(target):
        return checks.get(target)=='accepted' and target not in blocked and 'graph' not in blocked
    verified = verification_closure(graph, packet, accepted)
    for claim in graph['claims']:
        if (accepted('claim:'+claim['id']) and 'entity:'+claim['subjectId'] in verified
                and (not claim.get('targetId') or 'entity:'+claim['targetId'] in verified)
                and (not claim.get('featureId') or 'feature:'+claim['featureId'] in verified)):
            verified.add('claim:'+claim['id'])
    for coverage in graph['coverage']:
        if (accepted('coverage:'+coverage['anchorId'])
                and all('claim:'+identifier in verified for identifier in coverage['claimIds'])
                and all('feature:'+identifier in verified for identifier in coverage['featureIds'])):
            verified.add('coverage:'+coverage['anchorId'])
    rejected = {c['anchorId'] for c in graph['coverage'] if c['classification'] == 'non_factual'
                and 'coverage:' + c['anchorId'] in verified}
    from .parser_component_feedback import observe as observe_components
    observe_components(db, row, graph, packet, verified)
    rows = db.execute("SELECT * FROM parser_extractions WHERE interpretation_id=%s AND component='text_candidates'", (row['id'],)).fetchall()
    for extraction in rows:
        if db.execute("SELECT 1 FROM parser_assessments WHERE extraction_id=%s AND revision_id=%s AND policy='literal-route-grades-v1'",
                      (extraction['id'], row['revision_id'])).fetchone():
            continue
        values = json.loads(blobs.read(extraction['input_blob']))
        snapshot = json.loads(blobs.read(extraction['output_blob']))
        expected = verified_expectations(graph, packet, values, verified)
        safe_rejected = {v['anchorId'] for v in values if v['anchorId'] in rejected
            and (v['mediaType']!='application/pdf' or all(a['id'] in rejected for a in packet['anchors']
                 if a['pageId']==v['page']['sourcePageId']))}
        assessment = compare(snapshot, values, expected, safe_rejected)
        held_out=db.execute('''SELECT 1 FROM parser_holdouts h JOIN versions v ON v.source_id=h.source_id
            WHERE v.id=%s''',(row['version_id'],)).fetchone()
        if held_out:
            assessment.update(trainingExcluded=True,fixtures=[],regressions=[])
        # Additional checks on the same revision can arrive later. Do not freeze
        # an assessment while its source targets are still unreviewed.
        if any('coverage:' + anchor not in verified for anchor in packet['targets']):
            continue
        assessment.update(revisionId=str(row['revision_id']), extractionId=str(extraction['id']))
        assessment_blob = blobs.put(canonical(assessment))
        db.execute('INSERT INTO parser_assessments(extraction_id,revision_id,assessment_blob,counts) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                   (extraction['id'], row['revision_id'], assessment_blob, Jsonb(assessment['counts'])))
        for fixture in assessment['regressions']:
            db.execute('INSERT INTO parser_regressions(fixture_blob,extraction_id,revision_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                       (blobs.put(canonical(fixture)), extraction['id'], row['revision_id']))
        for fixture in assessment['fixtures']:
            fixture_blob = blobs.put(canonical(fixture))
            identifier = stable_id('parser-improvement-v1', extraction['id'], fixture_blob)
            db.execute('''INSERT INTO parser_improvement_jobs(id,extraction_id,revision_id,fixture_blob,parser_version_before,parser_code_before)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (identifier, extraction['id'], row['revision_id'],
                fixture_blob, extraction['parser_version'], extraction['parser_code_sha256']))
        audit(db, None, 'parser.assessed', extraction['id'], {'revisionId': str(row['revision_id']),
              'counts': assessment['counts'], 'gapCount': len(assessment['fixtures']), 'assessmentBlob': assessment_blob})

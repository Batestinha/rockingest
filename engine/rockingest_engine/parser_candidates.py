"""Run the existing deterministic extractor on pinned v3 source evidence.

Candidates are hints for independent interpretation, never facts or approvals.
The same serialized input is used by parser regression evaluation.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from bs4 import BeautifulSoup
from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.parser_types import IngestionJob, PageArtifact
from climbing_ingest_worker.parser_version import DETERMINISTIC_PARSER_VERSION

from .db import canonical, digest, stable_id

CONTRACT = 'engine-parser-candidates-v1'


def parser_identity(replacements=None):
    import climbing_ingest_worker.candidates as implementation
    root = Path(implementation.__file__).parent
    from climbing_ingest_worker.component_registry import FAMILIES
    paths = ('candidates.py', 'parser_types.py', 'parser_version.py', 'component_registry.py',
             'component_contract.py', 'component_execution.py', 'component_pipeline.py', 'component_downstream.py', 'parsers.py',
             'evidence.py', 'model_provenance.py', 'source_coordinates.py',
             *sorted({name for names in FAMILIES.values() for name in names}))
    replacements = replacements or {}
    hashes = {name: hashlib.sha256(replacements.get('workers/ingestion/src/climbing_ingest_worker/'+name,
              (root / name).read_text()).encode()).hexdigest() for name in paths}
    runtime = Path('/app/parser-visual-runtime.json')
    if runtime.is_file():
        hashes['visualRuntime'] = hashlib.sha256(runtime.read_bytes()).hexdigest()
    for name in ('parser_visual.py', 'parser_component_feedback.py', 'parser_controller.py', 'parser_evidence_stage.py',
                 'parser_evaluation.py', 'parser_feedback.py'):
        hashes['engine/'+name] = hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
    from climbing_ingest_worker.parser_patch_contract import version
    parser_version = version(replacements['workers/ingestion/src/climbing_ingest_worker/parser_version.py']) if replacements else DETERMINISTIC_PARSER_VERSION
    return {'version': parser_version, 'codeSha256': digest(hashes), 'contract': CONTRACT,
            'files': hashes, 'visualAvailable': runtime.is_file()}


def table_artifact(anchor, anchors):
    """Preserve actual HTML cells and headers, without guessing column meaning."""
    if not anchor.get('rowHtml'):
        return {}
    siblings = [a for a in anchors if a.get('sourceBlock') == anchor.get('sourceBlock')
                and a.get('rowHtml') and a.get('sourceBlock')]
    headers = []
    for sibling in siblings:
        cells = BeautifulSoup(sibling['rowHtml'], 'html.parser').select('th')
        if cells:
            headers = [cell.get_text(' ', strip=True) for cell in cells]
            break
    row = BeautifulSoup(anchor['rowHtml'], 'html.parser')
    cells = row.select('td')
    if not cells:
        return {}
    return {'tables': [{'headers': headers, 'rows': [{
        'text': anchor['text'], 'cells': [
            {'columnIndex': index, 'text': cell.get_text(' ', strip=True)}
            for index, cell in enumerate(cells)]}]}]}


def inputs(packet, pages, source_id, version_id):
    selected = set(packet['targets'])
    result = []
    seen_pages = set()
    for anchor in packet['anchors']:
        if anchor['id'] not in selected:
            continue
        page = pages.get(anchor['pageId'])
        if page is None:
            raise ValueError('parser_source_page_missing')
        text = anchor.get('text', '')
        artifact = table_artifact(anchor, packet['anchors'])
        if packet.get('sourceKey', '').startswith('pdf:'):
            if anchor['pageId'] in seen_pages:
                continue
            seen_pages.add(anchor['pageId'])
            text = page['text'] or ''
            artifact = {'nativeLayoutText': text}
        elif anchor['kind'] != 'text':
            continue  # Pixels require a source-image component fixture.
        else:
            artifact['source'] = {'kind': 'web_snapshot'}
        if not text.strip():
            continue
        result.append({
            'schemaVersion': 'engine-parser-input.v1', 'anchorId': anchor['id'],
            'sourceDocumentId': str(source_id), 'ingestionRunId': str(version_id),
            'mediaType': 'application/pdf' if packet.get('sourceKey', '').startswith('pdf:') else 'text/html',
            'sourceSha256': anchor.get('sourceSha256') or page['sha256'],
            'page': {'pageNumber': page['number'], 'sourcePageId': str(page['id']),
                     'width': page.get('width'), 'height': page.get('height'),
                     'text': text, 'artifact': artifact},
        })
    return result


def extract_input(value):
    if value.get('schemaVersion') != 'engine-parser-input.v1':
        raise ValueError('parser_input_contract_invalid')
    page = value['page']
    job = IngestionJob(value['ingestionRunId'], value['sourceDocumentId'], '',
                       value['mediaType'], 'captured-source', value['sourceSha256'])
    artifact = PageArtifact(page['pageNumber'], page.get('width'), page.get('height'),
                            None, page['text'], page['artifact'], page['sourcePageId'])
    return extract_candidates(job, artifact)


def extract_snapshot(values):
    parser = parser_identity()
    records, errors = [], []
    for value in values:
        try:
            candidates=extract_input(value)
        except Exception as error:
            errors.append({'inputSha256':digest(value),'code':'parser_execution_failed','type':type(error).__name__})
            continue  # Preserve source interpretation; verified misses can teach the parser.
        for index, candidate in enumerate(candidates):
            records.append({'id': stable_id(CONTRACT, digest(value), digest(candidate), index),
                            'anchorId': value['anchorId'], 'inputSha256': digest(value),
                            'candidate': candidate})
    return {'contract': CONTRACT, 'parser': parser, 'inputSha256': digest(values),
            'records': records, 'errors': errors, 'authority': 'unverified_deterministic_candidates'}


def hints(snapshot, *, maximum_bytes=24000):
    """Bound prompt overhead; retain every candidate in the immutable snapshot."""
    records = []
    for record in snapshot['records']:
        if len(canonical(records + [record])) > maximum_bytes:
            break
        records.append(record)
    return {'parser': snapshot['parser'], 'records': records,
            'retainedCount': len(snapshot['records']), 'includedCount': len(records),
            'failedInputs':len(snapshot.get('errors',[])),
            'authority': snapshot['authority']}


def fixture(value, expected, *, identifier, partition='trigger'):
    """Use the historical evaluator's production candidate path unchanged."""
    if not expected.get('mustInclude') and not expected.get('mustNotInclude'):
        raise ValueError('parser_fixture_has_no_expectations')
    return {'schemaVersion': 'parser-regression-fixture.v1', 'id': identifier,
            'partition': partition, 'sourceDocumentId': value['sourceDocumentId'],
            'ingestionRunId': value['ingestionRunId'], 'mediaType': value['mediaType'],
            'sourceSha256': value['sourceSha256'], 'page': value['page'],
            'expected': expected}

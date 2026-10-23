"""Unprivileged extraction only. Expectations and credentials are never mounted.

The host captures this output and sends it to the trusted oracle in a different
container. Candidate Python cannot replace that oracle or its assertions.
"""
import json
import sys

from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.parser_types import IngestionJob, PageArtifact


def extract(value):
    page = value['page']
    job = IngestionJob(value['ingestionRunId'], value['sourceDocumentId'], '',
                       value['mediaType'], 'parser-regression', value.get('sourceSha256'))
    return extract_candidates(job, PageArtifact(page['pageNumber'], page.get('width'), page.get('height'),
                              None, page['text'], page.get('artifact', {}), page.get('sourcePageId')))


def checked_extract(value):
    try:return extract(value)
    except Exception as error:
        return {'parserError':type(error).__name__}


if __name__ == '__main__':
    values = json.load(sys.stdin)
    print(json.dumps([checked_extract(value) for value in values], ensure_ascii=False, allow_nan=False))

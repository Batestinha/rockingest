"""Replay admitted visual text through the ordinary candidate parser."""
from .candidates import extract_candidates
from .parser_types import IngestionJob, PageArtifact


def replay(request, regions):
    from .ocr_regions import admitted_region_tables
    evidence = request['evidence']
    # Picture labels remain visual evidence, never ordinary page prose.
    text = '\n'.join(r.get('admittedText', '') for r in regions if r.get('ordinaryProse'))
    artifact = {'tables': admitted_region_tables(regions), 'regions': regions}
    box = evidence['sourcePixelBox']
    job = IngestionJob(evidence['versionId'], evidence['sourceDocumentId'], '', 'image/png',
                       'captured-source', evidence['sourceSha256'])
    page = PageArtifact(evidence['sourcePageNumber'], box[2]-box[0], box[3]-box[1], None, text, artifact, evidence['sourcePageId'])
    return extract_candidates(job, page)

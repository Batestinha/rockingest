"""Publish source-only preview or settled optical inventory without demotion.

This is the website caller's source evidence identity, distinct from its
reader generation. No historical unit is reactivated and no authorization
changes here. A new capture/page scope still publishes its new stage-zero
inventory; only a duplicate immutable capture awaiting a newer optical
attempt retains the currently committed evidence pointer until new stage one.
"""
import re

from rockingest_engine.db import digest,foreground_unit


def sha(value):
    return isinstance(value,str) and re.fullmatch(r'[a-f0-9]{64}',value) is not None


def page_selection(records,pages):
    # Archive inventory identifiers and the exact selected original/assembled
    # HTML are the independent capture identity, not regenerated block keys.
    if len(records)!=len(pages):
        return None
    by_number={number:record for number,record in records}
    if len(by_number)!=len(records) or len({doc.get('url') for _,doc in pages})!=len(pages):
        return None
    selected=[]
    for number,doc in pages:
        record=by_number.get(number)
        if (not record or record.get('url')!=doc.get('url') or not sha(record.get('inventory')) or
                not sha(doc.get('originalSha256')) or
                doc.get('assembledHtmlSha256') is not None and not sha(doc['assembledHtmlSha256'])):
            return None
        selected.append({'url':doc['url'],'inventorySha256':record['inventory'],'originalSha256':doc['originalSha256'],
                         'assembledHtmlSha256':doc.get('assembledHtmlSha256')})
    return sorted(selected,key=lambda page:page['url'])


def evidence_basis(*, archive_sha,manifest_sha,section,gallery_sha,linked_map_sha,records,pages,
                   overview_records,overview_pages,capture_closed,capture_scope,map_capture,map_hold,
                   sector_overviews,sector_overview_holds):
    """Exact immutable source inputs selected by this ordinary website read."""
    if not (sha(archive_sha) and sha(manifest_sha) and isinstance(section,str) and section and
            (gallery_sha is None or sha(gallery_sha)) and (linked_map_sha is None or sha(linked_map_sha)) and
            type(capture_closed) is bool):
        return None
    selected=page_selection(records,pages)
    overviews=page_selection(overview_records,overview_pages)
    if not selected or overviews is None or section not in {p['url'] for p in selected}:
        return None
    capture_sha=(capture_scope or {}).get('evidenceSha256')
    if capture_scope is not None and not sha(capture_sha):
        return None
    return digest({'contract':'website-source-evidence-basis-v1','archiveSha256':archive_sha,
                   'manifestSha256':manifest_sha,'section':section,'pages':selected,'overviewPages':overviews,
                   'gallerySupplementSha256':gallery_sha,'linkedMapSha256':linked_map_sha,
                   'captureClosed':capture_closed,'captureScopeSha256':capture_sha,
                   'linkedMapCapture':map_capture,'linkedMapHold':map_hold,
                   'sectorOverviewImages':sector_overviews,'sectorOverviewHolds':sector_overview_holds})


def inventory(db,version,section,entries,unresolved,*,basis,stage,source_evidence_basis,
              documentary_holds=(),map_attachments=(),capture_scope=None,sector_subject_id=None):
    """Store an immutable stage and advance a current pointer atomically.

    Old editions without a separately proven source basis keep the original,
    conservative transition. Established stage-one optics and subsequent
    preparation/owner results stay current across a same-capture stage-zero
    preview; a new optical stage advances atomically with newly staged facts.
    """
    source_evidence_basis=source_evidence_basis if sha(source_evidence_basis) else None
    data={'section':section,'entries':entries,'unresolved':unresolved,'basis':basis,'stage':stage}
    if source_evidence_basis:
        data['sourceEvidenceBasis']=source_evidence_basis
    if documentary_holds:data['documentaryMediaHolds']=list(documentary_holds)
    if map_attachments:data['linkedMapAttachments']=list(map_attachments)
    if capture_scope:data.update(captureScope=capture_scope,sectorSubjectId=sector_subject_id)
    identifier=foreground_unit(db,version,'source_entry_inventory',digest(data),data)
    db.execute('''INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)
        ON CONFLICT(version_id,section) DO UPDATE SET inventory_id=excluded.inventory_id,updated_at=now()
        WHERE source_import_sections.inventory_id IS DISTINCT FROM excluded.inventory_id AND EXISTS (
            SELECT 1 FROM units previous WHERE previous.id=source_import_sections.inventory_id AND
            (previous.input->>'basis' IS DISTINCT FROM %s OR coalesce((previous.input->>'stage')::int,0)<=%s)
            AND NOT (%s=0 AND coalesce((previous.input->>'stage')::int,0)>=1 AND %s::text IS NOT NULL
                AND previous.input->>'sourceEvidenceBasis' IS NOT DISTINCT FROM %s))''',
        (version,section,identifier,basis,stage,stage,source_evidence_basis,source_evidence_basis))
    return identifier

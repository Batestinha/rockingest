"""Capture references and identity readings retained from historical workflows."""
from .db import SchedulerRetired, stable_id


def pdf_link(db, source_id, version_id, url, label, referrer):
    pdf_id = stable_id(str(source_id), url)
    db.execute('''INSERT INTO discovered_pdfs(id,source_id,url,label) VALUES(%s,%s,%s,%s)
                  ON CONFLICT(source_id,url) DO NOTHING''', (pdf_id, source_id, url, label[:500]))
    db.execute('''INSERT INTO pdf_referrers(pdf_id,version_id,page_url,label) VALUES(%s,%s,%s,%s)
                  ON CONFLICT DO NOTHING''', (pdf_id, version_id, referrer, label[:500]))


def established_text_identities(db, version_id, *, include_held=False):
    return db.execute('''SELECT e.key,e.kind,e.name,e.source_label AS label,e.identity_path AS path,e.citation
        FROM entities e WHERE e.version_id=%s AND EXISTS(
            SELECT 1 FROM facts f JOIN units u ON u.id=f.unit_id WHERE f.subject_key=e.key
            AND (f.ready OR %s) AND NOT f.superseded AND NOT f.removed
            AND coalesce(u.input->>'evidenceScope','') NOT IN ('photo','image') AND NOT (u.input ? 'visualBounds'))
        ORDER BY e.key''',(version_id,include_held)).fetchall()


def interpret_page(db, page):
    raise SchedulerRetired('ingestion_scheduler_retired')

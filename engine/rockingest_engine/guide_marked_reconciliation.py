"""Review evidence when the ordinary numbered-PDF reader disagrees with a marked description."""
from datetime import datetime, timezone
import os

from . import current_publications, guide_literal_offer as wire
from .db import audit, digest, foreground_unit, stable_id


KIND='guide_marked_reader_disagreement'
NATIVE_RECIPE='foreground-poppler-table-v1'
MAX_HOLDS=600


def enabled():
    return bool(os.environ.get('ENGINE_GUIDE_MARKED_GRANT_FILE') and
                os.environ.get('ROCKINGEST_DETERMINISTIC_IMPORTS')=='qualification')


def current_mark_sql(mark='m',revision='p'):
    # A superseded or revoked approval never maintains an open review hold.
    return f"""(NOT {mark}.removed AND NOT {mark}.superseded AND {mark}.uncertain
        AND EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id AND q.state='committed'
            WHERE d.fact_id={mark}.id AND d.fact_sha256={revision}.sha256 AND d.decision='approved'
            AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=q.id AND old.state='revoked'))
        AND NOT EXISTS(SELECT 1 FROM source_fact_revisions newer JOIN decisions a
            ON a.fact_id=newer.fact_id AND a.fact_sha256=newer.sha256 AND a.decision='approved'
            JOIN decision_requests latest ON latest.id=a.request_id AND latest.state='committed'
            WHERE newer.observation_id={revision}.observation_id AND newer.revision>{revision}.revision
              AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=latest.id AND old.state='revoked')))"""


def competing_pdf_sql(reading='n',mark='m'):
    return f"""({reading}.field='description' AND {reading}.recipe='{NATIVE_RECIPE}'
        AND {reading}.ready AND NOT {reading}.uncertain AND NOT {reading}.removed AND NOT {reading}.superseded
        AND {reading}.delivery_revision_id IS NOT NULL AND {reading}.value IS DISTINCT FROM {mark}.value
        AND {current_publications.active_sql(reading)}
        AND NOT EXISTS(SELECT 1 FROM decisions sent_back JOIN decision_requests human ON human.id=sent_back.request_id
            WHERE sent_back.fact_id={reading}.id AND sent_back.fact_sha256={reading}.fact_sha256
              AND sent_back.decision IN ('rejected','corrected') AND NOT (human.input ? 'system')))"""


def unsettled_literal_sql(fact='f'):
    """Keep the current marked field when more than one live reading competes."""
    return f"""({fact}.field='description' AND EXISTS (
        SELECT 1 FROM facts m JOIN source_fact_revisions p ON p.id=m.delivery_revision_id
        WHERE m.subject_key={fact}.subject_key AND m.version_id={fact}.version_id AND m.recipe='{wire.RECIPE}'
          AND {current_mark_sql()} AND (m.value IS DISTINCT FROM {fact}.value OR EXISTS (
            SELECT 1 FROM facts n WHERE n.subject_key=m.subject_key AND n.version_id=m.version_id
              AND {competing_pdf_sql()}))))"""


def pairs(db,version,subjects=None):
    return db.execute(f"""SELECT p.id AS marked_revision,r.id AS reader_revision,r.payload->>'sourceSubjectId' AS subject,
           m.citation AS marked_citation,n.citation AS reader_citation
        FROM units offer JOIN facts m ON m.unit_id=offer.id AND m.recipe=%s AND m.field='description'
        JOIN source_fact_revisions p ON p.id=m.delivery_revision_id AND p.fact_id=m.id AND p.sha256=m.fact_sha256
        JOIN facts n ON n.version_id=m.version_id AND n.subject_key=m.subject_key AND {competing_pdf_sql()}
        JOIN source_fact_revisions r ON r.id=n.delivery_revision_id AND r.fact_id=n.id AND r.sha256=n.fact_sha256
             AND r.observation_id=p.observation_id
        WHERE offer.version_id=%s AND offer.kind='guide_marked_literal' AND {current_mark_sql()}
          AND (%s::text[] IS NULL OR r.payload->>'sourceSubjectId'=ANY(%s::text[]))
        ORDER BY p.id,r.id LIMIT %s""",(wire.RECIPE,version,subjects,subjects,MAX_HOLDS+1)).fetchall()


def references(value):
    return {key:value[key] for key in ('pageId','pageNumber','evidenceSha256')}


def observation(row):
    return {'code':KIND,'field':'description','subjectId':row['subject'],
            'markedRevisionId':str(row['marked_revision']),'readerRevisionId':str(row['reader_revision']),
            'markedEvidence':references(row['marked_citation']),'readerEvidence':references(row['reader_citation'])}


def key_for(version,reading):
    key=digest([reading['markedRevisionId'],reading['readerRevisionId']])
    return key,stable_id(version,KIND,key)


def record(db,version):
    """Persist each confirmed disagreement once at the ordinary reader boundary."""
    if not enabled():
        return 0
    active=pairs(db,version)
    if len(active)>MAX_HOLDS:
        raise ValueError('guide_marked_reader_review_limit')
    for pair in active:
        reading=observation(pair)
        key,identifier=key_for(version,reading)
        if db.execute('SELECT 1 FROM units WHERE id=%s',(identifier,)).fetchone():
            continue
        # Concurrent replay of the same proof must not add another aging event.
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('guide-review:'+identifier,))
        if db.execute('SELECT 1 FROM units WHERE id=%s',(identifier,)).fetchone():
            continue
        first_seen=db.execute('SELECT now() AS at').fetchone()['at'].isoformat()
        foreground_unit(db,version,KIND,key,{**reading,'firstSeen':first_seen})
        audit(db,None,'guide_marked.review_requested',identifier,reading)
    return len(active)


def decorate(db,report,*,include_age=False):
    """Project immutable engineering items alongside their current ordinary entries."""
    if not enabled() or not report['entries']:
        return report
    version=report['versionId']
    subjects=sorted({entry['subjectId'] for entry in report['entries'] if entry.get('subjectId') and not entry.get('inventoryState')})
    active=pairs(db,version,subjects)
    if len(active)>MAX_HOLDS:
        raise ValueError('guide_marked_reader_review_limit')
    identifiers=[key_for(version,observation(row))[1] for row in active]
    if not identifiers:
        return report
    grouped={}
    now=datetime.now(timezone.utc) if include_age else None
    for unit in db.execute('SELECT id,input FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',(identifiers,)).fetchall():
        item=unit['input']
        hold={**item,'engineeringItemId':str(unit['id']),'page':item['readerEvidence']['pageNumber'],
              'pageId':item['readerEvidence']['pageId']}
        if now is not None:
            hold['ageSeconds']=max(0,int((now-datetime.fromisoformat(item['firstSeen'])).total_seconds()))
        grouped.setdefault(item['subjectId'],[]).append(hold)
    for entry in report['entries']:
        if not entry.get('inventoryState') and (holds:=grouped.get(entry.get('subjectId'))):
            entry['reviewHolds']=holds
    return report

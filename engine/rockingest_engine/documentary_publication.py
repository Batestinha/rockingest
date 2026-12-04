"""Reconcile website documentary obligations against an acknowledged current owner head."""
import re
from collections import Counter, defaultdict

from .climb_assets import DOCUMENTARY_PHOTO, documentary_reference
from .db import digest


SHA = re.compile(r"[0-9a-f]{64}")


def valid_sha(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def plain_media(record):
    """Content addresses of unambiguous, undrawn Catalog photographs."""
    drawings = (record.get('climb') or {}).get('drawings',())
    drawing_ids = {d.get('photoId') for d in drawings}
    drawing_shas = {d.get('photoSha256') for d in drawings}
    occurrences = Counter(m.get('assetId') for m in record.get('media',()))
    return {m['assetId']:digest([m['sha256'],m['attribution'],m['documentaryPhoto']]) for m in record.get('media',())
            if (proof:=m.get('documentaryPhoto')) and m.get('id') and m['id']==m.get('assetId') and occurrences[m['id']]==1 and
            m['id'] not in drawing_ids and m.get('sha256') not in drawing_shas and proof.get('originalSha256') not in drawing_shas and
            m.get('kind')=='PHOTO' and m.get('provider')=='CATALOG' and
            m.get('status')=='READY' and not any(m.get(k) for k in ('imageView','preparation','presentation','publication'))
            and valid_sha(m.get('sha256')) and type(m.get('byteSize')) is int and m['byteSize']>0 and
            m.get('mimeType')=='image/jpeg' and isinstance(m.get('attribution'),str)}


def owner_heads(owner):
    heads = defaultdict(list)
    records = defaultdict(list)
    imports = Counter(i['id'] for i in owner['imports'])
    for head in owner.get('heads',()):
        heads[head['climb_id']].append(head)
    for state in owner['records']:
        record = state['record']
        records[record['id']].append(record)
    result = {}
    for cid, matches in heads.items():
        if len(matches)!=1 or len(records[cid])!=1 or imports[cid]!=1:
            continue
        head, = matches
        record, = records[cid]
        if (head.get('operation')!='UPSERT' or not head.get('revision_id') or
                record.get('visibility')!='PUBLIC' or record.get('stage')=='ARCHIVED' or
                record.get('kind') not in ('ROUTE','PROBLEM','PITCH')):
            continue
        subjects = {s['subjectId'] for s in record.get('sources',()) if s['sourceId']==owner['sourceId']}
        if subjects:
            result[cid] = {'revisionId':head['revision_id'],'revision':str(head['revision']),
                           'subjects':sorted(subjects),'media':plain_media(record)}
    return result


def expected_key(subject, photo):
    return (subject,photo.get('slot'),photo.get('sourceUrl'),photo.get('originalSha256'),
            photo.get('assetId'),photo.get('assetSha256'),photo.get('attribution'))


def sealed_media(db, source, version, version_sha, deliveries, heads, rows):
    candidates = {}
    for row in rows:
        if not any(photo.get('assetId') for photo in row.get('documentaryPhotos',())):
            continue
        cid = row.get('climbId')
        head = heads.get(cid)
        ack = deliveries.get(cid)
        if head and ack and row.get('subjectId') in head['subjects'] and (
            ack.get('operation'),ack.get('revision_id'),str(ack['revision'])
        )==('UPSERT',head['revisionId'],head['revision']):
            candidates[cid] = {'climb':cid,'head':head['revisionId'],'revision':ack['revision'],
                               'sha':ack['payload_sha256']}
    if not candidates:
        return {}
    from psycopg.types.json import Jsonb
    result = defaultdict(dict)
    for item in db.execute("""SELECT o.climb_id,p.payload AS fact, root.data->'fields' AS record
        FROM jsonb_to_recordset(%s::jsonb) h(climb text,head text,revision bigint,sha text)
        JOIN climb_outbox o ON o.climb_id=h.climb AND o.revision=h.revision AND o.payload_sha256=h.sha
        CROSS JOIN LATERAL jsonb_array_elements(o.payload->'records') AS root(data)
        CROSS JOIN LATERAL jsonb_array_elements_text(root.data->'evidenceIds') AS claim(id)
        JOIN source_fact_revisions p ON p.id=CASE
          WHEN claim.id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' THEN claim.id::uuid END
        WHERE o.source_id=%s AND o.version_id=%s AND o.state='delivered'
          AND o.receipt->>'revisionId'=h.head AND o.receipt->>'payloadSha256'=o.payload_sha256
          AND o.receipt->>'climbId'=h.climb AND o.receipt->>'revision'=h.revision::text AND o.receipt->>'operation'='UPSERT'
          AND o.payload->>'revisionId'=h.head AND o.payload->>'operation'='UPSERT'
          AND o.payload->>'sourceDocumentId'=%s AND o.payload->>'sourceSha256'=%s AND root.data->>'id'=o.climb_id
          AND p.payload->>'field'=%s AND p.payload->>'operation'='upsert' AND p.payload->>'sourceVersionId'=%s""",
        (Jsonb(list(candidates.values())),source,version,str(version),version_sha,DOCUMENTARY_PHOTO,str(version))):
        fact = item['fact']
        photo = (fact['citation'].get('locator') or {}).get('documentaryPhoto') or {}
        value = fact['value']
        subject = fact['sourceSubjectId']
        key = expected_key(subject,{**photo,'assetId':value.get('assetId'),'attribution':value.get('attribution')})
        if reference := documentary_reference(fact,fact['citation'],source):
            identity = digest([value.get('assetSha256'),value.get('attribution'),reference])
            if (any(s['sourceId']==str(source) and s['subjectId']==subject for s in item['record']['sources']) and
                    plain_media(item['record']).get(value.get('assetId'))==identity):
                result[item['climb_id']][key] = identity
    return result


def photo_status(row, photo, deliveries, heads, sealed):
    if not (photo.get('assetId') and valid_sha(photo.get('originalSha256')) and valid_sha(photo.get('assetSha256'))
            and photo.get('sourceUrl') and type(photo.get('slot')) is int and isinstance(photo.get('attribution'),str)):
        return 'held',photo.get('code','documentary_source_original_unverified')
    cid = row.get('climbId')
    head = heads.get(cid)
    if not head:
        return 'pending','documentary_receiver_head_unconfirmed'
    if row.get('subjectId') not in head['subjects']:
        return 'pending','documentary_receiver_subject_mismatch'
    ack = deliveries.get(cid)
    if not ack or (ack.get('operation'),ack.get('revision_id'),str(ack['revision']))!=(
            'UPSERT',head['revisionId'],head['revision']):
        return 'pending','documentary_current_receipt_unconfirmed'
    if not (identity:=sealed.get(cid,{}).get(expected_key(row['subjectId'],photo))):
        return 'pending','documentary_current_receipt_lacks_source_photo'
    if head['media'].get(photo['assetId'])!=identity:
        return 'pending','documentary_current_receiver_photo_missing'
    return 'received',None


def wake(db, version, climbs, *, exclude=None):
    """Recheck only existing publication jobs whose supplied photos can change."""
    if not climbs:
        return
    # An external change can invalidate a result still being computed. The
    # executing job is excluded when this observation came from its own check.
    updated = db.execute("""UPDATE source_import_runs j SET state='ready',due_at=now(),attempts=0,updated_at=now()
        FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
        WHERE j.version_id=%s AND s.version_id=j.version_id AND s.section=j.input->>'section'
          AND j.input->>'step'='publication:'||s.section
          AND j.id IS DISTINCT FROM %s::uuid
          AND EXISTS (SELECT 1 FROM versions v JOIN sources a ON a.id=v.source_id
             WHERE v.id=j.version_id AND v.current AND a.retired_at IS NULL AND v.media_type='application/zip')
          AND (j.state IN ('running','completed') OR j.state='blocked' AND j.outcome->>'retryOn'='publication_comparison')
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(u.input->'entries') entry
            WHERE entry->>'climbId'=ANY(%s::text[])
              AND EXISTS(SELECT 1 FROM jsonb_array_elements(entry->'documentaryPhotos') photo WHERE photo ? 'assetId'))
        """,(version,exclude,sorted(climbs)))
    if updated.rowcount:
        db.execute("SELECT pg_notify('rockingest_source_import','')")

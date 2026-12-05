"""Edition-scoped publisher PDF supplements for the ordinary website reader."""
from datetime import datetime
from hashlib import sha256,file_digest
from urllib.parse import urlsplit
from pathlib import Path
from .website_pitch_capture import owned_route_links, MAX_FILES, MAX_BYTES, MAX_PAGES
from .web_sector_reading import read_sector

SCHEMA='rockingest.linked-pdf-supplement.v1'
ROLE='linkedPitchSupplement'
LABEL='linked_pitch'


def valid_https(value):
    if not isinstance(value,str) or len(value)>2048:return False
    try:p=urlsplit(value)
    except ValueError:return False
    return p.scheme=='https' and bool(p.hostname) and not any((p.username,p.password,p.fragment))


def verify_pack(path,expected):
    path=Path(path)
    if not 0<path.stat().st_size<=MAX_FILES*MAX_BYTES+64*1024:
        raise ValueError('linked_pitch_supplement_size_limit')
    with path.open('rb') as stream:
        if file_digest(stream,'sha256').hexdigest()!=expected:
            raise ValueError('linked_pitch_supplement_digest_mismatch')


def select_documents(archive,manifest,original,source,section_urls,source_sha,section):
    """Reopen the actual parent language inventories and exact typed asset bytes."""
    from read_sector_website import captured,with_trusted_catalogue
    from website_linked_pitches import document_bytes,text_layout,PitchReadError
    system=explicit_system_scope(manifest)
    fields={'schema','sourceArchiveSha256','section','documents'}|({'parentSourceId','parentEditionId'} if system else set())
    if (set(manifest)!=fields or manifest['schema'] not in (SCHEMA,SYSTEM_SCHEMA) or
            manifest['schema']==SYSTEM_SCHEMA and not system or
            manifest['sourceArchiveSha256']!=source_sha or manifest['section']!=section or
            not isinstance(manifest['documents'],list) or not 1<=len(manifest['documents'])<=MAX_FILES or
            not valid_https(section)):
        raise ValueError('linked_pitch_supplement_manifest_invalid')
    docs=[with_trusted_catalogue(captured(original,r,frozen_only=True)) for r in source['documents']
          if r.get('url') in section_urls and not r.get('alias')]
    if ({d['language'] for d in docs}!={'pt','en'} or len(docs)!=2 or
            {d['url'] for d in docs}!=set(section_urls) or any(d.get('frozenCaptureHolds') for d in docs)):
        raise ValueError('linked_pitch_supplement_parent_scope_incomplete')
    routes=owned_route_links(docs,read_sector(docs)['tableClimbs'])
    documents=[];urls=set();digests=set();total=0
    original_records=[x for x in source.get('linkedPitchDocuments',[]) if isinstance(x,dict)]
    frozen={x.get('requestedUrl'):x for x in original_records}
    if len(frozen)!=len(original_records):
        raise ValueError('linked_pitch_supplement_frozen_document_conflict')
    for record in manifest['documents']:
        if (not isinstance(record,dict) or set(record)!={'requestedUrl','finalUrl','sha256','sizeBytes','pages','httpStatus','capturedAt'} or
                not valid_https(record['requestedUrl']) or record['requestedUrl']!=record['finalUrl'] or
                record['requestedUrl'] not in routes or record['requestedUrl'] in urls or record['sha256'] in digests or
                record['httpStatus']!=200 or not isinstance(record['capturedAt'],str)):
            raise ValueError('linked_pitch_supplement_document_scope_invalid')
        try:when=datetime.fromisoformat(record['capturedAt'].replace('Z','+00:00'))
        except ValueError as error:raise ValueError('linked_pitch_supplement_capture_time_invalid') from error
        if when.utcoffset() is None:raise ValueError('linked_pitch_supplement_capture_time_invalid')
        try:
            raw=document_bytes(archive,record)
            text_layout(raw,record['pages'])  # real bounded PDF and page count, not header only
        except PitchReadError as error:raise ValueError('linked_pitch_supplement_document_invalid') from error
        total+=len(raw)
        if total>MAX_FILES*MAX_BYTES:raise ValueError('linked_pitch_supplement_size_limit')
        urls.add(record['requestedUrl']);digests.add(record['sha256'])
        if (existing:=frozen.get(record['requestedUrl'])) and existing.get('sha256'):
            if any(record[k]!=existing.get(k) for k in ('requestedUrl','finalUrl','sha256','sizeBytes','pages')):
                raise ValueError('linked_pitch_supplement_frozen_document_conflict')
            # Exact redundancy with immutable parent is a no-op. A genuinely
            # missing member may be supplied with exactly its original digest;
            # corrupt/changed bytes cannot be hidden by a companion.
            try:document_bytes(original,existing)
            except PitchReadError as error:
                if str(error)!='linked_pitch_document_bytes_missing':
                    raise ValueError('linked_pitch_supplement_frozen_document_conflict') from error
            else:continue
        documents.append(record)
    if len(archive.infolist())!=len({i.filename for i in archive.infolist()}) or set(archive.namelist())!={'manifest.json',*('sha256/'+r['sha256'] for r in manifest['documents'])}:
        raise ValueError('linked_pitch_supplement_unexpected_members')
    return documents


def merge_documents(original_manifest, supplements, *, supplement_sha=None):
    result=list(original_manifest.get('linkedPitchDocuments',[]))
    by_url={r.get('requestedUrl'):i for i,r in enumerate(result)}
    for item in supplements:
        retained={**item,**({'supplementSha256':supplement_sha} if supplement_sha else {})}
        if item['requestedUrl'] in by_url:
            i=by_url[item['requestedUrl']]
            if result[i].get('sha256') and any(item.get(k)!=result[i].get(k) for k in
                    ('requestedUrl','finalUrl','sha256','sizeBytes','pages')):
                raise ValueError('linked_pitch_supplement_frozen_document_conflict')
            result[i]=retained
        else:
            by_url[item['requestedUrl']]=len(result)
            result.append(retained)
    return {**original_manifest,'linkedPitchDocuments':result}


class MemberArchive:
    """Use only registered supplementary content digests; do not overlay the original."""
    def __init__(self,original,supplement,documents):
        self.original=original;self.supplement=supplement
        self.members={'sha256/'+r['sha256'] for r in documents}
    def getinfo(self,name):
        return (self.supplement if name in self.members else self.original).getinfo(name)
    def read(self,member):
        name=member.filename if hasattr(member,'filename') else member
        return (self.supplement if name in self.members else self.original).read(member)


SYSTEM_SCHEMA='rockingest.linked-pdf-system-supplement.v2'
SYSTEM_AUTH='rockingest.linked-pdf-capture-authorization.v1'


def canonical_uuid(value):
    from uuid import UUID
    try:return isinstance(value,str) and str(UUID(value))==value
    except (ValueError,TypeError):return False


def explicit_system_scope(manifest):
    return (manifest.get('schema')==SYSTEM_SCHEMA and
            canonical_uuid(manifest.get('parentSourceId')) and canonical_uuid(manifest.get('parentEditionId')))


def ownerless_website_parent(row,manifest):
    """No generic NULL match: exact already registered canonical URL edition."""
    from .web_inventory import website_root
    return bool(explicit_system_scope(manifest) and row and row.get('actor_id') is None and
                row.get('kind')=='web' and row.get('scope')=='website' and
                str(row.get('id'))==manifest['parentEditionId'] and
                str(row.get('source_id'))==manifest['parentSourceId'] and
                row.get('sha256')==row.get('original_blob')==manifest.get('sourceArchiveSha256') and
                valid_https(row.get('url')) and valid_https(manifest.get('section')) and
                row['url']==website_root(manifest['section'])==website_root(row['url']))


def system_binding(parent,manifest,sha,principal):
    from .db import stable_id
    if not ownerless_website_parent(parent,manifest) or not canonical_uuid(principal):
        raise ValueError('linked_pitch_supplement_system_parent_scope_invalid')
    return {'contract':SYSTEM_AUTH,'submittedByPrincipalId':principal,
            'idempotencyKey':stable_id(parent['id'],SYSTEM_AUTH,manifest['section'],sha),
            'sourceId':manifest['parentSourceId'],'sourceDocumentId':manifest['parentEditionId'],
            'sourceSha256':manifest['sourceArchiveSha256'],'section':manifest['section'],'supplementSha256':sha,
            'role':ROLE}


def issue_system_authorization(parent,manifest,sha,uploader):
    """Internal automatic-import grant, not a human or model-approval receipt.
    Called only after the archive bytes/direct publisher source links validate.
    The actual credential is used with Platform, never the submitted actor string.
    """
    from . import system_submitter
    from .db import digest
    principal=system_submitter.principal()
    if str(uploader)!=principal:
        raise ValueError('linked_pitch_supplement_platform_principal_mismatch')
    binding=system_binding(parent,manifest,sha,principal)
    value=digest(binding)
    identifier=system_submitter.authorize(binding,value)
    if not canonical_uuid(identifier):
        raise ValueError('linked_pitch_supplement_system_authorization_invalid')
    return {'binding':binding,'payloadSha256':value,'authorizationId':identifier}


def verify_system_authorization(parent,manifest,sha,proof):
    from . import system_submitter
    from .db import digest
    if not isinstance(proof,dict) or set(proof)!={'binding','payloadSha256','authorizationId'} or not canonical_uuid(proof['authorizationId']):
        raise ValueError('linked_pitch_supplement_system_authorization_missing')
    principal=system_submitter.principal()
    binding=system_binding(parent,manifest,sha,principal)
    value=digest(binding)
    if proof['binding']!=binding or proof['payloadSha256']!=value or system_submitter.authorize(binding,value,proof['authorizationId'])!=proof['authorizationId']:
        raise ValueError('linked_pitch_supplement_system_authorization_mismatch')
    return proof

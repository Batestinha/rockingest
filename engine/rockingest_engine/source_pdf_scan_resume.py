"""Durable optical checkpoints for the ordinary deterministic PDF worker."""
from functools import partial
from hashlib import file_digest, sha256
import json
import os
import stat
import time
from types import SimpleNamespace

from psycopg.types.json import Jsonb

from .db import canonical, connect, digest, foreground_unit


PAGE = 'pdf_scan_page_reading'
OPTICAL = 'pdf_scan_optical_reading'
ORIGINAL = 'pdf_scan_original_binding'
KINDS = (PAGE, OPTICAL)
POLICY = 'rockingest.pdf-scan-checkpoints.v1'
PENDING = 'pdf_scan_reading_pending'
MAX_SLICE_PAGES = 12
MAX_SLICE_READS = 24
SLICE_SECONDS = 25
MAX_RECEIPT_BYTES = 4*1024*1024


class ScanPending(Exception):
    """The cooperative slice reached its limit before the next optical operation."""


class ScanSlice:
    def __init__(self, source, version, original, basis):
        self.version = str(version)
        self.scope = {'policy':POLICY,'sourceId':str(source),'versionId':self.version,
                      'originalSha256':original,'basis':str(basis)}
        self.started = None
        self.new_pages = self.new_reads = 0

    def input_for(self, page, phase):
        if str(page['version_id'])!=self.version:
            raise ValueError('pdf_scan_checkpoint_edition_mismatch')
        return {**self.scope,'phase':phase,'page':page['number'],'pageId':str(page['id']),
                'pageTextSha256':page['blob'],'pageSourceSha256':page.get('sha256',page['blob']),
                'pageImageSha256':page['image_blob'],
                'geometrySha256':digest(page['geometry']),'width':page['width'],'height':page['height']}

    def original_input(self, status):
        if not stat.S_ISREG(status.st_mode):
            raise ValueError('pdf_scan_original_not_regular')
        return {**self.scope,'file':{'device':status.st_dev,'inode':status.st_ino,'bytes':status.st_size,
                                    'modifiedNs':status.st_mtime_ns,'changedNs':status.st_ctime_ns}}

    def verify_original(self, path, *, force=False):
        with path.open('rb') as original:
            identity = self.original_input(os.fstat(original.fileno()))
            binding = None if force else self.restore(ORIGINAL,identity)
            if binding and binding['value']!={'verifiedSha256':self.scope['originalSha256']}:
                raise ValueError('pdf_scan_checkpoint_invalid')
            if not binding and file_digest(original,'sha256').hexdigest()!=self.scope['originalSha256']:
                raise ValueError('supplied PDF does not match frozen digest')
            if identity!=self.original_input(os.fstat(original.fileno())):
                raise ValueError('pdf_scan_original_changed')
        return identity,bool(binding)

    def assert_original(self, path, identity):
        if identity!=self.original_input(path.stat()):
            raise ValueError('pdf_scan_original_changed')

    def retain_original(self, path, identity):
        self.assert_original(path,identity)
        if not self.restore(ORIGINAL,identity):
            self.seal(ORIGINAL,identity,{'verifiedSha256':self.scope['originalSha256']})

    def restore(self, kind, data):
        with connect() as db:
            record = db.execute('''SELECT input,receipt,completed_at FROM units
                WHERE version_id=%s AND kind=%s AND input_key=%s''',(self.version,kind,digest(data))).fetchone()
        if not record:
            return None
        receipt = record['receipt']
        if (record['input']!=data or not record['completed_at'] or not isinstance(receipt,dict)
                or set(receipt)!={'value','sha256'} or digest(receipt['value'])!=receipt['sha256']):
            raise ValueError('pdf_scan_checkpoint_invalid')
        return receipt

    def seal(self, kind, data, value):
        # Round trip before comparing, so the first worker and a PostgreSQL
        # replay use the same JSON representation of tuples and coordinates.
        raw = canonical(value)
        if len(raw)>MAX_RECEIPT_BYTES:
            raise ValueError('pdf_scan_checkpoint_size_limit')
        value = json.loads(raw)
        receipt = {'value':value,'sha256':sha256(raw).hexdigest()}
        with connect() as db:
            identifier = foreground_unit(db,self.version,kind,digest(data),data)
            written = db.execute('''UPDATE units SET receipt=%s,completed_at=now()
                WHERE id=%s AND receipt IS NULL RETURNING id''',(Jsonb(receipt),identifier)).fetchone()
            if not written:
                existing = db.execute('SELECT input,receipt,completed_at FROM units WHERE id=%s',(identifier,)).fetchone()
                if existing['input']!=data or existing['receipt']!=receipt or not existing['completed_at']:
                    raise ValueError('pdf_scan_checkpoint_conflict')
        return value

    def remaining_time(self):
        now = time.monotonic()
        if self.started is None:
            self.started = now
        return now-self.started<SLICE_SECONDS

    def read(self, data, operation, image, region, **options):
        request = {**data,'region':region,'options':options,'imageMode':image.mode}
        if checked:=self.restore(OPTICAL,request):
            return checked['value']
        if self.new_reads>=MAX_SLICE_READS or not self.remaining_time():
            raise ScanPending
        self.new_reads+=1
        return self.seal(OPTICAL,request,operation(image,region,**options))

    def page(self, page, phase, operation, measure):
        data = self.input_for(page,phase)
        if checked:=self.restore(PAGE,data):
            return checked['value']
        if self.new_pages>=MAX_SLICE_PAGES or not self.remaining_time():
            raise ScanPending
        reader = SimpleNamespace(read=partial(self.read,data,operation))
        value = self.seal(PAGE,data,measure(reader))
        self.new_pages+=1
        return value

    def progress(self, page, total):
        with connect() as db:
            reads = db.execute('''SELECT count(*) n FROM units WHERE version_id=%s AND kind=%s
                AND input->>'basis'=%s AND input->>'policy'=%s AND completed_at IS NOT NULL''',
                (self.version,OPTICAL,self.scope['basis'],POLICY)).fetchone()['n']
        return {'processedPageThrough':page,'capturedPages':total,'nextPage':page+1,'sealedOpticalReads':reads}


def progressed_after(db, job):
    if job['input']['step']!='numbered_pdf':
        return False
    return db.execute('''SELECT EXISTS(SELECT 1 FROM units WHERE version_id=%s AND kind=ANY(%s)
        AND input->>'basis'=%s AND input->>'policy'=%s AND completed_at>%s) progressed''',
        (job['version_id'],list(KINDS),job['basis'],POLICY,job['updated_at'])).fetchone()['progressed']


def advanced(previous, outcome):
    before = previous.get('scanReading') or {}
    after = outcome['scanReading']
    keys = ('processedPageThrough','sealedOpticalReads','headerPagesThrough')
    return (all(after.get(key,0)>=before.get(key,0) for key in keys) and
            any(after.get(key,0)>before.get(key,0) for key in keys))

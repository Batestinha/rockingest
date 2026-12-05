"""Per-transaction verified source photo staging, without rewriting existing evidence."""
from collections import Counter,OrderedDict
from hashlib import sha256
from rockingest_engine import blobs
from rockingest_engine.db import digest

class EvidenceBytes:
    def __init__(self):
        self.verified={};self.stats=Counter()

    def put(self,data):
        wanted=sha256(data).hexdigest();previous=self.verified.get(wanted)
        try:
            identity=blobs.ensure_retained(wanted,len(data),previous)
        except FileNotFoundError:
            if blobs.put(data)!=wanted:raise RuntimeError('evidence_integrity_failure')
            identity=blobs.ensure_retained(wanted,len(data))
            self.stats.update(newBlobWrites=1,newBlobBytes=len(data))
        else:
            self.stats.update(**({'reusedBlobChecks':1,'reusedBlobBytes':len(data)} if previous==identity else
                                {'existingBlobChecks':1,'existingBlobBytes':len(data)}))
        self.verified[wanted]=identity
        return wanted


class PhotoStaging:
    """Only one exact archive occurrence in one still-open transaction can be reused."""
    def __init__(self,db,version,store,register):
        self.db=db;self.version=version['id'];self.store=store;self.register=register;self.pages={}

    def __call__(self,db,version,archive,plate):
        if db is not self.db or version['id']!=self.version or archive.fp is None:
            raise ValueError('website_photo_staging_scope_changed')
        item=plate['original']
        key=(id(archive),digest([item,plate['pageNumber'],plate['gallery']['slug'],plate['reading']['pixels'],plate.get('supplementReceipt')]))
        if key in self.pages:
            self.store.stats['photoRegistrationReuses']+=1
            page,unit=self.pages[key]
            return dict(page),unit
        page,unit=self.register(db,version,archive,plate,put=self.store.put)
        self.pages[key]=(dict(page),unit)
        self.store.stats['photoRegistrations']+=1
        return page,unit


class RGBWindow:
    """Small read-only per-run decoded-frame window; no stored arrays or mutable views."""
    def __init__(self,read,budget=24*1024**2):
        self.read=read;self.budget=budget;self.cache=OrderedDict();self.bytes=0;self.stats=Counter()

    def __call__(self,slot):
        if slot in self.cache:
            self.cache.move_to_end(slot);self.stats['rgbReuses']+=1;return self.cache[slot]
        a=self.read(slot);self.stats['rgbDecodes']+=1
        if a.flags.writeable or a.nbytes>self.budget:return a
        while self.cache and self.bytes+a.nbytes>self.budget:
            _,old=self.cache.popitem(last=False);self.bytes-=old.nbytes
        self.cache[slot]=a;self.bytes+=a.nbytes
        return a

    def clear(self):
        self.cache.clear();self.bytes=0

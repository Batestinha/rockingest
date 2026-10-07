"""Controller-owned capture progress referencing verified immutable blobs."""
from dataclasses import asdict
from datetime import datetime
import hashlib
import os
from pathlib import Path
import stat

from .models import CapturedAsset,CapturedPage
from .storage import canonical_json_bytes


def settings_digest(job):
    return hashlib.sha256(canonical_json_bytes({'url':job.start_url,'crawl':job.crawl_config})).hexdigest()


def pack_page(page):
    value=asdict(page)
    for key,item in value.items():
        if isinstance(item,Path):value[key]=str(item)
        elif isinstance(item,datetime):value[key]=item.isoformat()
    for asset in value['relevant_assets']:asset['storage_path']=str(asset['storage_path'])
    return value


def unpack_page(value,root):
    root=root.resolve(strict=True);value=dict(value)
    def verify(path,digest,size=None):
        lexical=Path(path)
        if lexical.resolve(strict=True)!=lexical or not lexical.is_relative_to(root):
            raise ValueError('Checkpoint escaped captured evidence')
        fd=os.open(lexical,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size>134_217_728 or size is not None and info.st_size!=size:
                raise ValueError('Checkpoint evidence size changed')
            hashed=hashlib.sha256()
            while chunk:=os.read(fd,1024*1024):hashed.update(chunk)
            if hashed.hexdigest()!=digest:raise ValueError('Checkpoint evidence hash changed')
        finally:os.close(fd)
        return lexical
    for prefix in ('raw','normalized'):
        value[prefix+'_storage_path']=verify(value[prefix+'_storage_path'],value[prefix+'_sha256'],value[prefix+'_size_bytes'])
    if value.get('screenshot_storage_path'):
        value['screenshot_storage_path']=verify(value['screenshot_storage_path'],value['screenshot_sha256'],value['visual_size_bytes'])
    assets=[]
    for source in value['relevant_assets']:
        source=dict(source);source['storage_path']=verify(source['storage_path'],source['sha256'],source['size_bytes'])
        assets.append(CapturedAsset(**source))
    value['relevant_assets']=assets;value['captured_at']=datetime.fromisoformat(value['captured_at'])
    return CapturedPage(**value)

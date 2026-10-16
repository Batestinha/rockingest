"""Bounded, private handoff of native-written JSON without a second token copy."""
import hashlib
import json
import os
import stat

from . import blobs, inference_capture
from .db import canonical

PROTOCOL = 'native-json-artifact-v1'
MAX_BYTES = 4 * 1024 * 1024
RECEIPT_SCHEMA = {'type':'object','properties':{
    'sha256':{'type':'string','pattern':'^[a-f0-9]{64}$'}},
    'required':['sha256'],'additionalProperties':False}


def prepare_workspace(workspace, child):
    from climbing_ingest_worker.codex_environment import prepare_codex_workspace
    path=workspace/'task-result.json'
    # Create the file while the controller owns the directory. Once handed to
    # the child, the controller has read/search capability, not write override.
    path.touch(mode=0o600,exist_ok=False)
    prepare_codex_workspace(workspace,child,writable=True)
    return path


def snapshot(path, child):
    """Read only this designated child-owned file, never a model-supplied path.

    A changing/incomplete checkpoint is skipped. Ownership, mode, link and size
    violations fail closed. An atomic replacement by the child is allowed.
    """
    try:
        before=path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(before.st_mode) or before.st_uid!=child.uid
            or before.st_gid!=child.gid or before.st_nlink!=1
            or stat.S_IMODE(before.st_mode)&0o077 or before.st_size>MAX_BYTES):
        raise RuntimeError('native_artifact_boundary_rejected')
    if not before.st_size:return None
    fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW)
    try:
        opened=os.fstat(fd)
        if (opened.st_dev,opened.st_ino)!=(before.st_dev,before.st_ino):return None
        pieces=[];remaining=MAX_BYTES+1
        while remaining:
            piece=os.read(fd,min(65536,remaining))
            if not piece:break
            pieces.append(piece);remaining-=len(piece)
        after=os.fstat(fd);raw=b''.join(pieces)
    finally:
        os.close(fd)
    if (len(raw)>MAX_BYTES or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)
            !=(after.st_size,after.st_mtime_ns,after.st_ctime_ns) or len(raw)!=after.st_size):return None
    try:
        value=json.loads(raw)
    except (ValueError,UnicodeDecodeError):return None
    return raw if isinstance(value,dict) else None


def record(raw, *, complete=False):
    blob=blobs.put(raw)
    inference_capture.event(canonical({'type':'rockingest.output_artifact',
        'protocol':PROTOCOL,'blob':blob,'complete':complete})+b'\n')


def validate_receipt(text, raw):
    try:
        receipt=json.loads(text)
    except (ValueError,TypeError):
        raise RuntimeError('native_artifact_receipt_invalid') from None
    if (raw is None or not isinstance(receipt,dict) or set(receipt)!={'sha256'}
            or receipt['sha256']!=hashlib.sha256(raw).hexdigest()):
        raise RuntimeError('native_artifact_receipt_mismatch')
    return raw.decode('utf-8')

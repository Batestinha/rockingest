"""Content-addressed immutable evidence. A receipt is never committed before fsync."""
import hashlib
import os
import stat
from pathlib import Path
from uuid import uuid4
import zipfile


def root():
    return Path(os.environ.get('ENGINE_EVIDENCE_DIR', '/var/lib/rockingest/engine'))


def path(sha):
    if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise ValueError('invalid_blob_hash')
    return root() / 'sha256' / sha[:2] / sha


def retained_identity(info):
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def ensure_retained(sha, size, verified=None):
    """Verify the actual regular inode and make it durable, without a duplicate write.

    A caller-scoped identity may avoid reheashing only the exact already
    synchronized inode. A missing file is the caller's normal fresh path.
    """
    target=path(sha)
    fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        before=os.fstat(stream.fileno());identity=retained_identity(before)
        if not stat.S_ISREG(before.st_mode) or before.st_size!=size:
            raise RuntimeError('evidence_integrity_failure')
        if identity==verified:
            if retained_identity(target.lstat())!=identity:
                raise RuntimeError('evidence_integrity_failure')
            return identity
        hasher=hashlib.sha256()
        while chunk:=stream.read(1024*1024):hasher.update(chunk)
        if (hasher.hexdigest()!=sha or retained_identity(os.fstat(stream.fileno()))!=identity or
                retained_identity(target.lstat())!=identity):
            raise RuntimeError('evidence_integrity_failure')
        # A prior put_stream(..., sync=False) may have linked this inode.
        os.fsync(stream.fileno())
    descriptor=os.open(target.parent,os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)
    if retained_identity(target.lstat())!=identity:
        raise RuntimeError('evidence_integrity_failure')
    return identity


def put(data: bytes):
    sha = hashlib.sha256(data).hexdigest()
    destination = path(sha)
    try:
        ensure_retained(sha,len(data))
        return sha
    except FileNotFoundError:
        pass
    destination.parent.mkdir(parents=True, exist_ok=True)
    scratch = destination.with_name('.' + str(uuid4()))
    try:
        with scratch.open('xb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(scratch, destination)
        except FileExistsError:
            # The winner can be an unsynced streamed import. Synchronize the
            # actual content-addressed inode, never a scratch substitute.
            ensure_retained(sha,len(data))
        else:
            descriptor = os.open(destination.parent, os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        scratch.unlink(missing_ok=True)
    return sha


def put_stream(stream, limit, sync=True):
    """Store what `stream` yields (read in 1 MiB chunks) as one blob, never holding it whole in memory; refuse more than
    `limit` bytes (an archive entry that expands past what its listing declared). The blob's hash. With sync=False the
    caller makes it durable later (sync_blobs), batching the fsyncs of many entries."""
    directory = root() / 'staging'
    directory.mkdir(parents=True, exist_ok=True)
    scratch = directory / ('.' + str(uuid4()))
    hasher, written = hashlib.sha256(), 0
    try:
        with scratch.open('xb') as output:
            while chunk := stream.read(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    raise ValueError('blob_stream_over_limit')
                hasher.update(chunk)
                output.write(chunk)
            output.flush()
            if sync:
                os.fsync(output.fileno())
        sha = hasher.hexdigest()
        destination = path(sha)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(scratch, destination)
        except FileExistsError:
            pass
        if sync:
            sync_blobs([sha])
        return sha
    finally:
        scratch.unlink(missing_ok=True)


def sync_blobs(shas):
    """fsync these blobs and their directories (once per directory)."""
    directories = set()
    for sha in dict.fromkeys(shas):
        target = path(sha)
        descriptor = os.open(target, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        directories.add(target.parent)
    for directory in directories:
        descriptor = os.open(directory, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def read(sha):
    data = path(sha).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError('evidence_integrity_failure')
    return data


def join(chunks):
    """Assemble large uploads without loading a guidebook into API memory."""
    directory = root() / 'staging'
    directory.mkdir(parents=True, exist_ok=True)
    scratch = directory / str(uuid4())
    hasher = hashlib.sha256()
    try:
        with scratch.open('xb') as output:
            for sha in chunks:
                data = read(sha)
                hasher.update(data)
                output.write(data)
            output.flush()
            os.fsync(output.fileno())
        sha = hasher.hexdigest()
        destination = path(sha)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(scratch, destination)
        except FileExistsError:
            pass
        descriptor = os.open(destination.parent, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return sha
    finally:
        scratch.unlink(missing_ok=True)


def bundle(manifest, hashes):
    """A deterministic website original containing actual evidence bytes."""
    directory = root() / 'staging'; directory.mkdir(parents=True, exist_ok=True)
    scratch = directory / str(uuid4())
    try:
        with zipfile.ZipFile(scratch, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            info = zipfile.ZipInfo('manifest.json'); info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, manifest)
            for sha in sorted(set(hashes)):
                info = zipfile.ZipInfo('sha256/' + sha); info.compress_type = zipfile.ZIP_DEFLATED
                hasher = hashlib.sha256()
                with path(sha).open('rb') as original, archive.open(info, 'w', force_zip64=True) as output:
                    while data := original.read(1024 * 1024):
                        hasher.update(data); output.write(data)
                if hasher.hexdigest() != sha: raise RuntimeError('evidence_integrity_failure')
        with scratch.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest(); os.fsync(stream.fileno())
        destination = path(sha); destination.parent.mkdir(parents=True, exist_ok=True)
        try: os.link(scratch, destination)
        except FileExistsError: pass
        descriptor = os.open(destination.parent, os.O_DIRECTORY)
        try: os.fsync(descriptor)
        finally: os.close(descriptor)
        return sha
    finally:
        scratch.unlink(missing_ok=True)

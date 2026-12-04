"""Read exact image members and measure only the frame needed for capture evidence."""

from hashlib import sha256
from io import BytesIO
from lzma import LZMAError
import os
import re
import subprocess
import sys
from zipfile import BadZipFile
from zlib import error as ZlibError

from PIL import Image

from . import blobs, capture, website_map_topo
from .guide_observer_evidence import (MAX_PREVIEW_SOURCE_EDGE, MAX_PREVIEW_SOURCE_PIXELS,
                                      gallery_media, sha)


JPEG_MARKER = re.compile(rb'\xff([\x01-\xfe])')
JPEG_HEADER_MARKER = re.compile(rb'\xff{1,32}([\x01-\xfe])')
JPEG_FRAMES = frozenset((0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf))
MAX_JPEG_SEGMENTS = 512
MAX_JPEG_SCANS = 64
JPEG_SCALE = 4
JPEG_TIMEOUT = 5


class ImageEvidenceHold(ValueError):
    def __init__(self, code, **details):
        super().__init__(code)
        self.details = {'code':code, **details}


class ImageBudget:
    def __init__(self, limit):
        self.remaining = limit

    def reserve(self, size):
        if not size:
            raise ImageEvidenceHold('sector_capture_image_integrity_failure', reason='empty_image_member')
        if size>capture.MAX_IMAGE:
            raise ImageEvidenceHold('sector_capture_image_resource_byte_limit',bytes=size,limitBytes=capture.MAX_IMAGE)
        if size>self.remaining:
            raise ImageEvidenceHold('sector_capture_image_total_byte_limit',bytes=size,remainingBytes=self.remaining)
        self.remaining -= size

    def archive_bytes(self, archive, counts, ref):
        if not sha(ref):
            raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='invalid_member_digest')
        name = 'sha256/'+ref
        if counts[name]==0:
            raise ImageEvidenceHold('sector_capture_missing_image_member',storage='archive')
        if counts[name]!=1:
            raise ImageEvidenceHold('sector_capture_ambiguous_image_member',storage='archive',members=counts[name])
        entry = archive.getinfo(name)
        self.reserve(entry.file_size)
        try:
            raw = archive.read(entry)
        except (BadZipFile, EOFError, LZMAError, OSError, RuntimeError, ZlibError) as error:
            raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='archive_member_unreadable') from error
        return exact_bytes(raw,ref,entry.file_size)

    def stored_bytes(self, ref):
        if not sha(ref):
            raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='invalid_member_digest')
        try:
            with blobs.path(ref).open('rb') as stream:
                size = os.fstat(stream.fileno()).st_size
                self.reserve(size)
                raw = stream.read(size+1)
        except FileNotFoundError as error:
            raise ImageEvidenceHold('sector_capture_missing_image_member',storage='blob') from error
        except OSError as error:
            raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='stored_member_unreadable') from error
        return exact_bytes(raw,ref,size)


def exact_bytes(raw, ref, size):
    if len(raw)!=size:
        raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='member_size_mismatch')
    if sha256(raw).hexdigest()!=ref:
        raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='member_digest_mismatch')
    return raw


def retain_archive_image(raw, ref):
    verified = {'bytes':len(raw),'originalBytesVerified':True}
    try:
        with blobs.path(ref).open('rb') as current:
            same = current.read(len(raw)+1)==raw
    except FileNotFoundError:
        try:
            blobs.put(raw)
        except (OSError,RuntimeError) as error:
            raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='retention_failed',**verified) from error
        return
    except OSError as error:
        raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='stored_member_unreadable',**verified) from error
    if not same:
        raise ImageEvidenceHold('sector_capture_image_integrity_failure',reason='stored_member_digest_mismatch',**verified)


def jpeg_structure(raw):
    """Require one complete marker stream, including escaped and progressive scans."""
    if not raw.startswith(b'\xff\xd8'):
        return False
    pos, frames, scans = 2, 0, 0
    entropy = False
    for _ in range(MAX_JPEG_SEGMENTS):
        if entropy:
            # Stuffed bytes and restart markers are data within the same scan.
            start = pos
            while found := JPEG_MARKER.search(raw,pos):
                pos = found.end()
                if found[1][0] not in range(0xd0,0xd8):
                    break
            if not found or found.start()==start:
                return False
        else:
            found = JPEG_HEADER_MARKER.match(raw,pos)
            if not found:
                return False
            pos = found.end()
        marker = found[1][0]
        if marker==0xd9:
            return bool(scans and frames==1 and pos==len(raw))
        if marker in range(0xd0,0xda) or marker<0xc0:
            return False
        length = int.from_bytes(raw[pos:pos+2],'big')
        if length<2 or pos+length>len(raw):
            return False
        if marker in JPEG_FRAMES:
            frames += 1
            if frames!=1 or scans:
                return False
        entropy = marker==0xda
        if entropy:
            scans += 1
            if frames!=1 or scans>MAX_JPEG_SCANS:
                return False
        pos += length
    return False


def check_jpeg(raw, width, height):
    # Pillow can return a frame after libjpeg has filled a truncated scan.
    # OpenCV reports that codec warning on stderr. A fixed child boundary
    # captures it without redirecting stderr for the rest of the engine.
    if not jpeg_structure(raw):
        return 'jpeg_marker_stream_invalid'
    try:
        result = subprocess.run([sys.executable,'-m','rockingest_engine.website_sector_image_evidence'],
                                input=raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,
                                timeout=JPEG_TIMEOUT,env={'PYTHONPATH':os.environ.get('PYTHONPATH',''),
                                                        'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1',
                                                        'PYTHONDONTWRITEBYTECODE':'1'})
    except subprocess.TimeoutExpired:
        return 'jpeg_decoder_timeout'
    except (OSError,subprocess.CalledProcessError):
        return 'jpeg_decoder_rejected'
    if result.stderr:
        return 'jpeg_decoder_warning'
    expected = f'{(width+JPEG_SCALE-1)//JPEG_SCALE} {(height+JPEG_SCALE-1)//JPEG_SCALE}\n'.encode()
    if result.stdout!=expected:
        return 'jpeg_reduced_frame_mismatch'
    return None


def image_frame(raw):
    """Validate already rehashed bytes and report existing whole-frame preview eligibility."""
    evidence = {'bytes':len(raw),'originalBytesVerified':True}
    try:
        with Image.open(BytesIO(raw)) as frame:
            width,height = frame.size
            media = gallery_media(raw)
            evidence.update(width=width,height=height,mediaType=media)
            if getattr(frame,'n_frames',1)!=1:
                raise ImageEvidenceHold('sector_capture_image_multiple_frames',**evidence)
            if media not in ('image/jpeg','image/png','image/webp','image/gif'):
                raise ImageEvidenceHold('sector_capture_image_preview_media_unsupported',**evidence)
            if (max(frame.size)>MAX_PREVIEW_SOURCE_EDGE or not 0<width*height<=MAX_PREVIEW_SOURCE_PIXELS):
                raise ImageEvidenceHold('sector_capture_image_preview_frame_limit',**evidence,
                                        limitPixels=MAX_PREVIEW_SOURCE_PIXELS,limitEdge=MAX_PREVIEW_SOURCE_EDGE)
            if media=='image/jpeg':
                if frame.format!='JPEG':
                    raise ImageEvidenceHold('sector_capture_image_decode_failed',reason='jpeg_media_mismatch',**evidence)
                if reason := check_jpeg(raw,width,height):
                    raise ImageEvidenceHold('sector_capture_image_decode_failed',reason=reason,**evidence)
            else:
                if width*height>website_map_topo.MAX_PIXELS:
                    raise ImageEvidenceHold('sector_capture_image_decode_pixel_limit',**evidence,
                                            limitPixels=website_map_topo.MAX_PIXELS)
                frame.load()
    except ImageEvidenceHold:
        raise
    except Image.DecompressionBombError as error:
        raise ImageEvidenceHold('sector_capture_image_preview_frame_limit',**evidence,
                                limitPixels=MAX_PREVIEW_SOURCE_PIXELS,limitEdge=MAX_PREVIEW_SOURCE_EDGE) from error
    except (OSError,ValueError,SyntaxError) as error:
        raise ImageEvidenceHold('sector_capture_image_decode_failed',reason='image_decoder_rejected',**evidence) from error
    return {**evidence,'nativePreview':'eligible','validation':'reduced_jpeg_decode' if media=='image/jpeg' else 'full_decode'}


def main():
    """Fixed codec child. The parent sets the signed preview frame bounds before decoding."""
    import cv2
    import numpy as np

    raw = sys.stdin.buffer.read(capture.MAX_IMAGE+1)
    if not 0<len(raw)<=capture.MAX_IMAGE:
        return 1
    with Image.open(BytesIO(raw),formats=('JPEG',)) as frame:
        if (max(frame.size)>MAX_PREVIEW_SOURCE_EDGE or not 0<frame.width*frame.height<=MAX_PREVIEW_SOURCE_PIXELS):
            return 1
    cv2.setNumThreads(1)
    reduced = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_REDUCED_COLOR_4|cv2.IMREAD_IGNORE_ORIENTATION)
    if reduced is None:
        return 1
    height,width = reduced.shape[:2]
    print(width,height)
    return 0


if __name__=='__main__':
    sys.exit(main())

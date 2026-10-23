"""Trusted bounded crop staging. Invoked separately from all candidate code."""
import hashlib
import io
import json
from pathlib import Path
import sys

from PIL import Image
from climbing_ingest_worker.component_contract import validate_input
from . import blobs


def stage(evidence, directory):
    validate_input({'schemaVersion': 'extraction-component-input.v2', 'component': 'ocr_text',
                    'evidence': evidence, 'input': {}})
    path = blobs.path(evidence['imageSha256'])
    if path.is_symlink() or path.resolve() != path.absolute() or path.stat().st_size > 64*1024*1024:
        raise ValueError('parser_visual_source_unsafe')
    data = blobs.read(evidence['imageSha256'])
    with Image.open(io.BytesIO(data)) as image:
        if image.size != (evidence['sourceWidth'], evidence['sourceHeight']) or image.width*image.height > 40_000_000:
            raise ValueError('parser_visual_image_bounds')
        box = evidence['sourcePixelBox']
        if box == [0, 0, image.width, image.height] and evidence['cropSha256'] == evidence['imageSha256']:
            crop = data
        else:
            output = io.BytesIO()
            image.crop(tuple(box)).save(output, format='PNG')
            crop = output.getvalue()
    if hashlib.sha256(crop).hexdigest() != evidence['cropSha256']:
        raise ValueError('parser_visual_crop_changed')
    target = Path(directory)/(evidence['cropSha256']+'.png')
    with target.open('xb') as stream:
        stream.write(crop)
    target.chmod(0o444)
    source = blobs.path(evidence['sourceSha256'])
    if source.is_file() and not source.is_symlink() and source.resolve() == source.absolute() and source.stat().st_size <= 64*1024*1024:
        with source.open('rb') as stream:
            is_pdf = stream.read(5) == b'%PDF-'
        if is_pdf:
            original = blobs.read(evidence['sourceSha256'])
            pdf = Path(directory)/(evidence['sourceSha256']+'.pdf')
            with pdf.open('xb') as stream:
                stream.write(original)
            pdf.chmod(0o444)
    return {'cropSha256': evidence['cropSha256'], 'bytes': len(crop)}


if __name__ == '__main__':
    print(json.dumps(stage(json.load(sys.stdin), '/staged')))

"""Attest installed offline visual inputs at image construction, never download."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil


def manifest():
    from climbing_ingest_worker.ocr_regions import engine_manifest
    value = engine_manifest()
    # Algorithms/recipes belong to the source identity. The immutable runtime
    # manifest describes installed binaries/models only, and survives patches.
    value = {k: v for k, v in value.items() if k not in ('recipes', 'classifierVersion', 'regionClassifierVersion')}
    value['settings'] = {k: v for k, v in value['settings'].items() if k != 'recipes'}
    binaries = {}
    for name in ('tesseract', 'pdftotext', 'pdfinfo'):
        path = shutil.which(name)
        if not path:
            raise ValueError('parser_visual_binary_missing')
        binaries[name] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return {'schemaVersion': 'parser-visual-runtime.v1', 'engines': value, 'binaries': binaries,
            'packages': {d.metadata['Name']: d.version for d in importlib.metadata.distributions()},
            'profile': {'cpus': 2, 'memoryMiB': 1536, 'scratchMiB': 512, 'threads': 1}}


if __name__ == '__main__':
    print(json.dumps(manifest(), sort_keys=True))

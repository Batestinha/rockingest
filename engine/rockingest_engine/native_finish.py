"""Validate native-written bytes, render diagnostics and return their checksum.

This is mechanical feedback, never a source interpretation or acceptance. The
controller still checks the designated file receipt and independently validates
the result. The native reviewer retains responsibility for semantic accuracy.
"""
import hashlib
import json
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rockingest_engine.native_runtime import configure_paths
    configure_paths()

from rockingest_engine import native_overlay, native_validate
from rockingest_engine.native_artifact import MAX_BYTES


def finish(task, raw, schema, input_directory, scratch):
    if len(raw) > MAX_BYTES:
        raise ValueError('native_result_too_large')
    output = json.loads(raw)
    issues = native_validate.validate(task['input'], output, schema)
    result = {'structurallyValid': not issues, 'issues': issues,
              'semanticReviewRequired': True}
    if issues:
        return result
    graph = native_overlay.candidate(task['input'], output)
    diagnostics = native_overlay.render(task, graph, input_directory, scratch)
    return {**result, 'sha256': hashlib.sha256(raw).hexdigest(),
            'diagnostics': diagnostics}


def main():
    if len(sys.argv) != 5:
        raise SystemExit('Usage: native_finish.py INPUT_JSON RESULT_JSON SCHEMA_JSON SCRATCH_DIRECTORY')
    task_path, result_path, schema_path, scratch = map(Path, sys.argv[1:])
    try:
        with result_path.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        result = finish(json.loads(task_path.read_text()), raw,
                        json.loads(schema_path.read_text()), task_path.parent, scratch)
    except (OSError, ValueError, KeyError, TypeError) as error:
        result = {'structurallyValid': False, 'error': str(error),
                  'semanticReviewRequired': True}
    print(json.dumps(result, ensure_ascii=False))
    return int(not result['structurallyValid'])


if __name__ == '__main__':
    raise SystemExit(main())

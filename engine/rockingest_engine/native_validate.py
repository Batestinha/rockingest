"""Read-only structural checks available inside the native agent's sandbox.

This uses the same compiler checks as the controller. It neither writes a
candidate nor grants semantic acceptance, publication or human approval.
"""
import json
import sys
from pathlib import Path

import jsonschema

# The native child deliberately has no controller PYTHONPATH or database env.
# Support an absolute script path without relaxing that environment boundary.
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rockingest_engine.native_runtime import configure_paths
    configure_paths()

from rockingest_engine import knowledge as k

CONTRACT = 'source-understanding-check-v1'


def validate(payload, output, schema):
    try:
        jsonschema.validate(output, schema)
    except jsonschema.ValidationError as error:
        return [k.finding('output', '/'.join(map(str, error.absolute_path)),
                          'schema', error.message)]
    if payload.get('validationContract') != CONTRACT:
        raise ValueError('unsupported_native_validation_contract')
    kind = payload['responseKind']
    if kind == 'understand':
        graph = output
    elif kind == 'repair_interpretation':
        try:
            graph = k.apply_patch(payload['candidate'], output, payload['baseRevision'], payload.get('findings', []))
        except (ValueError, KeyError, TypeError, jsonschema.ValidationError) as error:
            return [k.finding('output', 'baseRevision', 'invalid_patch', str(error))]
    elif kind in ('review_interpretation', 'inspect_interpretation'):
        required = set(payload['requiredChecks'])
        supplied = [item['target'] for item in output['checks']]
        issues = [k.finding(target, 'record', 'missing_check',
                           'Inspect this required target and return its check.')
                  for target in sorted(required - set(supplied))]
        issues.extend(k.finding(target, 'record', 'unexpected_check',
                                'Return only the requested checks.')
                      for target in sorted(set(supplied) - required))
        if len(supplied) != len(set(supplied)):
            issues.append(k.finding('output', 'checks', 'duplicate_check',
                                    'Return one decision per required target.'))
        if kind=='inspect_interpretation':
            # This validates bounded observation structure, not dispositions
            # or acceptance of the complete source interpretation.
            return issues
        from .identity_comparisons import resolution_issues
        issues.extend(resolution_issues(payload.get('source',{}),payload.get('candidate',k.empty_graph()),
            output,payload.get('findings',[]),payload.get('subjectProjections',{}).get('entities')))
        return issues
    elif kind == 'diagnose_interpretation':
        return []
    else:
        raise ValueError('unsupported_native_response_kind')
    if k.off_target(graph,payload['source']):
        return [k.finding('graph','scope','off_target_draft',
            'No requested target is represented. Extract source.targets; context anchors are read-only support.',
            payload['source']['targets'])]
    return k.validate(k.bind_coverage(graph, payload['source']), payload['source'])


def main():
    if len(sys.argv) != 4:
        raise SystemExit('Usage: native_validate.py INPUT_JSON RESULT_JSON SCHEMA_JSON')
    try:
        task, output, schema = [json.loads(Path(path).read_text()) for path in sys.argv[1:]]
        issues = validate(task['input'], output, schema)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'structurallyValid': False, 'error': str(error),
                          'semanticReviewRequired': True}))
        return 1
    print(json.dumps({'structurallyValid': not issues, 'issues': issues,
                      'semanticReviewRequired': True}, ensure_ascii=False))
    return int(bool(issues))


if __name__ == '__main__':
    raise SystemExit(main())

"""Bounded, credential-free final result consumed by the host executor."""
import json
import re


def emit_result(outcome: str, reason: str, retryAt: str | None = None) -> dict:
    if outcome not in {'completed','progressed','deferred','idle','failed'}:
        raise ValueError('Invalid worker outcome')
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,95}', reason):
        raise ValueError('Invalid worker reason')
    result = {'schemaVersion':'topomare.worker-result.v1','outcome':outcome,
              'reason':reason,'retryAt':retryAt}
    print(json.dumps(result, separators=(',', ':')), flush=True)
    return result

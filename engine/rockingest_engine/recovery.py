"""Bounded interpretation recovery; every resulting candidate is still verified."""
from __future__ import annotations

import copy
import re

import jsonschema

from .semantics import FIELD, SCHEMA, STRING, obj

RECIPE = 'interpretation-recovery-v1'
COMPLEXITY_ERRORS = ('agent_timeout', 'agent_incomplete_output', 'agent_output_too_large', 'agent_invalid_json', 'agent_context_too_large')
CITATION_ERRORS = ('extraction_quote_not_in_evidence', 'extraction_context_page_missing',
                   'extraction_identity_not_in_quote', 'extraction_value_not_in_quote',
                   'extraction_field_not_in_quote')

# The provider rejects the routed model or its settings for this account. A
# retry repeats the same rejection, like a spent allowance; the work settles
# instead of waiting for someone to change the routing (completion_policy).
# Admission reports NO_ROUTE when no configured route can take the work without
# a person (all rejected, signed out or unchecked); it settles the same way.
NO_ROUTE = 'provider_routes_unavailable'
MODEL_REJECTIONS = frozenset(('agent_model_unavailable', 'agent_reasoning_effort_invalid', NO_ROUTE))

TECHNICAL_ERRORS = frozenset((*COMPLEXITY_ERRORS, 'provider_response_too_large',
    'provider_output_invalid_json', 'provider_output_incomplete', 'agent_provider_error', 'agent_provider_cutoff'))


def execution_wait(code):
    from .connection_health import AUTH_ERRORS
    from climbing_ingest_worker.agent_runtime import WAITING_CODES
    return code in (*AUTH_ERRORS, *WAITING_CODES, 'provider_rate_limited',
        'provider_account_unavailable', 'administrative_pause', 'parser_improvement_disabled',
        'topo_escalation_route_unavailable', 'provider_monthly_budget_exhausted') or code.startswith(
            ('inference_', 'host_', 'provider_spend_', 'provider_price_'))


def should_replan(unit, code):
    # Queue/authentication waits update the visible status, but cannot erase a
    # real execution failure or count as the first failed model call.
    previous = unit.get('last_execution_error') or unit.get('error_code')
    return code == 'agent_provider_cutoff' or code in TECHNICAL_ERRORS and previous in TECHNICAL_ERRORS


def route_offset(data):
    # Older image subdivisions did not record their failed parent's routing
    # position. Their split reason still proves that the primary already failed.
    inherited = data.get('modelOffset')
    if inherited is None:
        inherited = int(data.get('splitReason') in COMPLEXITY_ERRORS)
    return inherited + max(0, data.get('repairRound', 0)-1)


def child_route_offset(unit, data, reason):
    # A fresh child has attempt=0, but that must not erase the parent failure.
    # Semantic splits retain the next repair's planned route; provider failures
    # advance past the actual failed attempt using only configured choices.
    return route_offset(data) + (unit['attempt'] + 1 if reason in COMPLEXITY_ERRORS else 0)


def citation_amendment(data):
    """A local evidence diagnostic need not regenerate every mapped line."""
    issues = data.get('issues', [])
    return bool(issues) and all(issue.startswith(CITATION_ERRORS) for issue in issues)


def use_amendment(data, previous):
    """Keep existing facts through the first repair and newly scoped children.

    Rewriting a large, mostly correct graph can exhaust the call before the
    missing attributes are returned. Amendments retain unmentioned evidence;
    the complete result still faces the same compiler and independent review.
    Empty interpretations and deliberate later rewrites keep their full schema.
    """
    if previous is None or data.get('overviewPolicy') or any(
            issue.startswith('extraction_invalid_amendment') for issue in data.get('issues', [])):
        return False
    refs=[entity['ref'] for entity in previous.get('entities',[])]
    if len(refs)!=len(set(refs)):
        return False  # A ref/index patch cannot identify which declaration to edit.
    return (data.get('repairMode') == 'amend' or citation_amendment(data)
            or (data.get('repairRound', 0) <= 1
                and any(entity.get('facts') for entity in previous.get('entities', []))))


AMENDMENT_SCHEMA = obj({
    'removeEntityRefs': {'type': 'array', 'items': STRING},
    'upsertEntities': SCHEMA['properties']['entities'],
    'factEdits': {'type': 'array', 'items': obj({
        'ref': STRING,
        'removeIndexes': {'type': 'array', 'items': {'type': 'integer', 'minimum': 0}},
        'add': {'type': 'array', 'items': FIELD}})}})
AMENDMENT_RULES = '''
CORRECTION STRATEGY: amend the previous interpretation rather than reproducing it.
Return only the requested amendment schema. Unmentioned entities and facts are
preserved exactly. Work through the review issues relevant to TARGET EXCERPT.
For a missing attribute, use factEdits with the existing entity ref, no removals,
and add the complete cited fact. removeIndexes uses zero-based indexes in that
entity's previous facts array. Replace an incorrect fact by removing its index
and adding the corrected fact. Do not remove sound facts to shorten the output.
Use upsertEntities for new entities or corrected names/containment/citations;
an upsert replaces that whole entity, so include ALL its retained facts. Use
removeEntityRefs only for unsupported or duplicate entities, repairing dependent
parentRef links as needed. Do not both upsert and fact-edit the same ref.
The complete amended graph will undergo evidence checks and independent semantic
review. A successful amendment is not approval and cannot bypass either check.
'''

CHECKPOINT_RULES = '''
BOUNDED RECOVERY CALL: return a useful, complete JSON result after a small batch
of fixes; this call need not finish every finding. Interpret at most SIX new or
changed attribute facts in this call, plus their necessary cited context entities
and parent relationships. Prioritize explicit check failures and unresolved review
findings. Keep every unchanged supported fact exactly; do not rewrite or delete
sound evidence to meet this batch size. A systematic field-label correction may
cover all affected facts if their values, citations and meaning stay unchanged.
If no previous attribute facts exist, return a small coherent first batch with
its complete cited parent chain. If using the full output schema, also retain all
previous supported facts; the batch limit applies only to new interpretation.
Return the completed work promptly instead of attempting to finish a dense region
in one call. Remaining omissions will be found by independent review of the WHOLE
target region and carried into the next correction. A partial candidate is not
complete or ready for human review. Do not invent evidence to close a finding.
'''


def amend(previous, patch):
    jsonschema.validate(patch, AMENDMENT_SCHEMA)
    result = copy.deepcopy(previous)
    entities = {item['ref']: item for item in result['entities']}
    if len(entities)!=len(result['entities']):
        raise ValueError('extraction_invalid_amendment_duplicate_base_reference')
    removed = patch['removeEntityRefs']
    replaced = [item['ref'] for item in patch['upsertEntities']]
    edits = {}
    for edit in patch['factEdits']:
        group = edits.setdefault(edit['ref'], {'removeIndexes': [], 'add': []})
        group['removeIndexes'].extend(edit['removeIndexes'])
        group['add'].extend(edit['add'])
    refs = removed + replaced
    if (len(refs) != len(set(refs)) or set(refs).intersection(edits)
            or any(ref not in entities for ref in [*removed, *edits])):
        raise ValueError('extraction_invalid_amendment_reference')
    for ref in removed:
        del entities[ref]
    for item in patch['upsertEntities']:
        entities[item['ref']] = copy.deepcopy(item)
    # Every index refers to the previous facts array, including when the agent
    # emits several edits for one subject. Never shift indexes between edits.
    for ref, edit in edits.items():
        facts = entities[ref]['facts']
        indexes = edit['removeIndexes']
        if len(indexes) != len(set(indexes)) or any(i >= len(facts) for i in indexes):
            raise ValueError('extraction_invalid_amendment_index')
        entities[ref]['facts'] = [fact for i, fact in enumerate(facts) if i not in indexes] + copy.deepcopy(edit['add'])
    result['entities'] = list(entities.values())
    return result


def text_children(data, page_text):
    """Partition exact character ranges; retain full context separately.

    No overlap or truncation is used to make work disappear. Reviewers complete
    boundary sentences from the full page and check only their child coverage.
    reviewObligations survives: child review must account for applicable prior
    objections even though the previous whole-page candidate is not reused.
    """
    if data.get('visualBounds') or data.get('targetIds') or data.get('overviewPolicy'):
        return []
    depth = data.get('textDepth', 0)
    text = data.get('text', page_text)
    offset = data.get('offset', 0)
    if depth >= 8 or len(text) < 800 or page_text[offset:offset+len(text)] != text:
        return []
    low, high, middle = len(text)//3, 2*len(text)//3, len(text)//2
    candidates = [m.end() for m in re.finditer(r'\n+|[.!?]\s+', text) if low <= m.end() <= high]
    if not candidates:
        candidates = [m.end() for m in re.finditer(r'\s+', text) if low <= m.end() <= high]
    if not candidates:
        return []  # Do not cut a token or invent a source boundary.
    boundary = min(candidates, key=lambda n: abs(n-middle))
    children = []
    for start, end in ((0, boundary), (boundary, len(text))):
        child = {k: v for k, v in data.items() if k not in (
            'candidateBlob', 'repairCandidates', 'issues', 'repairMode', 'repairIssueHashes')}
        child.update(text=text[start:end], offset=offset+start, textDepth=depth+1,
                     textScope={'start': offset+start, 'end': offset+end},
                     recoveryRecipe=RECIPE, repairRound=0, repairCandidates=[],
                     modelOffset=route_offset(data))
        children.append(child)
    return children

"""Shared trusted text-parser gate and aggregate, content-free diagnostics."""
import re
from collections import Counter

from climbing_ingest_worker.eval_parser import evaluate_candidates, _matches as matches


def citations_valid(fixture, candidate):
    citations = candidate.get('source_citations', [])
    return isinstance(citations, list) and bool(citations) and all(isinstance(c, dict)
        and c.get('sourceDocumentId') == fixture['sourceDocumentId']
        and c.get('pageNumber') == fixture['page']['pageNumber']
        and (not fixture['page'].get('sourcePageId') or c.get('sourcePageId') == fixture['page']['sourcePageId'])
        for c in citations)


def text_case(fixture, candidates):
    if isinstance(candidates, dict) and set(candidates) == {'parserError'} and re.fullmatch(
            r'[A-Za-z][A-Za-z0-9_]{0,80}', str(candidates['parserError'])):
        return {'ok': False, 'missed': len(fixture['expected'].get('mustInclude', [])),
                'unexpected': 0, 'duplicates': 0, 'citationFailure': False, 'parserError': candidates['parserError']}
    if not isinstance(candidates, list) or len(candidates) > 10000 or any(not isinstance(c, dict) for c in candidates):
        raise ValueError('parser_evaluation_output_invalid')
    report = evaluate_candidates(fixture, candidates)
    provenance = any(not citations_valid(fixture, candidate) for candidate in candidates)
    citation_text_misses = sum(bool(expected.get('sourceTextContains')) and any(
        matches(candidate, {key: value for key, value in expected.items() if key != 'sourceTextContains'})
        for candidate in candidates) for expected in report['missedExpected'])
    return {'ok': report['ok'] and not provenance, 'missed': len(report['missedExpected']),
            'unexpected': len(report['unexpectedCandidates']), 'duplicates': len(report['duplicateFingerprints']),
            'citationFailure': provenance, **({'citationTextMisses': citation_text_misses} if citation_text_misses else {})}


def protected_failure_kinds(cases):
    """Counts by fixed technical category; never return fixtures or expectations."""
    counts = Counter()
    for case in cases:
        if case.get('ok'):
            continue
        kinds = []
        if case.get('parserError'): kinds.append('execution')
        if case.get('citationFailure'): kinds.append('source_binding')
        if case.get('citationTextMisses'): kinds.append('citation_text')
        if case.get('missed', 0) > case.get('citationTextMisses', 0): kinds.append('missing_record')
        if case.get('unexpected'): kinds.append('unexpected_record')
        if case.get('duplicates'): kinds.append('duplicate_record')
        counts.update(kinds or ['component_contract'])
    return dict(sorted(counts.items()))

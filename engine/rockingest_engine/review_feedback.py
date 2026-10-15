"""Keep native review objections alive through repairs and subdivisions."""
from .db import digest

RECIPE = 'review-obligations-v1'


def obligations(issues):
    return list({digest(issue): {'id': digest(issue), 'issue': issue}
                 for issue in issues}.values())


def carry(data, assessment):
    """A fresh assessment replaces the pending set only after accounting for it.

    Resolved/out-of-scope findings remain in the immutable review receipt. Only
    unresolved and newly discovered findings travel into the next repair, so
    the prompt does not accumulate the complete history of every failed attempt.
    """
    if 'reviewedIssues' in assessment:
        validate(data, assessment)
        unresolved = {item['id']: item['reason'] for item in assessment['reviewedIssues']
                      if item['status'] == 'unresolved'}
        previous = [item['issue'] for item in data.get('reviewObligations', [])
                    if item['id'] in unresolved]
    else:
        unresolved = {}
        previous = [item['issue'] for item in data.get('reviewObligations', [])]
    pending = obligations([*previous, *assessment['issues']])
    for item in pending:
        if item['id'] in unresolved:
            # Carry the native reviewer's current explanation as well as the
            # original finding. A partially fixed issue can now be narrower.
            item['lastReviewReason'] = unresolved[item['id']]
    return {**data, 'reviewFeedbackRecipe': RECIPE,
            'reviewObligations': pending}


def validate(data, assessment):
    expected = {item['id']: item['issue'] for item in data.get('reviewObligations', [])}
    if not expected:
        return
    reviewed = assessment.get('reviewedIssues', [])
    if (len(reviewed) != len(expected) or {item['id'] for item in reviewed} != set(expected)
            or any(not item['reason'].strip() for item in reviewed)):
        raise ValueError('semantic_review_obligations_incomplete')
    for item in reviewed:
        # The durable ID determines which finding survives. Requiring its full
        # text to be copied into issues needlessly repeats an already rejected
        # review when a sentence is omitted or the remaining defect is narrowed.
        if item['status'] == 'unresolved' and assessment['accepted']:
            raise ValueError('semantic_review_obligations_unresolved')


def prompt(data):
    import json
    pending = data.get('reviewObligations', [])
    if not pending:
        return ''
    return ('\nUNRESOLVED NATIVE REVIEW FINDINGS:\n' + json.dumps(pending, ensure_ascii=False)
            + '\nThese are findings from earlier independent reviews, not source facts. '
              'Evaluate them against the original evidence and THIS target scope. '
              'Correct every applicable finding, including attribution of named subjects. '
              'Subdivision does not erase a finding. A context-cited entity can still own '
              'attributes stated in the target excerpt. Do not treat such attribution as '
              'out of scope merely because the entity heading is on a context page. '
              'Ignore a finding only if the source disproves it or it is wholly outside '
              'this excerpt/visual region and belongs to sibling work.\n')


REVIEW_RULES = '''
Return reviewedIssues with exactly one entry for EVERY supplied finding id:
- resolved: the current candidate correctly addresses the applicable finding;
- not_applicable: the issue is wholly outside this child's scope, or the source
  disproves it. Explain the boundary or contrary evidence precisely;
- unresolved: the applicable defect remains. Set accepted=false and describe the
  remaining defect precisely in issues, along with any newly discovered issues.
  The pipeline retains the original finding by its id and your current reason;
  you do not need to reproduce its old wording verbatim.
Give a specific source/candidate-based reason for each disposition. accepted=true
requires every applicable finding to be resolved. Do not accept a recurring defect
just because it now occurs in a smaller excerpt or a different model's candidate.
'''

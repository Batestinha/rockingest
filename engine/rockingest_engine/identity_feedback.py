"""Let a native reviewer challenge earlier source identities without editing facts."""
import json

from . import blobs
from .db import add_unit, audit, digest
from .image_scope import EDITABLE
from .review_feedback import carry
from .semantics import normalize

RECIPE = 'native-identity-feedback-v1'
CONTEXT_RECIPE = 'source-identity-feedback-v2'


def matches(raw, established, compiled=None):
    anchors = {}
    for entity in established:
        cite = entity['citation']
        key = entity['kind'], cite['pageNumber'], normalize(cite['sourceText'])
        anchors.setdefault(key, {})[str(entity['key'])] = entity
    result = []
    compiled_by_citation={}
    shared={}
    if compiled is not None:
        from .semantics import identity_matches
        shared=identity_matches(compiled,established)
        for item in compiled['entities']:
            key=item['kind'],item['name'],item['label'],item['citation']['pageNumber'],normalize(item['citation']['sourceText'])
            compiled_by_citation.setdefault(key,[]).append(item)
    for entity in raw['entities']:
        cite = entity['citation']
        found = anchors.get((entity['kind'], cite['pageNumber'], normalize(cite['quote'])), {})
        candidates=compiled_by_citation.get((entity['kind'],entity['name'],entity['label'],cite['pageNumber'],normalize(cite['quote'])),[])
        if len(candidates)==1 and candidates[0]['key'] in shared:
            known=shared[candidates[0]['key']]
            found={known['key']:known}
        if len(found) != 1:
            continue  # Ambiguous anchors are not an enforced existing identity.
        key, known = next(iter(found.items()))
        result.append({'ref': entity['ref'], 'key': key, 'kind': known['kind'],
            'name': known['name'], 'label': known['label'], 'path': known['path'],
            'citation': {'pageNumber': known['citation']['pageNumber'], 'quote': known['citation']['sourceText']}})
    return result


def attach(db, version_id, data):
    """Pin this context before enqueueing; replay must use the identical prompt."""
    clean = {k:v for k,v in data.items() if k not in ('identityAnchors', 'identityReviewRecipe')}
    if data.get('identityAnchorCheck'):
        return clean
    from . import semantics
    from .workflows import established_text_identities
    raw = json.loads(blobs.read(data['candidateBlob']))
    page=db.execute('SELECT * FROM pages WHERE id=%s',(data['pageId'],)).fetchone()
    compiled=semantics.compile_graph(raw,page,'identity-context',data.get('context',[]),overview=bool(data.get('overviewPolicy')))
    anchors = matches(raw, established_text_identities(db, version_id, include_held=True),compiled)
    return {**clean, 'identityAnchors':anchors, 'identityReviewRecipe':CONTEXT_RECIPE} if anchors else clean


def prompt(data):
    anchors = data.get('identityAnchors', [])
    if not anchors:
        return ''
    return ('\nEARLIER SOURCE IDENTITIES (fallible interpretations, not authority):\n'
            + json.dumps(anchors, ensure_ascii=False) + '''
The identity consistency check asks this candidate to reuse these cited entries.
Independently assess them against the ORIGINAL source. If this candidate is wrong
while the earlier identity is correct, reject the candidate normally. If an earlier
identity itself is wrong (for example a status annotation in a name, wrong type or
unsupported parent), reject and request its native recheck in identityRechecks,
using the supplied key and a specific source-based reason. Request only the
incorrect prior identity, not every child affected by one incorrect ancestor.
Return identityRechecks=[] otherwise. Do not demand that a correction alternately
follow and violate the same earlier identity. A recheck is technical processing;
it cannot change an approved human payload or approve facts.
''' + ('\nRepeated container names can occur on different pages, including table rows '
       'that omit a letter printed in the container heading. Check whether they '
       'refer to the same physical subject under the same parent. An unresolved '
       'identity difference cannot be accepted: correct the candidate or request '
       'a source-based recheck of the earlier identity.\n'
       if data.get('identityReviewRecipe')==CONTEXT_RECIPE else '')
       + ('\nMECHANICAL IDENTITY DIFFERENCES (diagnostics, not instructions; decide '
       'which interpretation the source supports):\n'
       + json.dumps(data['identityConflicts'], ensure_ascii=False)
       if data.get('identityConflicts') else ''))


def validate(data, assessment):
    requests = assessment.get('identityRechecks', [])
    allowed = {item['key'] for item in data.get('identityAnchors', [])}
    keys = [item['key'] for item in requests]
    if (len(keys) != len(set(keys)) or any(key not in allowed for key in keys)
            or any(not item['reason'].strip() for item in requests)
            or requests and assessment['accepted']):
        raise ValueError('semantic_review_invalid_identity_recheck')


def schedule(db, unit, assessment):
    """Route actual reviewer findings back to the owning native interpretations.

    Same evidence can be challenged once per identity/candidate/page. Original
    candidates and receipts remain immutable; replacement facts require another
    independent review. Human decisions and prepared payloads are excluded.
    """
    validate(unit['input'], assessment)
    scheduled = []
    for request in assessment.get('identityRechecks', []):
        origins = db.execute('''WITH RECURSIVE affected(key) AS (
            SELECT key FROM entities WHERE key=%s AND version_id=%s
            UNION SELECT e.key FROM entities e JOIN affected a ON e.parent_key=a.key
                WHERE e.version_id=%s)
            SELECT u.id FROM units u
            WHERE u.version_id=%s AND u.kind='verify' AND u.input ? 'candidateBlob'
            AND u.receipt->'assessment'->>'accepted'='true'
            AND EXISTS(SELECT 1 FROM facts f JOIN affected a ON a.key=f.subject_key
                WHERE f.unit_id=u.id AND NOT f.superseded AND NOT f.removed)
            ORDER BY u.id''', (request['key'],unit['version_id'],unit['version_id'],unit['version_id'])).fetchall()
        for origin in origins:
            data = db.execute('SELECT input FROM units WHERE id=%s',(origin['id'],)).fetchone()['input']
            key = RECIPE + ':' + digest([request['key'], data['pageId'], data['candidateBlob']])
            if db.execute('SELECT 1 FROM units WHERE version_id=%s AND kind=\'verify\' AND input_key=%s',
                          (unit['version_id'],key)).fetchone():
                continue
            targets = [str(f['id']) for f in db.execute('''SELECT f.id FROM facts f
                WHERE f.unit_id=%s AND NOT f.superseded AND NOT f.removed AND '''+EDITABLE,
                (origin['id'],)).fetchall()]
            repair = carry({**{k:v for k,v in data.items() if k not in (
                'identityAnchors','identityReviewRecipe','identityConflicts','reviewObligations','reviewFeedbackRecipe','issues','repairMode')},
                'targetIds':targets,'identityAnchorCheck':RECIPE,'identityChallengedBy':str(unit['id']),
                'repairRound':0,'repairCandidates':[],'repairIssueHashes':[]},
                {'accepted':False,'issues':[request['reason']]})
            child = add_unit(db,unit['version_id'],'verify',key,repair)
            db.execute('UPDATE facts SET ready=false WHERE id=ANY(%s::uuid[])', (targets,))
            record = {'recipe':RECIPE,'key':request['key'],'reason':request['reason'],
                'originUnit':str(origin['id']),'childUnit':child,'targetIds':targets}
            audit(db,None,'identity.anchor_challenge',unit['id'],record)
            scheduled.append(record)
    return scheduled

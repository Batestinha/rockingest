"""One-field proposals and independent reviews over immutable source readings.

The model accounts for every reading; Python only validates scope, preserves
provenance, and projects accepted claims. No value equality rule resolves a fact.
"""
import copy
import json

import jsonschema
from psycopg.types.json import Jsonb

from . import blobs, knowledge as k, interpretation_evidence as evidence
from .db import add_unit, audit, canonical, digest, stable_id
from .semantics import normalize, obj, STRING

PROTOCOL = 'native-field-reconciliation-v1'
# A comparison re-runs after its inputs changed at most this many times.
MAX_GENERATIONS = 2
# A subject's field gets at most this many comparisons across all its input sets.
# Each new input set restarts MAX_GENERATIONS, so this is what bounds the field.
MAX_SUBJECT_COMPARISONS = 20
OUTCOMES = ['equivalent','qualified','corrected','conflict','identity_review','evidence_required']
READING = obj({'id':STRING, 'disposition':{'type':'string','enum':[
    'retained','replaced','unsupported','identity_review','needs_evidence']},
    'claimIds':k.STRINGS, 'reason':STRING})
PROPOSAL = obj({'inputDigest':STRING, 'outcome':{'type':'string','enum':OUTCOMES},
    'readings':{'type':'array','items':READING}, 'claims':{'type':'array','items':k.CLAIM},
    'contextRequests':k.STRINGS, 'reason':STRING})
# Retained claims allow fields introduced after their creation to be absent.
# Native strict output requires every property, including nullable properties.
PROPOSAL_OUTPUT=copy.deepcopy(PROPOSAL)
PROPOSAL_OUTPUT['properties']['claims']['items']=copy.deepcopy(k.GRAPH_OUTPUT_SCHEMA['properties']['claims']['items'])
REVIEW = obj({'inputDigest':STRING,'proposalDigest':STRING,'checks':{'type':'array','items':k.CHECK}})


def is_packet(packet):
    return packet.get('reconciliation',{}).get('protocol') == PROTOCOL


def reading(db,item,cache):
    from .interpretation_publish import projected_identities, protected_sql
    key=(str(item['interpretation_id']),str(item['publication_revision_id']))
    if key not in cache:
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(key[0],)).fetchone()
        packet=json.loads(blobs.read(row['evidence_blob']))
        revision=db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s',(key[1],)).fetchone()
        graph=json.loads(blobs.read(revision['graph_blob']))
        cache[key]=(row,packet,graph,projected_identities(row,graph,packet))
    row,packet,graph,projections=cache[key]
    claim=next((c for c in graph['claims'] if 'claim:'+c['id']==item['target']),None)
    if not claim: raise ValueError('reconciliation_claim_provenance_missing')
    entities={e['id']:e for e in graph['entities']}; selected={}
    def collect(ref):
        if not ref or ref in selected:return
        entity=copy.deepcopy(entities[ref]);selected[ref]=entity
        entity['existingKey']=projections[ref]['key']
        entity['definitionEvidence']=k.definition_evidence(entity,packet)
        collect(entity['parentId'])
    collect(claim['subjectId']);collect(claim.get('targetId'))
    features={f['id']:f for f in graph['features']}; kept={}
    def feature(ref):
        if not ref or ref in kept:return
        kept[ref]=copy.deepcopy(features[ref])
        for related in kept[ref]['relatedFeatures']:feature(related)
        for subject in kept[ref]['subjectIds']:collect(subject)
    feature(claim.get('featureId'))
    identity_claims={};visited=set()
    while pending:=set(selected)-visited:
        for ref in sorted(pending):
            visited.add(ref);entity=selected[ref]
            for item_feature in k.anonymous_identity_features(entity,graph,packet):feature(item_feature['id'])
            for support in k.anonymous_identity_claims(entity,graph,packet):
                identity_claims[support['id']]=copy.deepcopy(support)
                collect(support.get('targetId'));feature(support.get('featureId'))
    refs=set(claim['evidence'])
    for entity in selected.values():refs.update(entity['evidence']);refs.update(k.definition_evidence(entity,packet))
    for item_feature in kept.values():refs.add(item_feature['anchorId'])
    for support in identity_claims.values():refs.update(support['evidence'])
    anchors={a['id']:a for a in packet['anchors']}
    protected=bool(db.execute(f'SELECT ({protected_sql()}) AS protected FROM facts f WHERE id=%s',
                             (item['id'],)).fetchone()['protected'])
    content={'sourceKey':row['source_key'],'subjectKey':item['subject_key'],'field':item['field'],
             'claim':claim,'entities':list(selected.values()),'features':list(kept.values()),
             'anchors':[anchors[ref] for ref in sorted(refs)],'protected':protected}
    if identity_claims:content['identityClaims']=list(identity_claims.values())
    identity=digest(content)
    snapshot={'factId':str(item['id']),'factSha256':item['fact_sha256'],
              'dependencySha256':item['dependency_sha256'],'interpretationId':str(row['id']),
              'revisionId':str(item['publication_revision_id']),'target':item['target'],
              'readingId':identity,'protected':protected,'evidenceBlob':row['evidence_blob']}
    return {'id':identity,'value':item['value'],**content},snapshot,packet


def stated_value(value):
    """What a reading states, leaving out the model's explanation of it.

    Publication stores a qualified value with the model's own prose. Two readings
    of the same printed value are worded differently, so comparing the prose asked
    a model to compare them (Cabo 2026-11-02: 94 of 324 compared pairs). Both
    readings stay live; this only decides whether they need a comparison.
    """
    if isinstance(value,dict) and value.get('type')=='source_alternatives':
        return ('source_alternatives',normalize(str(value.get('value'))).casefold(),
                tuple(sorted(normalize(str(item.get('value'))).casefold() for item in value.get('alternatives') or [])))
    return normalize(str(value)).casefold()


def signature(readings):
    return digest(sorted({r['id'] for r in readings}))


def coverage_key(db,saved,subject,field,cache):
    """What a comparison decided about one reading: its source, value, qualifiers and evidence.

    A reading's ID also hashes claim and entity IDs, which change whenever its
    source is revised. Those revisions say nothing new about this field, so they
    must not ask for another comparison. Returns None when the provenance cannot
    be read, which leaves the reading to be compared.
    """
    def load(kind,key,read):
        if (kind,key) not in cache:cache[(kind,key)]=read()
        return cache[(kind,key)]
    fact=db.execute('SELECT value FROM facts WHERE id=%s',(saved['factId'],)).fetchone()
    source=load('source',saved['interpretationId'],lambda:db.execute(
        'SELECT source_key FROM interpretation_units WHERE id=%s',(saved['interpretationId'],)).fetchone())
    graph=load('graph',saved['revisionId'],lambda:(lambda revision:json.loads(blobs.read(revision['graph_blob'])) if revision else None)(
        db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s',(saved['revisionId'],)).fetchone()))
    if not fact or not source or not graph:return None
    claim=next((c for c in graph['claims'] if 'claim:'+c['id']==saved['target']),None)
    anchors=load('anchors',saved['evidenceBlob'],lambda:{a['id']:a for a in json.loads(blobs.read(saved['evidenceBlob']))['anchors']})
    if not claim or any(ref not in anchors for ref in claim['evidence']):return None
    return digest({'sourceKey':source['source_key'],'subjectKey':subject,'field':field,'value':fact['value'],
                   'uncertain':claim['uncertain'],'alternatives':claim['alternatives'],'note':claim['note'],
                   'evidence':sorted(digest(anchors[ref]) for ref in claim['evidence'])})


def lineage(db,comparison_id,subject,field,cache):
    """Every reading a comparison has accounted for, through the earlier comparisons it read."""
    keys=set();ancestors=set();seen={comparison_id};queue=[comparison_id]
    while queue:
        row=db.execute('SELECT input_snapshot FROM interpretation_reconciliations WHERE interpretation_id=%s',
                       (queue.pop(),)).fetchone()
        for saved in row['input_snapshot'] if row else []:
            key=coverage_key(db,saved,subject,field,cache)
            if key:keys.add(key)
            earlier=saved['interpretationId']
            if earlier in seen:continue
            seen.add(earlier)
            if db.execute('SELECT 1 FROM interpretation_reconciliations WHERE interpretation_id=%s',(earlier,)).fetchone():
                ancestors.add(earlier);queue.append(earlier)
    return keys,ancestors


def uncompared(db,subject,field,items,cache):
    """Split live readings by whether a resolved comparison has already decided them.

    Republishing a source restores every reading it published, including ones
    a comparison already replaced. Feeding those back with that comparison's own
    output made a new input set each time, and the model re-decided unchanged
    values (Cabo 2026-11-02: one date compared 16 times, always equivalent).

    Returns the readings that still need comparing, the ones already decided, and
    the newest comparison still standing.
    """
    owners=[row for row in db.execute('''SELECT interpretation_id::text AS id,created_at FROM interpretation_reconciliations
        WHERE interpretation_id=ANY(%s::uuid[]) AND status='resolved' ORDER BY created_at DESC,interpretation_id''',
        (sorted({str(item['interpretation_id']) for item in items}),)).fetchall()]
    if not owners:return items,[],None
    keys=set();ancestors=set()
    for owner in owners:
        if owner['id'] in ancestors:continue
        found,earlier=lineage(db,owner['id'],subject,field,cache)
        keys|=found;ancestors|=earlier
    standing={owner['id'] for owner in owners}-ancestors
    remaining=[];decided=[]
    for item in items:
        identifier=str(item['interpretation_id'])
        if identifier in standing:remaining.append(item);continue
        known=identifier in ancestors or coverage_key(db,{'factId':str(item['id']),'interpretationId':identifier,
            'revisionId':str(item['publication_revision_id']),'target':item['target'],
            'evidenceBlob':evidence_blob(db,identifier,cache)},subject,field,cache) in keys
        (decided if known else remaining).append(item)
    return remaining,decided,owners[0]['id']


def evidence_blob(db,identifier,cache):
    if ('blob',identifier) not in cache:
        cache[('blob',identifier)]=db.execute('SELECT evidence_blob FROM interpretation_units WHERE id=%s',
                                              (identifier,)).fetchone()['evidence_blob']
    return cache[('blob',identifier)]


def packet_for(db,version_id,subject,field,records):
    """Read-only builder also used to freeze actual reconciliation bench inputs."""
    readings=sorted({r[0]['id']:r[0] for r in records}.values(),key=lambda r:r['id'])
    sha=signature(readings);targets={};contexts={};subjects={};features={};identity_claims={};renamed=[]
    for index,record in enumerate(readings):
        prefix=f'r{index}:';record=copy.deepcopy(record)
        for entity in record['entities']:
            entity['id']=prefix+entity['id']
            if entity['parentId']:entity['parentId']=prefix+entity['parentId']
            subjects[entity['id']]=entity
        for feature in record['features']:
            feature['id']=prefix+feature['id']
            feature['subjectIds']=[prefix+ref for ref in feature['subjectIds']]
            feature['relatedFeatures']=[prefix+ref for ref in feature['relatedFeatures']]
            features[feature['id']]=feature
        for support in record.get('identityClaims',[]):
            support['id']='identity-context:'+prefix+support['id'];support['subjectId']=prefix+support['subjectId']
            if support.get('targetId'):support['targetId']=prefix+support['targetId']
            if support.get('featureId'):support['featureId']=prefix+support['featureId']
            identity_claims[support['id']]=support
        claim=record['claim'];claim['id']=prefix+claim['id'];claim['subjectId']=prefix+claim['subjectId']
        if claim.get('targetId'):claim['targetId']=prefix+claim['targetId']
        if claim.get('featureId'):claim['featureId']=prefix+claim['featureId']
        for anchor in record.pop('anchors'):targets[anchor['id']]=anchor
        record.pop('entities');record.pop('features');renamed.append(record)
    for _,_,original in records:
        contexts.update({a['id']:a for a in original['anchors'] if a['id'] not in targets})
    packet=evidence.bundle('reconcile:'+sha,list(targets.values()),[],title='Compare source readings',path=[],
                           role='source_reconciliation',language='original',order=0)
    from .interpretation import compact_identity,IDENTITY_CITATION_POLICY
    keys=sorted({e['existingKey'] for e in subjects.values()})
    packet['identities']=[compact_identity(e) for e in db.execute('''SELECT key,kind,name,
        source_label AS label,parent_key,citation FROM entities WHERE version_id=%s AND key=ANY(%s)''',
        (version_id,keys)).fetchall()]
    packet['identityCitationPolicy']=IDENTITY_CITATION_POLICY
    for name,key in (('sourceIdentities','sourceSubjectId'),('sourceObservations','observationId')):
        packet[name]=list({item[key]:item for _,_,source in records for item in source.get(name,[])}.values())
    packet['reconciliation']={'protocol':PROTOCOL,'inputDigest':sha,'subjectKey':subject,'field':field,
        'readings':renamed,'subjects':list(subjects.values()),'features':list(features.values()),
        'availableContext':[{'id':a['id'],'kind':a['kind'],'pageId':a['pageId']} for a in contexts.values()],
        'contextSources':sorted({snapshot['evidenceBlob'] for _,snapshot,_ in records})}
    if identity_claims:packet['reconciliation']['identityClaims']=list(identity_claims.values())
    return packet


def prepare(db,version_id):
    from .interpretation_reconcile import candidates
    from .interpretation_publish import protected_sql
    db.execute('SELECT id FROM versions WHERE id=%s FOR UPDATE',(version_id,))
    created=False;cache={};coverage={}
    for subject,field,items in candidates(db,version_id):
        items,decided,standing=uncompared(db,subject,field,items,coverage)
        if decided:
            # The standing comparison already accounts for these. Withdraw them again
            # without another model call; protected facts are never touched.
            withdrawn=db.execute(f'''UPDATE facts f SET superseded=true,ready=false WHERE id=ANY(%s::uuid[])
                AND NOT f.superseded AND NOT ({protected_sql()}) RETURNING id''',
                ([str(item['id']) for item in decided],)).fetchall()
            if withdrawn:
                audit(db,None,'interpretation.reconciliation_reused',standing,
                      {'subjectKey':subject,'field':field,'withdrawnReadings':len(withdrawn),
                       'modelCallsMade':0,'humanApprovalCreated':False})
        if len({stated_value(item['value']) for item in items})<2:continue
        if standing and {str(item['interpretation_id']) for item in items}=={standing}:continue
        records=[reading(db,item,cache) for item in items]
        readings=list({r[0]['id']:r[0] for r in records}.values());readings.sort(key=lambda r:r['id'])
        sha=signature(readings)
        prior=db.execute('''SELECT * FROM interpretation_reconciliations WHERE version_id=%s
            AND protocol=%s AND (input_sha256=%s OR output_sha256=%s)''',
            (version_id,PROTOCOL,sha,sha)).fetchone()
        if prior and prior['status']!='superseded':
            # Equivalent republished IDs reuse the checked disposition, not another model call.
            if prior['status']!='resolved' or prior['input_sha256']!=sha:continue
            outputs=db.execute('''SELECT id FROM facts WHERE id=ANY(%s::uuid[])
                AND ready AND NOT superseded AND NOT removed''',(prior['output_fact_ids'],)).fetchall()
            if outputs:
                db.execute(f'''UPDATE facts f SET superseded=true,ready=false
                    WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})''',([str(i['id']) for i in items],))
                continue
            # The resolution's outputs were withdrawn while its inputs returned:
            # compare the current readings again rather than wait for a person.
            db.execute("UPDATE interpretation_reconciliations SET status='superseded' WHERE interpretation_id=%s",
                       (prior['interpretation_id'],))
            audit(db,None,'interpretation.reconciliation_output_unavailable',prior['interpretation_id'],
                  {'generation':prior['generation'],'recompare':prior['generation']<MAX_GENERATIONS})
            prior={**prior,'status':'superseded'}
        if prior and prior['generation']>=MAX_GENERATIONS:
            # Inputs keep changing under this comparison. Stop re-running it;
            # the source readings stay in review as they are.
            db.execute("UPDATE interpretation_reconciliations SET status='unresolved' WHERE interpretation_id=%s",
                       (prior['interpretation_id'],))
            db.execute("""UPDATE interpretation_units SET state='complete',completed_at=now(),technical_blocker=NULL,
                blocked_at=NULL WHERE id=%s""",(prior['interpretation_id'],))
            db.execute("UPDATE interpretation_units SET settled_reason='reconciliation_inputs_unstable' WHERE id=%s",
                       (prior['interpretation_id'],))
            audit(db,None,'interpretation.reconciliation_unresolved',prior['interpretation_id'],
                  {'reason':'reconciliation_inputs_unstable','generation':prior['generation'],
                   'acceptedCoverage':False,'humanInputRequired':False})
            continue
        packet=packet_for(db,version_id,subject,field,records)
        source_key='reconcile:'+sha;identifier=stable_id(version_id,PROTOCOL,sha)
        spent=db.execute('''SELECT count(*) AS n FROM interpretation_reconciliations WHERE version_id=%s AND protocol=%s
            AND subject_key=%s AND field=%s AND interpretation_id<>%s''',
            (version_id,PROTOCOL,subject,field,identifier)).fetchone()['n']>=MAX_SUBJECT_COMPARISONS
        page_ids=evidence.placements(db,version_id,packet['anchors'])
        db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
            SELECT %s,%s,%s,%s,%s,coalesce(max(ordinal),0)+1 FROM interpretation_units WHERE version_id=%s
            ON CONFLICT(id) DO UPDATE SET evidence_blob=excluded.evidence_blob,page_ids=excluded.page_ids,
                state='pending',revision_id=NULL,completed_at=NULL,technical_blocker=NULL,blocked_at=NULL''',
            (identifier,version_id,source_key,blobs.put(canonical(packet)),Jsonb(page_ids),version_id))
        for anchor in packet['anchors']:
            db.execute('INSERT INTO evidence_anchors VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                (anchor['id'],identifier,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
        ids=sorted(str(i['id']) for i in items)
        db.execute('''INSERT INTO interpretation_reconciliations(interpretation_id,version_id,subject_key,field,
            input_sha256,input_fact_ids,protocol,input_snapshot) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(interpretation_id) DO UPDATE SET input_fact_ids=excluded.input_fact_ids,
                input_snapshot=excluded.input_snapshot,status='pending',active_proposal_id=NULL,
                generation=interpretation_reconciliations.generation+1''',
            (identifier,version_id,subject,field,sha,Jsonb(ids),PROTOCOL,Jsonb([r[1] for r in records])))
        if spent:
            # Recorded so this input set is not considered again. No work is queued,
            # and the readings stay in review as they are.
            db.execute("UPDATE interpretation_reconciliations SET status='unresolved' WHERE interpretation_id=%s",(identifier,))
            db.execute("""UPDATE interpretation_units SET state='complete',completed_at=now(),technical_blocker=NULL,
                blocked_at=NULL WHERE id=%s""",(identifier,))
            db.execute("UPDATE interpretation_units SET settled_reason='reconciliation_subject_exhausted' WHERE id=%s",(identifier,))
            audit(db,None,'interpretation.reconciliation_unresolved',identifier,
                  {'reason':'reconciliation_subject_exhausted','limit':MAX_SUBJECT_COMPARISONS,
                   'acceptedCoverage':False,'humanInputRequired':False})
            continue
        db.execute(f'UPDATE facts f SET ready=false WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})',(ids,))
        created=True
    return created


def queue(db,row,kind,packet,**extra):
    comparison=db.execute('SELECT generation,active_proposal_id FROM interpretation_reconciliations WHERE interpretation_id=%s',
                          (row['id'],)).fetchone()
    data={'recipe':k.RECIPE,'reconciliationProtocol':PROTOCOL,'interpretationId':str(row['id']),
          'rootId':str(row['id']),'evidenceBlob':blobs.put(canonical(packet)),
          'revisionId':str(row['revision_id']) if row.get('revision_id') else None,'lane':'recovery',
          'generation':comparison['generation'],
          'proposalId':str(comparison['active_proposal_id']) if comparison['active_proposal_id'] else None,**extra}
    identifier=add_unit(db,row['version_id'],kind,PROTOCOL+':'+digest(data),data)
    state='verifying' if kind=='review_interpretation' else 'repairing' if kind!='understand' else 'interpreting'
    db.execute('''UPDATE interpretation_units SET state=%s,activated_at=coalesce(activated_at,now()),
        completed_at=NULL,technical_blocker=NULL,blocked_at=NULL WHERE id=%s''',(state,row['id']))
    return identifier


class GraphInvalid(ValueError):
    """A well-formed proposal whose content fails structural validation."""
    def __init__(self,issues):
        super().__init__('reconciliation_graph_invalid');self.issues=issues


# What a model must change when its answer breaks a decision rule. These reach
# the model as repair findings, so each one says what a correct answer looks like.
RULE_REASONS={
    'reconciliation_input_mismatch':'Copy inputDigest exactly from the input.',
    'reconciliation_readings_incomplete':'Provide exactly one disposition for every reading ID.',
    'reconciliation_duplicate_claim':'Give every output claim a distinct ID.',
    'reconciliation_dependent_work_has_claims':'identity_review and evidence_required return no claims.',
    'reconciliation_empty_resolution':'This outcome needs at least one output claim. '
        'Use identity_review if identities need correction, or evidence_required if original context is missing.',
    'reconciliation_conflict_not_explicit':'A conflict outcome marks every output claim uncertain with its supported alternatives. '
        'If the sources do not disagree, use the outcome that fits instead.',
    'reconciliation_disposition_invalid':'Every disposition needs a source-grounded reason and may name only output claim IDs.',
    'reconciliation_disposition_missing_claim':'A retained or replaced reading must name its output claim IDs.',
    'reconciliation_field_scope_escape':'Output claims may only state the indicated field, with targetId null.',
    'reconciliation_unknown_subject':'Use only the supplied subject IDs.',
    'reconciliation_unknown_feature':'Use only the supplied feature IDs.',
    'reconciliation_subject_scope_escape':'Output claims must be about the indicated subject.',
    'reconciliation_identity_context_conflict':'The supplied identities disagree. Use identity_review if they need correction.',
    'reconciliation_identity_context_mutation':'Give output claims new IDs. The supplied identity claims are read-only context.',
    'reconciliation_unknown_context':'Request only IDs listed in availableContext.',
    'reconciliation_context_request_invalid':'Use contextRequests with evidence_required, and only with that outcome.',
}


def scoped_review(value,targets):
    """Keep the checks a review was asked for; return them with what was ignored.

    One surplus acceptance must not discard an otherwise complete review: a
    format repair preserves contents, so the same answer came back and the
    comparison settled unresolved (Cabo 2026-11-02, 3 of about 30 checks each).
    A surplus rejection or contradictory duplicate is a real disagreement and
    is never dropped.
    """
    requested=set(targets);kept={};ignored=[]
    for check in value['checks']:
        target=check['target']
        if target in kept:
            if kept[target]['status']!=check['status']:raise ValueError('reconciliation_review_scope_escape')
            ignored.append(target)
        elif target in requested:kept[target]=check
        elif check['status']=='accepted':ignored.append(target)
        else:raise ValueError('reconciliation_review_scope_escape')
    return {**value,'checks':list(kept.values())},ignored


def checked_proposal_graph(value,packet):
    """Report a broken decision rule as a content defect the model can repair.

    A format repair must preserve contents, so it returns the same answer:
    65 of 66 such calls on Cabo were byte-identical, and each comparison then
    settled unresolved without the model ever hearing which rule it broke
    (2026-11-02). Schema failures stay with format repair.
    """
    try:return proposal_graph(value,packet)
    except GraphInvalid:raise
    except ValueError as error:
        code=str(error)
        raise GraphInvalid([k.finding('decision','proposal',code,
            RULE_REASONS.get(code,'The proposal breaks a reconciliation rule.'),
            resolution='Correct the proposal from the original evidence.')]) from error


def validation_packet(graph,packet):
    """The targets a field closure answers for: only the anchors it cites.

    An equivalent resolution may cite one of two identical readings; the other
    target stays covered by its original interpretation. Marking it represented
    with no records blocked half of Cabo's comparisons, and revalidating a
    published closure against every target reopened it in a loop (2026-10-25).
    """
    cited={anchor for c in graph['claims'] for anchor in c['evidence']}|{
        f['anchorId'] for f in graph['features']}|{anchor for e in graph['entities'] for anchor in e.get('evidence',[])}
    return {**packet,'targets':[anchor for anchor in packet['targets'] if anchor in cited]}


def proposal_graph(value,packet):
    context=packet['reconciliation'];jsonschema.validate(value,PROPOSAL)
    if value['inputDigest']!=context['inputDigest']:raise ValueError('reconciliation_input_mismatch')
    wanted={r['id'] for r in context['readings']};given=[r['id'] for r in value['readings']]
    if set(given)!=wanted or len(given)!=len(wanted):raise ValueError('reconciliation_readings_incomplete')
    claims=value['claims'];ids=[c['id'] for c in claims]
    if len(set(ids))!=len(ids):raise ValueError('reconciliation_duplicate_claim')
    if set(ids)&{c['id'] for c in context.get('identityClaims',[])}:
        raise ValueError('reconciliation_identity_context_mutation')
    if value['outcome'] in ('identity_review','evidence_required'):
        if claims:raise ValueError('reconciliation_dependent_work_has_claims')
    elif not claims:raise ValueError('reconciliation_empty_resolution')
    if value['outcome']=='conflict' and not all(c['uncertain'] for c in claims):
        raise ValueError('reconciliation_conflict_not_explicit')
    for item in value['readings']:
        if not item['reason'].strip() or not set(item['claimIds'])<=set(ids):
            raise ValueError('reconciliation_disposition_invalid')
        if item['disposition'] in ('retained','replaced') and not item['claimIds']:
            raise ValueError('reconciliation_disposition_missing_claim')
    for claim in claims:
        if claim['field']!=context['field'] or claim['targetId'] is not None:
            raise ValueError('reconciliation_field_scope_escape')
    subjects={e['id']:e for e in context['subjects']};features={f['id']:f for f in context['features']}
    chosen={};kept={}
    def entity(ref):
        if not ref or ref in chosen:return
        if ref not in subjects:raise ValueError('reconciliation_unknown_subject')
        chosen[ref]=copy.deepcopy(subjects[ref]);entity(chosen[ref]['parentId'])
    def feature(ref):
        if not ref or ref in kept:return
        if ref not in features:raise ValueError('reconciliation_unknown_feature')
        kept[ref]=copy.deepcopy(features[ref])
        for subject in kept[ref]['subjectIds']:entity(subject)
        for related in kept[ref]['relatedFeatures']:feature(related)
    for claim in claims:
        entity(claim['subjectId']);feature(claim['featureId'])
        if chosen[claim['subjectId']]['existingKey']!=context['subjectKey']:
            raise ValueError('reconciliation_subject_scope_escape')
    # Identity geometry stays evidence, never an extra published field.
    for item in context['features']:
        if any(ref in chosen and not chosen[ref]['name'] and not chosen[ref]['label'] for ref in item['subjectIds']):feature(item['id'])
    identity_claims={};visited=set()
    while pending:=set(chosen)-visited:
        for ref in sorted(pending):
            visited.add(ref)
            for support in context.get('identityClaims',[]):
                if support['subjectId']!=ref:continue
                identity_claims[support['id']]=copy.deepcopy(support)
                entity(support.get('targetId'));feature(support.get('featureId'))
    # Readings have separate local IDs for the same already projected identity.
    # Joining those references is bookkeeping, not a new identity decision. Keep
    # every original citation and the immutable reading payloads for review.
    representatives={};aliases={}
    for ref,item in sorted(chosen.items()):
        key=item.get('existingKey') or ref
        aliases[ref]=representatives.setdefault(key,ref)
    identities={};known={item['key']:item for item in packet.get('identities',[])}
    for ref,item in sorted(chosen.items()):
        identifier=aliases[ref];parent=aliases.get(item['parentId'],item['parentId'])
        if identifier not in identities:
            identities[identifier]={**item,'id':identifier,'parentId':parent}
        current=identities[identifier]
        if current['kind']!=item['kind']:
            # Source pages may type the same published ancestor differently
            # (sector vs area). Like parents below, use the published binding;
            # the readings keep both. 2026-10-25 this blocked comparisons of a
            # climb's opened_at after two format retries that could not help.
            kind=known.get(item['existingKey'],{}).get('kind')
            if not item.get('existingKey') or not kind:
                raise ValueError('reconciliation_identity_context_conflict')
            current['kind']=kind
        if current['parentId']!=parent:
            # Older source graphs may place the same known ancestor differently.
            # Use the existing display binding for this read-only field closure;
            # all competing parents remain in the readings. This path publishes
            # no identity or parent facts and cannot change that binding.
            current['parentId']=representatives.get(known.get(item['existingKey'],{}).get('parent_key'))
        for key in ('evidence','definitionEvidence'):
            current[key]=sorted(set(current.get(key,[]))|set(item.get(key,[])))
    projected=copy.deepcopy(claims)
    for claim in projected:claim['subjectId']=aliases[claim['subjectId']]
    for support in identity_claims.values():
        support['subjectId']=aliases[support['subjectId']]
        if support.get('targetId'):support['targetId']=aliases[support['targetId']]
        projected.append(support)
    for item in kept.values():item['subjectIds']=sorted({aliases[ref] for ref in item['subjectIds']})
    graph={'entities':list(identities.values()),'claims':projected,'features':list(kept.values())}
    scope=validation_packet(graph,packet)
    graph['coverage']=[{'anchorId':anchor,'classification':'represented',
        'claimIds':[c['id'] for c in projected if anchor in c['evidence']],
        'featureIds':[f['id'] for f in kept.values() if f['anchorId']==anchor],
        'reason':'Coverage of the compared field; original interpretations retain whole-source coverage.'}
        for anchor in scope['targets']] if claims else []
    issues=k.validate(graph,scope) if claims else []
    if issues:raise GraphInvalid(issues)
    requested=set(value['contextRequests'])
    if not requested<=set(a['id'] for a in context['availableContext']):
        raise ValueError('reconciliation_unknown_context')
    if (value['outcome']=='evidence_required') != bool(requested):
        raise ValueError('reconciliation_context_request_invalid')
    return graph


def dependencies(value,graph,packet):
    result=k.dependencies(graph,packet) if graph['claims'] else {}
    context=packet['reconciliation'];claims={c['id']:c for c in value['claims']}
    bindings={r['id']:r for r in value['readings']}
    for reading in context['readings']:
        binding=bindings[reading['id']]
        result['reading:'+reading['id']]=digest({'reading':reading,'disposition':binding,
            'claims':[claims[c] for c in binding['claimIds']]})
    result['decision']=digest(value)
    return result

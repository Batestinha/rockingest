"""Retrieve original source paragraphs across articles without adding targets.

Lexical ranking is a retrieval aid, not an interpretation of entity types or
relationships. The native agents still decide what the cited source means.
"""
from collections import Counter
import math
import re
import unicodedata

from .knowledge import COLLECTIONS

RECIPE='cross-article-source-context-v1'
IDENTITY_SUPPORT_POLICY='original-identity-support-v1'
MAX_IDENTITY_IMAGES=4
FEATURE_CONTEXT_POLICY='original-feature-context-v1'
LEGEND_CONTEXT_POLICY='original-legend-context-v1'
LEGEND_MEANING_POLICY='original-symbol-meaning-v1'


def terms(text):
    folded=unicodedata.normalize('NFKD',text).casefold()
    folded=''.join(c for c in folded if not unicodedata.combining(c))
    return [word for word in re.findall(r'\w+',folded) if any(c.isalpha() for c in word)]


def legend_context(packet, pool, *, graph=None,maximum=36000):
    """Supply original legend sections before drawing or interpreting symbols.

    Heading words select bounded read-only context; they do not establish that
    a legend applies to a particular image. That remains the agent's judgment.
    """
    targets=set(packet['targets'])
    if not any(a['kind']=='image' and a['id'] in targets for a in packet['anchors']):
        return packet
    known={a['id'] for a in packet['anchors']}
    legends={a['id']:a for a in [*pool,*packet['anchors']] if a['kind']=='text'
        and {'legend','legends','legenda','legendas'}&set(terms(' '.join(a.get('headings',[]))))}
    protected=(targets|referenced(graph)|identity_references(graph,packet)
               |set(packet.get('legendSourceContext',[]))|(set(legends)&known))
    cost=sum(len(a.get('text','')) for a in packet['anchors'] if a['id'] in protected-targets)
    budget=max(0,min(maximum//4,maximum-cost))
    added=[]
    for key in sorted(legends,key=lambda key:(legends[key].get('sourceUrl',''),legends[key].get('blockOrdinal',0),key)):
        size=len(legends[key].get('text',''))
        if key not in known and size<=budget:
            added.append(legends[key]);known.add(key);budget-=size
    remaining=max(0,maximum-cost-sum(len(a.get('text','')) for a in added))
    retained=[]
    for a in packet['anchors']:
        size=len(a.get('text',''))
        if a['id'] in protected or a['kind']=='image':retained.append(a)
        elif size<=remaining:retained.append(a);remaining-=size
    present={a['id'] for a in [*retained,*added]}
    return {**packet,'anchors':[*retained,*added],
        'legendContextPolicy':LEGEND_CONTEXT_POLICY,
        'legendMeaningPolicy':LEGEND_MEANING_POLICY,
        'legendSourceContext':sorted(set(legends)&present),
        'legendContextDeferred':sorted(set(legends)-present)}


def referenced(graph):
    refs=set()
    for collection in COLLECTIONS:
        for item in (graph or {}).get(collection,[]):
            refs.update(item.get('evidence',[]));refs.update(item.get('definitionEvidence',[]))
            if item.get('anchorId'):refs.add(item['anchorId'])
            for alternative in item.get('alternatives',[]):refs.update(alternative['evidence'])
    return refs


def comparison_references(packet, obligations=None):
    """Exact originals named by version-scoped native comparison questions."""
    selected=None if obligations is None else set(obligations)
    groups={}
    for question in packet.get('identityComparisons',{}).get('questions',[]):
        target=question['target']
        if selected is not None and target not in selected:continue
        for candidate in question['candidates']:
            for ref in candidate.get('sourceAnchors',[candidate.get('anchorId')]):
                if ref:groups.setdefault(ref,set()).add(target)
    return groups


def identity_references(graph, packet):
    """Exact source passages needed to inspect the suggested identities."""
    if not graph or not graph.get('entities') or not packet.get('identities'):return set(comparison_references(packet))
    from .identity_checks import relevant
    candidates={}
    for entity in graph['entities']:
        candidates.update(relevant(graph,packet,'entity:'+entity['id']))
    return ({item.get('citation',{}).get('anchorId') for item in candidates.values()}-{None}) | set(comparison_references(packet))


def requested_references(findings=(), evidence_scope=None):
    """Read exact lookup IDs from native work, without interpreting its claims.

    A verifier can name a missing passage in its reason/resolution even though
    it cannot cite that absent passage or image in evidence. Resolve only those
    opaque IDs against this version's actual captured anchors below. A request
    supplies lookup intent, never source truth or permission to widen scope.
    """
    refs=set(evidence_scope or ())
    for finding in findings:
        refs.update(finding.get('evidence',[]))
        refs.update(re.findall(r'\b[ti][0-9a-f]{15}\b',
            finding.get('reason','')+' '+finding.get('resolution','')))
    return refs


def enrich(packet, pool, *, graph=None, maximum=36000,feature_context=False,requested=()):
    known={a['id']:a for a in packet['anchors']}
    candidates={a['id']:a for a in pool if a['kind']=='text'}
    candidates.update({key:a for key,a in known.items() if a['kind']=='text'})
    if not candidates:return packet
    targets=set(packet['targets'])
    identity_refs=identity_references(graph,packet)&candidates.keys()
    requested_refs=set(requested)&candidates.keys()
    protected=targets|referenced(graph)|identity_refs|requested_refs|set(packet.get('legendSourceContext',[]))
    if not feature_context:
        protected.update(ref for refs in packet.get('featureSourceContext',{}).values() for ref in refs if ref in known)
    query_anchors=[known[key] for key in targets if key in known]
    # A picture may have no readable alt text. Its existing article context
    # supplies search terms; no generated summary replaces that source text.
    if not any(a.get('text','').strip() for a in query_anchors):
        query_anchors=list(known.values())
    query=set(terms(' '.join(a.get('text','')+' '+' '.join(a.get('headings',[])) for a in query_anchors)))
    subject_terms=set(terms(' '.join(e['name']+' '+e['label'] for e in (graph or {}).get('entities',[]))))
    query.update(subject_terms)
    stable_terms=subject_terms|set(terms(' '.join(known[key].get('text','')+' '+' '.join(known[key].get('headings',[]))
                                                  for key in targets if key in known)))
    feature_terms={f['id']:set(terms(f.get('label','')+' '+f.get('meaning','')))-stable_terms
                   for f in (graph or {}).get('features',[])} if feature_context else {}
    query.update(word for words in feature_terms.values() for word in words)
    documents={key:Counter(terms(a.get('text','')+' '+' '.join(a.get('headings',[])))) for key,a in candidates.items()}
    frequency=Counter(term for words in documents.values() for term in words)
    count=max(1,len(documents));average=sum(sum(words.values()) for words in documents.values())/count or 1

    def score(key,query=query):
        words=documents[key];length=sum(words.values())
        return sum(math.log(1+(count-frequency[word]+.5)/(frequency[word]+.5))
            * words[word]*2.2/(words[word]+1.2*(.25+.75*length/average)) for word in query&words.keys())

    rare_features={identifier:{word for word in words if frequency[word]<=max(1,count//20)}
                   for identifier,words in feature_terms.items()}
    feature_matches={key:{identifier for identifier,words in rare_features.items() if words&documents[key].keys()}
                     for key in candidates}
    feature_scores={key:max((score(key,rare_features[identifier]) for identifier in matches),default=0)
                    for key,matches in feature_matches.items()}
    feature_refs=set();feature_cost=0
    for key in sorted((key for key,matches in feature_matches.items() if matches),key=lambda key:(-feature_scores[key],key)):
        size=len(candidates[key].get('text',''))
        if feature_cost+size>maximum//4:continue
        feature_refs.add(key);feature_cost+=size
    protected|=feature_refs
    priority_refs=requested_refs|identity_refs|feature_refs
    ranked=sorted(((score(key),key) for key in candidates if key not in known),
                  key=lambda item:(item[1] not in requested_refs,item[1] not in identity_refs,item[1] not in feature_refs,
                                   -feature_scores[item[1]] if item[1] in feature_refs else -item[0],item[1]))
    selected=[];cost=0
    protected_context=sum(len(a.get('text','')) for key,a in known.items() if key in protected-targets)
    budget=max(0,min(maximum//4,maximum-protected_context))
    # Preserve complete paragraphs/rows. A related passage cannot be replaced
    # with snippets that lose a negation, qualification or containment clause.
    for relevance,key in ranked:
        if relevance<=0 and key not in priority_refs:break
        anchor=candidates[key];size=len(anchor.get('text',''))
        if cost+size>budget:continue
        selected.append(anchor);cost+=size
    if not selected:
        if not feature_context:return packet
        present=feature_refs&known.keys()
        return {**packet,'featureContextPolicy':FEATURE_CONTEXT_POLICY,
            'featureSourceContext':{identifier:sorted(key for key in present if identifier in feature_matches[key])
                                    for identifier in feature_terms}}
    remaining=max(0,maximum-cost-protected_context)
    retained=[]
    for anchor in packet['anchors']:
        if anchor['id'] in protected or anchor['kind']=='image':
            retained.append(anchor);continue
        size=len(anchor.get('text',''))
        if size<=remaining:retained.append(anchor);remaining-=size
    added_identity_refs=identity_refs&{a['id'] for a in selected}
    support=({'identitySupportPolicy':IDENTITY_SUPPORT_POLICY,
              'identitySupportAnchors':sorted(set(packet.get('identitySupportAnchors',[]))|added_identity_refs)}
             if added_identity_refs else {})
    present=feature_refs&{a['id'] for a in [*retained,*selected]}
    feature_support=({'featureContextPolicy':FEATURE_CONTEXT_POLICY,
        'featureSourceContext':{identifier:sorted(key for key in present if identifier in feature_matches[key])
                                for identifier in feature_terms}} if feature_context else {})
    return {**packet,'anchors':[*retained,*selected],**support,**feature_support,
            'contextRetrieval':{'recipe':RECIPE,'anchorIds':[a['id'] for a in selected],
                                'authority':'original_source_context_only'}}


def from_source(db, version_id, packet, *, graph=None, maximum=36000):
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND a.kind='text'
        AND NOT(a.page_id=ANY(%s::uuid[])) ORDER BY a.id,i.ordinal''',(version_id,list(excluded))).fetchall()
    pool=[row['data'] for row in rows]
    packet=legend_context(packet,pool,graph=graph,maximum=maximum)
    return enrich(packet,pool,graph=graph,maximum=maximum,feature_context=True)


def from_legend_source(db,version_id,packet,*,graph=None,maximum=36000):
    """Refresh old unattempted image work at its normal handoff, once per packet."""
    targets=set(packet['targets'])
    if not any(a['kind']=='image' and a['id'] in targets for a in packet['anchors']):return packet
    if (packet.get('legendContextPolicy')==LEGEND_CONTEXT_POLICY
            and packet.get('legendMeaningPolicy')==LEGEND_MEANING_POLICY
            and not packet.get('legendContextDeferred')):
        return packet
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND a.kind='text'
        AND jsonb_typeof(a.data->'headings')='array'
        AND NOT(a.page_id=ANY(%s::uuid[])) ORDER BY a.id,i.ordinal''',(version_id,list(excluded))).fetchall()
    return legend_context(packet,[row['data'] for row in rows],graph=graph,maximum=maximum)


def from_identity_source(db,version_id,packet,graph,maximum=36000,*,findings=(),evidence_scope=None):
    """Resolve exact missing citations without another whole-source search."""
    requested=requested_references(findings,evidence_scope)
    missing=(identity_references(graph,packet)|requested)-{a['id'] for a in packet['anchors']}
    if not missing:return packet
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND a.kind='text'
        AND a.id=ANY(%s) AND NOT(a.page_id=ANY(%s::uuid[]))
        ORDER BY a.id,i.ordinal''',(version_id,sorted(missing),list(excluded))).fetchall()
    return enrich(packet,[row['data'] for row in rows],graph=graph,maximum=maximum,requested=requested)


def required_image_references(packet,graph,obligations,findings=(),evidence_scope=None):
    """Actual source citations and requested comparisons, excluding index hints."""
    from .image_sources import record_references
    selected=set(obligations);groups=comparison_references(packet,selected)
    for ref in evidence_scope or ():groups.setdefault(ref,set()).update(selected)
    for target,refs in record_references(graph,selected).items():
        for ref in refs:groups.setdefault(ref,set()).add(target)
    for finding in findings:
        if finding['target'] in selected or finding['target']=='graph':
            for ref in requested_references([finding]):groups.setdefault(ref,set()).add(finding['target'])
    return groups


def image_references(packet,graph,obligations,findings=(),evidence_scope=None):
    from .identity_checks import relevant
    selected=set(obligations)
    groups=required_image_references(packet,graph,obligations,findings,evidence_scope)
    for target in selected:
        for candidate in relevant(graph,packet,target).values():
            ref=candidate.get('citation',{}).get('anchorId')
            if ref:groups.setdefault(ref,set()).add(target)
    return groups


def identity_images(packet,pool,graph,obligations,findings=(),evidence_scope=None):
    """Attach bounded original identity evidence, never extra extraction targets.

    Keep all exact anchor metadata so a native diagnosis can group larger work.
    Only the current group's originals are sent to the model. Already cited
    anchors remain available to validate unchanged records and their receipts.
    """
    known={a['id']:a for a in packet['anchors']}
    images={a['id']:a for a in pool if a['kind']=='image'}
    images.update({key:a for key,a in known.items() if a['kind']=='image'})
    explicit=comparison_references(packet,obligations)
    required=set(required_image_references(packet,graph,obligations,findings,evidence_scope))&images.keys()
    groups={ref:set(targets) for ref,targets in image_references(packet,graph,obligations,findings,evidence_scope).items() if ref in images}
    if not groups:
        if evidence_scope is None:return packet
        return {**packet,'identityImageAttachments':[],
            'identityImageContext':{'maximumOriginals':MAX_IDENTITY_IMAGES,'groups':[],
                'deferred':[],'requiredDeferred':[],'optionalDeferred':[],
                'authority':'original_read_only_identity_context'}}
    planned=set(evidence_scope or ())
    ordered=sorted(groups,key=lambda ref:(ref not in planned,ref not in explicit,ref not in required,ref))
    # Multiple source aliases of one original image consume one attachment.
    primary={a.get('originalImageSha256',a.get('imageSha256',a['id']))
             for a in packet['anchors'] if a['kind']=='image' and a['id'] in packet['targets']}
    selected=[];hashes=set();deferred=[]
    for ref in ordered:
        a=images[ref];sha=a.get('originalImageSha256',a.get('imageSha256',ref))
        if sha in primary or sha in hashes or len(hashes)<MAX_IDENTITY_IMAGES:
            selected.append(ref)
            if sha not in primary:hashes.add(sha)
        else:deferred.append(ref)
    added=set(groups)-known.keys()
    return {**packet,'anchors':[*packet['anchors'],*(images[ref] for ref in ordered if ref in added)],
        'identitySupportPolicy':IDENTITY_SUPPORT_POLICY,
        'identitySupportAnchors':sorted(set(packet.get('identitySupportAnchors',[]))|added),
        'identityImageAttachments':selected,
        'identityImageContext':{'maximumOriginals':MAX_IDENTITY_IMAGES,
            'groups':[{'anchorId':ref,'targets':sorted(groups[ref]),'attached':ref in selected} for ref in ordered],
            'deferred':deferred,'requiredDeferred':[ref for ref in deferred if ref in required],
            'optionalDeferred':[ref for ref in deferred if ref not in required],
            'authority':'original_read_only_identity_context'}}


def from_identity_images(db,version_id,packet,graph,obligations,findings=(),evidence_scope=None):
    refs=set(image_references(packet,graph,obligations,findings,evidence_scope))
    if not refs:
        return identity_images(packet,[],graph,obligations,findings,evidence_scope) if evidence_scope is not None else packet
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND (i.state<>'excluded' OR a.data ? 'imageVariantRepresentative') AND a.kind='image'
        AND a.id=ANY(%s) AND NOT(a.page_id=ANY(%s::uuid[]))
        ORDER BY a.id,i.ordinal''',(version_id,sorted(refs),list(excluded))).fetchall()
    return identity_images(packet,[r['data'] for r in rows],graph,obligations,findings,evidence_scope)

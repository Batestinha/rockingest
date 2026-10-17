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


def terms(text):
    folded=unicodedata.normalize('NFKD',text).casefold()
    folded=''.join(c for c in folded if not unicodedata.combining(c))
    return [word for word in re.findall(r'\w+',folded) if any(c.isalpha() for c in word)]


def referenced(graph):
    refs=set()
    for collection in COLLECTIONS:
        for item in (graph or {}).get(collection,[]):
            refs.update(item.get('evidence',[]));refs.update(item.get('definitionEvidence',[]))
            if item.get('anchorId'):refs.add(item['anchorId'])
            for alternative in item.get('alternatives',[]):refs.update(alternative['evidence'])
    return refs


def identity_references(graph, packet):
    """Exact source passages needed to inspect the suggested identities."""
    if not graph or not graph.get('entities') or not packet.get('identities'):return set()
    from .identity_checks import relevant
    candidates={}
    for entity in graph['entities']:
        candidates.update(relevant(graph,packet,'entity:'+entity['id']))
    return {item.get('citation',{}).get('anchorId') for item in candidates.values()}-{None}


def enrich(packet, pool, *, graph=None, maximum=36000):
    known={a['id']:a for a in packet['anchors']}
    candidates={a['id']:a for a in pool if a['kind']=='text'}
    candidates.update({key:a for key,a in known.items() if a['kind']=='text'})
    if not candidates:return packet
    targets=set(packet['targets'])
    identity_refs=identity_references(graph,packet)&candidates.keys()
    protected=targets|referenced(graph)|identity_refs
    query_anchors=[known[key] for key in targets if key in known]
    # A picture may have no readable alt text. Its existing article context
    # supplies search terms; no generated summary replaces that source text.
    if not any(a.get('text','').strip() for a in query_anchors):
        query_anchors=list(known.values())
    query=set(terms(' '.join(a.get('text','')+' '+' '.join(a.get('headings',[])) for a in query_anchors)))
    query.update(terms(' '.join(e['name']+' '+e['label'] for e in (graph or {}).get('entities',[]))))
    documents={key:Counter(terms(a.get('text','')+' '+' '.join(a.get('headings',[])))) for key,a in candidates.items()}
    frequency=Counter(term for words in documents.values() for term in words)
    count=max(1,len(documents));average=sum(sum(words.values()) for words in documents.values())/count or 1

    def score(key):
        words=documents[key];length=sum(words.values())
        return sum(math.log(1+(count-frequency[word]+.5)/(frequency[word]+.5))
            * words[word]*2.2/(words[word]+1.2*(.25+.75*length/average)) for word in query&words.keys())

    ranked=sorted(((score(key),key) for key in candidates if key not in known),
                  key=lambda item:(item[1] not in identity_refs,-item[0],item[1]))
    selected=[];cost=0
    protected_context=sum(len(a.get('text','')) for key,a in known.items() if key in protected-targets)
    budget=max(0,min(maximum//4,maximum-protected_context))
    # Preserve complete paragraphs/rows. A related passage cannot be replaced
    # with snippets that lose a negation, qualification or containment clause.
    for relevance,key in ranked:
        if relevance<=0 and key not in identity_refs:break
        anchor=candidates[key];size=len(anchor.get('text',''))
        if cost+size>budget:continue
        selected.append(anchor);cost+=size
    if not selected:return packet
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
    return {**packet,'anchors':[*retained,*selected],**support,
            'contextRetrieval':{'recipe':RECIPE,'anchorIds':[a['id'] for a in selected],
                                'authority':'original_source_context_only'}}


def from_source(db, version_id, packet, *, graph=None, maximum=36000):
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND a.kind='text'
        AND NOT(a.page_id=ANY(%s::uuid[])) ORDER BY a.id,i.ordinal''',(version_id,list(excluded))).fetchall()
    return enrich(packet,[row['data'] for row in rows],graph=graph,maximum=maximum)


def from_identity_source(db,version_id,packet,graph,maximum=36000):
    """Resolve exact missing citations without another whole-source search."""
    missing=identity_references(graph,packet)-{a['id'] for a in packet['anchors']}
    if not missing:return packet
    from .web_languages import inventory
    _,excluded=inventory(db,version_id)
    rows=db.execute('''SELECT DISTINCT ON(a.id) a.id,a.data FROM evidence_anchors a
        JOIN interpretation_units i ON i.id=a.interpretation_id
        WHERE i.version_id=%s AND i.state<>'excluded' AND a.kind='text'
        AND a.id=ANY(%s) AND NOT(a.page_id=ANY(%s::uuid[]))
        ORDER BY a.id,i.ordinal''',(version_id,sorted(missing),list(excluded))).fetchall()
    return enrich(packet,[row['data'] for row in rows],graph=graph,maximum=maximum)

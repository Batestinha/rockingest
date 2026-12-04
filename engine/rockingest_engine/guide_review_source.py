"""Use the existing literal documentary check on independently inventoried capture blocks."""
from collections import defaultdict
import unicodedata

from .db import digest
from .guide_observer_evidence import sha
from .guide_proposal_semantics import ACTION_TARGET, CREDIT, EXPLICIT_ROUTE, documentary_evidence


def normalized(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split())


def gallery_identity(item):
    return item.get('slot'),item.get('slug'),digest(item['binding']) if item.get('binding') else None


def index(items):
    galleries,names = defaultdict(list),defaultdict(list)
    for item,_ in items:
        if item['kind']=='gallery' and item.get('status')=='captured':
            galleries[gallery_identity(item)].append(item)
        if item['kind']=='tableRow' and item.get('publisherRecord') and item.get('name'):
            names[normalized(item['name'])].append(item)
    return galleries,names


def documentary(item, indexed):
    groups,names = indexed
    placement = gallery_identity(item)
    caption = item.get('caption')
    if not caption or not all(placement) or not sha(item.get('originalSha256')):
        return None
    candidates = set()
    claim = caption[:credit.start()] if (credit:=CREDIT.search(caption)) else caption
    for matcher in (EXPLICIT_ROUTE,ACTION_TARGET):
        for match in matcher.finditer(claim):
            name = normalized(match[1].strip().strip('"“”«»'))
            candidates.update((name,name.removeprefix('via ')))
    rows = [row for key in sorted(candidates) for row in names.get(key, ())]
    galleries = groups.get(placement,())
    if not rows or len(rows)>12 or not galleries or len(galleries)>4 or any(
            peer.get('originalSha256')!=item['originalSha256'] for peer in galleries):
        return None
    records = [{'kind':'gallery','itemKey':peer['key'],'parts':[{'key':'caption','text':peer['caption']}],
                'attributes':{'language':peer['locator']['language'],'slot':peer['slot'],
                              'slug':peer['slug'],'binding':peer['binding']}} for peer in galleries]
    for row in rows:
        attrs = {key:row[key] for key in ('name','place','number')}
        attrs['language'] = row['locator']['language']
        parts = [{'key':f'column:{c["column"]}','label':c['label'],'text':c['text']} for c in row['cells']
                 if c['status']=='captured']
        records.append({'kind':'tableRow','itemKey':row['key'],'parts':parts,'attributes':attrs})
    case = {'slot':item['slot'],'sourceLocation':{'captureItemKey':item['key'],
              'companionItemKeys':[r['itemKey'] for r in records if r['itemKey']!=item['key']]}}
    documentary_evidence(case,records)
    supported = [r for r in records if 'documentaryWitness' in r['attributes']]
    if not supported:
        return None
    catalogue = next(r for r in supported if r['kind']=='tableRow')
    return {'field':'documentaryPlacement',
            'subject':{key:catalogue['attributes'][key] for key in ('place','number','name')},
            'checks':[{'itemKey':r['itemKey'],**r['attributes']['documentaryWitness']} for r in supported]}

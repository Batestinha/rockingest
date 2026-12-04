"""Verify documentary captions against independently inventoried publisher rows."""
from collections import defaultdict
from hashlib import sha256
import unicodedata

from .guide_observer_evidence import sha


def normalized(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split())


def index(items):
    galleries,names = defaultdict(list),defaultdict(list)
    places,documents = set(),set()
    for item,_ in items:
        if source := item.get('locator',{}).get('sourceUrl'):
            if item['kind'] in ('tableRow','gallery','sectionText'):
                documents.add(source)
        if item['kind']=='gallery':
            galleries[item.get('slot')].append(item)
        elif item['kind']=='tableRow':
            if item.get('name'):
                names[normalized(item['name'])].append(item)
            if item.get('place'):
                places.add(normalized(item['place']))
        elif item['kind']=='sectionText' and item.get('role')=='heading' and item.get('text'):
            places.add(normalized(item['text']))
    return galleries,names,places,documents


def anchored_row(row):
    publisher = row.get('publisherRecord') or {}
    identity = tuple(publisher.get(key) for key in ('collection','sourceSectorId','sourceRowId'))
    ds = publisher.get('datasetShas') or ()
    if not (all(identity) and ds and all(sha(ref) for ref in ds) and row.get('place') and row.get('number')
            and row.get('status')=='captured'):
        return None,None
    names = [c for c in row['cells'] if c['status']=='captured' and c['label'] in ('Name','Route Name')
             and c['text']==row['name']]
    if len(names)!=1:
        return None,None
    return (identity,normalized(row['place']),row['number'],normalized(row['name'])),{
        'itemKey':row['key'],'role':'catalogue','part':f'column:{names[0]["column"]}','value':names[0]['text']}


def documentary(item,indexed):
    from website_documentary_photos import caption_target

    galleries,names,places,documents = indexed
    original = item.get('originalSha256')
    if not sha(original) or not item.get('slot') or not item.get('slug') or not item.get('binding'):
        return None
    peers = galleries[item['slot']]
    origins = {peer['locator']['sourceUrl'] for peer in peers}
    if origins!=documents or len(origins)!=len(peers) or len(peers)>4:
        return None
    assertions = set()
    checks,catalogue = [],{}
    for peer in peers:
        if (peer['status']!='captured' or peer.get('originalStatus')!='bound' or
                (peer.get('slug'),peer.get('binding'),peer.get('originalSha256'))!=(item['slug'],item['binding'],original)
                or (peer.get('originalProvenance') or {}).get('publisherTransform')):
            return None
        if not (reading:=caption_target(peer)):
            return None
        targets,explicit,_ = reading
        rows = [row for target in targets if explicit or target not in places for row in names[target]]
        if not rows or len(rows)>12 or len({row['locator']['sourceUrl'] for row in rows})!=len(rows):
            return None
        for row in rows:
            identity,proof = anchored_row(row)
            if not identity:
                return None
            assertions.add(identity)
            catalogue[row['key']] = proof
        if len(assertions)!=1:
            return None
        checks.append({'itemKey':peer['key'],'role':'caption','part':'caption','quote':peer['caption'],
                       'captionSha256':sha256(peer['caption'].encode()).hexdigest()})
    row = rows[0]
    return {'field':'documentaryPlacement',
            'subject':{key:row[key] for key in ('place','number','name')},
            'checks':[*checks,*catalogue.values()]}

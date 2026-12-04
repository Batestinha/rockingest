"""Account for every printed catalogue cell in the current independently read owner snapshot."""
import argparse
from collections import Counter
import json
from pathlib import Path


def load(path):
    return json.loads(path.read_bytes())


def display(text):
    return ' '.join((text or '').split())


def compare_cell(header, printed, row, record, source_id):
    info = record.get('information') or {}
    climb = record.get('climb') or {}
    def information(group, kind=None):
        return [v for v in info.get(group, ()) if v.get('sourceId') == source_id
                and v.get('evidenceIds') and (kind is None or v.get('kind') == kind)]
    if header == '#':
        # The owner links source subjects. Per-photo presentation numbers have another meaning.
        linked = any(s.get('subjectId') == row['subjectId'] and s.get('sourceId') == source_id
                     for s in record.get('sources', []))
        return ('mapped' if linked and printed == row['number'] else 'unaccounted'), 'record.sources[].subjectId'
    if header == 'Sub Sector':
        hint = climb.get('locationHint') or {}
        return ('mapped' if hint.get('evidenceIds') and display(hint.get('description')) == printed else 'unaccounted'), 'climb.locationHint'
    if header == 'Route Name':
        if printed == '?':
            omission = any(v['element'] == 'name' and v.get('evidenceSha256') for v in climb.get('omissions', []))
            if not record.get('name') and omission:
                return 'explicit_omission','climb.omissions[name]'
            return 'requires_review','name'
        return ('mapped' if display(record.get('name')) == printed else 'unaccounted'), 'name'
    if header == 'Grade':
        values = {display(v['text']) for v in information('gradeReadings','TABLE')}
        path = 'information.gradeReadings[TABLE]'
    elif header in ('Style','Type'):
        values = {display(v['text']) for v in information('classifications',header.upper())}
        path = 'information.classifications[' + header.upper() + ']'
    elif header in ('Quality','Rock Type'):
        characteristic = 'QUALITY' if header == 'Quality' else 'ROCK_TYPE'
        key = 'stars' if header == 'Quality' else 'printed'
        values = {str(v['value'][key]) for v in record.get('characteristics', [])
                  if v.get('key') == characteristic and key in v['value']}
        path = 'characteristics[' + characteristic + '].' + key
    elif header in ('Opened by','Date'):
        key = 'dateText' if header == 'Date' else 'text'
        values = {display(v[key]) for v in information('history','OPENED') if v.get(key)
                  and (header=='Date' or not v.get('dateText'))}
        path = 'information.history[OPENED].' + key
    elif header in ('Bolt Conditions','Rebolted'):
        prefix = header+': '
        values = {display(v['text'][len(prefix):]) for v in information('equipment')
                  if v['text'].startswith(prefix)}
        path = 'information.equipment[' + header + ']'
    else:
        return 'unmapped_column',header
    if header == 'Bolt Conditions' and printed == 'Unknown':
        # The publisher explicitly declines to assess the hardware. A positive
        # condition attributed to this source then requires separate evidence.
        return ('source_reports_unknown' if not values or values == {'Unknown'} else 'requires_review'), path
    if printed in ('','?'):
        return ('source_placeholder' if not values else 'source_placeholder_as_printed' if values == {printed} else 'requires_review'), path
    return ('mapped' if printed in values else 'unaccounted'),path


def audit(rows, ledger, snapshot, accepted):
    source = snapshot['sourceId']
    records = {r['record']['id']:r['record'] for r in snapshot['records']}
    heads = {r['climb_id']:r for r in snapshot['heads']}
    by_key = {(r['place'], r['number']):r for r in ledger['entries']}
    if len(by_key)!=len(ledger['entries']):
        raise ValueError('duplicate guide subject in observer')
    receipts = {r['revisionId']:r for r in accepted}
    cells = []
    subjects = []
    for expected in rows:
        printed = expected['fields']
        place, number = printed['Sub Sector'], printed['#']
        entry = by_key.get((place, number))
        record = None
        if entry and entry.get('ownerReceipt'):
            cid = entry['climbId']
            head = heads[cid]
            receipt = receipts[head['revision_id']]
            if (receipt['climbId'],receipt['revision'],receipt['payloadSha256']) != (
                    cid, entry['ownerReceipt']['revision'], entry['ownerReceipt']['payloadSha256']):
                raise ValueError('producer receipt differs from independent owner response')
            record = records[cid]
        subject={'place':place,'number':number,'ownerId':entry['climbId'] if record else None,
                 'sourceRow':expected['rowIndex'],'state':('received' if record else 'parked' if entry else 'missing_inventory')}
        subjects.append(subject)
        for header, text in printed.items():
            disposition, path = (compare_cell(header, display(text), entry, record, source) if record
                                 else (subject['state'],None))
            cells.append({**subject,'column':header,'printed':text,'disposition':disposition,'ownerField':path})
    failures = [r for r in cells if r['disposition'] in ('unaccounted','unmapped_column','requires_review','missing_inventory')]
    counts = Counter(r['disposition'] for r in cells)
    return {'tableRows':len(rows),'receivedRows':sum(s['state']=='received' for s in subjects),
            'printedCells':len(cells),'dispositions':dict(counts),'needsReview':failures,'cells':cells}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('reference','ledger','snapshot','receipts','section-url','output'):
        parser.add_argument('--'+name,required=True,type=str if name=='section-url' else Path)
    args = parser.parse_args()
    pages = [p for p in load(args.reference)['pages'] if p['url']==args.section_url]
    if len(pages)!=1:
        raise ValueError('expected one frozen source document')
    table, = [t for t in pages[0]['tables'] if {'Sub Sector','#','Route Name'}<=set(t['headers'])]
    result = audit(table['rows'],load(args.ledger),load(args.snapshot),load(args.receipts))
    result['independentPage'] = pages[0]['sha256']
    with args.output.open('x') as out:
        json.dump(result,out,indent=2,ensure_ascii=False)
        out.write('\n')
    print(json.dumps({k:result[k] for k in ('tableRows','receivedRows','printedCells','dispositions')}))


if __name__=='__main__':
    main()

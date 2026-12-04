"""Freeze checker-only source and receipt observations before any shadow proposal."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from bs4 import BeautifulSoup


def read(path):
    return json.loads(path.read_bytes())


def hashed(data):
    return hashlib.sha256(data).hexdigest()


def emit(path, value):
    with path.open('x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write('\n')


def displayed(node):
    return ' '.join(node.get_text(' ', strip=True).split())


def verified_member(archive, digest):
    raw = archive.read('sha256/' + digest)
    if hashed(raw) != digest:
        raise ValueError('archive member digest mismatch')
    return raw


def captured_tables(path, reference, suffix):
    """Use the archived browser-captured tables. Compare each cell with the frozen independent transcription."""
    expected = {page['url']:page for page in reference['pages'] if page['url'].endswith('/' + suffix)}
    result = {}
    with ZipFile(path) as archive:
        for document in read_zip_manifest(archive)['documents']:
            source = expected[document['url']]
            inventory = json.loads(verified_member(archive, document['inventory']))
            if inventory['originalSha256'] != source['sha256']:
                raise ValueError('an independent page and its original have different digests')
            native = BeautifulSoup(verified_member(archive, source['sha256']), 'lxml')
            assembled = BeautifulSoup(verified_member(archive, inventory['assembledHtmlSha256']), 'lxml')
            reference_table, = [table for table in source['tables'] if 'Sub Sector' in table['headers']]
            actual_table, = [table for table in assembled.select('table') if 'Sub Sector' in list(map(displayed, table.select('thead th')))]
            headers = list(map(displayed, actual_table.select('thead th')))
            rows = [dict(zip(headers, map(displayed, row.select(':scope > td')), strict=True))
                    for row in actual_table.select('tbody tr')]
            expected_rows = [{key:' '.join(value.split()) for key,value in row['fields'].items()} for row in reference_table['rows']]
            if headers != reference_table['headers'] or rows != expected_rows:
                raise ValueError('source tables differ from the frozen cell transcription')
            result[document['language']] = dict(original=source['sha256'], assembled=inventory['assembledHtmlSha256'],
                firstPageRows=len(native.select('table tbody tr')), columns=headers, rows=rows)
    if set(result) != {'en','pt'} or result['en']['rows'] != result['pt']['rows']:
        raise ValueError('missing or conflicting language edition')
    return result


def read_zip_manifest(archive):
    return json.loads(archive.read('manifest.json'))


def build(args):
    gold = args.gold
    registrations = {}
    def reference(name):
        p = gold / name
        raw = p.read_bytes()
        registrations[name] = hashed(raw)
        return [json.loads(line) for line in raw.splitlines()] if p.suffix=='.jsonl' else json.loads(raw)

    html = reference('cabo-frozen-html-20261129.json')
    esp = captured_tables(args.esp_originals, html, 'espinhaco')
    rav = captured_tables(args.ravina_originals, html, 'ravina-do-abrigo')
    baia = reference('baia-inventory-20261129.json')
    accepted = reference('acceptance-baia-20261129.json')
    fields = reference('baia-fields-20261129.jsonl')
    if not accepted['accepted'] or any(registrations[r['file']] != r['sha256'] for r in accepted['references']):
        raise ValueError('Baía field and inventory acceptance mismatch')
    with ZipFile(args.baia_archive) as archive:
        if hashed(archive.read('source/guide.pdf')) != baia['originalSha256']:
            raise ValueError('Baía original mismatch')
    identities = reference('cabo-moedinhas-four-physical-identities-v1.json')
    gallery = reference('cabo-espinhaco-documentary-gallery-v1.json')
    rav_gallery = reference('cabo-ravina-first-pass-v1.json')
    rav_panels = reference('cabo-ravina-composite-panels-v1.json')
    rav_grades = reference('cabo-ravina-historical-colour-key-v1.json')
    trace = read(args.project_reference)
    tables = {'Espinhaço':esp, 'Ravina':rav}
    if not (html['sourceArchiveSha256'] == identities['sourceArchiveSha256'] ==
            trace['sourceArchiveSha256'] == rav_gallery['sourceArchiveSha256']):
        raise ValueError('website originals have different canonical editions')

    receipts = read(args.esp_ledger)
    esp_by_key = {(r['place'],r['number']):r for r in receipts['entries']}
    if len(esp_by_key)!=102 or receipts['received']!=88:
        raise ValueError('expected the registered 88-receipt observation')
    rav_progress = read(args.ravina_ledger)
    rav_by_number = {r['number']:r for r in rav_progress['entries']}
    if len(rav_by_number)!=16 or rav_progress['received']!=0:
        raise ValueError('expected the registered Ravina sector observation')
    baia_verdict = read(args.baia_verdict)
    if not (baia_verdict['passed'] and baia_verdict['ownerClimbs']==141 and baia_verdict['verifiedSourceAppearances']==142):
        raise ValueError('Baía control was incomplete')
    cases = []
    def add(source, cohort, kind, subject, expected, witnesses, *, comparison='literal', source_ref):
        key = [source,cohort,kind,subject]
        key_sha = hashed(json.dumps(key, sort_keys=True, ensure_ascii=False).encode())
        cases.append(dict(id=key_sha, source=source, cohort=cohort, kind=kind, subject=subject,
                          comparison=comparison, expected=expected, witnesses=witnesses, reference=source_ref))

    seed = 'Rockingest read-only sidecar / 2026-12-04 / first shadow'
    def sample(rows, key, kind, size):
        return sorted(rows, key=lambda x:hashed((seed+'|'+kind+'|'+key(x)).encode()))[:size]
    for field in ('name','grade','description'):
        subset = [r for r in fields if r['field']==field and r['path'][-1].startswith('problem:') and r.get('value') is not None]
        for row in sample(subset, lambda r:r['id'], 'Baía '+field, 3):
            place = row['path'][-2].split(':',1)[1].upper()
            number = row['path'][-1].split(':',1)[1]
            add('Baía','sampled_received','printed_'+field,dict(place=place,number=number,page=row['page']),
                row['value'],[{'original':baia['originalSha256'],'page':row['page'],'sourceQuote':row['evidence']}],
                comparison='contains' if row.get('match')=='contains' else 'literal',source_ref=row['id'])
    absent = [r for r in fields if r['field']=='name' and r.get('expect')=='absent' and r['path'][-1].startswith('problem:')]
    for row in sample(absent, lambda r:r['id'],'Baía absent name',2):
        add('Baía','explicit_source_omission','printed_name',dict(place=row['path'][-2].split(':')[1].upper(),
            number=row['path'][-1].split(':')[1],page=row['page']),None,
            [{'original':baia['originalSha256'],'page':row['page'],'sourceQuote':row['evidence']}],comparison='source_omission',source_ref=row['id'])

    for src, captured in tables.items():
        key = lambda row: row['Sub Sector']+'|'+row['#']
        rows = captured['en']['rows']
        eligible = [r for r in rows if src=='Ravina' or esp_by_key[(r['Sub Sector'],r['#'])]['ownerReceipt']]
        for field,column in [('printed_style','Style'),('printed_type','Type'),('printed_grade','Grade')]:
            for row in sample([r for r in eligible if r[column] not in ('','?')],key,src+' '+field,2):
                subject = {'place':row['Sub Sector'],'number':row['#']}
                witnesses = [{'original':c['original'],'table':0,'column':column,'rowNumber':row['#'],
                              'subsector':row['Sub Sector']} for c in captured.values()]
                add(src,'sampled_received' if src=='Espinhaço' else 'parked_source_field',
                    field,subject,row[column],witnesses,source_ref='cabo-frozen-html-20261129.json')
    for photo in gallery['photos']:
        slot = photo['slot']
        expected = photo.get('climb')
        how = 'literal' if expected else ('requires_more_evidence' if slot==31 else 'unscorable')
        target = None if not expected else [expected['place'],expected['printedNumber']]
        cites = [{'original':meta['pageSha256'],'slot':slot,'caption':photo['captions'][lang]['caption'],
                  'photoOriginal':photo['sha256']} for lang,meta in gallery['languagePages'].items()]
        add('Espinhaço', 'received_attachment' if target else 'unassigned_documentary_photo',
            'documentary_attachment',{'slot':slot},target,cites,comparison=how,source_ref='cabo-espinhaco-documentary-gallery-v1.json')

    for number,item in identities['climbs'].items():
        if 'physical_rock_unresolved' not in esp_by_key[('Moedinhas',number)]['assemblyErrors']:
            raise ValueError('target physical rock hold disappeared before freeze')
        add('Espinhaço','parked','physical_rock',{'place':'Moedinhas','number':number,'slot':item['slot']},
            None,[{'original':item['originalSha256'],'slot':item['slot'],'qualification':item['releaseEvidence']}],
            comparison='requires_more_evidence',source_ref='cabo-moedinhas-four-physical-identities-v1.json')
    for slot,plate in trace['plates'].items():
        for number,reading in plate['projects'].items():
            subject = {'place':'Moedinhas','number':number,'slot':int(slot)}
            cite = {'original':plate['sha256'],'slot':int(slot),'nativeFrame':plate['size'],
                    'printedNumeralNative':reading['printedNumeralNative']}
            cohort = 'received_appearance' if esp_by_key[('Moedinhas',number)]['ownerReceipt'] else 'parked'
            add('Espinhaço',cohort,'source_line_extent',subject,reading['extent'],[cite],source_ref='original-projects.json')
    for item in rav_gallery['rows']:
        number = item['#']
        raw = rav_by_number[number]
        subject = {'place':item['Sub Sector'], 'number':number}
        plate = rav_gallery['gallery'][0]
        if int(number) not in plate['expectedClimbs']:
            raise ValueError('modern caption lost a source number')
        add('Ravina','parked_source_field','caption_name',dict(**subject,slot=1),item['Route Name'],
            [{'original':r['original'],'slot':1,'photoOriginal':plate['sourceOriginalSha256'],'rowNumber':number}
             for r in rav.values()],source_ref='cabo-ravina-first-pass-v1.json')
        if 'physical_rock_unresolved' in raw['assemblyErrors']:
            add('Ravina','parked','physical_rock',subject,None,[],comparison='unscorable',
                source_ref='The historical reference establishes photo-panel names and printed numbers. It does not independently assign a physical parent to this entire climb.')
        else:
            if number!='1':
                raise ValueError('unexpected independently grounded cliff')
            add('Ravina','reader_catch_up_control','physical_rock',subject,rav_panels['plates'][0]['panels'][0]['printedHeading'],
                [{'original':rav_panels['plates'][0]['sha256'],'slot':2,'box':rav_panels['plates'][0]['panels'][0]['legend']}],
                source_ref='cabo-ravina-composite-panels-v1.json')
    # These are source headings on pictured panels. Assigning the whole route to a
    # physical cliff is separately scored above, including the route that spans faces.
    for plate in rav_panels['plates']:
        for panel in plate['panels']:
            for printed in panel.get('printedLegendRoutes', []):
                number = printed['number']
                add('Ravina','independently_measured_face','photo_panel_name',
                    {'place':'Ravina do Abrigo','number':number,'slot':plate['slot']}, panel['printedHeading'],
                    [{'original':plate['sha256'],'slot':plate['slot'],'box':panel['legend']}],
                    source_ref='cabo-ravina-composite-panels-v1.json')
    for number,r in rav_grades['sultaoPanel']['rows'].items():
        add('Ravina','conflicting_printed_editions','historical_key_row',{'place':'Ravina do Abrigo','number':number,'slot':2},
            r['keyText'],[{'original':rav_grades['sheetHashes']['2'],'slot':2,'box':r['keyBox']}],
            source_ref='cabo-ravina-historical-colour-key-v1.json')
    if len({c['id'] for c in cases})!=len(cases):
        raise ValueError('shadow case identity repeated')
    counts = Counter((c['source'],c['cohort'],c['kind'],c['comparison']) for c in cases)
    return dict(schema='rockingest.independent-sidecar-shadow.v1', seed=seed, references=registrations,
        otherPinnedInputs={k:hashed(getattr(args,k).read_bytes()) for k in ('project_reference','esp_ledger','ravina_ledger','baia_verdict')},
        preliminaries={name:{lang:{k:v for k,v in c.items() if k!='rows'}|{'rows':len(c['rows']),'cells':len(c['rows'])*len(c['columns'])}
                               for lang,c in source.items()} for name,source in tables.items()},
        selection='All four measured Moedinhas identity holds, both project extents on three plates, all 14 documentary photographs, all 16 Ravina modern captions and physical-parent dispositions, four printed panel assignments, three measured historical grade keys, plus deterministic stratified random printed fields. The same photo seen in two languages counts once.',
        limitations=['The scoped Ravina replay retained 15 physical-parent holds. An independently established parent is missing for these climbs. Log any proposed assignments for independent review before scoring.',
                     'Plate 33 has a different inflection of the climb title. The frozen independent documentary reference leaves this attachment unconfirmed.',
                     'Extent is a source reading. A correct extent does not verify a line against the pixels. The ordinary geometry verifier and receiver check remain mandatory.',
                     'A source-supported omission requires an explicit grounded reading. An abstention does not establish an omission. No abstention clears a hold.'],
        counts=[dict(source=s,cohort=c,kind=k,comparison=m,total=v)for (s,c,k,m),v in sorted(counts.items())],
        cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('gold','esp-originals','ravina-originals','baia-archive','esp-ledger','ravina-ledger','baia-verdict','project-reference','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    args = parser.parse_args()
    report = build(args)
    emit(args.output,report)
    print(json.dumps({s:sum(c['source']==s for c in report['cases']) for s in ('Baía','Espinhaço','Ravina')},ensure_ascii=False))


if __name__=='__main__':
    main()

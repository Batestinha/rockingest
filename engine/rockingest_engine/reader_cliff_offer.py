"""Prepare an unverified qualification placement from a retained physical-sheet reading."""
import argparse
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
from time import time
from uuid import UUID

from . import guide_capture_coverage, guide_physical_rock, guide_website_assessment, source_imports
from .db import canonical, connect, digest
from .guide_literal_offer import NATIVE, fresh, identifier, key_file, sha, signed

CONTRACT = 'rockingest.reader-cliff-placement-offer.v1'
STRATEGY = 'rockingest.guide-website-physical-sheet.v1'
STEP = 'guide_marked_cliff:'
UNIT = 'guide_marked_cliff'


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def claim_from_receipt(retained):
    checks = retained.get('checks') or {}
    proof = checks.get('sourceProof') or {}
    panel = proof.get('panel') or {}
    heading = (panel.get('heading') or {}).get('text')
    trace = (panel.get('trace') or {}).get('requirementId')
    if (not isinstance(heading,str) or not heading.strip() or len(heading)>100 or
            not identifier(proof.get('sourceSubjectId')) or not identifier(trace) or
            not sha(panel.get('originalSha256')) or not sha(checks.get('questionKey'))):
        return None
    return {'field':'climb','key':'rockId','reason':'DOUBTFUL','cliffName':heading,
            'sourceSubjectId':proof.get('sourceSubjectId'),'originalPhotoSha256':panel.get('originalSha256'),
            'traceRequirementId':trace,'questionKey':checks.get('questionKey')}


def checked_envelope(body, signing):
    offered = body.get('offer') if isinstance(body,dict) else None
    need(isinstance(offered,dict) and set(body)=={'offer','signature'} and sha(body.get('signature')) and
         hmac.compare_digest(signed(signing,offered)['signature'],body['signature']),
         'guide_marked_cliff_signature_invalid')
    names = {'contract','sourceId','editionId','editionSha256','inventoryId','section','field','jobKey','native','receipt','claim'}
    native = offered.get('native') or {}
    retained = offered.get('receipt') or {}
    need(set(offered)==names and offered['contract']==CONTRACT and offered['field']==guide_physical_rock.FIELD and
         all(identifier(offered[k]) for k in ('sourceId','editionId','inventoryId')) and
         all(sha(offered[k]) for k in ('editionSha256','jobKey')) and isinstance(offered['section'],str) and
         0<len(offered['section'])<=300 and isinstance(native,dict) and isinstance(retained,dict) and
         NATIVE==native.keys() and isinstance(retained.get('provider'),dict) and
         all(native[k]==(retained.get('provider') or {}).get(k) for k in NATIVE) and retained.get('key')==offered['jobKey'] and
         isinstance(offered['claim'],dict) and offered['claim']==claim_from_receipt(retained),
         'guide_marked_cliff_offer_invalid')
    return offered,digest(offered)


def broker_attestation(db,case,receipt):
    """The broker only signs its own committed, current successful observation."""
    from .reader_delivery_capabilities import enabled
    path = os.environ.get('GUIDE_MARKED_BROKER_SIGNING_KEY_FILE')
    if not enabled() or not path or case.get('field')!=guide_physical_rock.FIELD or case.get('kind')!='held':
        return None
    provider = receipt.get('provider') or {}
    checks = receipt.get('checks') or {}
    if (receipt.get('status')!='website_assessment_observed' or receipt.get('physicalStrategy')!=STRATEGY or
            checks.get('photographedSurfaceReading')!='rock_surface_along_trace' or
            (checks.get('sourceProof',{}).get('panel') or {}).get('trace',{}).get('state')!='confined_to_panel' or
            not NATIVE<=provider.keys() or not fresh(provider.get('startedAt'),int(time()))):
        return None
    claim = claim_from_receipt(receipt)
    if claim is None:
        return None
    job = db.execute('SELECT input_sha,receipt,status FROM jobs WHERE key=?',(receipt['key'],)).fetchone()
    native = db.execute('SELECT receipt FROM calls WHERE job=? AND id=? AND route=? AND kind=\'proposal\'',
                        (receipt['key'],provider['attemptId'],provider['route'])).fetchone()
    if (not job or job['input_sha']!=receipt['inputSha256'] or job['status']!=receipt['status'] or
            not job['receipt'] or json.loads(job['receipt'])!=receipt or not native or not native['receipt'] or
            json.loads(native['receipt'])!={name:value for name,value in provider.items() if name!='canaryId'}):
        return None
    payload = {'contract':CONTRACT,**{name:case[name] for name in ('sourceId','editionId','editionSha256','inventoryId',
               'section','field')},'jobKey':receipt['key'],'receipt':receipt,'native':{k:provider[k] for k in NATIVE},
               'claim':claim}
    value = signed(key_file(path),payload)
    return value if len(canonical(value))<=18_000 else None


def literal_cell(row, aliases):
    found = [cell.get('text') for cell in row.get('cells',()) if cell.get('label') in aliases and
             cell.get('status')=='captured']
    return found[0] if len(found)==1 else None


def placement(manifest,native,reopened):
    """The provider describes the pictured surface. The printed heading supplies the proposed name."""
    proof = manifest['sourceProof']
    panel = proof['panel']
    check = native.get('checks') or {}
    provider = native.get('provider') or {}
    evidence = native.get('evidence') or []
    need(native.get('status')=='website_assessment_observed' and native.get('physicalStrategy')==STRATEGY and
         native.get('websiteAssessment')==manifest['contract'] and not native.get('skippedEvidence') and
         panel['trace']['state']=='confined_to_panel' and check.get('sourceProof')==proof and
         check.get('questionKey')==manifest['questionKey']==manifest['scopeSha256']==check.get('scopeSha256') and
         check.get('photographedSurfaceReading')=='rock_surface_along_trace' and check.get('independentReviewRequired') is True and
         identifier(provider.get('attemptId')) and identifier(provider.get('canaryId')) and sha(provider.get('nativeResponseSha256')),
         'retained_native_reading_does_not_bind_current_panel')
    by_id = {row['evidenceId']:row for row in evidence}
    observations = (native.get('output') or {}).get('observations',())
    observed = {item['evidenceId']:item.get('reading') for item in observations}
    specs = manifest['originals']
    expected = {item['id'] for item in specs}
    need(len(evidence)==len(by_id) and len(observations)==len(observed)==len(expected) and set(observed)==expected and
         len(by_id)==len(reopened)==len(expected)+1 and set(by_id)==set(reopened),
         'retained_native_evidence_roster_changed')
    sheet = []
    rows = []
    cited = {entry['itemKey']:entry for entry in proof['publisherRows']}
    for spec in specs:
        key,role = spec['id'],spec['role']
        body,mime,source_sha = reopened[key]
        old = by_id[key]
        need(old.get('readSha256')==sha256(body).hexdigest() and old.get('sourceSha256')==source_sha==spec['sha256'] and
             old.get('websiteRole')==role and old.get('representation')==spec['kind'],
             'native_original_reopen_differs')
        if role==guide_physical_rock.SHEET:
            need(mime=='image/jpeg' and observed[key]=='rock_surface_along_trace' and
                 panel['originalSha256']==source_sha and check.get('potentialPositiveEvidenceIds')==[key],
                 'native_surface_is_unconfirmed_or_cross_face')
            sheet.append({'id':key,'sourceSha256':source_sha,'sourceUrl':panel['sourceImage']['sourceUrl'],
                          'galleryPlacements':panel['galleryPlacements'],'heading':panel['heading'],
                          'legend':panel['legend'],'printedNumber':panel['number'],'panelBox':panel['panelBox'],
                          'pixels':panel['pixels'],'traceRequirementId':panel['trace']['requirementId'],
                          'traceGeometrySha256':panel['trace']['geometrySha256']})
        elif role==guide_physical_rock.ROW:
            row = json.loads(body)
            archived = cited[spec['archiveItemKey']]
            publisher = archived['publisherRecord']
            number,name = literal_cell(row,('#',)),literal_cell(row,('Route Name','Name'))
            need(observed[key]=='context_only' and (number,name)==(manifest['number'],manifest['name']) and
                 publisher.get('sourceRowId') and publisher.get('sourceSectorId') and publisher.get('datasetShas'),
                 'native_placement_publisher_row_does_not_bind_climb')
            rows.append({'id':key,'sourceSha256':source_sha,'publisherRecord':publisher,'locator':archived['locator'],
                         'number':number,'name':name})
        else:
            raise ValueError('native_placement_unexpected_role')
    original_rows = {(row['publisherRecord']['collection'],row['publisherRecord']['sourceSectorId'],
                      row['publisherRecord']['sourceRowId']) for row in rows}
    need(len(sheet)==len(original_rows)==1 and len(rows)==len(cited) and
         panel['legend']['name']==manifest['name'] and panel['number']['label']==manifest['number'] and
         isinstance(panel['heading']['text'],str) and 0<len(panel['heading']['text'])<=100,
         'native_placement_literal_or_relationship_not_unique')
    return {'contract':CONTRACT,'status':'proposed_unverified','field':{'field':'climb','key':'rockId','reason':'DOUBTFUL'},
            'scope':{k:manifest[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','number','name','place')},
            'sourceSubjectId':proof['sourceSubjectId'],'cliff':{'role':'CLIFF','name':panel['heading']['text']},
            'sourceEvidence':{'questionKey':manifest['questionKey'],'photograph':sheet[0],'publisherRows':rows},
            'observation':{'nativeAttemptId':provider['attemptId'],'nativeCanaryId':provider['canaryId'],
                           'nativeResponseSha256':provider['nativeResponseSha256'],'nativeReceiptSha256':digest(native)}}


def inspect(db,source,edition,section,native,*,readonly=True):
    if readonly:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    source_imports.check_lane(db)
    bound = db.execute('''SELECT v.id,v.source_id,v.current,v.sha256,v.original_blob,v.media_type,s.inventory_id,
        u.input->'entries' AS entries FROM versions v JOIN sources src ON src.id=v.source_id AND src.retired_at IS NULL
        JOIN source_import_sections s ON s.version_id=v.id AND s.section=%s
        JOIN units u ON u.id=s.inventory_id AND u.kind='source_entry_inventory' AND u.version_id=v.id
        WHERE v.id=%s AND v.source_id=%s AND v.current AND u.input->>'section'=s.section''',(section,edition,source)).fetchone()
    need(bound and 0<len(bound['entries'])<=500,'current_qualification_cliff_inventory_unavailable')
    found = guide_capture_coverage.website(bound,section,db)
    expected = (native.get('checks') or {}).get('questionKey')
    matches = [(item,refs,manifest) for item,refs,manifest in
               guide_physical_rock.packets(db,bound,bound['inventory_id'],section,found,bound['entries'])
               if manifest['questionKey']==expected]
    need(len(matches)==1,'native_cliff_scope_is_missing_or_stale')
    item,refs,manifest = matches[0]
    reopened = {}
    for spec in refs:
        identity = digest([item['key'],spec])
        reopened[identity] = guide_physical_rock.read(db,bound,bound['inventory_id'],section,item['key'],
                                                     {'id':identity,**spec},bound['entries'],found)
        if spec['kind']==guide_website_assessment.MANIFEST:
            old = next((entry for entry in native['evidence'] if entry['evidenceId']==identity),None)
            need(old and old['readSha256']==sha256(reopened[identity][0]).hexdigest() and
                 old['sourceSha256']==manifest['scopeSha256'],'native_cliff_manifest_changed')
    return placement(manifest,native,reopened)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=lambda value:str(UUID(value)),required=True)
    parser.add_argument('--edition',type=lambda value:str(UUID(value)),required=True)
    parser.add_argument('--section',required=True)
    parser.add_argument('--retained-native',type=Path,required=True)
    parser.add_argument('--native-sha',required=True)
    args = parser.parse_args()
    with args.retained_native.open('rb') as stream:
        raw = stream.read(128*1024+1)
    need(len(raw)<=128*1024,'native_cliff_receipt_exceeds_bound')
    native = json.loads(raw)
    need(sha(args.native_sha) and digest(native)==args.native_sha,'retained_native_cliff_receipt_changed')
    with connect(9000) as db:
        result = inspect(db,args.source,args.edition,args.section,native)
    print(canonical(result).decode())


if __name__=='__main__':
    main()

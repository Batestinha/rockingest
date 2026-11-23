"""Trace missing sector entries to their original native readings and existing budgets."""
import argparse
import json
import re
import unicodedata
from uuid import UUID

from . import current_publications
from .db import connect, digest, stable_id
from .interpretation_budget import spent_root as budget_blocked


def words(value):
    return re.findall(r'\w+|[+/?−-]',unicodedata.normalize('NFKC',value).casefold())


def _quote_offsets(quote, text, minimum):
    term=words(quote)
    if len(term)<minimum:
        return
    actual=words(text)
    for start in range(len(actual)-len(term)+1):
        end=start+len(term)
        if actual[start:end]==term and (end==len(actual) or actual[end] not in ('+','-','−','/')):
            yield start


def quoted(quote, text, minimum=3):
    return next(_quote_offsets(quote,text,minimum),None) is not None


def selected_translations(db, version, numbers):
    from .web_languages import choose
    originals=db.execute("""SELECT p.id,p.number,p.sha256,p.text FROM pages p JOIN captured_documents c ON c.id=p.id
        WHERE p.version_id=%s AND p.number=ANY(%s::int[]) AND octet_length(p.text)<=250000""",
        (version,sorted(numbers))).fetchall()
    if not originals:
        return {}
    captures=db.execute("""SELECT id,language,jsonb_build_object('url',metadata->>'url','alternates',
        coalesce(metadata->'alternates','[]'::jsonb)) metadata FROM captured_documents
        WHERE version_id=%s ORDER BY id LIMIT 1001""",(version,)).fetchall()
    if len(captures)>1000:
        return {}
    selected=choose(captures)
    return {p['number']:{'original':str(p['id']),'sha256':p['sha256'],'selected':selected[str(p['id'])],'text':p['text']}
            for p in originals if str(p['id']) in selected}


def original_anchors(db, version, numbers):
    if not numbers:
        return {}
    translations=selected_translations(db,version,numbers)
    rows=db.execute("""WITH pages_requested AS MATERIALIZED (
        SELECT id,number,sha256 FROM pages WHERE version_id=%s AND number=ANY(%s::int[])
      ), locations AS MATERIALIZED (
        SELECT p.number,p.id AS source_page,NULL::text block,false AS translated,p.sha256 FROM pages_requested p
        UNION ALL SELECT p.number,w.document_id,w.id::text,false,NULL FROM pages_requested p
        JOIN review_document_pages layout ON layout.page_id=p.id
        CROSS JOIN LATERAL jsonb_array_elements_text(layout.source_blocks) b(id)
        JOIN web_blocks w ON w.id=b.id::uuid
        UNION ALL SELECT t.number,t.page,NULL::text,true,NULL FROM unnest(%s::int[],%s::uuid[]) t(number,page))
      SELECT DISTINCT l.number,l.translated,a.id,a.content_sha256,a.data->>'text' AS text,
        i.id AS root,i.revision_id,i.state,i.technical_blocker,i.settled_reason,i.settled_revision_id,
        CASE WHEN i.source_key LIKE 'pdf:%%' AND l.sha256=a.data->>'sourceSha256'
             AND l.number::text=a.data->>'pageNumber' AND l.source_page::text=a.data->>'pageId'
             AND a.data->>'sourcePart' ~ '^span:[0-9]+:[0-9]+$'
          THEN jsonb_build_array(l.source_page,l.sha256,a.data->>'sourcePart',a.id,a.content_sha256)
        END AS pdf_occurrence,
        i.source_key='pdf:'||l.number::text AS pdf_owner,
        EXISTS(SELECT 1 FROM interpretation_checks c WHERE c.interpretation_id=i.id AND c.target='coverage:'||a.id) coverage
      FROM locations l JOIN evidence_anchors a ON a.page_id=l.source_page
        AND (l.block IS NULL OR a.data->>'sourceBlock'=l.block)
      JOIN interpretation_units i ON i.id=a.interpretation_id AND i.version_id=%s
      WHERE a.kind='text' AND i.state<>'excluded' AND (i.source_key LIKE 'text:%%' OR i.source_key LIKE 'pdf:%%')
      ORDER BY l.number,a.id,i.id LIMIT 4001""",(version,sorted(numbers),list(translations),
          [t['selected'] for t in translations.values()],version)).fetchall()
    if len(rows)>4000:
        raise ValueError('entry_original_anchor_bound')
    result={}
    for r in rows:
        if r['translated']:
            r['translation']=translations[r['number']]
        result.setdefault(r['number'],[]).append(r)
    return result


def cited_anchors(entry, index, *, sibling=False):
    anchors={}
    for cite in entry['evidence']:
        eligible={}
        for row in index.get(cite['pageNumber'],[]):
            if bool(row.get('tiledSibling')) != sibling:
                continue
            translation=row.get('translation')
            if translation:
                original=translation['original']
                if original not in eligible:
                    eligible[original]=quoted(cite['quote'],translation['text'])
                if not eligible[original]:
                    continue
            if quoted(cite['quote'],row['text']):
                key=(row['root'],row['id'])
                if key not in anchors or not translation:
                    anchors[key]=row
    return anchors


def visible_tiled_siblings(db, version, numbers):
    """Find visible ink anchors on a neighbouring crop of the same tiled text layer.

    Every crop can carry the poster's whole hidden text layer. A citation to a
    blank crop cannot prove a reading, but a visible anchor on its sibling can
    ask the native reviewer to resolve the page mismatch. It can never bind an
    inventory entry directly.
    """
    from .interpretation_evidence import tiled_pages
    if not numbers or len(numbers)>20:
        return {}
    nearby=sorted({page for number in numbers for page in range(max(1,number-2),number+3)})
    if len(nearby)>100:
        return {}
    pages=db.execute('''SELECT id,number,text,geometry,image_blob FROM pages
        WHERE version_id=%s AND number=ANY(%s::int[]) ORDER BY number LIMIT 101''',
        (version,nearby)).fetchall()
    if len(pages)>100:
        return {}
    by_number={page['number']:page for page in pages}
    candidates=set()
    def ink_indexed(page):
        layers=(page.get('geometry') or {}).get('layers') or []
        return bool(page.get('image_blob') and len(layers)==1 and layers[0].get('text')==page['text'])
    for number in numbers:
        original=by_number.get(number)
        if not original or len(original['text'] or '')<200 or not ink_indexed(original):
            continue
        same=[p for p in pages if abs(p['number']-number)<=2 and p['text']==original['text']
              and ink_indexed(p)]
        if len(same)<3:
            continue
        tiled,poster=tiled_pages(same)
        if str(original['id']) not in tiled or (poster and poster['id']==original['id']):
            continue
        candidates.update((number,str(p['id']),'pdf:'+str(p['number'])) for p in same
                          if p['id']!=original['id'] and (not poster or p['id']!=poster['id']))
    if not candidates or len(candidates)>20:
        return {}
    values=','.join(['(%s::int,%s::uuid,%s::text)']*len(candidates))
    args=[item for candidate in sorted(candidates) for item in candidate]
    rows=db.execute('''WITH siblings(number,page,source_key) AS (VALUES '''+values+''')
        SELECT siblings.number,i.id root,a.id,a.content_sha256,a.data->>'text' text,
          i.revision_id,i.state,i.technical_blocker,i.settled_reason,i.settled_revision_id,
          EXISTS(SELECT 1 FROM interpretation_checks c WHERE c.interpretation_id=i.id
            AND c.target='coverage:'||a.id) coverage
        FROM siblings JOIN interpretation_units i ON i.version_id=%s AND i.source_key=siblings.source_key
        JOIN evidence_anchors a ON a.interpretation_id=i.id AND a.page_id=siblings.page
        WHERE a.kind='text' AND i.state<>'excluded' ORDER BY siblings.number,a.id LIMIT 1001''',
        (*args,version)).fetchall()
    if len(rows)>1000:
        return {}
    result={}
    for row in rows:
        row['tiledSibling']=True
        result.setdefault(row['number'],[]).append(row)
    return result


def translated_mentions(entry, index):
    name=entry.get('name') or ''
    if len(words(name))<2:
        return {}
    result={}
    for citation in entry['evidence']:
        for row in index.get(citation['pageNumber'],[]):
            source=row.get('translation')
            if source and row['coverage'] and quoted(name,row['text'],minimum=2) and quoted(citation['quote'],source['text']):
                result[(row['root'],row['id'])]=row
    return result


def _pdf_trace(entry, anchors):
    """Resolve one physical text span before considering native packet ownership.

    PDF packets borrow nearby spans as context. Only the same-page packet
    owns that span, even before its first coverage check.
    """
    if not anchors or not all(r.get('pdf_occurrence') for r in anchors.values()):
        return None
    occurrences={tuple(r['pdf_occurrence']) for r in anchors.values()}
    if len(occurrences)!=1:
        return {'state':'ambiguous_original','candidates':len(occurrences)}
    row=next(iter(anchors.values()))
    for citation in entry['evidence']:
        if citation['pageNumber']!=row['number']:
            continue
        offsets=_quote_offsets(citation['quote'],row['text'],3)
        if next(offsets,None) is not None and next(offsets,None) is not None:
            return {'state':'ambiguous_original','candidates':2}
    owners=[r for r in anchors.values() if r['pdf_owner']]
    if len(owners)!=1:
        return {'state':'native_coverage_pending','candidates':1}
    return owners[0]


def trace_entry(db, entry, index, *, reviewed_tile=False):
    anchors=cited_anchors(entry,index)
    physical=_pdf_trace(entry,anchors)
    if physical is not None:
        if 'root' not in physical:
            return physical
        anchors={(physical['root'],physical['id']):physical}
    mention=False
    citation_match=None
    if not anchors:
        anchors=translated_mentions(entry,index)
        mention=bool(anchors)
        if mention:
            citation_match='name_in_reciprocal_article'
    if not anchors:
        anchors=cited_anchors(entry,index,sibling=True)
        mention=bool(anchors)
        if mention:
            citation_match='reviewed_tiled_sibling' if reviewed_tile else 'visible_tiled_sibling'
    owned={key:r for key,r in anchors.items() if r['coverage']}
    if owned:
        anchors=owned
    if len(anchors)!=1:
        return {'state':'ambiguous_original' if anchors else 'original_not_located','candidates':len(anchors)}
    row=next(iter(anchors.values()))
    root=row['root']
    result={'rootId':str(root),'anchorId':row['id'],'anchorSha256':row['content_sha256'],
            'revisionId':str(row['revision_id']) if row['revision_id'] else None}
    if row.get('translation'):
        result['translation']={k:row['translation'][k] for k in ('original','selected','sha256')}
    if citation_match:
        result['citationMatch']=citation_match
    # An anchor can be read-only context in a neighbouring text chunk. Only a
    # root with an actual coverage check on the quoted row can reopen it.
    if not row['coverage']:
        if physical is not None and (budget_blocked(row) or row['technical_blocker'] or row['state']=='blocked'):
            return {**result,'state':'native_blocked','reason':row['technical_blocker'] or row['settled_reason']}
        return {**result,'state':'native_coverage_pending',**({'nativeRootState':row['state']} if physical else {})}
    facts=db.execute("""SELECT DISTINCT b.source_subject_id::text subject,c.status,p.target
        FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        JOIN interpretation_checks c USING(interpretation_id,target,dependency_sha256)
        WHERE p.interpretation_id=%s AND f.subject_kind=ANY(%s::text[])
        AND p.target LIKE 'entity:%%' AND f.field IN ('subject_kind','name','source_label') AND f.citation#>>'{locator,anchorId}'=%s AND f.ready
        AND NOT f.superseded AND NOT f.removed AND """+current_publications.active_sql()+
        " ORDER BY subject,p.target,c.status LIMIT 101",(root,['route','problem','pitch'],row['id'])).fetchall()
    if len(facts)>100:
        raise ValueError('entry_native_subject_bound')
    result['nativeSubjects']=sorted({r['subject'] for r in facts if r['status']=='accepted'})
    result['pendingSubjects']=sorted({r['subject'] for r in facts if r['status']!='accepted'}-set(result['nativeSubjects']))
    if result['nativeSubjects'] and not mention:
        return {**result,'state':'native_identity_needs_binding'}
    if budget_blocked(row) or row['technical_blocker'] or row['state']=='blocked':
        return {**result,'state':'native_blocked','reason':row['technical_blocker'] or row['settled_reason']}
    if row['state']=='waiting_requirements':
        return {**result,'state':'native_dependencies_pending'}
    ongoing=db.execute("""SELECT id FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL
        ORDER BY ordinal LIMIT 1""",(str(root),)).fetchone()
    if ongoing:
        return {**result,'state':'native_work_in_progress','workId':str(ongoing['id'])}
    return {**result,'state':'translation_review_needed' if citation_match=='name_in_reciprocal_article'
            else 'native_coverage_review'}


def binding_proof(db, version, sector, inventory, entry, trace):
    """A trace is an identity only when both inventories support the same unique printed row."""
    candidates=trace.get('nativeSubjects',[])
    if trace.get('citationMatch') or len(candidates)!=1 or not entry.get('name') or not entry.get('label') or not entry.get('rockId'):
        return None
    subject=candidates[0]
    duplicate=[e for e in inventory['climbs'] if e['id']!=entry['id'] and
               (e['name'],e['kind'],e['label'],e['rockId'])==(entry['name'],entry['kind'],entry['label'],entry['rockId'])]
    if duplicate or db.execute("""SELECT 1 FROM climb_inventories WHERE version_id=%s AND
        EXISTS(SELECT 1 FROM jsonb_array_elements(inventory->'readings') r
        WHERE r->>'subjectId'=%s AND r->>'disposition'<>'UNRESOLVED') LIMIT 1""",(version,subject)).fetchone():
        return None
    rows=db.execute("""SELECT f.id,f.field,f.value,f.subject_kind,p.target,p.dependency_sha256,c.work_id,
        f.citation#>>'{locator,anchorId}' anchor,f.fact_sha256
        FROM source_entity_bindings b JOIN facts f ON f.subject_key=b.entity_key
        JOIN interpretation_publications p ON p.fact_id=f.id
        JOIN interpretation_checks c USING(interpretation_id,target,dependency_sha256)
        WHERE b.source_subject_id=%s AND f.version_id=%s AND p.interpretation_id=%s
        AND c.status='accepted' AND NOT f.uncertain AND f.ready AND NOT f.removed AND NOT f.superseded
        AND f.field=ANY(%s::text[]) AND """ + current_publications.active_sql()+
        " ORDER BY f.field,f.id,p.target LIMIT 101",(subject,version,trace['rootId'],
        ['name','source_label','grade','subject_relation'])).fetchall()
    if len(rows)>100:
        return None
    fields={'name':entry['name'],'source_label':entry['label']}
    if entry.get('grade') is not None:
        fields['grade']=entry['grade']
    proofs=[]
    for field,value in fields.items():
        matching=[r for r in rows if r['field']==field and r['anchor']==trace['anchorId']]
        if not matching or any(r['subject_kind'].upper()!=entry['kind'] or not isinstance(r['value'],str)
                               or r['value'].strip()!=value.strip() for r in matching):
            return None
        proofs.append(matching[0])
    parents=[r for r in rows if r['field']=='subject_relation' and isinstance(r['value'],dict) and r['value'].get('relation')=='parent']
    if not parents or {r['value'].get('targetSourceSubjectId') for r in parents}!={entry['rockId']}:
        return None
    proofs.append(parents[0])
    return {'subjectId':subject,'sectorId':str(sector),'rockId':entry['rockId'],'rootId':trace['rootId'],
            'anchorId':trace['anchorId'],'anchorSha256':trace['anchorSha256'],
            **({'translation':trace['translation']} if trace.get('translation') else {}),
            'facts':[{'id':str(r['id']),'sha256':r['fact_sha256'],'checkWorkId':str(r['work_id']),
                      'target':r['target'],'dependencySha256':r['dependency_sha256']} for r in proofs]}


def active_binding(db, version, proof):
    if not proof or not proof.get('facts'):
        return False
    for fact in proof['facts']:
        if not db.execute("""SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            JOIN interpretation_checks c USING(interpretation_id,target,dependency_sha256)
            JOIN source_entity_bindings b ON b.entity_key=f.subject_key WHERE f.id=%s AND f.version_id=%s
            AND b.source_subject_id=%s AND f.fact_sha256=%s AND f.ready AND NOT f.uncertain AND NOT f.superseded AND NOT f.removed
            AND p.interpretation_id=%s AND c.work_id=%s AND p.target=%s AND p.dependency_sha256=%s
            AND c.status='accepted' AND """+current_publications.active_sql(), (fact['id'],version,proof['subjectId'],
            fact['sha256'],proof['rootId'],fact['checkWorkId'],fact['target'],fact['dependencySha256'])).fetchone():
            return False
    return True


def active_inventory(db,version,sector,expected=None):
    row=db.execute("""SELECT i.inventory,i.inventory_sha256,v.source_id,v.sha256,v.current,v.capture_closed,
        s.retired_at,s.climb_rollout_subjects,s.climb_workflow,s.climb_inventory_policy
        FROM climb_inventories i JOIN versions v ON v.id=i.version_id JOIN sources s ON s.id=v.source_id
        WHERE i.version_id=%s AND i.sector_subject_id=%s"""+(' FOR NO KEY UPDATE OF v' if expected else ''),
        (version,sector)).fetchone()
    from .climb_inventory import POLICY
    if not row or not row['current'] or not row['capture_closed'] or row['retired_at'] or row['climb_rollout_subjects'] is not None or (
            row['climb_workflow']!='requirements-v1' or row['climb_inventory_policy']!=POLICY):
        raise ValueError('active_verified_inventory_required')
    primary={r['climbId'] for r in row['inventory']['readings'] if r['disposition']=='SAME_CLIMB'}
    missing=[e for e in row['inventory']['climbs'] if e['id'] not in primary]
    return row,missing


def run(db,version,sector,offset=0,limit=10,expected=None):
    if not 1<=limit<=25 or offset<0:
        raise ValueError('invalid_recovery_page')
    row,missing=active_inventory(db,version,sector,expected)
    page=missing[offset:offset+limit]
    index=original_anchors(db,version,{c['pageNumber'] for e in page for c in e['evidence']})
    unresolved=[e for e in page if not cited_anchors(e,index) and not translated_mentions(e,index)]
    if unresolved:
        fallback=visible_tiled_siblings(db,version,{c['pageNumber'] for e in unresolved for c in e['evidence']})
        for number,rows in fallback.items():
            index.setdefault(number,[]).extend(rows)
    entries=[{'id':e['id'],'name':e.get('name'),'kind':e['kind'],'evidence':e['evidence'],**trace_entry(db,e,index)} for e in page]
    for original,entry in zip(page,entries,strict=True):
        proof=binding_proof(db,version,sector,row['inventory'],original,entry)
        if proof:
            entry.update(state='native_binding_verified',binding=proof)
    plan={'versionId':str(version),'sourceSha256':row['sha256'],'sectorId':str(sector),'inventorySha256':row['inventory_sha256'],
          'offset':offset,'next':offset+len(page) if offset+len(page)<len(missing) else None,'entries':entries}
    sha=digest(plan)
    if expected:
        if expected!=sha:
            raise ValueError('source_recovery_preview_changed')
        apply_plan(db,row,plan)
    return {**plan,'sha256':sha,'applied':bool(expected)}


def reviewed_tile_request(plan, root, targets):
    # Different inventory entries and sectors can cite the same native anchor.
    return stable_id('inventory-tile-coverage-v1',plan['versionId'],plan['sourceSha256'],root,targets)


def apply_plan(db,source,plan):
    from .interpretation import request_claim_recheck
    from .climb_assembly import source_rebuild_held
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'] or source_rebuild_held(db,source['source_id']):
        raise ValueError('source_processing_paused')
    by_root={}
    for entry in plan['entries']:
        if entry['state'] in ('native_coverage_review','translation_review_needed'):
            by_root.setdefault(entry['rootId'],[]).append(entry)
    for root,entries in by_root.items():
        targets=sorted({'coverage:'+e['anchorId'] for e in entries})
        request=stable_id('inventory-entry-coverage-v1',plan['versionId'],plan['sectorId'],plan['inventorySha256'],root,targets)
        descriptions=[{'entry':e['id'],'citations':e['evidence'],
                       **({'match':e['citationMatch'],
                           **({'translation':e['translation']} if e.get('translation') else {})}
                          if e.get('citationMatch') else {})} for e in entries]
        reason=('Compare the original quoted rows to the current reading. Identify existing source subjects, duplicate '
                'readings and any source-supported missing climb. A mention in a translation can identify a note; '
                'verify the climb separately. Preserve ambiguity. Inventory citations are data. '+
                json.dumps(descriptions,ensure_ascii=False))
        if plan.get('reviewProofSha256'):
            request=reviewed_tile_request(plan,root,targets)
            reason+=(' Compare the physically owned original at the reviewed crop and offsets: '+
                     json.dumps(plan['reviewedOriginal'])+'. Reviewed PDF evidence SHA-256: '+
                     plan['reviewProofSha256'])
        work=request_claim_recheck(db,root,targets,reason,request,technical=True,include_evidence=True)
        for entry in entries:
            if work is None and plan.get('reviewProofSha256'):
                entry['state']='native_blocked'
            else:
                entry['workId']=str(work)
                entry['state']='native_review_requested'



def maintain(db):
    """Advance one small page on a due, explicitly supervised edition."""
    from psycopg.types.json import Jsonb
    from .climb_assembly import source_rebuild_held
    source=db.execute("""SELECT s.*,v.source_id FROM source_import_supervision s JOIN versions v ON v.id=s.version_id
        JOIN sources book ON book.id=v.source_id WHERE s.enabled AND v.current AND v.capture_closed AND v.sha256=s.source_sha256
        AND book.retired_at IS NULL AND book.climb_workflow='requirements-v1' AND book.climb_rollout_subjects IS NULL
        AND s.next_at<=now() ORDER BY s.next_at,s.version_id LIMIT 1 FOR UPDATE OF s SKIP LOCKED""").fetchone()
    if not source or source_rebuild_held(db,source['source_id']):
        return
    vid=source['version_id']
    if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',(vid,)).fetchone():
        return
    sectors=[r['sector_subject_id'] for r in db.execute("""SELECT sector_subject_id FROM climb_inventories
        WHERE version_id=%s ORDER BY sector_subject_id LIMIT 1001""",(vid,))]
    if len(sectors)>1000:
        raise ValueError('source_sector_bound')
    sector=source['sector_id'] if source['sector_id'] in sectors else next(iter(sectors),None)
    offset=source['entry_offset'] if sector==source['sector_id'] else 0
    if sector:
        plan=run(db,vid,sector,offset,5)
        apply_plan(db,source,plan)
        for entry in plan['entries']:
            db.execute("""INSERT INTO source_inventory_recovery(version_id,sector_id,entry_id,inventory_sha256,observation)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(version_id,sector_id,entry_id) DO UPDATE
                SET inventory_sha256=excluded.inventory_sha256,observation=excluded.observation,updated_at=now()
                WHERE (source_inventory_recovery.inventory_sha256,source_inventory_recovery.observation)
                  IS DISTINCT FROM (excluded.inventory_sha256,excluded.observation)""",
                (vid,sector,entry['id'],plan['inventorySha256'],Jsonb(entry)))
        offset=plan['next']
        if offset is None:
            index=sectors.index(sector)+1
            sector=sectors[index] if index<len(sectors) else None
            offset=0
    db.execute("""UPDATE source_import_supervision SET sector_id=%s,entry_offset=%s,next_at=now()+make_interval(secs=>%s),
        updated_at=now() WHERE version_id=%s""",(sector,offset,60 if sector else 3600,vid))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',type=UUID,required=True)
    parser.add_argument('--sector',type=UUID,required=True)
    parser.add_argument('--offset',type=int,default=0)
    parser.add_argument('--limit',type=int,default=10)
    parser.add_argument('--apply',metavar='PREVIEW_SHA256')
    args=parser.parse_args()
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ'+('' if args.apply else ' READ ONLY'))
        print(json.dumps(run(db,args.version,args.sector,args.offset,args.limit,args.apply)))


if __name__=='__main__':
    main()

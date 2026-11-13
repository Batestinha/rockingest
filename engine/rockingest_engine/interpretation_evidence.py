"""Coherent source evidence with stable anchors and independent page placement."""
from __future__ import annotations

import io
import json
import re
from collections import defaultdict

from bs4 import BeautifulSoup
from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, semantics
from .db import canonical, digest, stable_id
from .knowledge import RECIPE, DEPENDENCY_POLICY, DEFINITION_POLICY

TEXT_BUDGET = 14000
CONTEXT_BUDGET = 36000


def anchor_id(kind, source, key, text=''):
    return kind[0]+digest([source,key,text])[:15]


def text_spans(text, maximum=6000):
    """Partition at paragraphs/sentences, retaining every non-whitespace byte."""
    start = 0
    while start < len(text):
        end = min(len(text),start+maximum)
        if end < len(text):
            boundary = max(text.rfind('\n',start+maximum//2,end),text.rfind('. ',start+maximum//2,end))
            if boundary>start: end=boundary+1
        piece = text[start:end]
        if piece.strip(): yield start,end,piece
        start=end


def block_anchors(block, page_id):
    """Tables retain whole rows, with their column headings as shared context."""
    document = BeautifulSoup(block.get('html',''),'html.parser')
    rows = document.select('tr')
    source = block.get('sourceSha256') or digest(block)
    key = block['id']
    result = []
    from .source_links import links_for_anchor, links_for_block
    source_links = links_for_block(block)
    if rows and 'sourceLinks' not in block:
        from .source_links import links_for_node
        table = document.select_one('table')
        source_links = links_for_node(table or document, block.get('sourceUrl') or '')
    if rows:
        parts = [(f'row:{i}',row.get_text(' ',strip=True),str(row)) for i,row in enumerate(rows)]
        table_text = ' '.join(row.get_text(' ',strip=True) for row in rows)
        # Preserve captions/other surrounding text as separate source evidence.
        for node in document.select('table'):
            for child in node.select('tr'): child.decompose()
        remaining = document.get_text(' ',strip=True)
        if remaining and remaining not in table_text: parts.insert(0,('surrounding',remaining,str(document)))
    else:
        parts = [(f'span:{start}:{end}',text,None) for start,end,text in text_spans(block.get('text',''))]
    for part,text,html in parts:
        if not text.strip(): continue
        result.append({'id':anchor_id('text',source,key+':'+part,text), 'kind':'text',
            'text':text,'pageId':str(page_id),'sourceSha256':source,'sourceBlock':key,
            'sourcePart':part,'sourceUrl':block.get('sourceUrl'),'headings':block.get('headings',[]),
            'domPath':block.get('domPath'), **({'rowHtml':html} if html else {})})
        scoped_links = links_for_anchor(result[-1], source_links)
        if scoped_links:
            result[-1]['sourceLinks'] = scoped_links
    return result


def chunks(anchors, maximum=TEXT_BUDGET):
    pending,size=[],0
    for anchor in anchors:
        if pending and size+len(anchor.get('text',''))>maximum:
            yield pending;pending,size=[],0
        pending.append(anchor);size+=len(anchor.get('text',''))
    if pending: yield pending


def context_for(targets, anchors, maximum=CONTEXT_BUDGET):
    ids = {a['id'] for a in targets}
    paths = {tuple(a.get('headings',[])) for a in targets}
    ranked = sorted(enumerate(anchors),key=lambda entry:(tuple(entry[1].get('headings',[])) not in paths,entry[0]))
    result,size=[],0
    for _,anchor in ranked:
        if anchor['id'] in ids or anchor['kind']=='image': continue
        cost=len(anchor.get('text',''))
        if size+cost>maximum: continue
        result.append(anchor);size+=cost
    return result


def bundle(key, targets, context, *, title, path, role, language, order):
    unique = {a['id']:a for a in [*targets,*context]}
    return {'recipe':RECIPE,'dependencyPolicy':DEPENDENCY_POLICY,'definitionPolicy':DEFINITION_POLICY,
            'sourceKey':key,'title':title,'path':path,'role':role,
            'language':language,'ordinal':order,'targets':[a['id'] for a in targets],
            'anchors':list(unique.values()),'identities':[]}


def website_bundles(db, version_id, *, canonical_images=True):
    from .image_variants import group_packets
    packets=list(_website_bundles(db,version_id))
    yield from group_packets(packets) if canonical_images else packets


def settled_without_image(db, version_id):
    """Asset URLs whose unit settled without an image (a vector icon, a video in an <img>, an undecodable inline
    image): rendering and planning leave them out, so interpretation does too. Interpreting such sources raised
    interpretation_source_asset_missing every minute once their render stopped failing (2026-11-12). An asset
    answered as a download (octet-stream or attachment: a Next.js /_next/image on Bloco Bouldering) settles as a PDF
    choice that render shows as a placeholder; until someone chooses it, it holds no image either."""
    rows=db.execute("""SELECT input_key,input FROM units WHERE version_id=%s AND kind='asset'
        AND receipt IS NOT NULL AND (receipt ? 'skipped' OR receipt ? 'pdf')""",(str(version_id),)).fetchall()
    return {r['input'].get('url',r['input_key']) for r in rows}|{r['input_key'] for r in rows}


def _website_bundles(db, version_id):
    version_id=str(version_id)
    # Outline order is presentation metadata, not a source interpretation key.
    # Group original article blocks before pagination and retain complete rows.
    from .web_languages import inventory
    captures,excluded=inventory(db,version_id)
    selected=[str(c['id']) for c in captures if str(c['id']) not in excluded]
    records=db.execute("""SELECT b.id,b.document_id,b.block,c.language,c.metadata
        FROM web_blocks b JOIN captured_documents c ON c.id=b.document_id
        WHERE c.version_id=%s AND c.id=ANY(%s::uuid[]) ORDER BY c.created_at,b.ordinal""",(version_id,selected)).fetchall()
    assets=db.execute("""SELECT p.id,p.blob,p.image_blob,p.width,p.height,p.url,u.input_key,u.input
        FROM pages p JOIN units u ON u.id=p.unit_id
        WHERE p.version_id=%s AND u.kind='asset' AND p.image_blob IS NOT NULL""",(version_id,)).fetchall()
    by_url={a['input'].get('url',a['input_key']):a for a in assets}
    skipped=settled_without_image(db,version_id)
    order_by_block={}
    for item in db.execute("""SELECT rp.ordinal,rp.source_blocks,d.language FROM review_document_pages rp
        JOIN (SELECT DISTINCT ON(language) id,language FROM review_documents WHERE version_id=%s AND complete
              ORDER BY language,created_at DESC) d ON d.id=rp.document_id ORDER BY d.language,rp.ordinal""",(version_id,)).fetchall():
        for block in item['source_blocks']:
            order_by_block.setdefault(block,(item['language'],item['ordinal']))
    articles={}
    for row in records:
        block={**row['block'],'id':str(row['id']),'captureId':str(row['document_id'])}
        source=row['metadata'].get('canonicalUrl') or block.get('sourceUrl') or str(row['document_id'])
        key=(row['language'],source)
        articles.setdefault(key,[]).append(block)
    image_packets={};order=0
    ordered=sorted(articles.items(),key=lambda item:min((order_by_block.get(b['id'],(item[0][0],10**9)) for b in item[1])))
    for (language,source),blocks in ordered:
        texts=[];images=[]
        for block in blocks:
            texts.extend({**anchor,'blockOrdinal':block.get('ordinal',0)} for anchor in block_anchors(block,block['captureId']))
            for item in block.get('assets',[]):
                url=item if isinstance(item,str) else item.get('url') or item.get('src')
                asset=by_url.get(url)
                if not asset:
                    from .capture import pdf_url
                    if pdf_url(url) or url in skipped: continue
                    raise ValueError('interpretation_source_asset_missing')
                sha=asset['image_blob']
                images.append({'id':anchor_id('image',sha,version_id),'kind':'image',
                    'text':item.get('alt','') if isinstance(item,dict) else '',
                    'pageId':str(asset['id']),'imageSha256':sha,'sourceSha256':asset['blob'],
                    'originalImageSha256':asset['blob'],
                    'width':asset['width'],'height':asset['height'],'sourceBlock':block['id'],
                    'sourceBlocks':[block['id']],'sourceUrl':url,'sourceUrls':[url],'headings':block.get('headings',[]),
                    'captureId':block['captureId'],'blockOrdinal':block.get('ordinal',0),
                    'occurrences':[{'blockId':block['id'],'captureId':block['captureId'],'articleUrl':source,'language':language}]})
        heading=next((b['text'] for b in blocks if b.get('kind')=='heading' and b.get('text')),source)
        for target in chunks(texts):
            order+=1
            yield bundle('text:'+digest([a['id'] for a in target]),target,context_for(target,texts),
                title=heading,path=[source],role='source_article',language=language,order=order)
        for image in images:
            identity=image['imageSha256']
            # Prioritize the source heading and neighbouring descriptions/rows.
            nearby=sorted(texts,key=lambda a:(a.get('blockOrdinal',0)>2,abs(a.get('blockOrdinal',0)-image['blockOrdinal'])))
            context=context_for([image],nearby)
            if identity in image_packets:
                packet=image_packets[identity];original=packet['anchors'][0]
                original['sourceBlocks']=sorted(set(original['sourceBlocks']+image['sourceBlocks']))
                original['sourceUrls']=sorted(set(original['sourceUrls']+image['sourceUrls']))
                original['occurrences'].extend(o for o in image['occurrences'] if o not in original['occurrences'])
                known={a['id'] for a in packet['anchors']}
                packet['anchors'].extend(a for a in context if a['id'] not in known)
                packet['anchors']=[original,*context_for([original],packet['anchors'][1:])]
                if packet['language']!=language: packet['language']='multilingual'
            else:
                order+=1
                image_packets[identity]=bundle('image:'+identity,[image],context,title=heading,
                    path=[source],role='source_image',language=language,order=order)
    yield from image_packets.values()


INK_LEVEL=200
INK_MARGIN=2


def _layer_spans(page):
    return [span for layer in (page.get('geometry') or {}).get('layers') or [] for span in layer.get('spans',[])]


def tiled_pages(pages):
    """Find PDFs made by cropping one poster: every page repeats the poster's whole text layer.

    Returns the set of tiled page ids and the poster page that shows all of it. The
    poster repeats what the crops show at a smaller size, and reading both turns
    each problem into two records.
    """
    groups=defaultdict(list)
    for page in pages:
        if len(page['text'] or '')>=200:groups[page['text']].append(page)
    group=max(groups.values(),key=len,default=[])
    if len(group)<3:return set(),None
    ranked=sorted(group,key=lambda page:len(_layer_spans(page)),reverse=True)
    poster=None
    if _layer_spans(ranked[0]) and len(_layer_spans(ranked[0]))>=1.5*len(_layer_spans(ranked[1])):poster=ranked[0]
    return {str(page['id']) for page in pages},poster


def _ink_mask(page):
    """The page picture as dark-pixel marks, or None when there is no readable picture."""
    if not page.get('image_blob'):return None
    try:
        with Image.open(io.BytesIO(blobs.read(page['image_blob']))) as image:
            return image.convert('L').point(lambda value:255 if value<INK_LEVEL else 0)
    except (OSError,ValueError):return None


def _on_ink(mask,span):
    """Whether anything is printed under a text span. A span without a box stays."""
    box=span.get('box')
    if mask is None or not box:return True
    width,height=mask.size
    area=(max(0,int(box['x']*width)-INK_MARGIN),max(0,int(box['y']*height)-INK_MARGIN),
          min(width,int((box['x']+box['width'])*width)+INK_MARGIN+1),
          min(height,int((box['y']+box['height'])*height)+INK_MARGIN+1))
    return area[0]<area[2] and area[1]<area[3] and mask.crop(area).getbbox() is not None


def visible_text(page,maximum_gap=3):
    """The parts of a tiled page's text that are actually printed there, as (start,end,text).

    A crop carries the poster's whole hidden text. Text can lie on the page and
    still have blank paper beneath it, where no reader can find the entry.
    """
    text=semantics.evidence_text(page)
    layers=(page.get('geometry') or {}).get('layers') or []
    if len(layers)!=1 or layers[0].get('text')!=text:
        yield from text_spans(text)
        return
    ranges=[];mask=_ink_mask(page)
    for start,end in sorted((span['start'],span['end']) for span in layers[0].get('spans',[]) if _on_ink(mask,span)):
        if ranges and start<=ranges[-1][1]+maximum_gap:ranges[-1][1]=max(ranges[-1][1],end)
        else:ranges.append([start,end])
    for start,end in ranges:
        if text[start:end].strip():yield start,end,text[start:end]


def skipped_poster(db,version_id):
    """The id of the page pdf_bundles leaves out of a cropped poster, if there is one."""
    pages=db.execute('''SELECT p.* FROM pages p JOIN units u ON u.id=p.unit_id
        WHERE p.version_id=%s AND u.kind='page' ORDER BY p.number''',(version_id,)).fetchall()
    _,poster=tiled_pages(pages)
    return str(poster['id']) if poster else None


def pdf_bundles(db,version_id):
    pages=db.execute('''SELECT p.* FROM pages p JOIN units u ON u.id=p.unit_id
        WHERE p.version_id=%s AND u.kind='page' ORDER BY p.number''',(version_id,)).fetchall()
    tiled,poster=tiled_pages(pages)
    if poster:pages=[page for page in pages if page['id']!=poster['id']]
    all_text=[]
    for page in pages:
        for start,end,text in (visible_text(page) if str(page['id']) in tiled else text_spans(semantics.evidence_text(page))):
            all_text.append({'id':anchor_id('text',page['sha256'],f'{page["number"]}:{start}:{end}',text),
                'kind':'text','text':text,'pageId':str(page['id']),'pageNumber':page['number'],
                'sourceSha256':page['sha256'],'sourcePart':f'span:{start}:{end}',
                'headings':[],'sourceUrl':None})
    for page in pages:
        texts=[a for a in all_text if a['pageId']==str(page['id'])]
        # Keep complete physical pages and their photos together for PDFs. Maps
        # with no text still receive a whole-image interpretation, never bands.
        image=[]
        if page['image_blob']:
            image=[{'id':anchor_id('image',page['image_blob'],str(page['number'])),'kind':'image','text':'',
                    'pageId':str(page['id']),'pageNumber':page['number'],'imageSha256':page['image_blob'],
                    'sourceSha256':page['sha256'],'width':page['width'],'height':page['height'],'headings':[]}]
        context=context_for(texts+image,all_text)
        yield bundle('pdf:'+str(page['number']),texts+image,context,title=page['title'],path=[],
                     role='source_page',language='original',order=page['number'])


def placement_index(db,version_id):
    block_pages=defaultdict(list)
    for row in db.execute('''SELECT rp.page_id,rp.source_blocks FROM review_document_pages rp
        JOIN (SELECT DISTINCT ON(language) id FROM review_documents
              WHERE version_id=%s AND complete ORDER BY language,created_at DESC) d ON d.id=rp.document_id''',(version_id,)).fetchall():
        for block in row['source_blocks']: block_pages[block].append(str(row['page_id']))
    return block_pages


def placements(db,version_id,anchors,index=None):
    """Page layout is an index over original evidence, never its work identity."""
    block_pages=placement_index(db,version_id) if index is None else index
    return sorted({p for a in anchors for b in a.get('sourceBlocks',[a.get('sourceBlock')])
                   for p in block_pages.get(b,[a['pageId']])})


def prepare(db,version):
    """Persist the full ownership manifest before replacing any legacy work."""
    version_id=str(version['id'])
    if db.execute('SELECT 1 FROM interpretation_runs WHERE version_id=%s',(version_id,)).fetchone(): return True
    if not version['capture_closed']: return False
    if db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='transcribe' AND receipt IS NULL",(version_id,)).fetchone(): return False
    if version.get('web_recipe') and not db.execute('''SELECT 1 FROM review_documents
        WHERE version_id=%s AND complete''',(version_id,)).fetchone(): return False
    packets=list(website_bundles(db,version_id) if version.get('web_recipe') else pdf_bundles(db,version_id))
    if not packets: return False
    from .completion_policy import POLICY
    db.execute('''INSERT INTO interpretation_runs(version_id,recipe,behavior_revision) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING''',
               (version_id,RECIPE,POLICY))
    manifest=[];index=placement_index(db,version_id)
    for packet in packets:
        identifier=stable_id(version_id,RECIPE,packet['sourceKey'])
        blob=blobs.put(canonical(packet))
        from .image_variants import ownership_anchors, primary_anchor, CANDIDATES
        page_ids=placements(db,version_id,ownership_anchors(packet),index)
        primary=primary_anchor(packet)
        state='verifying' if primary and primary.get(CANDIDATES) else 'pending'
        db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (identifier,version_id,packet['sourceKey'],blob,Jsonb(page_ids),packet['ordinal']))
        if state!='pending':
            db.execute("UPDATE interpretation_units SET state=%s WHERE id=%s AND revision_id IS NULL AND activated_at IS NULL",
                       (state,identifier))
        for anchor in packet['anchors']:
            db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                (anchor['id'],identifier,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
        manifest.append({'id':identifier,'evidence':blob,'pages':page_ids,'targets':packet['targets']})
    db.execute("UPDATE interpretation_runs SET state='active',inventory_sha256=%s WHERE version_id=%s AND state='preparing'",
               (blobs.put(canonical(manifest)),version_id))
    return True

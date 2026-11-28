"""Read a bounded page of original entries and the evidence that followed each one."""
from .climb_requirements import current_generation_sql
from .fact_revisions import wire_digest


def inventory_rows(inventory, offset, limit):
    matches = {}
    for reading in inventory['readings']:
        if reading.get('climbId'):
            matches.setdefault(reading['climbId'], []).append(reading)
    return [(entry, matches.get(entry['id'], []))
            for entry in inventory['climbs'][offset:offset + limit]]


def public_id(source, subject, proposed, aliases, imports):
    for candidate in (aliases.get(f'climbing_ingest:{source}:{subject}'),
                      aliases.get(f'{source}:{subject}'), proposed):
        if candidate in imports:
            return candidate
    return None


def guide_ledger(db, source, version=None, sector=None, offset=0, limit=25):
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError('invalid_ledger_page')
    edition = db.execute("""SELECT id,sha256 FROM versions WHERE source_id=%s AND
        ((%s::uuid IS NULL AND current) OR id=%s)""", (source, version, version)).fetchone()
    if not edition:
        raise LookupError('source_version_not_found')
    vid = edition['id']
    sectors = db.execute("""SELECT i.sector_subject_id id, i.inventory_sha256 sha,
        g.structure->'nodes'->(i.sector_subject_id::text)->>'name' name,
        jsonb_array_length(i.inventory->'climbs') entries
        FROM climb_inventories i JOIN guide_outlines g USING(version_id)
        WHERE i.version_id=%s ORDER BY name,i.sector_subject_id""", (vid,)).fetchall()
    selected = str(sector) if sector else (str(sectors[0]['id']) if sectors else None)
    result = {'versionId':str(vid), 'sourceSha256':edition['sha256'], 'sectorId':selected,
              'sectors':[{'id':str(s['id']),'name':s['name'],'entries':s['entries'],'inventorySha256':s['sha']} for s in sectors],
              'entries':[], 'unresolvedReadings':0, 'unmatchedEntries':0, 'offset':offset, 'limit':limit}
    if selected is None:
        return result
    row = db.execute("""SELECT inventory,verify_unit_id FROM climb_inventories
        WHERE version_id=%s AND sector_subject_id=%s""", (vid, selected)).fetchone()
    if not row:
        raise LookupError('sector_inventory_not_found')
    inventory = row['inventory']
    result['unresolvedReadings'] = sum(r['disposition']=='UNRESOLVED' for r in inventory['readings'])
    linked = {r['climbId'] for r in inventory['readings'] if r['disposition']=='SAME_CLIMB'}
    result['unmatchedEntries'] = sum(c['id'] not in linked for c in inventory['climbs'])
    page = inventory_rows(inventory, offset, limit)
    recovery={r['entry_id']:r['observation'] for r in db.execute(
        'SELECT entry_id,observation FROM source_inventory_recovery WHERE version_id=%s AND sector_id=%s AND inventory_sha256=%s AND entry_id=ANY(%s::text[])',
        (vid,selected,next(s['sha'] for s in sectors if str(s['id'])==selected),[e['id'] for e,_ in page]))}
    from .inventory_recovery import active_binding
    supplemental={}
    for entry,readings in page:
        if any(r['disposition']=='SAME_CLIMB' for r in readings):
            continue
        observation=recovery.get(entry['id']) or {}
        proof=observation.get('binding')
        if active_binding(db,vid,proof):
            supplemental[entry['id']]=proof['subjectId']
        elif proof:
            recovery[entry['id']]={**observation,'state':'binding_recheck_required'}
    subjects = [r['subjectId'] for _, readings in page for r in readings if r['disposition']=='SAME_CLIMB'] + list(supplemental.values())
    work_rows = db.execute(f"""SELECT w.subject_id,w.climb_id,w.state,w.blocker,w.generation,
        (SELECT jsonb_agg(r.kind ORDER BY r.kind) FROM (SELECT DISTINCT r.kind
         FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
         WHERE d.work_id=w.id AND d.generation={current_generation_sql()} AND d.blocking
         AND r.state NOT IN ('verified','absent')) r) requirements,
        (SELECT jsonb_agg(to_jsonb(t)) FROM (SELECT DISTINCT c.state,c.next_action action,c.detail reason,
            CASE WHEN c.state='waiting' THEN c.next_at ELSE NULL END "nextAt"
         FROM climb_dependencies d JOIN requirement_continuations c ON c.requirement_id=d.requirement_id
         WHERE d.work_id=w.id AND d.generation={current_generation_sql()} AND d.blocking
         AND c.state<>'completed' ORDER BY c.state,c.next_action LIMIT 12) t) continuations,
        (SELECT jsonb_build_object('id',o.receipt->>'id','revision',o.revision,'digest',o.payload_sha256,
          'contract',o.payload->>'contract','revisionId',o.receipt->>'revisionId')
         FROM climb_outbox o WHERE o.version_id=w.version_id AND o.climb_id=w.climb_id AND o.state='delivered'
         ORDER BY o.revision DESC LIMIT 1) receipt
        FROM climb_work w WHERE w.version_id=%s AND w.subject_id=ANY(%s::uuid[])""", (vid, subjects)).fetchall() if subjects else []
    work = {str(w['subject_id']):w for w in work_rows}
    owner = db.execute("""SELECT inventory,owner_basis->'aliases' aliases,source_record_revisions
        FROM climb_reconciliation WHERE source_id=%s""", (source,)).fetchone() or {}
    imports = {i['id']:i['complete'] for i in owner.get('inventory') or []}
    aliases = owner.get('aliases') or {}
    revisions = owner.get('source_record_revisions') or {}
    canonical = {subject:public_id(source,subject,w['climb_id'],aliases,imports) for subject,w in work.items()}
    ids = [v for v in canonical.values() if v]
    observations = db.execute("""SELECT record_id,application,revision,available,through FROM source_projection_observations
        WHERE version_id=%s AND record_id=ANY(%s::text[])""",(vid,ids)).fetchall() if ids else []
    apps = {}
    for o in observations:
        apps.setdefault(o['record_id'],{})[o['application']] = {'revision':o['revision'],'available':o['available'],'through':str(o['through'])}
    from .source_observations import current_reviews
    reviews=current_reviews(db,vid,ids) if ids else {}
    numbers = sorted({c['pageNumber'] for entry,_ in page for c in entry['evidence']})
    pages = {p['number']:p for p in db.execute('SELECT id,number,sha256 FROM pages WHERE version_id=%s AND number=ANY(%s::int[])',(vid,numbers))}
    for entry, readings in page:
        primary = next((r for r in readings if r['disposition']=='SAME_CLIMB'), None)
        subject = primary['subjectId'] if primary else supplemental.get(entry['id'])
        w = work.get(subject) or {}
        cid = canonical.get(subject)
        result['entries'].append({'id':entry['id'],'kind':entry['kind'],'name':entry.get('name'),'label':entry.get('label'),
            'evidence':[{'pageNumber':c['pageNumber'],'quote':c['quote'],
                         'pageId':str(pages[c['pageNumber']]['id']) if c['pageNumber'] in pages else None,
                         'sha256':pages[c['pageNumber']]['sha256'] if c['pageNumber'] in pages else None} for c in entry['evidence']],
            'verificationId':str(row['verify_unit_id']), 'verifiedNativeBinding':supplemental.get(entry['id']), 'readings':readings,'canonicalId':cid,'ownerRevision':revisions.get(cid),
            'recovery':recovery.get(entry['id']), 'workState':w.get('state'), 'blockers':w.get('blocker') or [], 'requirements':w.get('requirements') or [],
            'continuations':w.get('continuations') or [],
            'receipt':w.get('receipt'),'complete':imports.get(cid), 'applications':apps.get(cid,{}),'visuals':reviews.get(cid,[])})
    return result


def visual_basis(original_hashes, publication_hash, bindings, owner_revision, builds):
    """Shared pixels can have different lines, labels or page membership."""
    return wire_digest({'originals':original_hashes,'publication':publication_hash,'bindings':bindings,
                        'revision':owner_revision,'builds':builds})

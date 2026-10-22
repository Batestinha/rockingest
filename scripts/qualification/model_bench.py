"""Paired, identical-input model bench for interpretation work (Claude vs Grok, and later GPT).

Runs inside the engine image via `engine_fresh_run.py bench`, against a stopped run's
database (read-only use) with an inference worker's credentials. Writes only to /out.

  model_bench.py prepare [--seed N]      build /out/items.jsonl and /out/requests/*.json
  model_bench.py run ARM... [--only ITEM_PREFIX...] [--sample FRACTION] [--repeats N] [--limit N]
                                          call every item on all ARMs in pairs; /out/calls.jsonl
  model_bench.py score                    /out/scores.jsonl (deterministic; no model judges)

An ARM is provider:model:effort, e.g. anthropic:claude-opus-5-5:high or xai:grok-4.7:high.
Prompts and model outputs are kept under /out for scoring and are never printed.
"""
import argparse
import concurrent.futures
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import random
import sys
import time
import traceback
import uuid
from functools import partial

from climbing_ingest_worker.agent_runtime import AgentError, AgentRequest, subscription, strict_json
from climbing_ingest_worker.codex_environment import disposable_codex_directory
from rockingest_engine import blobs, knowledge as k
from rockingest_engine.db import connect, canonical, stable_id
from rockingest_engine.interpretation_publish import projected_identities, SUBJECT_PROJECTION_POLICY
from rockingest_engine.provider import prepare_call_directory, repeated_answer
from rockingest_engine.subscription_client import openai_subscription
from rockingest_engine import inference_admission
from rockingest_engine.connection_health import AUTH_ERRORS
from climbing_ingest_worker.task_routing import access_checked

import bench_facts
import gold_eval
import review_seeds

OUT = Path('/out')
GOLD = Path('/bench/gold')
SOURCES = {'Baia do Mexilhoeiro': 'baia.jsonl', 'Cabo da Roca': 'cabo.jsonl'}
LIMITS = {'callSeconds': 1800, 'outputTokens': 32768}
REPAIR_REASONS = {
    'wrong_grade': ('unsupported_value', 'The grade value is not what the cited source prints for this climb.'),
    'wrong_name': ('identity', 'The name is not what the cited source prints for this climb.'),
    'wrong_label': ('identity', 'The printed number is not what the cited source shows for this climb.'),
    'wrong_parent': ('containment', 'This climb is placed under the wrong container according to the cited source.'),
    'swapped_line': ('wrong_relationship', 'This topo line is linked to the wrong climb according to the cited source.'),
    'missing_safety': ('missing_information', 'A safety-relevant statement in the cited source is not represented.'),
}
FLOOR_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['ok'],
                'properties': {'ok': {'type': 'boolean'}}}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical(value))


def append(path, record):
    with path.open('a') as handle:
        handle.write(json.dumps(record, sort_keys=True, default=str) + '\n')


def prefix(prompt):
    """The engine prompt is POLICY, rules and instruction, then '\\nINPUT:\\n' and canonical JSON (no raw newlines)."""
    head, marker, _ = prompt.rpartition('\nINPUT:\n')
    if not marker: raise ValueError('bench_prompt_without_input')
    return head


def request(task, schema, head, payload, images):
    prompt = head + '\nINPUT:\n' + canonical(payload).decode()
    return {'task': task, 'schema': schema, 'prompt': prompt, 'images': images, 'structuredInput': payload,
            'promptSha256': hashlib.sha256(prompt.encode()).hexdigest()}


# ---------------------------------------------------------------- prepare

def recorded(db, root_id, kind, newest=False):
    """Succeeded calls of one unit kind for a root, with their exact request blobs."""
    return db.execute(f'''SELECT a.request_blob, a.output_blob, u.input FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.kind=%s AND u.input->>'interpretationId'=%s AND a.state='succeeded' AND a.request_blob IS NOT NULL
        ORDER BY a.created_at {'DESC' if newest else 'ASC'}''', (kind, root_id)).fetchall()


def stored_request(row):
    data = json.loads(blobs.read(row['request_blob']))
    data['structuredInput'] = json.loads(blobs.read(data['structuredInputBlob'])) if data.get('structuredInputBlob') else None
    return data


def prepare(args):
    if (OUT/'items.jsonl').exists():raise SystemExit('frozen bench already exists; use a new label')
    rng = random.Random(args.seed)
    items = []
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        roots = db.execute('''SELECT iu.*, s.display_name AS source,
            (SELECT array_agg(p.number ORDER BY p.number) FROM pages p WHERE p.id::text IN (SELECT jsonb_array_elements_text(iu.page_ids))) AS page_numbers
            FROM interpretation_units iu JOIN versions v ON v.id=iu.version_id AND v.current
            JOIN sources s ON s.id=v.source_id ORDER BY s.display_name, iu.ordinal''').fetchall()
        gold = {source: [json.loads(line) for line in (GOLD / name).read_text().splitlines() if line.strip()]
                for source, name in SOURCES.items()}
        # Extraction: every root whose pages carry reference rows, replayed from its first recorded understand call.
        for root in roots:
            if root['source_key'].startswith('reconcile:'):continue
            pages = set(root['page_numbers'] or [])
            if not any(r.get('page') in pages for r in gold.get(root['source'], [])): continue
            calls = recorded(db, str(root['id']), 'understand')
            if not calls: continue
            data = stored_request(calls[0])
            item = {'item': f'extract:{root["id"]}', 'task': 'extraction', 'root': str(root['id']),
                    'versionId': str(root['version_id']), 'source': root['source'], 'pages': sorted(pages)}
            write_json(OUT / 'requests' / (item['item'].replace(':', '_') + '.json'),
                       request('topo_extraction', data['schema'], prefix(data['prompt']), data['structuredInput'],
                               data.get('images') or []))
            items.append(item)
        # Review and repair: accepted graphs of completed roots, clean and with one planted error each.
        repair_template = next((stored_request(row) for root in roots
                                for row in recorded(db, str(root['id']), 'repair_interpretation')
                                if not (row['input'].get('repairPlan') or row['input'].get('scope'))), None)
        seeded = []
        from rockingest_engine import field_reconciliation as fields
        from rockingest_engine.field_reconciliation_work import native_request
        # Include the actual completed and unfinished comparisons; their evidence
        # is frozen independently of whether the old workflow converged.
        for root in roots:
            comparison=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(root['id'],)).fetchone()
            if not comparison:continue
            facts=db.execute('''SELECT f.*,p.interpretation_id,p.target,p.revision_id publication_revision_id,p.dependency_sha256
                FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE f.id=ANY(%s::uuid[])''',
                (comparison['input_fact_ids'],)).fetchall()
            if len({str(f['id']) for f in facts})!=len(comparison['input_fact_ids']):
                raise ValueError('benchmark_missing_original_readings')
            cache={};records=[fields.reading(db,f,cache) for f in facts]
            packet=fields.packet_for(db,root['version_id'],comparison['subject_key'],comparison['field'],records)
            item={'item':f'reconcile:{root["id"]}','task':'reconciliation','root':str(root['id']),
                  'source':root['source'],'inputDigest':packet['reconciliation']['inputDigest'],
                  'readingCount':len(packet['reconciliation']['readings']),'historicallyComplete':root['state']=='complete'}
            data=native_request({'kind':'understand','input':{}},packet)
            data['promptSha256']=hashlib.sha256(data['prompt'].encode()).hexdigest()
            write_json(OUT/'requests'/(item['item'].replace(':','_')+'.json'),data);items.append(item)
            old=recorded(db,str(root['id']),'understand')
            if old:
                item={**item,'item':f'reconcile-legacy:{root["id"]}','task':'reconciliation_legacy'}
                write_json(OUT/'requests'/(item['item'].replace(':','_')+'.json'),
                           {**stored_request(old[0]),'task':'topo_extraction'});items.append(item)
        for root in roots:
            if root['state'] != 'complete' or not root['revision_id']: continue
            reviews = [r for r in recorded(db, str(root['id']), 'review_interpretation', newest=True)
                       if not r['input'].get('responseKind') and not r['input'].get('instructions')]
            if not reviews: continue
            template = stored_request(reviews[0])
            packet = json.loads(blobs.read(root['evidence_blob']))
            if packet.get('reconciliation') or packet.get('retainedImageVariantReadings'): continue
            revision = db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s',
                                  (root['revision_id'],)).fetchone()
            graph = json.loads(blobs.read(revision['graph_blob']))
            required = sorted(k.dependencies(graph, packet))
            for name, seed in review_seeds.SEEDS.items():
                made = seed(graph, random.Random(f'{args.seed}:{root["id"]}:{name}'))
                if made: seeded.append((root, packet, graph, template, required, made))
            item = {'item': f'review-clean:{root["id"]}', 'task': 'review', 'root': str(root['id']),
                    'source': root['source'], 'required': required}
            write_json(OUT / 'requests' / (item['item'].replace(':', '_') + '.json'),
                       review_request(root, packet, graph, template, required))
            items.append(item)
        # Balance seed types: round-robin over types, random within a type.
        by_type = {}
        for entry in seeded: by_type.setdefault(entry[5][1]['seed'], []).append(entry)
        for entries in by_type.values(): rng.shuffle(entries)
        chosen = []
        while len(chosen) < args.seeded and any(by_type.values()):
            for entries in by_type.values():
                if entries and len(chosen) < args.seeded: chosen.append(entries.pop())
        for number, (root, packet, graph, template, required, (mutated, expectation)) in enumerate(chosen):
            base = {'root': str(root['id']), 'source': root['source'], 'expectation': expectation, 'required': required}
            item = {**base, 'item': f'review-seeded:{number}:{expectation["seed"]}', 'task': 'review'}
            write_json(OUT / 'requests' / (item['item'].replace(':', '_') + '.json'),
                       review_request(root, packet, mutated, template, required))
            items.append(item)
            if repair_template and number < args.repairs:
                item = {**base, 'item': f'repair:{number}:{expectation["seed"]}', 'task': 'repair'}
                write_json(OUT / 'requests' / (item['item'].replace(':', '_') + '.json'),
                           repair_request(root, packet, mutated, template, repair_template, expectation))
                write_json(OUT / 'graphs' / (item['item'].replace(':', '_') + '.json'), mutated)
                items.append(item)
    for number in range(args.floor):
        item = {'item': f'floor:{number}', 'task': 'floor'}
        write_json(OUT / 'requests' / (item['item'].replace(':', '_') + '.json'), {
            'task': 'topo_verification', 'schema': FLOOR_SCHEMA, 'images': [], 'structuredInput': None,
            'prompt': f'Bench latency probe {number}. Return {{"ok": true}}.'})
        items.append(item)
    with (OUT / 'items.jsonl').open('w') as handle:
        for item in items: handle.write(json.dumps(item, sort_keys=True) + '\n')
    counts = {}
    for item in items: counts[item['task']] = counts.get(item['task'], 0) + 1
    print(json.dumps({'items': len(items), 'byTask': counts, 'repairTemplate': bool(repair_template)}))


def review_request(root, packet, graph, template, required):
    payload = dict(template['structuredInput'])
    payload.update(candidate=graph, findings=[], requiredChecks=required,
                   subjectProjections={'policy': SUBJECT_PROJECTION_POLICY, 'authority': 'technical_identifiers_only',
                                       'entities': projected_identities(root, graph, packet)})
    return request('topo_verification', template['schema'], prefix(template['prompt']), payload, template.get('images') or [])


def repair_request(root, packet, graph, review_template, repair_template, expectation):
    code, reason = REPAIR_REASONS[expectation['seed']]
    record = expectation['restore']['record']
    evidence = [record['anchorId']] if expectation['restore']['collection'] == 'features' else list(record.get('evidence', []))
    finding = k.finding(expectation['targets'][0], expectation['property'], code, reason, evidence,
                        'Correct it from the cited source evidence.')
    shape = (repair_template['structuredInput'].get('findings') or [{}])[0]
    if 'id' in shape: finding['id'] = stable_id('bench-finding', root['id'], expectation['seed'], finding['target'])
    payload = {key: value for key, value in review_template['structuredInput'].items() if key != 'requiredChecks'}
    payload.update(candidate=graph, findings=[finding], strategy=0, scopedInstructions=None, repairPlan=None, scope=None,
                   responseKind='repair_interpretation',
                   subjectProjections={'policy': SUBJECT_PROJECTION_POLICY, 'authority': 'technical_identifiers_only',
                                       'entities': projected_identities(root, graph, packet)})
    return request('fact_correction', repair_template['schema'], prefix(repair_template['prompt']), payload,
                   review_template.get('images') or [])


# ---------------------------------------------------------------- run

def connections():
    with connect() as db:
        settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration']
        from rockingest_engine.connection_health import states,AUTH_ERRORS
        blocked={s['key'].removeprefix('provider:') for s in states(db)}
        blocked.update(s['key'].removeprefix('provider:') for s in db.execute('SELECT key FROM cooldowns WHERE until_at>now() OR reason=ANY(%s)',(list(AUTH_ERRORS),)).fetchall())
    return [c for c in settings['connections'] if c['id'] not in blocked and c['enabled'] and c.get('credential_file')
            and c['access_type'] == 'subscription']


def parse_arm(text):
    provider, model, effort = text.split(':')
    return {'arm': text, 'provider': provider, 'model': model, 'effort': effort,
            'reasoning': { {'anthropic':'effort','openai':'reasoning.effort'}.get(provider,'reasoning_effort'): effort}}


def call(arm, connection, item, repeat):
    data = json.loads((OUT / 'requests' / (item['item'].replace(':', '_') + '.json')).read_bytes())
    call_id = str(uuid.uuid4())
    record = {'call': call_id, 'arm': arm['arm'], 'item': item['item'], 'task': item['task'], 'repeat': repeat,
              'promptSha256': data.get('promptSha256')}
    started = time.time()
    from rockingest_engine.inference_capture import observe
    from climbing_ingest_worker.agent_runtime import reported_usage
    pending_bytes=b'';native_usage={}
    def observe_usage(data):
        nonlocal pending_bytes,native_usage
        pending_bytes+=data if isinstance(data,bytes) else data.encode()
        lines=pending_bytes.split(b'\n');pending_bytes=lines.pop()
        for line in lines:
            try:event=json.loads(line)
            except (ValueError,UnicodeError):continue
            if isinstance(event,dict) and event.get('usage'):
                native_usage=reported_usage(event['usage'])
    try:
        with disposable_codex_directory(prefix='bench-call-') as directory:
            images, prompt = prepare_call_directory(directory, connection, data['prompt'],
                image_blob=data.get('image'),image_blobs=data.get('images') or None,
                structured_input=data['structuredInput'])
            agent = AgentRequest(task=data.get('task','topo_extraction'), prompt=prompt, job_id='bench-' + call_id, cwd=directory,
                                 timeout_seconds=LIMITS['callSeconds'], images=images, output_schema=data['schema'],
                                 reasoning_settings=arm['reasoning'], max_output_tokens=LIMITS['outputTokens'])
            # Preserve the old graph transport when comparing it with the scoped
            # protocol. Checkpoints belong to this bench, never its source store.
            evidence_root=os.environ['ENGINE_EVIDENCE_DIR']
            os.environ['ENGINE_EVIDENCE_DIR']=str(OUT/'artifacts'/call_id)
            try:
                with inference_admission.admission(), observe(observe_usage):
                    text, usage = subscription(connection, arm['model'], agent,
                        partial(openai_subscription,artifact_output=bool(data.get('responseTransport'))))
            finally:os.environ['ENGINE_EVIDENCE_DIR']=evidence_root
        record.update(state='succeeded', usage=usage or native_usage)
        (OUT / 'outputs').mkdir(exist_ok=True)
        (OUT / 'outputs' / (call_id + '.txt')).write_text(text)
        try:
            strict_json(repeated_answer(text)); record['validJson'] = True
        except Exception:
            record['validJson'] = False
    except inference_admission.Deferred as error:
        record.update(state='deferred',error='host_admission_deferred',admissionReason=str(error),retryable=False)
    except AgentError as error:
        record.update(state='failed', error=error.error_code, retryable=bool(getattr(error, 'retryable', False)),
                      retryAfter=getattr(error, 'retry_after_seconds', 0))
    except Exception as error:  # a bench bug or client crash; keep the type only
        record.update(state='failed', error='bench_' + type(error).__name__)
        print('bench_error:'+type(error).__name__,file=sys.stderr)
    if pending_bytes:observe_usage(b'\n')
    if native_usage and not record.get('usage'):record['usage']=native_usage
    record['usageKnown']=all(key in (record.get('usage') or {}) for key in ('input_tokens','output_tokens')) or record.get('error') in (
        *AUTH_ERRORS,'agent_credential_busy','host_admission_deferred')
    record.update(startedAt=started, seconds=round(time.time() - started, 2))
    write_json(OUT/'receipts'/(call_id+'.json'),record)
    return record


def child_identity(uid):
    os.environ['CODEX_CHILD_UID'] = os.environ['CODEX_CHILD_GID'] = str(uid)


def run(args):
    arms = [parse_arm(text) for text in args.arms]
    if len(arms)>2:raise SystemExit('at most two native inference workers')
    available = connections()
    chosen = {}
    for arm in arms:
        match = [c for c in available if c['provider'] == arm['provider']
                 and access_checked(c,arm['model'],arm['reasoning'],True)]
        if not match: raise SystemExit(f'no enabled subscription connection for {arm["provider"]}')
        chosen[arm['arm']] = match[0]
    items = [json.loads(line) for line in (OUT / 'items.jsonl').read_text().splitlines()]
    if args.only: items = [i for i in items if i['item'].startswith(tuple(args.only))]
    if args.sample < 1:  # a fixed, arm-independent subset (e.g. half the items for a second effort tier)
        items = [i for i in items if int(hashlib.sha256(i['item'].encode()).hexdigest(), 16) % 1000 < args.sample * 1000]
    plan = [(item, repeat) for item in items for repeat in range(args.repeats)]
    random.Random(args.seed).shuffle(plan)
    if args.limit: plan = plan[:args.limit]
    log = OUT / 'calls.jsonl'
    recorded={json.loads(line)['call'] for line in log.read_text().splitlines() if json.loads(line).get('call')} if log.exists() else set()
    # Recover a completed child if the parent stopped while waiting for its pair.
    for path in sorted((OUT/'receipts').glob('*.json')):
        receipt=json.loads(path.read_bytes())
        if receipt['call'] not in recorded:
            append(log,{**receipt,'recoveredReceipt':True});recorded.add(receipt['call'])
    done = set()
    if log.exists():
        for line in log.read_text().splitlines():
            r = json.loads(line)
            if r.get('error')!='host_admission_deferred' and (r['state'] == 'succeeded' or not r.get('retryable')):
                done.add((r['arm'], r['item'], r['repeat']))
    # Each arm gets its own process and child UID, like the engine's separate inference workers:
    # the runtime reaps every process of its child UID after a call, which would kill a concurrent call.
    context = multiprocessing.get_context('fork')
    pools = {arm['arm']: concurrent.futures.ProcessPoolExecutor(1, mp_context=context, initializer=child_identity,
                                                                initargs=(62010 + index,))
             for index, arm in enumerate(arms)}
    disabled=set();deferred=False
    for item, repeat in plan:
        pending = [arm for arm in arms if arm['arm'] not in disabled and (arm['arm'], item['item'], repeat) not in done]
        for attempt in range(3):
            if not pending: break
            # A pair starts together, so both models see the same host and network conditions.
            futures = {pools[arm['arm']].submit(call, arm, chosen[arm['arm']], item, repeat):arm for arm in pending}
            outcomes={}
            for future in concurrent.futures.as_completed(futures):
                arm=futures[future];result=future.result();outcomes[arm['arm']]=result
                append(log, {**result, 'attempt': attempt})
                print(json.dumps({key: result.get(key) for key in ('arm', 'item', 'state', 'error', 'seconds')}), flush=True)
                if result.get('error') in (*AUTH_ERRORS,'subscription_rate_limited','host_admission_deferred'):
                    disabled.add(arm['arm'])
                deferred=deferred or result.get('error')=='host_admission_deferred'
            results=[outcomes[arm['arm']] for arm in pending]
            pending = [arm for arm, result in zip(pending, results)
                       if arm['arm'] not in disabled and result['state'] == 'failed' and result.get('retryable')]
            waits = [r.get('retryAfter') or 0 for r in results if r['state'] == 'failed' and r.get('retryable')]
            if pending: time.sleep(min(3600, max(30, *waits)))
    for pool in pools.values():pool.shutdown(wait=True)
    if deferred:raise SystemExit(75)


# ---------------------------------------------------------------- score

def prepare_reconciliation_reviews(args):
    from rockingest_engine import field_reconciliation as fields
    from rockingest_engine.field_reconciliation_work import native_request
    items=[json.loads(line) for line in (OUT/'items.jsonl').read_text().splitlines()]
    originals={i['item']:i for i in items};known=set(originals);added=[]
    for call_record in [json.loads(line) for line in (OUT/'calls.jsonl').read_text().splitlines()]:
        if call_record['state']!='succeeded' or call_record['task']!='reconciliation':continue
        original=originals[call_record['item']]
        source=json.loads((OUT/'requests'/(original['item'].replace(':','_')+'.json')).read_bytes())['structuredInput']['source']
        try:
            proposal=strict_json(repeated_answer((OUT/'outputs'/(call_record['call']+'.txt')).read_text()))
            graph=fields.proposal_graph(proposal,source)
        except Exception:continue
        required=sorted(fields.dependencies(proposal,graph,source))
        graph_digest=hashlib.sha256(canonical(graph)).hexdigest()
        identifier='reconcile-review:'+call_record['call']+':'+graph_digest[:16]
        if identifier in known:continue
        item={**original,'item':identifier,'task':'reconciliation_review','parentCall':call_record['call'],
              'required':required,'proposalDigest':hashlib.sha256(canonical(proposal)).hexdigest(),
              'graphDigest':graph_digest}
        data=native_request({'kind':'review_interpretation','input':{'targets':required}},source,proposal,graph)
        data['promptSha256']=hashlib.sha256(data['prompt'].encode()).hexdigest()
        write_json(OUT/'requests'/(identifier.replace(':','_')+'.json'),data);added.append(item);known.add(identifier)
    for item in added:append(OUT/'items.jsonl',item)
    print(json.dumps({'independentReconciliationReviews':len(added)}))

def score(args):
    items = {json.loads(line)['item']: json.loads(line) for line in (OUT / 'items.jsonl').read_text().splitlines()}
    calls = [json.loads(line) for line in (OUT / 'calls.jsonl').read_text().splitlines()]
    gold = {source: [json.loads(line) for line in (GOLD / name).read_text().splitlines() if line.strip()]
            for source, name in SOURCES.items()}
    results = OUT / 'scores.jsonl'
    results.unlink(missing_ok=True)
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        roots = {str(r['id']): r for r in db.execute('SELECT * FROM interpretation_units').fetchall()}
        for record in calls:
            if record['state'] != 'succeeded': continue
            item = items[record['item']]
            result = {'call': record['call'], 'arm': record['arm'], 'item': record['item'], 'task': item['task'],
                      'repeat': record['repeat']}
            try:
                output = strict_json(repeated_answer((OUT / 'outputs' / (record['call'] + '.txt')).read_text()))
                data = json.loads((OUT / 'requests' / (item['item'].replace(':', '_') + '.json')).read_bytes())
                if item['task'] == 'extraction':
                    from rockingest_engine.interpretation import locate_entries
                    root = roots[item['root']]
                    packet = json.loads(blobs.read(root['evidence_blob']))
                    graph = k.bind_coverage(k.salvage(output), packet)
                    graph = locate_entries(graph, packet)
                    facts = bench_facts.facts(root, graph, packet)
                    wanted = [r for r in gold[item['source']] if r.get('page') in item['pages']]
                    report = gold_eval.score(wanted, facts)
                    result.update(structuralFindings=len(k.validate(graph, packet)), facts=len(facts),
                                  classes=report['classes'], safety=report['safety'],
                                  extraSubjects=report['extraSubjects']['count'],
                                  duplicateIdentities=report['fragmentation']['duplicateIdentities'])
                elif item['task'] == 'review':
                    result.update(falseRejections=review_seeds.false_rejections(output, item['required'], item.get('expectation')))
                    if item.get('expectation'):
                        result.update(review_seeds.detected(output, item['expectation']), seed=item['expectation']['seed'])
                elif item['task'] == 'repair':
                    graph = json.loads((OUT / 'graphs' / (item['item'].replace(':', '_') + '.json')).read_bytes())
                    patched = k.apply_patch(graph, output, data['structuredInput']['baseRevision'])
                    seeded_id = item['expectation']['restore']['record']['id']
                    result.update(restored=review_seeds.restored(patched, item['expectation']),
                                  collateral=review_seeds.collateral(graph, patched, seeded_id),
                                  seed=item['expectation']['seed'])
                elif item['task']=='reconciliation':
                    from rockingest_engine.field_reconciliation import proposal_graph
                    graph=proposal_graph(output,data['structuredInput']['source'])
                    result.update(structurallyValid=True,claims=len(graph['claims']),
                                  outcome=output['outcome'],semanticAccepted=None,requiresIndependentReview=True)
                elif item['task']=='reconciliation_legacy':
                    result.update(structuralFindings=len(k.validate(output,data['structuredInput']['source'])),
                                  semanticAccepted=None,requiresIndependentReview=True)
                elif item['task']=='reconciliation_review':
                    import jsonschema
                    from rockingest_engine.field_reconciliation import REVIEW
                    jsonschema.validate(output,REVIEW)
                    checks={c['target']:c['status'] for c in output['checks']}
                    accepted=(output['inputDigest']==item['inputDigest'] and output['proposalDigest']==item['proposalDigest']
                        and len(checks)==len(output['checks']) and set(checks)==set(item['required'])
                        and all(s=='accepted' for s in checks.values()))
                    pinned=item.get('graphDigest')==hashlib.sha256(canonical(data['structuredInput']['candidate'])).hexdigest()
                    result.update(parentCall=item['parentCall'],semanticAccepted=accepted if pinned else None,
                                  graphDigest=item.get('graphDigest'),
                                  checksRequired=len(item['required']),checksReturned=len(checks))
                result['scored'] = True
            except Exception as error:
                result.update(scored=False, error=type(error).__name__)
            append(results, result)
    print(json.dumps({'scored': sum(1 for _ in results.open())}))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    sub = commands.add_parser('prepare')
    sub.add_argument('--seed', type=int, default=20261020)
    sub.add_argument('--seeded', type=int, default=40)
    sub.add_argument('--repairs', type=int, default=20)
    sub.add_argument('--floor', type=int, default=10)
    sub = commands.add_parser('run')
    sub.add_argument('arms', nargs='+')
    sub.add_argument('--only', nargs='*')
    sub.add_argument('--limit', type=int)
    sub.add_argument('--repeats', type=int, default=1)
    sub.add_argument('--sample', type=float, default=1.0)
    sub.add_argument('--seed', type=int, default=20261020)
    commands.add_parser('score')
    commands.add_parser('prepare-reconciliation-reviews')
    args = parser.parse_args()
    {'prepare': prepare, 'run': run, 'score': score,
     'prepare-reconciliation-reviews':prepare_reconciliation_reviews}[args.command](args)


if __name__ == '__main__':
    main()

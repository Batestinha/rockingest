"""Trusted database/oracle side of the independent host parser consumer.

Invoked in the installed engine container, never imported from a candidate.
Only the separate native worker proposes code. This module grants no human
approval, delivery or production deployment authority.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

from psycopg.types.json import Jsonb
from climbing_ingest_worker.parser_patch_contract import validate, replacements, ALLOWED, IMPLEMENTATION, VERSION
from climbing_ingest_worker.component_registry import allowed_paths, COMPONENTS, TESTS, family, affected_components
from climbing_ingest_worker.component_contract import FIXTURE_SCHEMA, require_protected, judge as judge_component

from . import blobs
from .db import audit, canonical, connect, stable_id
from .parser_candidates import parser_identity
from .parser_repair import MAX_ATTEMPTS

LEASE_SECONDS = 1800


def identity(value, pattern, code):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(code)
    return value


def active(db):
    row = db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchone()
    if not row:
        raise ValueError('parser_release_not_commissioned')
    return row


def fenced(db, args, states):
    job = db.execute('SELECT *,lease_until>now() lease_live FROM parser_improvement_jobs WHERE id=%s FOR UPDATE',
                     (args['jobId'],)).fetchone()
    if (not job or job['state'] not in states or not job['lease_live'] or job['lease_owner'] != args['owner']):
        raise ValueError('parser_controller_stale_lease')
    if active(db)['commit_sha'] != args['baseCommit']:
        raise ValueError('parser_controller_stale_base')
    return job


def transition(db, job, state, error=None):
    db.execute('''UPDATE parser_improvement_jobs SET state=%s,error_code=%s,lease_owner=NULL,
        lease_until=NULL,updated_at=now() WHERE id=%s''', (state, error, job['id']))
    audit(db, None, 'parser.'+state, job['id'], {'errorCode': error, 'attempts': job['attempts']})


def commission(db, args):
    """Initial exact image registration, only while processing is paused."""
    if not db.execute('SELECT paused FROM settings WHERE id=1 FOR UPDATE').fetchone()['paused']:
        raise ValueError('parser_commission_requires_pause')
    current = db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchone()
    parser = parser_identity()
    commit = identity(args['commit'], r'[0-9a-f]{40}', 'parser_commit_invalid')
    image = identity(args['image'], r'sha256:[0-9a-f]{64}', 'parser_image_invalid')
    if current:
        if (current['commit_sha'], current['image_id'], current['code_sha256']) != (commit,image,parser['codeSha256']):
            raise ValueError('parser_already_commissioned')
        return {'commissioned': True, 'parser': parser}
    receipt = {'contract': 'engine-parser-release.v1', 'kind': 'initial', 'commit': commit,
               'imageId': image, 'parser': parser}
    db.execute('''INSERT INTO parser_releases(id,parser_version,code_sha256,commit_sha,image_id,receipt_blob)
        VALUES(%s,%s,%s,%s,%s,%s)''', (stable_id('parser-release',commit,image),parser['version'],
          parser['codeSha256'],commit,image,blobs.put(canonical(receipt))))
    db.execute('UPDATE settings SET parser_improvement_enabled=true WHERE id=1')
    if args.get('visual'):
        from .parser_visual import available
        if not available():raise ValueError('parser_visual_runtime_missing')
        db.execute('UPDATE settings SET parser_visual_enabled=true WHERE id=1')
    audit(db,None,'parser.commissioned',None,receipt)
    return {'commissioned': True, 'parser': parser}


def claim(db, args):
    setting = db.execute('SELECT paused,parser_improvement_enabled FROM settings WHERE id=1').fetchone()
    if not setting['parser_improvement_enabled']:
        return None
    # Explicit dry qualification may inspect/verify while paused; native repair
    # remains governed by the normal engine pause and connection settings.
    if setting['paused'] and not args.get('whilePaused', False):
        return None
    release = active(db)
    db.execute("SELECT pg_advisory_xact_lock(hashtext('engine-parser-controller'))")
    db.execute("""UPDATE parser_improvement_jobs SET state='needs_baseline',retry_at=NULL
        WHERE state='waiting_evidence' AND base_commit IS DISTINCT FROM %s""",(release['commit_sha'],))
    if db.execute('SELECT 1 FROM parser_improvement_jobs WHERE lease_until>now() LIMIT 1').fetchone():
        return None
    job = db.execute('''SELECT * FROM parser_improvement_jobs
        WHERE state IN ('needs_baseline','preparing','needs_verification','verifying','promotion_queued')
        AND (retry_at IS NULL OR retry_at<=now()) AND (lease_until IS NULL OR lease_until<=now())
        ORDER BY CASE WHEN state='promotion_queued' THEN 0 WHEN state IN ('needs_verification','verifying') THEN 1 ELSE 2 END,
                 created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED''').fetchone()
    if not job:
        return None
    stage = ('preparing' if job['state'] in ('needs_baseline','preparing') else
             'verifying' if job['state'] in ('needs_verification','verifying') else 'promotion_queued')
    if stage!='preparing' and job['base_commit'] != release['commit_sha']:
        transition(db, job, 'needs_baseline', 'parser_base_advanced')
        return None
    # Previously passed regressions and promoted triggers are immutable CAS
    # fixtures. Never disclose this set to the native patch generator.
    protected = job['protected_fixtures'] if stage!='preparing' else [r['fixture_blob'] for r in
        db.execute('SELECT fixture_blob FROM parser_regressions WHERE fixture_blob<>%s ORDER BY fixture_blob',
                   (job['fixture_blob'],)).fetchall()]
    if stage=='preparing':
        for fixture in json.loads(Path(__file__).with_name('parser_regressions.json').read_text()):
            sha=blobs.put(canonical(fixture))
            if sha not in protected and sha!=job['fixture_blob']:protected.append(sha)
        if job['component']!='text_candidates':
            trigger=json.loads(blobs.read(job['fixture_blob']))
            binding=db.execute('SELECT * FROM parser_source_bindings WHERE version_id=%s',
                               (trigger['request']['evidence']['versionId'],)).fetchone()
            if binding and not trigger.get('sourceWorkId'):
                trigger.update(sourceWorkId=binding['source_work_id'],editionAssertionId=binding['edition_assertion_id'])
                job['fixture_blob']=blobs.put(canonical(trigger))
                db.execute('UPDATE parser_improvement_jobs SET fixture_blob=%s WHERE id=%s',(job['fixture_blob'],job['id']))
            selected=[]
            for sha in protected:
                fixture=json.loads(blobs.read(sha))
                if fixture.get('schemaVersion')==FIXTURE_SCHEMA:
                    context=db.execute('SELECT * FROM parser_source_bindings WHERE version_id=%s',
                        (fixture['request']['evidence']['versionId'],)).fetchone()
                    if context:
                        fixture.update(sourceWorkId=context['source_work_id'],editionAssertionId=context['edition_assertion_id'],partition='held_out')
                    if fixture.get('sourceWorkId')==trigger.get('sourceWorkId') or fixture['partition']=='trigger':
                        fixture['partition']='regression'
                    sha=blobs.put(canonical(fixture))
                selected.append(sha)
            protected=selected
            try:require_protected([trigger,*[json.loads(blobs.read(s)) for s in protected]],job['component'],
                                  affected=affected_components(job['component']))
            except ValueError as error:
                transition(db,job,'waiting_evidence',str(error))
                db.execute('UPDATE parser_improvement_jobs SET base_commit=%s WHERE id=%s',(release['commit_sha'],job['id']))
                return None
    db.execute('''UPDATE parser_improvement_jobs SET state=%s,lease_owner=%s,
        base_commit=CASE WHEN %s='preparing' THEN %s ELSE base_commit END,
        lease_until=now()+(%s*interval '1 second'),updated_at=now() WHERE id=%s''',
        (stage,args['owner'],stage,release['commit_sha'],LEASE_SECONDS,job['id']))
    return {'jobId': str(job['id']), 'owner': args['owner'], 'stage': stage, 'component':job['component'],
            'allowedPaths':sorted(allowed_paths(job['component'])),
            'tests':list(TESTS[family(job['component'])])+['test_component_contract.py'] if job['component']!='text_candidates' else [],
            'baseCommit': release['commit_sha'], 'baseImage': release['image_id'],
            'baseParser': release['code_sha256'], 'fixtureBlob': job['fixture_blob'],
            'fixtures': [json.loads(blobs.read(sha)) for sha in [job['fixture_blob'],*protected]],
            'protectedBlobs': protected, 'attempts': job['attempts'], 'patchBlob': job['patch_blob'],
            'patch': json.loads(blobs.read(job['patch_blob'])) if stage!='preparing' else None,
            'request': json.loads(blobs.read(job['request_blob'])) if stage!='preparing' else None,
            'promotion': json.loads(blobs.read(job['promotion_blob'])) if job['promotion_blob'] else None}


def judge(args):
    from .parser_evaluation import text_case
    fixtures, outputs = args['fixtures'], args['outputs']
    if len(fixtures)!=len(outputs) or not fixtures:
        raise ValueError('parser_evaluation_output_count')
    reports = []
    for fixture, candidates in zip(fixtures, outputs):
        if fixture.get('schemaVersion')==FIXTURE_SCHEMA:
            reports.append(judge_component(fixture,candidates))
            continue
        reports.append(text_case(fixture, candidates))
    return {'contract':'engine-parser-evaluation.v1', 'fixtureBlobs':[blobs.put(canonical(f)) for f in fixtures],
            'outputBlob':blobs.put(canonical(outputs)), 'cases': reports,
            'ok': all(r['ok'] for r in reports)}


def prepare(db, args):
    from .parser_evaluation import protected_failure_kinds
    job = fenced(db,args,('preparing',))
    report = args['evaluation']
    if report['fixtureBlobs'][0]!=job['fixture_blob'] or len(report['cases'])<3:
        raise ValueError('parser_protected_fixtures_required')
    # The trusted seed corpus includes positive and negative cases; source
    # regressions accumulate on top. A later verified fixture can expose a
    # regression in the installed parser. Blocking repair on that failure
    # would make every job wait for a release that no job can produce.
    # Retain the failed baseline and disclose only its aggregate failure count.
    # verified() rejects new protected failures; it cannot demand that a blind
    # patch fix hidden cases the installed parser already fails (2026-10-24:
    # one pre-existing citation failure rejected every job for hours).
    if report['cases'][0]['ok']:
        transition(db,job,'not_reproducible')
        return {'state':'not_reproducible'}
    source_files=args['sourceFiles']
    if set(source_files)!=allowed_paths(job['component']):
        raise ValueError('parser_source_files_invalid')
    request={'contract':'engine-parser-repair.v1','baseCommit':args['baseCommit'],
             'component':job['component'],
             'sourceFiles':source_files,'sourceHashes':{p:hashlib.sha256(v.encode()).hexdigest() for p,v in source_files.items()},
             'trigger':json.loads(blobs.read(job['fixture_blob'])),
             'baseline':report['cases'][0],
             'baselineProtectedFailures':sum(not c['ok'] for c in report['cases'][1:]),
             'baselineProtectedFailureKinds':protected_failure_kinds(report['cases'][1:]),
             'attemptsUsed':job['attempts']}
    db.execute('''UPDATE parser_improvement_jobs SET base_commit=%s,request_blob=%s,baseline_blob=%s,
        protected_fixtures=%s,patch_blob=NULL,verification_blob=NULL,promotion_blob=NULL WHERE id=%s''',
        (args['baseCommit'],blobs.put(canonical(request)),blobs.put(canonical(report)),
         Jsonb(report['fixtureBlobs'][1:]),job['id']))
    state='ready_for_repair' if job['attempts']<MAX_ATTEMPTS else 'failed'
    transition(db,job,state,'parser_attempt_budget_exhausted' if state=='failed' else None)
    return {'state':state}


def verified(db, args):
    from .parser_evaluation import protected_failure_kinds
    job=fenced(db,args,('verifying','promotion_queued'))
    request=json.loads(blobs.read(job['request_blob']))
    payload=json.loads(blobs.read(job['patch_blob']))
    version=validate(payload,request)
    files=replacements(payload,request)
    expected_identity=parser_identity(files)
    report=args['evaluation']
    if report['fixtureBlobs']!=[job['fixture_blob'],*job['protected_fixtures']] or args['patchBlob']!=job['patch_blob']:
        raise ValueError('parser_verification_binding')
    # Without a retained baseline every protected case must pass, as before.
    baseline=json.loads(blobs.read(job['baseline_blob'])) if job['baseline_blob'] else None
    if baseline and baseline['fixtureBlobs']!=report['fixtureBlobs']:
        raise ValueError('parser_verification_binding')
    before=baseline['cases'][1:] if baseline else [{'ok':True}]*(len(report['cases'])-1)
    regressed=[i for i,(old,new) in enumerate(zip(before,report['cases'][1:]),1) if old['ok'] and not new['ok']]
    preexisting=sum(not old['ok'] and not new['ok'] for old,new in zip(before,report['cases'][1:]))
    receipt={'evaluation':report,'patchBlob':job['patch_blob'],'baseCommit':job['base_commit'],
             'testsPassed':bool(args['testsPassed']), 'parserVersion':version,
             'parserCodeSha256':expected_identity['codeSha256'], 'parserIdentity':expected_identity,
             'acceptance':'trigger-fixed-no-new-protected-failures-v1','newProtectedFailures':len(regressed),
             'preexistingProtectedFailures':preexisting,
             'accepted':bool(report['cases'][0]['ok'] and not regressed and args['testsPassed'])}
    db.execute('UPDATE parser_improvement_jobs SET verification_blob=%s WHERE id=%s',
               (blobs.put(canonical(receipt)),job['id']))
    if not receipt['accepted']:
        # Bounded resynthesis with feedback from the independent verifier.
        # Paid native output and every rejected verification remain in CAS/audit.
        request['previousFailure']={'trigger':report['cases'][0],
            'protectedFailures':sum(not r['ok'] for r in report['cases'][1:]),
            'protectedFailureKinds':protected_failure_kinds(report['cases'][1:]),'newProtectedFailures':len(regressed),
            'newProtectedFailureKinds':protected_failure_kinds([report['cases'][i] for i in regressed]),
            'testsPassed':bool(args['testsPassed'])}
        request['attemptsUsed']=job['attempts']
        db.execute('UPDATE parser_improvement_jobs SET request_blob=%s WHERE id=%s',
                   (blobs.put(canonical(request)),job['id']))
        state='ready_for_repair' if job['attempts']<MAX_ATTEMPTS else 'failed'
        transition(db,job,state,'parser_regression_failed')
        return {'state':state}
    return {'state':job['state'],'verified':True,'parserVersion':version}


def accepted(verification):
    # Receipts before the no-new-regressions rule recorded only evaluation.ok.
    if 'accepted' in verification:
        return verification['accepted'] is True
    return bool(verification['evaluation']['ok'] and verification['testsPassed'])


def exported(db, args):
    job=fenced(db,args,('verifying',))
    receipt=json.loads(blobs.read(job['verification_blob']))
    if not accepted(receipt):
        raise ValueError('parser_verification_required')
    manifest=args['promotion']
    if (manifest.get('schemaVersion')!='rockingest.parser-promotion.v1' or manifest['runId']!=str(job['id'])
            or manifest['baseCommit']!=job['base_commit']
            or [f['sha256'] for f in manifest['fixtures']]!=[job['fixture_blob'],*job['protected_fixtures']]):
        raise ValueError('parser_promotion_binding')
    db.execute('UPDATE parser_improvement_jobs SET promotion_blob=%s WHERE id=%s',
               (blobs.put(canonical(manifest)),job['id']))
    transition(db,job,'promotion_queued')
    return {'state':'promotion_queued'}


def activate(db,args):
    """Called from the newly built image, after independent image verification.

    Host consumer pauses/drains workers and owns activation. Stale old workers
    fail the parser code fence instead of silently using the old parser.
    """
    if not db.execute('SELECT paused FROM settings WHERE id=1 FOR UPDATE').fetchone()['paused']:
        raise ValueError('parser_activation_requires_pause')
    job=fenced(db,args,('promotion_queued',))
    promotion=json.loads(blobs.read(job['promotion_blob']))
    verification=json.loads(blobs.read(job['verification_blob']))
    parser=parser_identity()
    if (not accepted(verification)
            or parser['version']!=verification['parserVersion'] or parser['codeSha256']!=verification['parserCodeSha256']
            or promotion['candidateCommit']!=args['commit']):
        raise ValueError('parser_release_binding')
    image=identity(args['image'],r'sha256:[a-f0-9]{64}','parser_image_invalid')
    receipt={'contract':'engine-parser-release.v1','kind':'improvement','jobId':str(job['id']),
             'commit':args['commit'],'imageId':image,'parser':parser,'promotionBlob':job['promotion_blob'],
             'verificationBlob':job['verification_blob'],'priorRelease':str(active(db)['id'])}
    db.execute('UPDATE parser_releases SET retired_at=now() WHERE retired_at IS NULL')
    db.execute('''INSERT INTO parser_releases(id,job_id,parser_version,code_sha256,commit_sha,image_id,receipt_blob)
        VALUES(%s,%s,%s,%s,%s,%s,%s)''',(stable_id('parser-release',args['commit'],image),job['id'],
        parser['version'],parser['codeSha256'],args['commit'],image,blobs.put(canonical(receipt))))
    db.execute('INSERT INTO parser_regressions(fixture_blob,extraction_id,revision_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
               (job['fixture_blob'],job['extraction_id'],job['revision_id']))
    transition(db,job,'promoted')
    audit(db,None,'parser.activated',job['id'],receipt)
    return {'state':'promoted','parser':parser,'commit':args['commit'],'image':image}


def visual_upgrade(db,args):
    from .parser_visual import available
    if not db.execute('SELECT paused FROM settings WHERE id=1 FOR UPDATE').fetchone()['paused']:
        raise ValueError('parser_activation_requires_pause')
    if not available():raise ValueError('parser_visual_runtime_missing')
    current=active(db)
    checkpoint_blob=args.get('checkpointBlob') or blobs.put(canonical(args['checkpoint']))
    checkpoint=json.loads(blobs.read(checkpoint_blob))
    commit=identity(args['commit'],r'[a-f0-9]{40}','parser_commit_invalid')
    image=identity(args['image'],r'sha256:[a-f0-9]{64}','parser_image_invalid')
    parser=parser_identity()
    if (current['commit_sha'],current['image_id'],current['code_sha256'])==(commit,image,parser['codeSha256']):
        prior=json.loads(blobs.read(current['receipt_blob']))
        if prior.get('kind')!='visual_integration_baseline' or prior.get('checkpointBlob')!=checkpoint_blob:
            raise ValueError('parser_visual_checkpoint_required')
        return {'commissioned':True,'parser':parser}
    if (not checkpoint.get('backupVerified') or not checkpoint.get('restoreVerified')
            or checkpoint.get('baseImage')!=current['image_id'] or checkpoint.get('commit')!=commit):
        raise ValueError('parser_visual_checkpoint_required')
    if (db.execute("SELECT 1 FROM agent_attempts WHERE state='running' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM parser_visual_runs WHERE state='running' AND lease_until>now()").fetchone()
            or db.execute('SELECT 1 FROM parser_improvement_jobs WHERE lease_until>now()').fetchone()):
        raise ValueError('parser_visual_draining')
    receipt={'contract':'engine-parser-release.v1','kind':'visual_integration_baseline','commit':commit,
        'imageId':image,'parser':parser,'priorRelease':str(current['id']),'checkpointBlob':checkpoint_blob}
    db.execute('UPDATE parser_releases SET retired_at=now() WHERE retired_at IS NULL')
    db.execute('''INSERT INTO parser_releases(id,parser_version,code_sha256,commit_sha,image_id,receipt_blob)
        VALUES(%s,%s,%s,%s,%s,%s)''',(stable_id('parser-release',commit,image),parser['version'],parser['codeSha256'],
        commit,image,blobs.put(canonical(receipt))))
    db.execute('UPDATE settings SET parser_improvement_enabled=true,parser_visual_enabled=true WHERE id=1')
    db.execute("""UPDATE parser_improvement_jobs SET state='needs_baseline',lease_owner=NULL,lease_until=NULL,retry_at=NULL
        WHERE state NOT IN ('promoted','failed','superseded')""")
    audit(db,None,'parser.visual_upgraded',None,receipt)
    return {'commissioned':True,'parser':parser}


def dispatch(args):
    operation=args['operation']
    if operation=='judge':
        return judge(args)
    with connect() as db:
        if operation=='status':
            release=db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchone()
            return {'paused':db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'],
                    'release':dict(release) if release else None}
        if operation in ('visual_claim','visual_complete'):
            from . import parser_visual
            return (parser_visual.claim if operation=='visual_claim' else parser_visual.complete)(db,args)
        if operation=='visual_upgrade':
            return visual_upgrade(db,args)
        if operation=='visual_replay':
            from .parser_visual import prepare as prepare_visual
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(args['interpretationId'],)).fetchone()
            if not row:raise ValueError('parser_visual_root_missing')
            return prepare_visual(db,row,json.loads(blobs.read(row['evidence_blob'])),retrospective=True)
        if operation=='component_observe':
            from .parser_component_feedback import queue
            extraction=db.execute('SELECT * FROM parser_extractions WHERE id=%s',(args['extractionId'],)).fetchone()
            if not extraction or extraction['component'] not in COMPONENTS:raise ValueError('parser_component_unknown')
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(extraction['interpretation_id'],)).fetchone()
            if not row['revision_id']:raise ValueError('parser_component_revision_required')
            if db.execute('SELECT 1 FROM parser_holdouts h JOIN versions v ON v.source_id=h.source_id WHERE v.id=%s',
                          (extraction['version_id'],)).fetchone():raise ValueError('parser_component_holdout')
            return {'observationId':queue(db,extraction,row)}
        if operation=='bind_source_context':
            version=db.execute('SELECT * FROM versions WHERE id=%s',(args['versionId'],)).fetchone()
            receipt=json.loads(blobs.read(args['receiptBlob']))
            if (not version or receipt.get('versionId')!=str(version['id']) or receipt.get('sourceSha256')!=version['sha256']
                    or receipt.get('state')!='verified' or not receipt.get('basis')
                    or any(receipt.get(k)!=args.get(k) for k in ('sourceWorkId','editionAssertionId','evidenceBlob'))
                    or not all(isinstance(args.get(k),str) and 0<len(args[k])<256 for k in ('sourceWorkId','editionAssertionId'))):
                raise ValueError('parser_component_source_context_invalid')
            values=(args['versionId'],args['sourceWorkId'],args['editionAssertionId'],args['evidenceBlob'],args['receiptBlob'])
            blobs.read(args['evidenceBlob'])
            old=db.execute('SELECT * FROM parser_source_bindings WHERE version_id=%s',(args['versionId'],)).fetchone()
            if old and (old['source_work_id'],old['edition_assertion_id'],old['evidence_blob'],old['receipt_blob'])!=values[1:]:
                raise ValueError('parser_component_source_context_immutable')
            db.execute('''INSERT INTO parser_source_bindings(version_id,source_work_id,edition_assertion_id,evidence_blob,receipt_blob)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',values)
            db.execute("UPDATE parser_improvement_jobs SET state='needs_baseline' WHERE state='waiting_evidence' AND component<>'text_candidates'")
            return {'bound':True}
        if operation=='exclude_source':
            source=db.execute('SELECT id FROM sources WHERE id=%s FOR UPDATE',(args['sourceId'],)).fetchone()
            if not source:raise ValueError('parser_source_missing')
            if db.execute('''SELECT 1 FROM parser_extractions e JOIN versions v ON v.id=e.version_id
                WHERE v.source_id=%s LIMIT 1''',(args['sourceId'],)).fetchone():
                raise ValueError('parser_holdout_must_precede_extraction')
            db.execute("INSERT INTO parser_holdouts(source_id,reason) VALUES(%s,'qualification') ON CONFLICT DO NOTHING",(args['sourceId'],))
            audit(db,None,'parser.holdout_frozen',args['sourceId'],{})
            return {'trainingExcluded':True,'sourceId':args['sourceId']}
        if operation=='defer':
            job=fenced(db,args,('preparing','verifying','promotion_queued'))
            state={'preparing':'needs_baseline','verifying':'needs_verification','promotion_queued':'promotion_queued'}[job['state']]
            transition(db,job,state,identity(args['errorCode'],r'[a-z0-9_]{1,100}','parser_error_invalid'))
            db.execute("UPDATE parser_improvement_jobs SET retry_at=now()+interval '5 minutes' WHERE id=%s",(job['id'],))
            return {'state':state}
        if operation=='renew':
            job=fenced(db,args,('preparing','verifying','promotion_queued'))
            db.execute("UPDATE parser_improvement_jobs SET lease_until=now()+(%s*interval '1 second') WHERE id=%s",
                       (LEASE_SECONDS,job['id']))
            return {'renewed':True}
        handlers={'commission':commission,'claim':claim,'prepare':prepare,'verified':verified,
                  'exported':exported,'activate':activate}
        if operation not in handlers:
            raise ValueError('parser_controller_operation_invalid')
        return handlers[operation](db,args)


if __name__=='__main__':
    try:
        print(json.dumps(dispatch(json.load(sys.stdin)),default=str,ensure_ascii=False))
    except Exception as error:
        code=str(error) if isinstance(error,ValueError) and re.fullmatch(r'parser_[a-z_]+',str(error)) else 'parser_controller_error'
        print(json.dumps({'errorCode':code}))
        sys.exit(1)

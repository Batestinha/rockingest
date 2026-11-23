"""Two assembler bundles over the live climbs' own inputs, read-only (contract session, 2026-11-20).

A bundle change (an assembler fix, or the move to a new core) must change only the climbs it means to. For each
climb this rebuilds the input climb_work._complete gives the assembler and runs both bundles on it. Each climb is
counted identical, changed (with the JSON paths that differ) or failed.

The input is built with reads only: the outline as adopted, the sector inventory's decisions as they stand, the
climb's approved (or, under proposal review, open) readings, its media without planning, the owner's snapshot. Where
_complete would first plan work (an outline, an inventory or rock reading not yet done, a retracted or undefined
reading), the climb is reported as not assembled, with the reason. Auto-publish and requirement bookkeeping are
skipped: they change no assembler input.

Fidelity: the OLD bundle's dependencySha256 on this input is compared with the climb's latest stored assembly. A
match shows the read-only input is what production assembled from, for that climb.

Read-only by construction: each source runs in one REPEATABLE READ READ ONLY transaction, which refuses any write, and
ends with txid_current_if_assigned() asserted NULL. DBOS is never launched. One source at a time, gated on host I/O
pressure between sources.
"""
import json
import os
import random
import subprocess
import time
from pathlib import Path

PRESSURE = Path(os.environ.get('TOPOMARE_PRESSURE_STATE', '/run/topomare/pressure-state.json'))
MOST_PATHS = 20
# One read-only transaction per CHUNK climbs, each proven: a snapshot held for a whole large source (Cabo, ~1 h) would
# hold back vacuum for every table that long.
CHUNK = 150


def run_bundle(bundle, value):
    encoded = json.dumps({'operation': 'assembleClimb', 'input': value}, default=str, ensure_ascii=False,
                         separators=(',', ':')).encode()
    result = subprocess.run(['node', '--max-old-space-size=512', str(bundle)], input=encoded, capture_output=True,
                            timeout=120, check=False)
    if result.returncode:
        raise RuntimeError('bundle_failed: ' + result.stderr.decode(errors='replace')[-400:])
    return json.loads(result.stdout)


def differences(old, new, path='', found=None):
    """The JSON paths at which two values differ (at most MOST_PATHS)."""
    found = [] if found is None else found
    if len(found) >= MOST_PATHS:
        return found
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new)):
            if key not in old or key not in new:
                found.append(f'{path}.{key}')
            else:
                differences(old[key], new[key], f'{path}.{key}', found)
    elif isinstance(old, list) and isinstance(new, list) and _keyed(old) and _keyed(new):
        # Records and other lists of identified items are compared by id, so one inserted record is one difference.
        before, after = {i['id']: i for i in old}, {i['id']: i for i in new}
        for key in sorted(set(before) | set(after)):
            if key not in before or key not in after:
                found.append(f'{path}[{key}]' + ('+' if key not in before else '-'))
            else:
                differences(before[key], after[key], f'{path}[{key}]', found)
    elif isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            found.append(f'{path}[len {len(old)}->{len(new)}]')
        for index, (a, b) in enumerate(zip(old, new)):
            differences(a, b, f'{path}[{index}]', found)
    elif old != new:
        found.append(path or '.')
    return found[:MOST_PATHS]


def _keyed(items):
    return bool(items) and all(isinstance(i, dict) and isinstance(i.get('id'), str) for i in items) and \
        len({i['id'] for i in items}) == len(items)


def _placement(db, version, structure, climb, chain):
    """climb_inventory.placement without its planning: None wherever it would first plan a reading."""
    from . import climb_inventory as inventory
    if not structure or not inventory.enabled(db, version['id']):
        return None
    parents = chain.get(str(climb), ())
    if inventory.placed_on_rock(structure, parents):
        return None
    sector = inventory.climb_sector(structure, parents)
    row = inventory.adopted(db, version['id'], sector) if sector else None
    if not row:
        return None
    rock, verification = inventory.current_placement(row, climb)
    if not rock:
        return None
    new = rock in ((row['structure'].get('rocks') or {}).get('rocks') or {})
    if new:
        structure = {**structure, 'legacyRocks': {**structure.get('legacyRocks', {}),
                                                  **{r: sector for r in row['structure']['rocks']['rocks']}}}
    return {'rockId': rock, 'sector': sector, 'verificationId': verification, 'new': new, 'structure': structure}


def _decision(db, version, structure, climb, chain, settled):
    """climb_work.inventory_decision without its planning or held-reading recheck: the decision as it stands."""
    from . import climb_inventory as inventory
    if not structure or settled or not inventory.enabled(db, version['id']):
        return None
    sector = inventory.climb_sector(structure, chain.get(climb, ()))
    row = inventory.adopted(db, version['id'], sector) if sector else None
    decided = inventory.decision(row['structure'], climb) if row else None
    if decided is None or isinstance(decided, str):
        return decided
    return {'sector': sector, 'verificationId': decided[1]}


def climb_input(db, version, job, owner, label, *, media_hook=None):
    """(the assembleClimb input, None) for one climb, read-only as _complete builds it; or (None, why not)."""
    from . import climb_assembly as assembly, climb_proposals as proposals, guide_outline
    from .climb_readiness import settled_subjects
    from .climb_work import context, media, outline_evidence
    from .source_identity import retired_reading, split_of
    review_mode = proposals.mode(db, version['id'])
    reader = proposals.review_rows if review_mode else assembly.approved_rows
    structure = None
    if guide_outline.enabled(db, version['id']):
        adopted = guide_outline.adopted(db, version['id'])
        if not adopted:
            return None, 'guide_outline_pending'
        structure = adopted['structure']
    chain = {}
    subjects, rows = context(db, version['id'], job['subject_id'], structure, chain, reader)
    if retired_reading(db, version['id'], job['subject_id']):
        return None, 'source_definition_pending'
    split = split_of(db, version['id'], job['subject_id'])
    if split and split[0] == str(job['subject_id']):
        return None, 'source_identity_split'
    placed = _placement(db, version, structure, str(job['subject_id']), chain)
    if placed:
        structure = placed['structure']
        more, more_rows = context(db, version['id'], placed['rockId'], structure, chain, reader)
        known = {str(r['revision_id']) for r in rows}
        rows = sorted([*rows, *(r for r in more_rows if str(r['revision_id']) not in known)],
                      key=lambda r: (r['created_at'], str(r['revision_id'])))
        subjects = sorted(set(subjects) | set(more))
    overrides = {}
    evidence_rows, evidence, access = outline_evidence(db, version['id'], structure, subjects)
    if structure:
        overrides = {k: v for k, v in guide_outline.parent_overrides(structure, chain).items() if k in subjects}
    if placed:
        overrides[str(job['subject_id'])] = placed['rockId']
    settled = sorted(settled_subjects(db, version['id'], subjects, approval_optional=bool(review_mode)))
    inventory = {}
    decided = _decision(db, version, structure, str(job['subject_id']), chain, str(job['subject_id']) in settled)
    if isinstance(decided, str):
        return None, decided
    if decided:
        inventory = {str(job['subject_id']): decided}
    if placed and placed['new']:
        inventory[placed['rockId']] = {'sector': placed['sector'], 'verificationId': placed['verificationId'], 'rock': True}
    settled = sorted(set(settled) | set(inventory))
    if not any(r['payload']['sourceSubjectId'] == str(job['subject_id']) and r['payload']['operation'] == 'upsert' for r in rows):
        return None, 'no_current_definition'
    rows = sorted([*rows, *evidence_rows], key=lambda r: (r['created_at'], str(r['revision_id'])))
    climb_media, pending_media = media(db, version, sorted(set(subjects) | set(evidence)), structure, evidence=evidence)
    if media_hook is not None:
        media_hook(sorted(set(subjects) | set(evidence)), structure, evidence)
    raw = [{'sequence': i + 1, 'receivedAt': r['created_at'].isoformat(), 'fact': {
        **r['payload'], 'approval': {'kind': 'system_derivation' if r['automatic'] else 'fact_decision'}}} for i, r in enumerate(rows)]
    return {'climbSubjectId': str(job['subject_id']), 'sourceId': str(version['source_id']), 'rows': raw, 'snapshot': owner,
            'settledSubjectIds': settled, 'photos': climb_media, 'pendingMediaSubjects': pending_media,
            **({'parentOverrides': overrides} if overrides else {}),
            **({'outlineEvidence': evidence} if evidence else {}),
            **({'outlineAccess': access} if access else {}),
            **({'sourceLabel': {k: v for k, v in label.items() if k != 'sourceId'}} if label else {})}, None


def connector_eligible(candidate):
    """Whether train 13's written-directions connector may change this climb: its sector has no footprint and a PRECISE
    or APPROXIMATE point, and an approach of that sector has written directions, no guide line and a parking."""
    records = {r['id']: r for r in candidate.get('records') or ()}
    sector = records.get((candidate.get('access') or {}).get('sectorId'))
    spatial = (sector or {}).get('fields', {}).get('spatial') or {}
    if not sector or spatial.get('footprint') or not spatial.get('point') or spatial.get('precision') not in ('PRECISE', 'APPROXIMATE'):
        return False
    return any(r['fields'].get('kind') == 'APPROACH' and r['fields'].get('sectorId') == sector['id'] and r['fields'].get('parkingId')
               and (r['fields'].get('description') or '').strip() and not (r['fields'].get('sourceAccess') or {}).get('originalLine')
               for r in records.values())


def wait_for_quiet(limit=5.0, pause=30, most=3600):
    """Between sources: wait while host I/O pressure is high (the host's own pressure state, when readable)."""
    waited = 0
    while waited < most:
        try:
            state = json.loads(PRESSURE.read_text())
        except (OSError, ValueError):
            return
        if float(state.get('ioFullAvg10') or 0) < limit:
            return
        time.sleep(pause)
        waited += pause


def candidate_assets(path):
    """A candidate release's climb_assets module, loaded beside the live one inside the live package, so its photos()
    builds the candidate input with the live engine for everything else (train 15: drawn topos are listed READY)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('rockingest_engine.climb_assets_candidate', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PACE = {'file': None, 'pause': 0.0, 'chunk': None}


def paced(clock=time.sleep, read=None):
    """While the host's pace file says PAUSE (b9's pace.sh: Hub activity timeouts, database reads, protected I/O),
    wait; called only between transactions, so no snapshot is held while waiting (2026-11-20: a 150-climb snapshot
    on Cabo starved the Hub activity panel). Returns the seconds waited."""
    path, waited = PACE['file'], 0
    if not path:
        return 0
    def state():
        try:
            return (read or (lambda p: open(p).read()))(path).strip().upper()
        except OSError:
            return 'PAUSE'  # No signal is no permission.
    while not state().startswith('GO'):
        clock(120)
        waited += 120
    return waited


def source_parity(db, version, old, new, *, sample=1.0, seed=20261120, out=None, climbs=None, assets=None, mito=False):
    """Both bundles over one source's climbs, in one read-only transaction. Returns its summary. With assets (a
    candidate climb_assets module), the new bundle reads the input that module's photos() builds, the old bundle the
    live one's; fidelity is judged on the live input only."""
    from . import climb_assembly as assembly
    from .source_labels import labels
    started = time.monotonic()
    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    owner = assembly.snapshot(str(version['source_id']))
    label = next((s for s in labels(db) if s['sourceId'] == str(version['source_id'])), None)
    from .fact_revisions import wire_digest
    jobs = db.execute("""SELECT w.*,a.candidate->>'dependencySha256' stored_sha,a.candidate->'evidenceRevisionIds' stored_evidence,
        a.candidate->>'mediaSha256' stored_media,a.candidate->'dependencies' stored_dependencies,w.completed_generation>=w.generation AS current
        FROM climb_work w LEFT JOIN climb_assemblies a ON a.id=w.assembly_id
        WHERE w.version_id=%s AND w.state NOT IN ('superseded','withdrawn') ORDER BY w.id""", (version['id'],)).fetchall()
    if climbs:
        jobs = [j for j in jobs if str(j['id']) in climbs]
    if sample < 1.0:
        jobs = random.Random(seed).sample(jobs, max(1, round(len(jobs) * sample))) if jobs else []
    summary = {'source': version.get('display_name') or str(version['source_id']), 'versionId': str(version['id']),
               'climbs': len(jobs), 'identical': 0, 'changed': 0, 'failed': 0, 'notAssembled': {}, 'faithful': 0,
               'unfaithful': 0, 'staleAssembly': 0, 'changedNotEligible': 0, 'inputChanged': 0}
    if mito:
        summary.update(archivedHeads=0, archivedParity=0, archivedGuardHeld=0)

    def proven():
        if db.execute('SELECT txid_current_if_assigned() IS NULL AS clean').fetchone()['clean'] is not True:
            raise RuntimeError('parity_wrote: this source transaction was assigned a transaction id')
        db.rollback()
    chunk = PACE['chunk'] or CHUNK
    for index, job in enumerate(jobs):
        if index and index % chunk == 0:
            proven()
            paced()
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        if PACE['pause']:
            time.sleep(PACE['pause'])
        calls = []
        try:
            value, why = climb_input(db, version, job, owner, label, media_hook=lambda *a: calls.append(a))
        except Exception as error:  # a write attempted here is refused by the read-only transaction
            summary['failed'] += 1
            _emit(out, {'climb': str(job['id']), 'failed': 'input: ' + str(error)[:300]})
            db.rollback()
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            continue
        if value is None:
            summary['notAssembled'][why] = summary['notAssembled'].get(why, 0) + 1
            continue
        candidate = value
        if assets is not None and calls:
            # Only the media differ: the same media() call with the candidate's photos(), on the same snapshot.
            from unittest.mock import patch
            from . import climb_assets as live_assets
            from .climb_work import media
            subjects, structure, evidence = calls[-1]
            try:
                with patch.object(live_assets, 'photos', assets.photos):
                    photos, pending = media(db, version, subjects, structure, evidence=evidence)
            except Exception as error:
                summary['failed'] += 1
                _emit(out, {'climb': str(job['id']), 'failed': 'candidate media: ' + str(error)[:300]})
                db.rollback()
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                continue
            candidate = {**value, 'photos': photos, 'pendingMediaSubjects': pending}
            if json.dumps([photos, pending], sort_keys=True, default=str) != json.dumps(
                    [value['photos'], value['pendingMediaSubjects']], sort_keys=True, default=str):
                summary['inputChanged'] += 1
        historical = None
        if mito:
            from .mito_archived_context import archived_context
            historical = archived_context(db, version, str(job['subject_id']), owner)
            if historical:
                summary['archivedHeads'] += 1
                candidate = {**candidate, 'archivedContext': historical}
        try:
            before, after = run_bundle(old, value), run_bundle(new, candidate)
        except Exception as error:
            summary['failed'] += 1
            _emit(out, {'climb': str(job['id']), 'failed': str(error)[:300]})
            continue
        if historical:
            expected = set(historical['contextIds'])
            actual = {r['id'] for r in after['records'] if r['fields']['kind'] in ('REGION', 'AREA', 'SECTOR')}
            guard = sorted(set(assembly.unresolved_context_identity(after, owner, version['source_id'])
                               + assembly.reparented_existing(after, owner)))
            expected_records = {r['record']['id']: r['record'] for r in owner['records']}
            changed_parents = [r['id'] for r in after['records'] if r['id'] in expected
                               and r['fields'].get('parentId') != expected_records[r['id']].get('parentId')]
            same = after['id'] == historical['climbId'] and expected == actual and not changed_parents
            summary['archivedParity'] += int(same)
            summary['archivedGuardHeld'] += int(bool(guard))
            _emit(out, {'climb': str(job['id']), 'ownerClimb': historical['climbId'],
                        'exactHistoricalContext': same, 'missing': sorted(expected - actual),
                        'added': sorted(actual - expected), 'changedParents': sorted(changed_parents),
                        'identityGuards': guard, 'candidateErrors': after.get('errors', [])})
        # Fidelity only where the stored assembly is the climb's latest: nothing changed since it was assembled.
        if job['stored_sha'] and not job['current']:
            summary['staleAssembly'] += 1
        elif job['stored_sha']:
            # The stored dependencySha256 is the compiled digest folded with the PREPARED records
            # (climb_assembly.persist_candidate), so it is not the bundle's output: what is compared is the input's own
            # identity as _complete records it (evidence revisions, media) and the old bundle's dependencies.
            dependencies = sorted(before.get('dependencies') or ())
            evidence = sorted(str(r['fact'].get('revisionId')) for r in value['rows'] if r['fact'].get('sourceSubjectId') in set(dependencies))
            media = wire_digest([m for m in value['photos'] if m.get('subjectId') in set(dependencies)])
            checks = {'evidence': evidence == sorted(job['stored_evidence'] or ()), 'media': media == job['stored_media'],
                      'dependencies': dependencies == sorted(job['stored_dependencies'] or ())}
            summary['faithful' if all(checks.values()) else 'unfaithful'] += 1
            if not all(checks.values()):
                _emit(out, {'climb': str(job['id']), 'subject': str(job['subject_id']), 'unfaithful': [k for k, v in checks.items() if not v],
                            'state': job['state'], 'media': sorted(json.dumps(m, sort_keys=True, default=str)[:400]
                                                                   for m in value['photos'] if m.get('subjectId') in set(dependencies))})
        if json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True):
            summary['identical'] += 1
            continue
        summary['changed'] += 1
        eligible = connector_eligible(before)
        summary['changedNotEligible'] += 0 if eligible else 1
        _emit(out, {'climb': str(job['id']), 'subject': str(job['subject_id']), 'changed': differences(before, after),
                    'connectorEligible': eligible})
    proven()
    summary['readOnlyProven'] = True
    summary['seconds'] = round(time.monotonic() - started, 1)
    return summary


def _emit(out, line):
    if out is not None:
        out.write(json.dumps(line, ensure_ascii=False, default=str) + '\n')
        out.flush()


def main(argv=None):
    import argparse
    import sys
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--old', required=True, help='the current assembler bundle (assembler.mjs)')
    parser.add_argument('--new', required=True, help='the candidate assembler bundle')
    parser.add_argument('--source', action='append', default=[], help='a source run in full (display name); repeatable')
    parser.add_argument('--sample-rest', type=float, default=0.0, help='fraction of every other live source sampled')
    parser.add_argument('--seed', type=int, default=20261120)
    parser.add_argument('--climb', action='append', default=[], help='only these climb_work ids (with --source)')
    parser.add_argument('--skip', action='append', default=[], help='a source already compared (display name); repeatable')
    parser.add_argument('--new-assets', help="a candidate release's climb_assets.py: the new bundle reads its input")
    parser.add_argument('--sample', action='append', default=[], help='NAME=FRACTION: this source at its own fraction; repeatable')
    parser.add_argument('--chunk', type=int, help='climbs per read-only transaction (default %d)' % CHUNK)
    parser.add_argument('--pause', type=float, default=0.0, help='seconds between climbs')
    parser.add_argument('--pace-file', help='a file the host writes GO or PAUSE into; read between transactions')
    parser.add_argument('--mito-archived-context', action='store_true',
                        help='compare the exact reviewed Mito Alentejano edition using the candidate identity binding')
    args = parser.parse_args(argv)
    if args.mito_archived_context and (args.source or args.sample or args.skip or args.sample_rest):
        parser.error('--mito-archived-context already scopes the exact source and edition')
    summaries = []
    with connect() as db:
        db.execute('SET default_transaction_read_only=on')
        versions = db.execute("""SELECT v.*,s.display_name FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.current AND s.retired_at IS NULL ORDER BY s.display_name""").fetchall()
        db.rollback()
    assets = candidate_assets(args.new_assets) if args.new_assets else None
    PACE.update(file=args.pace_file, pause=args.pause, chunk=args.chunk)
    fractions = {name: float(fraction) for name, fraction in (item.rsplit('=', 1) for item in args.sample)}
    if args.mito_archived_context:
        from .mito_archived_context import EDITION, SOURCE, SOURCE_HASH
        versions = [v for v in versions
                    if (str(v['source_id']), str(v['id']), v['sha256']) == (SOURCE, EDITION, SOURCE_HASH)]
        if len(versions) != 1:
            parser.error('reviewed Mito Alentejano edition is not current')
    for version in versions:
        if version['display_name'] in args.skip:
            continue
        own = fractions.get(version['display_name'])
        full = args.mito_archived_context or (version['display_name'] in args.source and own is None)
        if not full and not own and not args.sample_rest:
            continue
        wait_for_quiet()
        paced()
        with connect() as db:
            summary = source_parity(db, version, args.old, args.new, sample=1.0 if full else own or args.sample_rest,
                                    seed=args.seed, out=sys.stdout, climbs=set(args.climb) or None,
                                    assets=assets, mito=args.mito_archived_context)
        summary['full'] = full
        summaries.append(summary)
        print(json.dumps({'summary': summary}, ensure_ascii=False), flush=True)
    totals = {k: sum(s[k] for s in summaries) for k in ('climbs', 'identical', 'changed', 'failed', 'faithful', 'unfaithful',
                                                       'staleAssembly', 'changedNotEligible', 'inputChanged')}
    print(json.dumps({'totals': totals, 'sources': len(summaries)}), flush=True)


if __name__ == '__main__':
    main()

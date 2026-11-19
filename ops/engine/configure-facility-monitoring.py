#!/usr/bin/env python3
"""Commission reviewed gym URLs in the native monitor; never approve facts.

Run in an isolated engine-image operator container with the database URL secret
mounted read-only. Preview first, then apply the exact manifest SHA-256. This is
machine configuration (null actor), not a delegated human source decision.
"""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit


def validate(value):
    if set(value) != {'schemaVersion', 'intervalMinutes', 'automaticPublication', 'sources'}:
        raise ValueError('invalid_monitor_manifest')
    if value['schemaVersion'] != 1 or value['intervalMinutes'] != 10080 or value['automaticPublication'] is not False:
        raise ValueError('weekly_review_only_monitor_required')
    if not isinstance(value['sources'], list) or not 1 <= len(value['sources']) <= 100:
        raise ValueError('invalid_source_count')
    seen = set()
    for source in value['sources']:
        if set(source) != {'url', 'name', 'scope'} or source['scope'] != 'page':
            raise ValueError('bounded_page_scope_required')
        url = urlsplit(source['url'])
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or
                url.port not in (None, 80, 443) or url.fragment or len(source['url']) > 2048):
            raise ValueError('invalid_public_source_url')
        if not isinstance(source['name'], str) or not 1 <= len(source['name']) <= 240 or source['url'] in seen:
            raise ValueError('invalid_or_duplicate_source')
        seen.add(source['url'])
    return value


# Gym, directory and municipal-wall sources are read for their climbing facilities (engine facility_reading.py).
READING_POLICY = 'facility-reading-v1'


def action(prior, minutes):
    if prior is None:
        return 'create'
    if prior['retired_at'] is not None:
        raise ValueError('retired_source_requires_explicit_reactivation')
    return 'unchanged' if prior['monitor_minutes'] == minutes and prior['auto_publish'] is False and \
        prior.get('reading_policy') == READING_POLICY else 'configure'


def configure(manifest, *, apply=False):
    from rockingest_engine import intake
    from rockingest_engine.db import connect, audit, enqueue, uid
    from rockingest_engine.web_inventory import RECIPE
    rows = []
    # A single transaction publishes the captures only after their review-only
    # policy has been installed. An interrupted run cannot partially commission.
    with connect(30000) as db:
        if not apply:
            db.execute('SET TRANSACTION READ ONLY')
        for source in manifest['sources']:
            url, minutes = source['url'], manifest['intervalMinutes']
            if apply:
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (f'web:{url}:page',))
            prior = db.execute("SELECT * FROM sources WHERE kind='web' AND scope='page' AND (url=%s OR url_aliases ? %s) ORDER BY created_at LIMIT 1",
                               (url, url)).fetchone()
            change = action(prior, minutes)
            if apply and change == 'create':
                prior = intake.accept(db, None, f'web:{url}:page', 'web', source['name'],
                                      url=url, scope='page', monitoring=minutes, web_recipe=RECIPE)
                db.execute('''UPDATE sources SET auto_publish=false,reading_policy=%s WHERE id=%s
                    AND (auto_publish IS DISTINCT FROM false OR reading_policy IS DISTINCT FROM %s)''',
                           (READING_POLICY, prior['id'], READING_POLICY))
            elif apply and change == 'configure':
                if prior['monitor_minutes'] != minutes:
                    number = db.execute('SELECT max(number)+1 AS n FROM versions WHERE source_id=%s', (prior['id'],)).fetchone()['n']
                    key = f"monitor:{prior['id']}:{uid()}"
                    enqueue(db, 'monitor', key, [str(prior['id']), number], delay=minutes*60)
                    db.execute('UPDATE sources SET monitor_minutes=%s,monitor_workflow_id=%s,next_check_at=now()+make_interval(mins=>%s) WHERE id=%s',
                               (minutes, key, minutes, prior['id']))
                db.execute('''UPDATE sources SET auto_publish=false,reading_policy=%s WHERE id=%s
                    AND (auto_publish IS DISTINCT FROM false OR reading_policy IS DISTINCT FROM %s)''',
                           (READING_POLICY, prior['id'], READING_POLICY))
            if apply and change != 'unchanged':
                audit(db, None, 'facility.monitoring.configured', prior['id'],
                      {'origin': 'owner-requested-operator', 'minutes': minutes, 'autoPublish': False, 'scope': 'page',
                       'readingPolicy': READING_POLICY})
            current = db.execute('SELECT id,monitor_minutes,next_check_at,auto_publish,reading_policy FROM sources WHERE id=%s',
                                 (prior['id'],)).fetchone() if prior else None
            rows.append({'url': url, 'action': change, 'source': current})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--apply-sha256')
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    manifest = validate(json.loads(raw))
    if args.apply_sha256 and args.apply_sha256 != digest:
        raise ValueError('manifest_sha256_mismatch')
    rows = configure(manifest, apply=bool(args.apply_sha256))
    print(json.dumps({'manifestSha256': digest, 'applied': bool(args.apply_sha256), 'sources': rows}, default=str))


if __name__ == '__main__':
    main()

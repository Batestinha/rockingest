"""Preview or change bounded learning on one immutable, current source edition."""
import argparse
import json
from uuid import UUID

from .db import audit, connect, digest


def campaign(db, version, enabled, expected=None, purpose='learning'):
    tables={'learning':'model_trial_sources','supervision':'source_import_supervision'}
    table=tables[purpose]
    edition = db.execute("""SELECT v.id,v.sha256,v.source_id,v.current,v.capture_closed,s.retired_at
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s"""+
        (' FOR NO KEY UPDATE OF v' if expected else ''), (version,)).fetchone()
    if not edition or not edition['sha256'] or (enabled and (
            not edition['current'] or not edition['capture_closed'] or edition['retired_at'])):
        raise ValueError('sealed_current_edition_required')
    previous = db.execute(f'SELECT enabled,source_sha256 FROM {table} WHERE version_id=%s',
                          (version,)).fetchone()
    target = {'sourceId':str(edition['source_id']), 'versionId':str(version),'sourceSha256':edition['sha256'],
              'enabled':enabled,'purpose':purpose,**({'limitPerUtcDay':12} if purpose=='learning' else {})}
    fingerprint = digest(target)
    if expected:
        if expected != fingerprint:
            raise ValueError('campaign_preview_changed')
        if not previous or previous['enabled'] != enabled or previous['source_sha256'] != edition['sha256']:
            db.execute(f"""INSERT INTO {table}(version_id,source_sha256,enabled) VALUES(%s,%s,%s)
                ON CONFLICT(version_id) DO UPDATE SET enabled=excluded.enabled,source_sha256=excluded.source_sha256,
                updated_at=clock_timestamp()""", (version,edition['sha256'],enabled))
            if purpose=='learning':
                db.execute('UPDATE model_routing_refresh SET next_at=now() WHERE id=1')
            else:
                db.execute('UPDATE source_import_supervision SET next_at=now() WHERE version_id=%s',(version,))
            audit(db,None,'source.campaign_changed',version,target)
    return {**target,'previouslyEnabled':bool(previous and previous['enabled']),'sha256':fingerprint,'applied':bool(expected)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',type=UUID,required=True)
    parser.add_argument('--purpose',choices=('learning','supervision'),default='learning')
    parser.add_argument('--state',choices=('enabled','disabled'),required=True)
    parser.add_argument('--apply',metavar='PREVIEW_SHA256')
    args=parser.parse_args()
    with connect() as db:
        if not args.apply:
            db.execute('SET TRANSACTION READ ONLY')
        print(json.dumps(campaign(db,args.version,args.state=='enabled',args.apply,args.purpose)))


if __name__=='__main__':
    main()

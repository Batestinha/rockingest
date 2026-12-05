"""Optional finite, journal-bound native reservation window for a private study."""
from uuid import UUID
from contextlib import contextmanager
from rockingest_guide_observer import proposal_protocol as protocol

CONTRACT='rockingest.guide-native-window.v1'
EXPIRED='proposal_qualification_window_expired'
EXHAUSTED='proposal_qualification_attempt_cap_exhausted'
CANARIES='proposal_qualification_canary_cap_exhausted'
MISMATCH='proposal_qualification_window_mismatch'
SCOPE='proposal_qualification_scope_not_admitted'
FIELD='proposal_qualification_field_not_admitted'
ROUTE='proposal_qualification_route_not_admitted'
SCHEMA="""
CREATE TABLE IF NOT EXISTS qualification_windows(
 id TEXT PRIMARY KEY, config_sha TEXT NOT NULL, prior_calls_sha TEXT NOT NULL,
 first_started INTEGER NOT NULL, expires INTEGER NOT NULL, max_attempts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS qualification_reservations(
 window TEXT NOT NULL, attempt_id TEXT NOT NULL PRIMARY KEY,
 FOREIGN KEY(window) REFERENCES qualification_windows(id));
CREATE INDEX IF NOT EXISTS qualification_reservation_window ON qualification_reservations(window);
CREATE TABLE IF NOT EXISTS qualification_work_claims(
 window TEXT NOT NULL, work_key TEXT NOT NULL, job_key TEXT NOT NULL,
 PRIMARY KEY(window,work_key));
"""

class FenceError(ValueError):
    def __init__(self,reason):super().__init__(reason);self.reason=reason

def require(condition,reason=MISMATCH):
    if not condition:raise FenceError(reason)

def validate(fence):
    if fence is None:return None
    require(isinstance(fence,dict) and set(fence)=={'contract','id','notBefore','expires','maxAttempts','maxCanaries',
                                                        'scope','fields','routes','priorCallsSha256'})
    require(fence['contract']==CONTRACT and protocol.checksum(fence['id']) and protocol.checksum(fence['priorCallsSha256']))
    start,end,limit=(fence[k] for k in ('notBefore','expires','maxAttempts'))
    require(all(type(v) is int for v in (start,end,limit,fence['maxCanaries'])) and 0<end-start<=48*3600
            and 1<=limit<=200 and 0<=fence['maxCanaries']<=limit)
    scope=fence['scope']
    require(isinstance(scope,dict) and set(scope)=={'sourceId','editionId','editionSha256'}
            and protocol.checksum(scope['editionSha256']))
    try:require(all(str(UUID(scope[k]))==scope[k] for k in ('sourceId','editionId')))
    except (AttributeError,ValueError,TypeError):raise FenceError(MISMATCH) from None
    fields=fence['fields']
    require(isinstance(fields,list) and 1<=len(fields)<=len(protocol.FIELDS) and
            all(isinstance(f,str) and f in protocol.FIELDS for f in fields) and len(set(fields))==len(fields))
    routes=fence['routes']
    require(isinstance(routes,list) and 1<=len(routes)<=8)
    for route in routes:
        require(isinstance(route,dict) and set(route)=={'connectionId','provider','model','settingsSha256','route'}
                and route['provider'] in ('openai','anthropic') and protocol.checksum(route['route'])
                and protocol.checksum(route['settingsSha256']) and isinstance(route['model'],str) and 1<=len(route['model'])<=160)
        try:require(str(UUID(route['connectionId']))==route['connectionId'])
        except (TypeError,ValueError,AttributeError):raise FenceError(MISMATCH) from None
    require(len({r['route'] for r in routes})==len(routes) and len({r['connectionId'] for r in routes})==len(routes))
    return fence

def identity(route):
    return {'connectionId':route['connectionId'],'provider':route['provider'],'model':route['model'],
            'settingsSha256':protocol.digest(route['settings']),'route':route.get('baseRoute',route['route'])}

def routes(config,choices):
    if not (fence:=config.get('qualificationWindow')):return choices
    return [r for r in choices if r['access']=='subscription' and identity(r) in fence['routes']]

def calls_digest(db,*,without_window=None):
    sql='SELECT * FROM calls'
    params=()
    if without_window is not None:
        sql+=' WHERE NOT EXISTS(SELECT 1 FROM qualification_reservations q WHERE q.window=? AND q.attempt_id=calls.id)'
        params=(without_window,)
    rows=db.execute(sql+' ORDER BY id LIMIT 20001',params).fetchall()
    require(len(rows)<=20000)
    return protocol.digest([dict(r) for r in rows])

@contextmanager
def write_transaction(db):
    # Provider invocation must occur only after its reservation transaction is
    # committed. An outer caller-owned transaction cannot supply that guarantee.
    if db.in_transaction:
        raise FenceError('proposal_native_reservation_transaction_open')
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def admitted(db,config,now):
    with write_transaction(db):
        return verify_locked(db,config,now)


def verify_locked(db,config,now):
    require(db.in_transaction)

    fence=validate(config.get('qualificationWindow'))
    old=db.execute('SELECT * FROM qualification_windows ORDER BY first_started').fetchall()
    if fence is None:
        require(not old)
        return None
    require(len(old)<=1)
    config_sha=protocol.digest(fence)
    if old:
        row=old[0]
        require(row['id']==fence['id'] and row['config_sha']==config_sha and row['prior_calls_sha']==fence['priorCallsSha256'])
        require(calls_digest(db,without_window=fence['id'])==fence['priorCallsSha256'])
        require(not db.execute('SELECT 1 FROM qualification_reservations q LEFT JOIN calls c ON c.id=q.attempt_id WHERE q.window=? AND c.id IS NULL LIMIT 1',(fence['id'],)).fetchone())
    else:
        require(fence['notBefore']<=now<fence['expires'],EXPIRED)
        require(calls_digest(db)==fence['priorCallsSha256'])
        db.execute('INSERT INTO qualification_windows VALUES(?,?,?,?,?,?)',
                   (fence['id'],config_sha,fence['priorCallsSha256'],now,fence['expires'],fence['maxAttempts']))
    return fence

def scope_check(fence,case):
    if fence is not None:
        require(all(case.get(k)==v for k,v in fence['scope'].items()),SCOPE)
        require(case.get('field') in fence['fields'],FIELD)

def reason(db,fence,now):
    if fence is None:return None
    if not fence['notBefore']<=now<fence['expires']:return EXPIRED
    count=db.execute('SELECT count(*) FROM qualification_reservations WHERE window=?',(fence['id'],)).fetchone()[0]
    return EXHAUSTED if count>=fence['maxAttempts'] else None

def reserve(db,fence,route,identifier,now,kind):
    if fence is None:return
    require(db.in_transaction)
    require(route['access']=='subscription' and identity(route) in fence['routes'],ROUTE)
    blocked=reason(db,fence,now)
    require(not blocked,blocked)
    if kind!='proposal':
        spent=db.execute("""SELECT count(*) FROM qualification_reservations q JOIN calls c ON c.id=q.attempt_id
                             WHERE q.window=? AND c.kind<>'proposal'""",(fence['id'],)).fetchone()[0]
        require(spent<fence['maxCanaries'],CANARIES)
    db.execute('INSERT INTO qualification_reservations VALUES(?,?)',(fence['id'],identifier))


def claim_work(db,fence,work_key,job_key):
    if fence is None:return
    require(db.in_transaction)
    require(protocol.checksum(work_key) and protocol.checksum(job_key))
    existing=db.execute('SELECT job_key FROM qualification_work_claims WHERE window=? AND work_key=?',
                        (fence['id'],work_key)).fetchone()
    if existing:
        require(existing['job_key']==job_key,'anonymous_face_equivalent_scope_inflight')
    else:
        db.execute('INSERT INTO qualification_work_claims VALUES(?,?,?)',(fence['id'],work_key,job_key))

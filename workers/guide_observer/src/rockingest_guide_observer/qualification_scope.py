"""Public immutable native qualification admission; no credentials or reference data."""
from uuid import UUID
from . import proposal_protocol as protocol

CONTRACT='rockingest.guide-native-window.v1'
MULTI='rockingest.guide-native-window.v2'
MISMATCH='proposal_qualification_window_mismatch'
HEADER='X-Guide-Qualification-Window'
STATUS_PATH='/guide-proposals/v1/qualification-window'
SCOPE='proposal_qualification_scope_not_admitted'
FIELD='proposal_qualification_field_not_admitted'
ROUTE='proposal_qualification_route_not_admitted'

class FenceError(ValueError):
    def __init__(self,reason):super().__init__(reason);self.reason=reason

def require(condition,reason=MISMATCH):
    if not condition:raise FenceError(reason)

def uuid(value):
    try:return str(UUID(value))==value
    except (AttributeError,ValueError,TypeError):return False

def valid_fields(fields):
    return isinstance(fields,list) and 1<=len(fields)<=len(protocol.FIELDS) and all(isinstance(f,str) and f in protocol.FIELDS for f in fields) and len(set(fields))==len(fields)

def valid_scope(scope):
    return all(uuid(scope[k]) for k in ('sourceId','editionId')) and protocol.checksum(scope['editionSha256'])

def validate(fence):
    if fence is None:return None
    base={'contract','id','notBefore','expires','maxAttempts','maxCanaries','routes','priorCallsSha256'}
    require(isinstance(fence,dict) and (fence.get('contract'),set(fence)-base) in ((CONTRACT,{'scope','fields'}),(MULTI,{'scopes'})) and base<=set(fence))
    multi=fence['contract']==MULTI
    require(protocol.checksum(fence['id']) and protocol.checksum(fence['priorCallsSha256']))
    start,end,limit=(fence[k] for k in ('notBefore','expires','maxAttempts'))
    require(all(type(v) is int for v in (start,end,limit,fence['maxCanaries'])) and 0<end-start<=48*3600 and
            (0 if multi else 1)<=limit<=200 and 0<=fence['maxCanaries']<=limit)
    routes=fence['routes']
    require(isinstance(routes,list) and (0 if multi else 1)<=len(routes)<=8)
    # A new aggregate grant can explicitly admit a commissioned xAI
    # subscription, already supported by ordinary last-resort routing. Keep
    # historical single-source v1 admission unchanged and never widen an
    # already issued immutable scope by implication.
    providers=('openai','anthropic','xai') if multi else ('openai','anthropic')
    for route in routes:
        require(isinstance(route,dict) and set(route)=={'connectionId','provider','model','settingsSha256','route'} and
                route['provider'] in providers and protocol.checksum(route['route']) and protocol.checksum(route['settingsSha256']) and
                isinstance(route['model'],str) and 1<=len(route['model'])<=160 and uuid(route['connectionId']))
    require(len({r['route'] for r in routes})==len(routes) and len({r['connectionId'] for r in routes})==len(routes))
    if not multi:
        scope=fence['scope'];require(isinstance(scope,dict) and set(scope)=={'sourceId','editionId','editionSha256'} and valid_scope(scope))
        require(valid_fields(fence['fields']))
    else:
        roster=fence['scopes'];require(isinstance(roster,list) and 1<=len(roster)<=16)
        approved={r['route'] for r in routes};used=set();identities=set()
        for scope in roster:
            require(isinstance(scope,dict) and set(scope)=={'sourceId','editionId','editionSha256','fields','routes'} and valid_scope(scope) and valid_fields(scope['fields']))
            key=scope['sourceId'];require(key not in identities);identities.add(key)
            selected=scope['routes'];require(isinstance(selected,list) and all(protocol.checksum(v) for v in selected) and len(selected)==len(set(selected)) and set(selected)<=approved)
            used.update(selected)
        require(used==approved and (not approved or limit>0))
    return fence

def scope_rows(fence):
    if fence['contract']==CONTRACT:return [{**fence['scope'],'fields':fence['fields'],'routes':[r['route'] for r in fence['routes']]}]
    return fence['scopes']

def binding(fence,case):
    if fence is None:return None
    source=next((s for s in scope_rows(fence) if all(case.get(k)==s[k] for k in ('sourceId','editionId','editionSha256'))),None)
    require(source is not None,SCOPE)
    require(case.get('field') in source['fields'],FIELD)
    return source

def scope_check(fence,case):
    binding(fence,case)

def scope_routes(fence,case):
    if fence is None:return None
    return set(binding(fence,case)['routes'])

def field_routes(fence,fields):
    if fence is None:return None
    selected=[s for s in scope_rows(fence) if set(s['fields'])&set(fields)]
    require(bool(selected),FIELD)
    return {r for scope in selected for r in scope['routes']}

def native_fields(fence):
    return sorted({f for s in scope_rows(fence) if s['routes'] for f in s['fields']})

# Worker query predicate, applied before bounded LIMIT selection, not after.
SQL_MATCH="""(? IS NULL OR EXISTS(SELECT 1 FROM json_each(?) q WHERE
    json_extract(q.value,'$.sourceId')=p.source AND json_extract(q.value,'$.editionId')=p.edition
    AND json_extract(q.value,'$.editionSha256')=json_extract(p.case_json,'$.editionSha256')
    AND json_extract(p.case_json,'$.field') IN (SELECT value FROM json_each(q.value,'$.fields'))))"""

def selector(fence):
    return protocol.canonical([s for s in scope_rows(fence) if s['routes']]).decode() if fence else None

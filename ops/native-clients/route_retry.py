"""Exact settled zero-dispatch quota proof; no new provider authority."""
from hashlib import sha256
from pathlib import Path
import freeze
import native_comparison as comparison

def read(path):
    freeze.need(0<path.stat().st_size<=4*1024*1024,'native_client_route_refusal_file_unbounded')
    raw=sha256(path.read_bytes()).hexdigest()
    return freeze.read_pin(path,raw,cap=4*1024*1024),raw

def no_calls_refusal(path,plan,qualification):
    """Only a complete settled, independently measured zero-dispatch quota refusal can replay."""
    if not (path/'route-refusal.json').is_file():return False
    r,_=read(path/'route-refusal.json')
    if r!={'contract':'rockingest.native-client-route-refusal.v1','planSha256':plan,
           'qualificationSha256':qualification,'allNativeDispatchSettled':True,'providerCalls':0,
           'receipts':[],'passed':False}:return False
    holds=[]
    for role in ('engine','automation'):
        d=path/role
        if not d.is_dir():continue
        for entry in d.iterdir():
            if not entry.is_dir() or not freeze.SHA.fullmatch(entry.name):continue
            if (entry/'intent.json').exists() or (entry/'receipt.json').exists():return False
            p=entry/'quota.json'
            if not p.is_file():continue
            q,_=read(p)
            try:
                scope,_=read(path/(role+'-inference-private.json'))
                route=next(x for x in scope['assignedRoutes'] if x['routeKey']==entry.name)
                account=next(x for x in scope['accounts'] if x['accountRef']==route['accountRef'])
                binding=comparison.route_binding(account,route,role,q['profileAccountSha256'])
                actual=comparison.verify_quota(q,binding,q['observedAt'],reserve=False)
                if actual['reserveSatisfied'] is False:holds.append(sha256(p.read_bytes()).hexdigest())
            except (ValueError,KeyError,TypeError,OSError,StopIteration):return False
    return bool(holds)


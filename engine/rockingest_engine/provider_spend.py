"""Atomic per-account UTC-month spending, independent of semantic success."""
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from .db import digest
from . import provider_prices as prices

DEFAULT_LIMIT = 75_000_000
NONBILLABLE = frozenset(('agent_request_rejected','agent_auth_unavailable','agent_auth_required',
    'agent_reasoning_effort_invalid','agent_image_path_rejected','agent_image_format_rejected',
    'agent_image_size_rejected','subscription_rate_limited'))


class SpendWait(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.error_code=code
        self.retry_after=60


def account_key(account):
    metadata=(account.get('capabilities') or {}).get('accountCredentialMetadata') or {}
    return digest(['provider-account',account['provider'],metadata.get('providerAccountKey') or account['id']])


def identities(account):
    caps=account.get('capabilities') or {}
    metadata=caps.get('accountCredentialMetadata') or {}
    email=(caps.get('accountIdentity') or {}).get('email')
    values={'provider':metadata.get('providerAccountKey'),
        'email':email.strip().casefold() if email else None,'credential':caps.get('credentialFingerprintSuffix')}
    return sorted(digest(['provider-spend-identity',account['provider'],kind,value]) for kind,value in values.items() if value)


def period(db):
    return db.execute("SELECT date_trunc('month',now() AT TIME ZONE 'UTC')::date AS period").fetchone()['period']


def ensure(db, account):
    identity_keys=identities(account)
    for identifier in identity_keys:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(identifier,))
    existing=db.execute('SELECT account_key FROM provider_spend_connections WHERE connection_id=%s',(account['id'],)).fetchone()
    linked={r['account_key'] for r in db.execute('SELECT account_key FROM provider_spend_identities WHERE identity_key=ANY(%s)', (identity_keys,)).fetchall()}
    if existing: linked.add(existing['account_key'])
    if len(linked)>1: raise SpendWait('provider_spend_identity_conflict')
    key=next(iter(linked)) if linked else account_key(account)
    db.execute('INSERT INTO provider_spend_accounts(account_key) VALUES(%s) ON CONFLICT DO NOTHING',(key,))
    db.execute('INSERT INTO provider_spend_connections(connection_id,account_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',(account['id'],key))
    for identifier in identity_keys:
        db.execute('INSERT INTO provider_spend_identities(identity_key,account_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',(identifier,key))
    return db.execute('SELECT * FROM provider_spend_accounts WHERE account_key=%s FOR UPDATE',(key,)).fetchone()


def bootstrap(db, account, *, exclude_attempt=None):
    ready=db.execute('''SELECT a.* FROM provider_spend_connections c JOIN provider_spend_accounts a USING(account_key)
        WHERE c.connection_id=%s AND c.bootstrap_complete''', (account['id'],)).fetchone()
    if ready:
        return ready
    row=ensure(db,account)
    current=period(db)
    # Exact account keys only. Existing requests, including failed responses,
    # remain charged; a migration never silently starts the month at zero.
    attempts=db.execute('''SELECT id,selection,state,error_code,usage,reused_from_id FROM agent_attempts
        WHERE connection_id=%s AND created_at>=(%s::date::timestamp AT TIME ZONE 'UTC')
        ORDER BY created_at LIMIT 10001''',(account['id'],current)).fetchall()
    if len(attempts)>10000:
        raise SpendWait('provider_spend_history_bound')
    for attempt in attempts:
        if str(attempt['id']) == str(exclude_attempt):
            continue
        if attempt['reused_from_id']:
            continue
        value={};amount=None
        state='unknown'
        preflight=(attempt['error_code'] or '').startswith(('provider_spend_','provider_price_')) or attempt['error_code']=='provider_monthly_budget_exhausted'
        if (attempt['error_code'] in NONBILLABLE or preflight) and not attempt['usage']:
            state,amount='nonbillable',0
        else:
            try:
                choice=(attempt['selection'] or {}).get('choice') or {}
                value=prices.price(account['provider'],choice.get('model'))
                amount=prices.cost(value,attempt['usage']);state='settled'
            except prices.Unpriced:
                pass
        db.execute('''INSERT INTO provider_spend_entries(id,account_key,attempt_id,period,reserved_microusd,
            settled_microusd,state,price,usage) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            ('attempt:'+str(attempt['id']),row['account_key'],attempt['id'],current,
             amount if amount is not None else row['monthly_limit_microusd'],amount,state,Jsonb(value),Jsonb(attempt['usage'])))
    db.execute('UPDATE provider_spend_accounts SET bootstrap_complete=true WHERE account_key=%s',(row['account_key'],))
    db.execute('UPDATE provider_spend_connections SET bootstrap_complete=true WHERE connection_id=%s',(account['id'],))
    row['bootstrap_complete']=True
    return row


def totals(db, key, month=None):
    return db.execute('''SELECT coalesce(sum(settled_microusd) FILTER(WHERE period=%s),0)::bigint AS spent,
        coalesce(sum(reserved_microusd) FILTER(WHERE settled_microusd IS NULL),0)::bigint AS reserved,
        count(*) FILTER(WHERE state='unknown') AS unknown FROM provider_spend_entries WHERE account_key=%s
        AND (period=%s OR settled_microusd IS NULL)''', (month or period(db),key,month or period(db))).fetchone()


def reserve(db, account, attempt_id, model, input_tokens, output_tokens):
    first_party={'openai':'https://api.openai.com/v1','anthropic':'https://api.anthropic.com/v1'}
    if account['provider'] not in first_party or (account.get('endpoint') or first_party[account['provider']]).rstrip('/')!=first_party[account['provider']]:
        raise SpendWait('provider_price_endpoint_unavailable')
    try:
        value=prices.price(account['provider'],model)
    except prices.Unpriced as error:
        raise SpendWait(str(error)) from error
    bootstrap(db,account,exclude_attempt=attempt_id)
    row=ensure(db,account)
    identifier='attempt:'+str(attempt_id)
    previous=db.execute('SELECT * FROM provider_spend_entries WHERE id=%s',(identifier,)).fetchone()
    if previous:
        # A timeout/replay cannot send the same billable request a second time.
        raise SpendWait('provider_spend_request_already_reserved')
    catalog=(account.get('capabilities') or {}).get('modelCatalog') or {}
    entry=next((e for e in catalog.get('entries',[]) if e['model']==model),{})
    context=entry.get('contextWindow') or 1_100_000
    if type(context) is not int or context>1_100_000:
        raise SpendWait('provider_price_context_unavailable')
    ceiling=prices.bound(value,min(input_tokens,context),output_tokens)
    used=totals(db,row['account_key'])
    if used['spent']+used['reserved']+ceiling>row['monthly_limit_microusd']:
        raise SpendWait('provider_monthly_budget_exhausted')
    db.execute('''INSERT INTO provider_spend_entries(id,account_key,attempt_id,period,reserved_microusd,state,price)
        VALUES(%s,%s,%s,%s,%s,'reserved',%s)''',
        (identifier,row['account_key'],attempt_id,period(db),ceiling,Jsonb(value)))
    return identifier


def settle(db, attempt_id, usage=None, error=None):
    row=db.execute('SELECT * FROM provider_spend_entries WHERE id=%s FOR UPDATE',('attempt:'+str(attempt_id),)).fetchone()
    if not row or row['settled_microusd'] is not None:
        return
    amount=None;state='unknown'
    if usage:
        try:
            amount=prices.cost(row['price'],usage);state='settled'
        except (prices.Unpriced,KeyError):
            pass
    elif error in NONBILLABLE:
        amount=0;state='nonbillable'
    db.execute('''UPDATE provider_spend_entries SET settled_microusd=%s,state=%s,usage=%s,updated_at=now()
        WHERE id=%s AND ROW(settled_microusd,state,usage) IS DISTINCT FROM ROW(%s,%s,%s::jsonb)''',
        (amount,state,Jsonb(usage),row['id'],amount,state,Jsonb(usage)))


def maximum_input(request):
    # UTF-8 bytes bound text tokens. Image billing is bounded by encoded bytes
    # plus dimensions, not an optimistic chars/4 estimate. Reject oversize work
    # in the normal adapter; reserving conservatively does not loosen limits.
    total=len(request.prompt.encode('utf-8'))+len(str(request.output_schema).encode('utf-8'))+4096
    for path in request.images:
        from PIL import Image
        with Image.open(path) as img:
            total+=max(path.stat().st_size*2,img.width*img.height)
    return total


def snapshots(db, accounts):
    result={};month=period(db)
    next_month=datetime(month.year+(month.month==12),1 if month.month==12 else month.month+1,1,tzinfo=timezone.utc).isoformat()
    for account in accounts:
        if account['access_type']!='api': continue
        row=db.execute('''SELECT a.* FROM provider_spend_accounts a JOIN provider_spend_connections c USING(account_key)
            WHERE c.connection_id=%s''',(account['id'],)).fetchone()
        used=totals(db,row['account_key'],month) if row else {'spent':0,'reserved':0,'unknown':0}
        limit=row['monthly_limit_microusd'] if row else DEFAULT_LIMIT
        result[account['id']]={'currency':'USD','monthlyLimit':limit/1_000_000,'spent':used['spent']/1_000_000,
            'reserved':used['reserved']/1_000_000,'remaining':max(0,limit-used['spent']-used['reserved'])/1_000_000,
            'resetAt':next_month,'unknownCalls':used['unknown'],'accountingReady':bool(row and row['bootstrap_complete'])}
    return result


def maintain(db):
    configuration=db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    for account in (configuration or {}).get('configuration',{}).get('connections',[]):
        if account['access_type']=='api': bootstrap(db,account)
    for row in db.execute('''SELECT e.attempt_id,a.usage,a.error_code FROM provider_spend_entries e
        JOIN agent_attempts a ON a.id=e.attempt_id WHERE e.settled_microusd IS NULL
        AND (a.usage IS NOT NULL OR a.error_code IS NOT NULL) ORDER BY e.created_at LIMIT 100''').fetchall():
        settle(db,row['attempt_id'],row['usage'],row['error_code'])


def states(db):
    rows=db.execute('''SELECT c.connection_id,a.monthly_limit_microusd,a.bootstrap_complete,
        coalesce(sum(e.settled_microusd) FILTER(WHERE e.period=date_trunc('month',now() AT TIME ZONE 'UTC')::date),0)
        +coalesce(sum(e.reserved_microusd) FILTER(WHERE e.settled_microusd IS NULL),0) committed
        FROM provider_spend_connections c JOIN provider_spend_accounts a USING(account_key)
        LEFT JOIN provider_spend_entries e ON e.account_key=a.account_key AND
            (e.period=date_trunc('month',now() AT TIME ZONE 'UTC')::date OR e.settled_microusd IS NULL)
        GROUP BY c.connection_id,a.monthly_limit_microusd,a.bootstrap_complete''').fetchall()
    return [{'key':'provider:'+str(row['connection_id']),'seconds':60,
        'reason':'provider_monthly_budget_exhausted' if row['bootstrap_complete'] else 'provider_spend_reconciling'}
        for row in rows if not row['bootstrap_complete'] or row['committed']>=row['monthly_limit_microusd']]

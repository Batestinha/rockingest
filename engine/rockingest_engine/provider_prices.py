"""Pinned standard/global first-party rates; unsupported billing fails closed.

USD per million tokens is numerically micro-USD per token. Never use floats.
Sources checked 2026-11-28:
https://developers.openai.com/api/docs/pricing
https://developers.openai.com/api/docs/models/gpt-6.1-terra?site_locale=en
https://platform.claude.com/docs/en/about-claude/pricing
The adapter does not request cache writes, tools, premium speed or residency.
"""
from decimal import Decimal, ROUND_CEILING

VERSION = 'standard-global-2026-11-28'
# input, output, cache read, cache write (short/long retention), long threshold
RATES = {
    ('openai','gpt-6.2-astra'): ('8','40','.4','10','20',272000),
    ('openai','gpt-6.2-sol'): ('2','10','.1','2.5','5',272000),
    ('openai','gpt-6-astra'): ('10','50','1','12.5','25',272000),
    ('openai','gpt-6.1-sol'): ('2','10','.1','2.5','5',272000),
    ('openai','gpt-6.1-terra'): ('1','5','.05','1.25','2.5',272000),
    ('openai','gpt-6-luna'): ('.1','.5','.01','.125','.25',272000),
    ('anthropic','claude-fable-5-2'): ('8','40','.2','10','16',None),
    ('anthropic','claude-opus-5-5'): ('4','20','.2','5','8',None),
    ('anthropic','claude-sonnet-5-5'): ('2','10','.1','2.5','4',None),
    ('anthropic','claude-haiku-5-5'): ('.1','.5','.01','.125','.2',100000),
}


class Unpriced(ValueError):
    pass


def price(provider, model):
    values = RATES.get((provider,model))
    if values is None:
        raise Unpriced('provider_price_unavailable')
    return {'version':VERSION,'provider':provider,'model':model,
        **dict(zip(('input','output','cached','writeShort','writeLong','longThreshold'),values))}


def rates(value, tokens):
    result = {key:Decimal(value[key]) for key in ('input','output','cached','writeShort','writeLong')}
    if value['longThreshold'] is not None and tokens>value['longThreshold']:
        for key in result:
            result[key] *= Decimal('5' if value['provider']=='anthropic' else '1.5' if key=='output' else '2')
    return result


def integer(value):
    if type(value) is not int or value<0:
        raise Unpriced('provider_usage_unavailable')
    return value


def cost(value, usage):
    if not isinstance(usage,dict):
        raise Unpriced('provider_usage_unavailable')
    if usage.get('service_tier') not in (None,'default','standard') or usage.get('speed') not in (None,'standard'):
        raise Unpriced('provider_billing_tier_unavailable')
    if usage.get('inference_geo') not in (None,'global'):
        raise Unpriced('provider_billing_region_unavailable')
    incoming, outgoing = integer(usage.get('input_tokens')), integer(usage.get('output_tokens'))
    if value['provider']=='anthropic':
        cached = integer(usage.get('cache_read_input_tokens',0))
        writes = integer(usage.get('cache_creation_input_tokens',0))
        long = integer((usage.get('cache_creation') or {}).get('ephemeral_1h_input_tokens',0))
        if long>writes: raise Unpriced('provider_usage_invalid')
        total = incoming+cached+writes
    else:
        detail=usage.get('input_tokens_details') or {}
        cached=integer(detail.get('cached_tokens',0));writes=integer(detail.get('cache_write_tokens',0))
        if writes: raise Unpriced('provider_cache_retention_unknown')
        long=0;total=incoming;incoming-=cached
        if incoming<0: raise Unpriced('provider_usage_invalid')
    r=rates(value,total)
    return int((incoming*r['input']+outgoing*r['output']+cached*r['cached']+
        (writes-long)*r['writeShort']+long*r['writeLong']).to_integral_value(rounding=ROUND_CEILING))


def bound(value, input_tokens, output_tokens):
    r=rates(value,input_tokens)
    # No automatic cache write in this adapter. Reserve its most expensive
    # retention anyway so future cache changes cannot under-reserve a request.
    return int((input_tokens*max(r['input'],r['writeLong'])+output_tokens*r['output']).to_integral_value(rounding=ROUND_CEILING))

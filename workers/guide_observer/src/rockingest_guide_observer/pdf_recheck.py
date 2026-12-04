"""Identify a retained native result eligible for a source-only paragraph recheck."""
from . import proposal_protocol as protocol


POLICY='pdf-description-source-literal-v1'
MAX_RECHECKS=3


def scoped(case):
    return (case.get('kind'),case.get('field'),case.get('section'),case.get('holdCode'))==(
        'held','pdfDescription','numbered PDF','native_pdf_entry_reading_unchecked')


def only_line_padding(value,quote):
    if not isinstance(value,str) or not isinstance(quote,str):
        return False
    value,quote=(text.replace('\r\n','\n') for text in (value,quote))
    if value==quote or '\r' in value or '\r' in quote:
        return False
    model,source=(text.split('\n') for text in (value,quote))
    return (1<len(model)==len(source) and model[-1]==source[-1] and bool(model[-1].strip()) and
            all(a.rstrip(' \t')==b.rstrip(' \t') and a.strip() for a,b in zip(model[:-1],source[:-1])))


def predecessor(receipt):
    if receipt.get('status')!='failed_deterministic_check' or receipt.get('sourceDerivation'):
        return None
    provider=receipt.get('provider') or {}
    attempt=provider.get('attemptId') if isinstance(provider,dict) else None
    try:
        if not isinstance(attempt,str) or protocol.identifier(attempt)!=attempt:
            return None
        output=protocol.parsed(receipt['output'])
    except (ValueError,TypeError,KeyError):
        return None
    checks=receipt.get('checks') or {}
    findings=checks.get('citations',[]) if isinstance(checks,dict) else []
    citations=output['citations']
    if (isinstance(findings,list) and len(findings)==len(citations)==1 and isinstance(findings[0],dict) and
            checks.get('status')=='failed_deterministic_check' and not checks.get('conflictingValues') and
            output['decision']=='propose' and
            findings[0].get('check')=='field_binding_mismatch' and findings[0].get('representation')=='page-text' and
            (findings[0].get('evidenceId'),findings[0].get('quote'))==(citations[0]['evidenceId'],citations[0]['quote']) and
            only_line_padding(output['value'],citations[0]['quote'])):
        return attempt
    return None


def verified_derivation(receipt,original=None):
    raw={k:v for k,v in receipt.items() if k not in ('case','markedOffer','sourceDerivation')}
    derived=receipt.get('sourceDerivation')
    if not isinstance(derived,dict) or (original is not None and raw!=original):
        return None
    attempt=predecessor(raw)
    if (not attempt or derived.get('policy')!=POLICY or derived.get('originalReceiptSha256')!=protocol.digest(raw) or
            derived.get('nativeAttemptId')!=attempt or (derived.get('checks') or {}).get('status')!='literal_supported'):
        return None
    quote=raw['output']['citations'][0]['quote']
    if derived.get('output')!={**raw['output'],'value':quote}:
        return None
    return derived

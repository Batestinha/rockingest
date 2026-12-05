"""Native quota screen projections. No provider access, credentials, or model calls.

Only the documented native surfaces are supported. The screen is in-memory
and read from an already admitted, authenticated CLI session; raw terminal
text is never a receipt. Integer display rounding is conservative.
"""
from datetime import datetime,timezone,timedelta
import math,re

class QuotaUnavailable(ValueError): pass
def need(ok,reason):
    if not ok:raise QuotaUnavailable(reason)
UTC=timezone.utc
MONTHS={x.casefold():i for i,x in enumerate(('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'),1)}
FULL_MONTHS={x.casefold():i for i,x in enumerate(('January','February','March','April','May','June','July','August','September','October','November','December'),1)}
MONTHS.update(FULL_MONTHS)
MAX_SCREEN=128*1024
PROFILE={
 'anthropic':{'command':'/usage','menu':r'/usage(?:\s+[—–-]?\s*)[^\n]*(?:usage limits|plan usage|session cost|usage and cost)','version':'2.1.337'},
 'google':{'command':'/model','menu':r'/model(?:\s+[—–-]?\s*)Manage model configuration','version':'0.72.0'},
 'xai':{'command':'/usage','menu':r'/usage(?:\s+[—–-]?\s*)[^\n]*(?:credit usage|billing|usage limits)','version':'1.0.104'},
}

def lines(screen):
    need(isinstance(screen,str) and len(screen)<=MAX_SCREEN,'quota_screen_bound')
    # Actual terminal projection, not strip-ANSI concatenation of historic
    # redraw frames. Reject control characters if a caller hands raw bytes.
    need(not any(ord(c)<32 and c not in '\n\t' for c in screen),'quota_screen_not_rendered')
    return [r.strip().strip('│║┃╎╏').strip() for r in screen.splitlines()]

def observed_window(name,used,reset,now,*,display='integer',coverage='window'):
    need(type(used) in (int,float) and math.isfinite(used) and 0<=used<=100 and
         type(reset) in (int,float) and math.isfinite(reset) and now<reset<=now+32*86400,'quota_window_invalid')
    # Floor or nearest integer displays never underestimate the worst case
    # when one whole display unit is conservatively added.
    upper=min(100,used+(1 if display=='integer' else 0))
    return {'window':name,'displayedUsedPercent':used,'usedPercentUpperBound':upper,'resetsAtLowerBound':int(reset),
            'displayPrecision':display,'coverage':coverage}

def date_reset(text,now,max_seconds,*,clock12=False,allow_clock_only=False,explicit_zone=False):
    # Native session is pinned TZ=UTC; no local-zone or year guessing. An
    # omitted year is accepted only when a unique future day falls in the
    # known provider window.
    text=text.strip()
    if explicit_zone:
        m=re.fullmatch(r'(.+?)\s+\((?:UTC|Etc/UTC|GMT)\)',text,re.I)
        need(m is not None,'quota_reset_zone_unverified');text=m[1]
    date=r'(?:(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2})(?:,|\s+at)?\s+)?'
    hh=r'(?P<hour>\d{1,2}):(?P<minute>\d{2})'+(r'\s*(?P<period>am|pm)' if clock12 else '')
    m=re.fullmatch(date+hh,text,re.I);need(m is not None,'quota_reset_text_unsupported')
    h=int(m['hour']);minute=int(m['minute'])
    need(0<=minute<60 and (1<=h<=12 if clock12 else 0<=h<24),'quota_reset_clock')
    if clock12:h=h%12+(12 if m['period'].lower()=='pm' else 0)
    ref=datetime.fromtimestamp(now,UTC);candidates=[]
    if m['month']:
        month=MONTHS.get(m['month'].casefold());need(month is not None,'quota_reset_month')
        for year in (ref.year,ref.year+1):
            try:candidates.append(datetime(year,month,int(m['day']),h,minute,tzinfo=UTC).timestamp())
            except ValueError:pass
    else:
        need(allow_clock_only,'quota_reset_missing_date')
        for days in (0,1):
            day=ref.date()+timedelta(days=days);candidates.append(datetime(day.year,day.month,day.day,h,minute,tzinfo=UTC).timestamp())
    valid=[v for v in candidates if now<v<=now+max_seconds]
    need(len(valid)==1,'quota_reset_unproven');return valid[0]

def claude_statusline(payload,now):
    # Official statusline JSON exists only *after* a response. Caller must
    # never use this adapter to initiate a quota-bootstrap turn.
    limits=payload.get('rate_limits') if isinstance(payload,dict) else None
    need(isinstance(limits,dict) and set(limits)=={'five_hour','seven_day'},'claude_statusline_windows_incomplete')
    return [observed_window(k,limits[k]['used_percentage'],limits[k]['resets_at'],now,display='native_numeric')
            for k in ('five_hour','seven_day')]

def parse_claude(screen,now):
    # Only explicit account allowance rows in the native Usage tab.
    # Additional model-category windows are kept; missing reset is a hold.
    out=[];rows=lines(screen);pending=None;parts=[]
    label=re.compile(r'Current session|Current week \(all models\)|Current week \([A-Za-z0-9 ._-]{1,48}\)',re.I)
    inline=re.compile(r'(?P<label>Current session|Current week \([A-Za-z0-9 ._-]{1,48}\)):\s*(?P<used>\d{1,3}(?:\.\d+)?)% used\s*[·•]\s*resets\s+(?P<reset>.+)',re.I)
    def add(name,used,reset):
        first=name.lower()=='current session';key='five_hour' if first else 'weekly:'+name[name.index('(')+1:-1].lower().replace(' ','_')
        need(not any(w['window']==key for w in out),'claude_quota_duplicate_window')
        at=date_reset(reset,now,5*3600+120 if first else 7*86400+120,clock12=True,allow_clock_only=first,explicit_zone=True)
        out.append(observed_window(key,float(used),at,now))
    for row in rows:
        m=inline.fullmatch(row)
        if m:
            need(pending is None,'claude_quota_incomplete_window');add(m['label'],m['used'],m['reset']);continue
        if re.match(r'Current session:|Current week \(.*?\):',row,re.I):raise QuotaUnavailable('claude_quota_incomplete_window')
        if label.fullmatch(row):
            need(pending is None,'claude_quota_incomplete_window');pending=row;parts=[];continue
        if pending:
            used=re.fullmatch(r'[█▉▊▋▌▍▎▏░▒▓ ─━\[\]]*\s*(\d{1,3}(?:\.\d+)?)% used',row,re.I)
            reset=re.fullmatch(r'Resets\s+(.+)',row,re.I)
            if used:parts.append(('used',used[1]))
            elif reset:parts.append(('reset',reset[1]))
            elif row and not all(c in '─━┄┅━ ' for c in row):raise QuotaUnavailable('claude_quota_incomplete_window')
            if len(parts)==2:
                need({k for k,_ in parts}=={'used','reset'},'claude_quota_ambiguous_window')
                values=dict(parts);add(pending,values['used'],values['reset']);pending=None
    need(pending is None and {'five_hour','weekly:all_models'}<={w['window'] for w in out},'claude_quota_windows_incomplete')
    return out

def parse_google(screen,now,expected_tiers):
    # v0.72.0 ModelQuotaDisplay groups underlying model buckets by tier and
    # prints the largest usage in each visible tier. Never label these as a
    # full authoritative raw model window list.
    rows=lines(screen);needs=tuple(expected_tiers)
    need(needs and len(set(needs))==len(needs) and set(needs)<={'Pro','Flash','Flash Lite'},'gemini_quota_expected_tiers_unbound')
    need('Select Model' in rows and rows.count('Model usage')==1,'gemini_model_quota_dialog_unproven')
    start=rows.index('Model usage')+1;out=[];seen=set()
    for row in rows[start:]:
        if row in ('(Press Esc to close)','Press Esc to close'):break
        if not row or all(c in '─━┄┅┌┐└┘╭╮╰╯ ' for c in row):continue
        m=re.fullmatch(r'(Pro|Flash Lite|Flash)\s+[█▉▊▋▌▍▎▏░▒▓━─\[\] ]*\s*(\d{1,3})%\s+Resets:\s*(\d{1,2}:\d{2}\s*[AP]M)\s*\((?:(\d{1,3})h)?\s*(?:(\d{1,2})m)?\)',row,re.I)
        need(m is not None,'gemini_model_quota_row_unrecognized')
        tier=next((t for t in needs if t.lower()==m[1].lower()),None)
        need(tier is not None and tier not in seen,'gemini_model_quota_roster_unbound');seen.add(tier)
        h=int(m[4] or 0);minutes=int(m[5] or 0);duration=h*3600+minutes*60
        need(0<=minutes<60 and duration>120 and duration<=32*86400,'gemini_model_quota_countdown_unproven')
        # Renderer rounds countdown UP to whole minutes. The lower bound
        # must precede actual reset; compare with the simultaneously visible
        # local clock, not arbitrary estimated provider limits.
        lower=now+duration-60;clock=date_reset(m[3],now+duration-180,360,clock12=True,allow_clock_only=True)
        need(lower-120<=clock<=now+duration+120,'gemini_model_quota_clock_conflict')
        out.append(observed_window('tier:'+tier.lower().replace(' ','_'),int(m[2]),min(lower,clock),now,coverage='tier_max_visible_not_raw_windows'))
    need(seen==set(needs),'gemini_model_quota_roster_incomplete');return out

def parse_xai(screen,now):
    rows=lines(screen);fields=[]
    for i,row in enumerate(rows):
        m=re.fullmatch(r'(Weekly|Monthly) limit: (\d{1,3})%',row)
        if m:
            need(i+1<len(rows),'grok_quota_reset_missing')
            reset=re.fullmatch(r'Next reset: (.+)',rows[i+1])
            need(reset is not None,'grok_quota_reset_missing')
            period=m[1].lower()
            at=date_reset(reset[1],now,(7 if period=='weekly' else 32)*86400+120)
            fields.append(observed_window(period,int(m[2]),at,now))
    need(len(fields)==1,'grok_quota_period_missing_or_ambiguous')
    # Billing/auto-topup buttons/amounts are not read, selected, or granted.
    return fields

def project(provider,screen,now,*,expected_tiers=()):
    need(provider in PROFILE,'quota_provider_unsupported')
    windows={'anthropic':lambda:parse_claude(screen,now),'google':lambda:parse_google(screen,now,expected_tiers),'xai':lambda:parse_xai(screen,now)}[provider]()
    visible=lines(screen)
    # A fully displayed native usage tab has an explicit tab title and
    # closing/navigation affordance, not just an isolated stale bar.
    complete_claude=(provider=='anthropic' and any(re.fullmatch(r'Usage(?: limits)?',r,re.I) for r in visible) and
        any(re.search(r'(?:press )?esc(?:ape)? to (?:close|cancel|exit)',r,re.I) for r in visible) and
        not any(re.search(r'loading usage|no usage data|usage unavailable|scroll for more|more windows',r,re.I) for r in visible))
    return {'provider':provider,'source':'native_'+PROFILE[provider]['command'][1:]+'_display',
            'completeVisibleUsageTab':complete_claude,
            'observedAt':int(now),'windows':windows,'observedReserveSatisfied':all(w['usedPercentUpperBound']<70 for w in windows),
            'accountBound':False,'completeAccountQuotaProven':False,'eligibleForDispatch':False,
            'reason':'actual_same_account_cli_fixture_and_window_coverage_unqualified','resetRedeemed':False}

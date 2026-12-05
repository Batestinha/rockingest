import fcntl,json,os,pty,struct,subprocess,sys,time,tty,unittest
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from native_quota import *
from gemini_models import parse_model_options,oauth_profile_settings,native_model_list_argv
from native_quota_pty import Screen,menu_exact,observe_pty,native_argv

NOW=datetime(2026,12,5,19,0,tzinfo=timezone.utc).timestamp()
CLAUDE="""Usage
Current session: 25% used · resets Dec 5, 9:00pm (UTC)
Current week (all models): 40% used · resets Dec 10, 8:00pm (UTC)
"""
GOOGLE="""Select Model
Model usage
Pro         ██████ 25% Resets: 9:00 PM (2h)
Flash       ███ 10% Resets: 11:00 PM (4h)
Flash Lite  ░░ 0% Resets: 8:30 PM (1h 30m)
(Press Esc to close)
"""
GROK="""Usage limit
Weekly limit: 34%
Next reset: Dec 11, 18:00
"""

class Quota(unittest.TestCase):
    def test_provider_native_formats_conservative_and_no_authority(self):
        for p,screen,tiers,number in [('anthropic',CLAUDE,(),2),('google',GOOGLE,('Pro','Flash','Flash Lite'),3),('xai',GROK,(),1)]:
            with self.subTest(p=p):
                got=project(p,screen,NOW,expected_tiers=tiers)
                self.assertEqual(len(got['windows']),number)
                self.assertTrue(got['observedReserveSatisfied'])
                self.assertFalse(got['eligibleForDispatch']);self.assertFalse(got['accountBound']);self.assertFalse(got['resetRedeemed'])
                self.assertNotIn('screen',got)
    def test_all_visible_windows_reserve_and_rounding(self):
        s=CLAUDE+'Current week (Fable): 69% used · resets Dec 10, 8:00pm (UTC)\n'
        got=project('anthropic',s,NOW)
        self.assertEqual(len(got['windows']),3);self.assertFalse(got['observedReserveSatisfied'])
        self.assertFalse(project('xai',GROK.replace('34%','69%'),NOW)['observedReserveSatisfied'])
        self.assertFalse(project('google',GOOGLE.replace('25%','69%'),NOW,expected_tiers=('Pro','Flash','Flash Lite'))['observedReserveSatisfied'])
    def test_missing_unbound_stale_and_historical_tokens_refused(self):
        for p,s,tiers in [('anthropic',CLAUDE.replace(' (UTC)',''),()),('anthropic',CLAUDE+'Current week (Fable): 0% used',()),
                          ('anthropic',CLAUDE.replace('Dec 10','Dec 3'),()),('google','No API calls have been made in this session.',('Pro',)),
                          ('google',GOOGLE.replace('Flash Lite  ░░ 0% Resets: 8:30 PM (1h 30m)',''),('Pro','Flash','Flash Lite')),
                          ('google',GOOGLE.replace('9:00 PM (2h)','8:30 PM (2h)'),('Pro','Flash','Flash Lite')),
                          ('xai','sessionId: 12\nturns: 10\ncostUsdTicks: 0',()),('xai',GROK.replace('Weekly limit','Usage'),()),
                          ('xai',GROK.replace('Dec 11','Dec 1'),()),('xai',GROK+GROK,())]:
            with self.subTest(p=p,s=s),self.assertRaises(QuotaUnavailable):project(p,s,NOW,expected_tiers=tiers)
    def test_claude_post_response_only_parser_and_ambiguous_statusline(self):
        v={'rate_limits':{'five_hour':{'used_percentage':20.4,'resets_at':NOW+3600},'seven_day':{'used_percentage':45.2,'resets_at':NOW+86400}}}
        self.assertEqual(claude_statusline(v,NOW)[0]['usedPercentUpperBound'],20.4)
        with self.assertRaises(QuotaUnavailable):claude_statusline({},NOW)
        with self.assertRaises(QuotaUnavailable):claude_statusline({'rate_limits':{'five_hour':v['rate_limits']['five_hour']}},NOW)
    def test_ansi_overwrites_not_accumulated_and_menu_needs_exact_command(self):
        scr=Screen()
        scr.feed(b'Weekly limit: 4%\r\nNext reset: Dec 11, 18:00')
        self.assertIn('4%',scr.text())
        scr.feed(b'\x1b[2J\x1b[HWeekly limit: 99%\r\nNext reset: Dec 11, 18:00')
        self.assertNotIn('4%',scr.text())
        self.assertFalse(project('xai',scr.text(),NOW)['observedReserveSatisfied'])
        self.assertFalse(menu_exact('anthropic','> /usage'))
        self.assertFalse(menu_exact('anthropic','/usage Show plan usage limits\n/usage-credits View credits'))
        self.assertTrue(menu_exact('anthropic','/usage Show plan usage limits'))
        self.assertTrue(menu_exact('google','/model Manage model configuration'))
        self.assertTrue(menu_exact('xai','/usage View credit usage built-in'))
        self.assertFalse(menu_exact('xai','/usage View credit usage skill'))
    def test_real_local_pty_fake_cli_only_slash_then_return(self):
        # Process is a deterministic stand-in, not an authenticated native
        # fixture or provider call. Real PTY + actual bytes verify the state
        # machine; protected operator never prints raw screen.
        snippet=r'''import os,sys,time
def display(x):os.write(1,b"\x1b[2J\x1b[H"+x.encode().replace(b"\n",b"\r\n"))
display("Grok Build\n>\n")
b=b""
while len(b)<len(b"/usage"):b+=os.read(0,100)
if b!=b"/usage":sys.exit(5)
display("Grok Build\n/usage View credit usage (built-in)\n")
if os.read(0,1)!=b"\r":sys.exit(6)
display("Usage limit\nWeekly limit: 34%\nNext reset: Dec 11, 18:00\n")
time.sleep(10)
'''
        master,slave=pty.openpty();tty.setraw(slave);fcntl.ioctl(slave,0x5414,struct.pack('HHHH',64,160,0,0))
        p=subprocess.Popen([sys.executable,'-c',snippet],stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
        os.close(slave)
        try:
            got=observe_pty('xai',master,p,version='1.0.104',deadline_seconds=5,wall=lambda:NOW)
            self.assertEqual(got['nativeCommand'],'/usage');self.assertFalse(got['modelPromptSubmitted'])
            self.assertFalse(got['eligibleForDispatch']);self.assertFalse(got['rawTerminalRetained'])
        finally:p.terminate();p.wait(timeout=3);os.close(master)

    def test_exact_native_argument_roster_and_no_cross_provider_or_prompt(self):
        for p,exe in [('anthropic','claude'),('google','gemini'),('xai','grok')]:
            args=native_argv(p,'/usr/local/bin/'+exe)
            self.assertEqual(args[0],'/usr/local/bin/'+exe)
            self.assertFalse(any(x in args for x in ('-p','--prompt','--model','--api-key')))
        with self.assertRaises(QuotaUnavailable):native_argv('anthropic','/usr/local/bin/codex')
        with self.assertRaises(QuotaUnavailable):native_argv('google','gemini')

    def test_wrong_menu_real_pty_never_sends_enter(self):
        snippet=r'''import os,select,sys
def display(x):os.write(1,b"\x1b[2J\x1b[H"+x.encode().replace(b"\n",b"\r\n"))
display("Claude Code\n>\n")
b=b""
while len(b)<len(b"/usage"):b+=os.read(0,100)
if b!=b"/usage":sys.exit(4)
display("Claude Code\n/usage-credits View billing settings\n")
if select.select([0],[],[],1.2)[0]:sys.exit(5)
sys.exit(0)
'''
        master,slave=pty.openpty();tty.setraw(slave);fcntl.ioctl(slave,0x5414,struct.pack('HHHH',64,160,0,0))
        proc=subprocess.Popen([sys.executable,'-c',snippet],stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
        os.close(slave)
        try:
            with self.assertRaises(QuotaUnavailable):
                observe_pty('anthropic',master,proc,version='2.1.337',deadline_seconds=4,wall=lambda:NOW)
            self.assertEqual(proc.wait(timeout=2),0)
        finally:
            if proc.poll() is None:proc.terminate();proc.wait(timeout=2)
            os.close(master)

    def test_official_gemini_model_options_are_not_account_quota_or_entitlement(self):
        data=[{'modelId':'auto','id':'auto','contextLimits':{'inputTokens':100}},
              {'modelId':'gemini-3-pro','id':'gemini-3-pro','contextLimits':{'inputTokens':100,'outputTokens':30}}]
        got=parse_model_options(json.dumps(data).encode())
        self.assertEqual(got['aliases'],['auto']);self.assertEqual(got['models'][0]['model'],'gemini-3-pro')
        self.assertFalse(got['eligibleForDispatch']);self.assertFalse(got['providerModelEntitlementProven'])
        self.assertEqual(oauth_profile_settings()['security']['auth']['enforcedType'],'oauth-personal')
        self.assertEqual(oauth_profile_settings()['billing']['overageStrategy'],'never')
        self.assertEqual(native_model_list_argv('/usr/local/bin/gemini'),['/usr/local/bin/gemini','models','list','--output-format','json'])
        data[1]['id']='different'
        with self.assertRaises(ValueError):parse_model_options(json.dumps(data).encode())

if __name__=='__main__':unittest.main()

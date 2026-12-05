class Select(unittest.TestCase):
    """Successor selector controls; all account/role rows are local fixtures."""
    def setUp(self):
        old={'accountRef':R,'provider':'openai','model':'gpt-6.1-sol','reasoningSettings':{'reasoning.effort':'ultra'},
             'tasks':['parser_repair'],'routeKey':S,'roles':['engine','automation']}
        account={'accountRef':R,'provider':'openai','accessType':'subscription','credentialGenerationSha256':S}
        def model(name,effort='ultra'):
            return {'model':name,'inputModalities':['image'],'reasoningEfforts':[effort]}
        self.model=model;self.roster={'assignedRoutes':[old],'enabledAccounts':[account]}
        entries=[model('gpt-6.2-astra'),model(old['model'])]
        self.models=[{**account,'source':'subscription_client','checkedAt':datetime.now(timezone.utc).isoformat(),
                     'accountBinding':'registered_credential_login_confirmed','profileAccountSha256':T,'complete':True,
                     'models':entries,'catalogSha256':digest(entries)}]

    def test_actual_offer_is_opportunity_not_promotion(self):
        x=selection(self.roster,self.models)
        self.assertEqual(x['decision'],'benchmark')
        self.assertEqual(x['new']['new']['model'],'gpt-6.2-astra')
        self.assertEqual(x['new']['new']['accountRef'],R)
        self.assertEqual(len(x['candidates']),1)

    def test_never_cross_account_documentation_stale_or_uncommissionable(self):
        from copy import deepcopy
        for mode in ('cross-account','docs','stale','text_only','wrong_effort','alias','older'):
            c=deepcopy(self.models)
            if mode=='cross-account':c[0]['accountRef']='d'*12
            elif mode=='docs':c[0]['source']='provider_documentation'
            elif mode=='stale':c[0]['checkedAt']=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
            elif mode=='text_only':c[0]['models'][0]['inputModalities']=['text']
            elif mode=='wrong_effort':c[0]['models'][0]['reasoningEfforts']=['low']
            elif mode=='alias':c[0]['models'][0]['model']='latest'
            else:c[0]['models'][0]['model']='gpt-6.0-sol'
            c[0]['catalogSha256']=digest(c[0]['models'])
            self.assertEqual(selection(self.roster,c)['decision'],
               'candidate_pending' if mode in ('cross-account','docs','stale') else 'no_stronger_candidate',mode)

    def test_newer_lower_or_unknown_tier_is_measured_not_ranked(self):
        c=self.models[0]
        c['models']=[self.model('gpt-7.1-luna'),self.model('gpt-6.3-terra'),*c['models']]
        c['catalogSha256']=digest(c['models'])
        got=selection(self.roster,self.models)
        self.assertEqual(got['new']['new']['model'],'gpt-7.1-luna')
        self.assertEqual({p['new']['new']['model'] for p in got['candidates']},
                         {'gpt-7.1-luna','gpt-6.3-terra','gpt-6.2-astra'})

    def test_unknown_concrete_generation_is_visible_pending(self):
        c=self.models[0];old=c['models'][1]
        for offered in ('gpt-vnext','gpt-6.1-nova'):
            c['models']=[self.model(offered),old];c['catalogSha256']=digest(c['models'])
            got=selection(self.roster,self.models)
            self.assertEqual(got['decision'],'candidate_pending')
            self.assertTrue(any(x['model']==offered and x['status']=='pending' for x in got['opportunities']))

    def test_claude_peers_and_grok_last_without_inventing_quota(self):
        claude={'accountRef':'1'*12,'provider':'anthropic','accessType':'subscription','credentialGenerationSha256':S}
        grok={'accountRef':'e'*12,'provider':'xai','accessType':'subscription','credentialGenerationSha256':S}
        roster={'enabledAccounts':[claude,grok,*self.roster['enabledAccounts']],
          'assignedRoutes':[{'routeKey':T,'accountRef':claude['accountRef'],'provider':'anthropic','model':'claude-opus-5-4',
                            'reasoningSettings':{'effort':'high'},'tasks':['parser_repair'],'roles':['engine','automation']},
                            {'routeKey':'d'*64,'accountRef':grok['accountRef'],'provider':'xai','model':'grok-4',
                            'reasoningSettings':{'reasoning_effort':'high'},'tasks':['parser_repair'],'roles':['engine']},
                            *self.roster['assignedRoutes']]}
        def cat(acct,source,names):
            items=[self.model(name,'high') for name in names]
            aliases=[{'alias':name,'resolvedModel':name,'reasoningEfforts':['high']} for name in names]
            return {**acct,'source':source,'checkedAt':self.models[0]['checkedAt'],'models':items,
                    'catalogSha256':digest(items),'aliases':aliases,'aliasesSha256':digest(aliases),'complete':True,
                    'concreteIdsAccountBound':True,'profileAccountSha256':S,'accountBinding':'registered_credential_login_confirmed'}
        rows=[*self.models,cat(claude,'claude_control_initialize',['claude-opus-5-4','claude-opus-5-5']),
              cat(grok,'grok_models_profile',['grok-4','grok-5'])]
        got=selection(roster,rows)
        self.assertEqual(got['decision'],'benchmark')
        self.assertEqual(got['new']['new']['provider'],'anthropic')
        self.assertEqual({p['new']['new']['provider'] for p in got['candidates']},{'openai','anthropic'})
        self.assertTrue(any(x['provider']=='xai' and x['status']=='pending' for x in got['opportunities']))
        self.assertFalse(next(x for x in got['accountCoverage'] if x['provider']=='xai')['comparisonAdapter']['executable'])
        self.assertEqual(selection({'enabledAccounts':[claude],'assignedRoutes':[]},[rows[1]])['decision'],'no_stronger_candidate')

    def test_explicit_configured_unavailable_is_pending_not_active(self):
        got=selection({**self.roster,'assignedRoutes':[],'unavailableConfigured':[{
            'task':'parser_repair','provider':'anthropic','model':'claude-opus-4-7','reason':'assigned_api_canary_not_authorized'}]},self.models)
        self.assertEqual(got['decision'],'candidate_pending')
        self.assertEqual(got['opportunities'][0]['reason'],'assigned_api_canary_not_authorized')

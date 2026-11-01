import {describe,expect,it} from 'vitest';
import {accountsNeedingSignIn} from './SignInBanner.js';

const account=(overrides:Record<string,unknown>)=>({name:'Claude',enabled:true,accessType:'subscription',health:'error',
  assignedRoutes:['topo_extraction'],capabilities:{},...overrides});

describe('accountsNeedingSignIn',()=>{
  it('lists only active, routed subscription accounts that lost their sign-in',()=>{
    expect(accountsNeedingSignIn([account({}),account({name:'Idle',assignedRoutes:[]}),account({name:'Off',enabled:false}),
      account({name:'Fine',health:'ready'}),account({name:'Key',accessType:'api'})] as never)).toEqual(['Claude']);
  });
});

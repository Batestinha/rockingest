import {Alert,Button} from 'antd';
import {useEffect,useState} from 'react';
import {ingestApi} from './api.js';
import {t} from './i18n.js';

type Account={name:string;enabled:boolean;accessType:string;health:string;assignedRoutes:string[];capabilities:{accountIdentity?:{email?:string|null}|null}};

/** Active, routed accounts whose sign-in was lost (the engine reports these as health "error"). */
export function accountsNeedingSignIn(connections:Account[]):string[]{
  return connections.filter(item=>item.enabled&&item.accessType==='subscription'&&item.health==='error'&&item.assignedRoutes.length>0)
    .map(item=>item.name||item.capabilities.accountIdentity?.email||'');
}

const REFRESH_MS=5*60_000;

export function SignInBanner({onOpen}:{onOpen:()=>void}){
  const [names,setNames]=useState<string[]>([]);
  useEffect(()=>{let active=true;
    const load=()=>void ingestApi.modelSettings().then(value=>{if(active)setNames(accountsNeedingSignIn(value.connections as Account[]));}).catch(()=>{});
    load();const timer=setInterval(load,REFRESH_MS);return()=>{active=false;clearInterval(timer);};},[]);
  if(!names.length)return null;
  return <Alert type="warning" showIcon className="sign-in-banner" message={t('{0} needs signing in again',names.join(', '))}
    description={t('Work moves to your other accounts meanwhile. Anything no account can take finishes with its facts marked uncertain, and reopens automatically after you sign in.')}
    action={<Button size="small" onClick={onOpen}>{t('Open Settings')}</Button>}/>;
}

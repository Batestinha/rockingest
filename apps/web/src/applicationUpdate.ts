import {useEffect,useState} from 'react';

const CHECK_INTERVAL_MS=60_000;
const ASSET=/\/assets\/index-[\w-]+\.js/u;

export const scriptAsset=(text:string|null|undefined)=>text?.match(ASSET)?.[0]??null;

/** A newer build is out when the served page names a different script. Anything else, such as a sign-in page, says nothing. */
export async function updateIsAvailable(loaded:string|null,read:()=>Promise<{ok:boolean;text:()=>Promise<string>}>){
  if(!loaded)return false;
  try{
    const response=await read();
    if(!response.ok)return false;
    const served=scriptAsset(await response.text());
    return served!==null&&served!==loaded;
  }catch{return false;}
}

/** Checks while the tab is visible. Never reloads by itself: an upload or unsaved edit may be open. */
export function useApplicationUpdate(){
  const [available,setAvailable]=useState(false);
  useEffect(()=>{
    if(!import.meta.env.PROD)return;
    const loaded=scriptAsset(document.querySelector('script[src*="/assets/index-"]')?.getAttribute('src'));
    let last=-Infinity,stopped=false;
    const check=()=>{
      if(document.visibilityState!=='visible'||!navigator.onLine||Date.now()-last<CHECK_INTERVAL_MS)return;
      last=Date.now();
      void updateIsAvailable(loaded,()=>fetch('/',{cache:'no-store',credentials:'same-origin'})).then(found=>{if(found&&!stopped)setAvailable(true);});
    };
    const timer=window.setInterval(check,CHECK_INTERVAL_MS);
    document.addEventListener('visibilitychange',check);window.addEventListener('online',check);
    return()=>{stopped=true;window.clearInterval(timer);document.removeEventListener('visibilitychange',check);window.removeEventListener('online',check);};
  },[]);
  return available;
}

/** Keep a slow response useful: the next poll starts after it settles. */
export function startSourcePolling(load:()=>Promise<void>,visible:()=>boolean,interval=15_000){
  let stopped=false;let timer:ReturnType<typeof setTimeout>;
  const poll=async(first=false)=>{
    if(!stopped&&(first||visible()))await load();
    if(!stopped)timer=setTimeout(()=>void poll(),interval);
  };
  void poll(true);
  return ()=>{stopped=true;clearTimeout(timer);};
}

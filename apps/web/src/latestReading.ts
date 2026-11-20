/**
 * One reading at a time for a polled view. A timed poll never starts while a reading is still on its way, so a
 * reading slower than the poll interval still arrives: Cabo's processing history took 24-30 s against a 15 s poll,
 * each poll superseded the request before it, and the drawer never left "Loading history" (2026-11-20). What the
 * person asks for (opening the view, Refresh) always starts and supersedes an older reading; a cancelled reader
 * applies nothing.
 */
export function latestReading<T>(fetch:()=>Promise<T>,apply:(value:T)=>void,fail:(error:unknown)=>void){
  let generation=0,inFlight=0;
  const start=()=>{
    const attempt=++generation;inFlight=attempt;
    void fetch().then(value=>{if(attempt===generation)apply(value);},error=>{if(attempt===generation)fail(error);})
      .finally(()=>{if(inFlight===attempt)inFlight=0;});
  };
  return {
    request:start,
    poll:()=>{if(!inFlight)start();},
    cancel:()=>{generation++;inFlight=0;},
  };
}

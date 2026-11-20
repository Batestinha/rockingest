import {expect,it} from 'vitest';
import {latestReading} from './latestReading.js';

function deferred<T>(){let resolve!:(value:T)=>void,reject!:(error:unknown)=>void;
  const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};}
const settle=()=>new Promise(resolve=>setTimeout(resolve,0));

it('a reading slower than the poll interval still arrives (Cabo history, 2026-11-20)',async()=>{
  const calls:ReturnType<typeof deferred<string>>[]=[],applied:string[]=[];
  const reader=latestReading(()=>{const call=deferred<string>();calls.push(call);return call.promise;},value=>applied.push(value),()=>{});
  reader.request();reader.poll();reader.poll();
  expect(calls).toHaveLength(1);
  calls[0]!.resolve('history');await settle();
  expect(applied).toEqual(['history']);
  reader.poll();expect(calls).toHaveLength(2);
});

it('what the person asks for supersedes an older reading, whose late answer is never shown',async()=>{
  const calls:ReturnType<typeof deferred<string>>[]=[],applied:string[]=[];
  const reader=latestReading(()=>{const call=deferred<string>();calls.push(call);return call.promise;},value=>applied.push(value),()=>{});
  reader.request();reader.request();
  calls[1]!.resolve('fresh');await settle();calls[0]!.resolve('stale');await settle();
  expect(applied).toEqual(['fresh']);
});

it('a cancelled reader applies nothing, a failure is reported once, and polling resumes after it',async()=>{
  const calls:ReturnType<typeof deferred<string>>[]=[],applied:string[]=[],failed:unknown[]=[];
  const reader=latestReading(()=>{const call=deferred<string>();calls.push(call);return call.promise;},value=>applied.push(value),error=>failed.push(error));
  reader.request();calls[0]!.reject(new Error('offline'));await settle();
  expect(failed).toHaveLength(1);
  reader.poll();expect(calls).toHaveLength(2);
  reader.cancel();calls[1]!.resolve('late');await settle();
  expect(applied).toEqual([]);
});

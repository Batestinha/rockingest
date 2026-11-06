import {afterEach,expect,it,vi} from 'vitest';
import {startSourcePolling} from './sourcePolling.js';

afterEach(()=>vi.useRealTimers());

it('accepts a response slower than the polling interval without overlapping requests',async()=>{
  vi.useFakeTimers();let resolve!:()=>void;
  const request=new Promise<void>(done=>{resolve=done;});
  const load=vi.fn(()=>request),stop=startSourcePolling(load,()=>true);
  await vi.advanceTimersByTimeAsync(45_000);
  expect(load).toHaveBeenCalledTimes(1);
  resolve();await vi.advanceTimersByTimeAsync(0);
  await vi.advanceTimersByTimeAsync(14_999);expect(load).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);expect(load).toHaveBeenCalledTimes(2);
  stop();
});

it('does not schedule another request when a pending page is closed or its search changes',async()=>{
  vi.useFakeTimers();let resolve!:()=>void;
  const load=vi.fn(()=>new Promise<void>(done=>{resolve=done;}));
  const stop=startSourcePolling(load,()=>true);stop();resolve();
  await vi.advanceTimersByTimeAsync(60_000);expect(load).toHaveBeenCalledTimes(1);
});

it('waits while hidden and resumes when the page becomes visible',async()=>{
  vi.useFakeTimers();let visible=false;const load=vi.fn(async()=>{});
  const stop=startSourcePolling(load,()=>visible);
  await vi.advanceTimersByTimeAsync(30_000);expect(load).toHaveBeenCalledTimes(1);
  visible=true;await vi.advanceTimersByTimeAsync(15_000);expect(load).toHaveBeenCalledTimes(2);
  stop();
});

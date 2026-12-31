import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ProviderRetryStatus, retryStatusText } from '../../frontend/components/provider-retry-status';
import type { ProviderRetry } from '../../frontend/lib/runtime-adapter';
const retry: ProviderRetry = { session_id:'session:a',turn_id:'turn:a',resolved_model_call_id:'call:a',draft_id:'draft:a',attempt:3,retry_number:3,max_retries:5,phase:'waiting',reason:'connection_recovery',remaining_seconds:8.3,has_semantic_output:false,observedAt:1000 };
afterEach(()=>{cleanup();vi.useRealTimers();vi.restoreAllMocks();});
const numbers=(text:string)=>text.match(/-?\d+(?:\.\d+)?/g)?.map(Number);
it('counts down from receipt with a monotonic local clock and rounds up',()=>{
 expect(numbers(retryStatusText(retry,1000))).toEqual([9,3,5]);
 expect(numbers(retryStatusText(retry,1300))).toEqual([8,3,5]);
 expect(numbers(retryStatusText(retry,12000))).toEqual([0,3,5]);
 const reconnect={...retry,phase:'reconnecting' as const};
 const connecting=retryStatusText(reconnect,999999);
 const regenerating=retryStatusText({...reconnect,has_semantic_output:true},999999);
 expect(numbers(connecting)).toEqual([3,5]);
 expect(numbers(regenerating)).toEqual([3,5]);
 expect(connecting).not.toBe(regenerating);
 expect(retryStatusText({...reconnect,reason:'tool_argument_regeneration'},999999)).toBe(regenerating);
});
it('distinguishes the reasons for waiting at the same countdown and retry number',()=>{
 const labels=[retryStatusText(retry,1000),retryStatusText({...retry,reason:'provider_recovery'},1000),
  retryStatusText({...retry,reason:'tool_argument_regeneration'},1000),retryStatusText({...retry,has_semantic_output:true},1000)];
 for(const label of labels) expect(numbers(label)).toEqual([9,3,5]);
 expect(new Set(labels).size).toBe(labels.length);
});
it('clears explicit null, restores the current fact on remount, and adds no controls',()=>{
 vi.useFakeTimers(); let now=1000;vi.spyOn(performance,'now').mockImplementation(()=>now);
 const displayed=()=>numbers(screen.getByRole('status').textContent!);
 const view=render(<ProviderRetryStatus retry={retry}/>);expect(displayed()).toEqual([9,3,5]);
 now=3400;act(()=>vi.advanceTimersByTime(400));expect(displayed()).toEqual([6,3,5]);
 view.rerender(<ProviderRetryStatus retry={null}/>);expect(screen.queryByRole('status')).toBeNull();
 expect(vi.getTimerCount()).toBe(0);
 view.rerender(<ProviderRetryStatus retry={{...retry,phase:'reconnecting'}}/>);expect(displayed()).toEqual([3,5]);
 expect(screen.queryByRole('button')).toBeNull();
 view.unmount();render(<ProviderRetryStatus retry={{...retry,remaining_seconds:2,observedAt:now}}/>);expect(displayed()).toEqual([2,3,5]);
});

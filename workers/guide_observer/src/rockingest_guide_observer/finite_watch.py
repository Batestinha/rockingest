"""Finish a bounded watch after current due work settles; never kill a call."""


def disposition(schedule,now,deadline,minimum_delay=10):
    if not isinstance(schedule,dict) or schedule.get('contract')!='rockingest.guide-proposal-schedule.v1':
        return {'state':'held_schedule_unavailable','park':True,'nextInterestingAt':None,'qualificationPassed':False}
    if type(now) is not int or type(deadline) is not int or minimum_delay<1:
        raise ValueError('qualification_watch_time_invalid')
    next_at=schedule.get('nextInterestingAt')
    if type(next_at) is not int:
        return {'state':'held_schedule_unavailable','park':True,'nextInterestingAt':None,'qualificationPassed':False}
    pending=schedule.get('currentTargetDue') or any(schedule.get(k,0)>0 for k in ('incompleteCaptureSections','unscannedDiscoveryScopes','incompleteOutputSections','incompleteReviewSections')) or any(
        type(schedule.get(k)) is int and schedule[k]<=now for k in ('nextRetainedRecheckAt','nextMarkedCheckAt'))
    last=schedule.get('lastNativeDisposition')
    # An actual turn just returned a result. Make one bounded follow-up so a
    # direct empty queue cannot conceal another due retained upgrade/recheck.
    if last and last!='proposal_qualification_window_status_unavailable':pending=True
    if now>=deadline or not pending or next_at>=deadline:
        return {'state':'watch_deadline' if now>=deadline or next_at>=deadline else 'due_work_settled_waiting',
                'park':True,'nextInterestingAt':next_at,'qualificationPassed':False}
    return {'state':'due_work_remains','park':False,'sleepSeconds':max(minimum_delay,next_at-now),
            'nextInterestingAt':next_at,'qualificationPassed':False}

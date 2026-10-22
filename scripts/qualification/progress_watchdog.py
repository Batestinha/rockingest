"""Restart-safe stall detection based only on durable per-source stage results."""
from dataclasses import dataclass, field
from datetime import datetime


def epoch(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


@dataclass
class ProgressWatchdog:
    threshold_seconds: float = 900
    stages: dict = field(default_factory=dict)

    def observe(self, source, stage, *, completed, required, now, accepted_at=None,
                last_progress_at=None, external_blocker=None, paused=False):
        key = f'{source}:{stage}'
        current = self.stages.get(key)
        evidence_time = epoch(last_progress_at)
        if current is None:
            current = {'completed': completed, 'since': evidence_time or epoch(accepted_at) or now}
        elif completed > current['completed']:
            current = {'completed': completed, 'since': evidence_time or now}
        elif evidence_time and evidence_time>current['since']:
            # Partial independent checks are durable progress; provider successes are not.
            current = {'completed': completed, 'since': evidence_time}
        elif completed < current['completed']:
            # A new generation has different obligations; its accepted time is
            # explicit and must not inherit completion from a previous source.
            current = {'completed': completed, 'since': epoch(accepted_at) or now}
        self.stages[key] = current
        # Pause intervals survive observer restarts and do not become a stall
        # immediately after an operator resumes the source.
        if paused and current.get('pausedSince') is None:
            current['pausedSince'] = now
        elif not paused and current.get('pausedSince') is not None:
            current['pausedSeconds'] = current.get('pausedSeconds', 0) + max(0, now-current.pop('pausedSince'))
        excluded = current.get('pausedSeconds', 0)
        if current.get('pausedSince') is not None:
            excluded += max(0, now-current['pausedSince'])
        elapsed = max(0, now - current['since'] - excluded)
        unfinished = required is None or completed < required
        return {'source': source, 'stage': stage, 'secondsWithoutProgress': int(elapsed),
                'classification': 'complete' if not unfinished else 'paused' if paused else
                    'external' if external_blocker else 'defective' if elapsed >= self.threshold_seconds else 'processing',
                'reason': external_blocker, 'lastDurableProgressAt': current['since']}

    def observe_snapshot(self,source,progress,*,now,paused=False,external_blocker=None):
        completion=progress['completion']
        external_blocker=progress.get('waitReason') or external_blocker
        stages=[]
        for name,state in progress['stages'].items():
            observed=self.observe(source,name,completed=state['verified'],required=state['required'],now=now,
                accepted_at=state['startedAt'],last_progress_at=state['lastProgressAt'],
                paused=paused,external_blocker=external_blocker)
            if state['blocked']:observed['classification']='defective'
            elif name=='reconciliation' and not state['required'] and not completion['complete']:
                observed['classification']='pending'
            stages.append(observed)
        # A zero queue between discovery and reconciliation never ends a watch.
        return {'source':source,'complete':bool(completion['complete'] and completion['receipt']),
                'receipt':completion['receipt'],'stages':stages,
                'lastProviderSuccessAt':progress['providerProgress']['lastSuccessAt']}

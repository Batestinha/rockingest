"""Durable soak accounting. Queue waits count; explicit downtime is excluded.

Callers supply source acceptance/completion times and retained execution events.
Polling activity is never evidence of completion. This module starts no soak.
All times are UTC epoch seconds; serialize ``state`` after each observation.
"""
from dataclasses import dataclass, field


def duration_union(intervals, start, end):
    merged = []
    for left, right in sorted((max(start, a), min(end, b)) for a, b in intervals):
        if right <= left:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return sum(right-left for left, right in merged)


@dataclass
class SoakMetrics:
    state: dict = field(default_factory=lambda: {'sources': {}, 'downtime': {}, 'interruptions': {}, 'executions': {}})

    def source(self, source_id, generation, accepted_at, *, extracted_pages, ready_pages,
               ready_facts, remaining_work, observed_at):
        key = f'{source_id}:{generation}'
        prior = self.state['sources'].get(key)
        if prior and prior['acceptedAt'] != accepted_at:
            raise ValueError('A generation cannot change its acceptance time')
        if observed_at < accepted_at or min(extracted_pages, ready_pages, ready_facts, *remaining_work.values()) < 0:
            raise ValueError('Invalid source observation')
        complete = not any(value for stage, value in remaining_work.items() if stage != 'humanReview')
        self.state['sources'][key] = {
            'sourceId': source_id, 'generation': generation, 'acceptedAt': accepted_at,
            'extractedPages': extracted_pages, 'readyPages': ready_pages, 'readyFacts': ready_facts,
            'remainingWork': remaining_work,
            'completedAt': (prior or {}).get('completedAt', observed_at) if complete else None,
            'observedAt': observed_at,
        }
        if complete and self.state['sources'][key]['completedAt'] is None:
            self.state['sources'][key]['completedAt'] = observed_at

    def downtime(self, event_id, start, end, reason):
        if reason not in {'operator_pause', 'deployment', 'service_unavailable'} or end < start:
            raise ValueError('Downtime needs an explicit, bounded cause')
        self.state['downtime'][event_id] = {'start': start, 'end': end, 'reason': reason}

    def interruption(self, event_id, *, at, kind, classification, recovered_at=None):
        if classification not in {'working_properly', 'defective', 'unclassified'}:
            raise ValueError('Unknown interruption classification')
        prior = self.state['interruptions'].get(event_id)
        if prior and (prior['at'], prior['kind']) != (at, kind):
            raise ValueError('An interruption identity cannot change')
        self.state['interruptions'][event_id] = dict(at=at, kind=kind,
            classification=classification, recoveredAt=recovered_at)

    def execution(self, request_id, start, end, stage, memory_peak_bytes):
        if end < start or memory_peak_bytes is not None and memory_peak_bytes < 0:
            raise ValueError('Invalid execution receipt')
        self.state['executions'][request_id] = dict(start=start, end=end, stage=stage, memoryPeakBytes=memory_peak_bytes)

    def report(self, now):
        intervals = [(row['start'], row['end']) for row in self.state['downtime'].values()]
        sources = []
        for row in self.state['sources'].values():
            end = row['completedAt'] if row['completedAt'] is not None else now
            real = max(0, end-row['acceptedAt'])
            active = max(0, real-duration_union(intervals, row['acceptedAt'], end))
            sources.append({**row, 'realSeconds': real, 'activeSeconds': active,
                'readyPagesPerActiveHour': row['readyPages']*3600/active if active else None,
                'readyFactsPerActiveHour': row['readyFacts']*3600/active if active else None})
        counts = {kind: sum(row['classification'] == kind for row in self.state['interruptions'].values())
                  for kind in ('working_properly', 'defective', 'unclassified')}
        return {'schemaVersion': 'rockingest.soak-metrics.v1', 'sources': sources,
            'interruptions': {'total': len(self.state['interruptions']), **counts},
            'workerSeconds': sum(row['end']-row['start'] for row in self.state['executions'].values()),
            'completionTimeMeaning': 'First verified zero-work observation; human review excluded',
            'activeTimeMeaning': 'Elapsed time excluding explicit downtime; queue and provider waits included'}


def apply_observation(metrics, observation):
    """One explicit, restart-safe monitoring sample; never infer a completed stage."""
    if observation.get('schemaVersion') != 'rockingest.soak-observation.v1':
        raise ValueError('Versioned soak observation required')
    now=observation['observedAt']
    for row in observation['sources']:
        metrics.source(row['sourceId'],row['generation'],row['acceptedAt'],
            extracted_pages=row['extractedPages'],ready_pages=row['readyPages'],ready_facts=row['readyFacts'],
            remaining_work=row['remainingWork'],observed_at=now)
    for row in observation.get('downtime',[]):
        metrics.downtime(row['id'],row['start'],row['end'],row['reason'])
    for row in observation.get('interruptions',[]):
        metrics.interruption(row['id'],at=row['at'],kind=row['kind'],classification=row['classification'],
            recovered_at=row.get('recoveredAt'))
    for row in observation.get('executions',[]):
        metrics.execution(row['id'],row['start'],row['end'],row['stage'],row.get('memoryPeakBytes'))
    return metrics.report(now)


def main():
    import argparse
    import json
    import os
    from pathlib import Path
    import sys
    import tempfile
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',required=True,help='Persistent accounting JSON; keep across monitor restarts')
    args=parser.parse_args()
    target=Path(args.state)
    metrics=SoakMetrics(json.loads(target.read_text())) if target.exists() else SoakMetrics()
    report=apply_observation(metrics,json.load(sys.stdin))
    descriptor,temporary=tempfile.mkstemp(prefix='.'+target.name+'-',dir=target.parent)
    try:
        with os.fdopen(descriptor,'w') as output:
            json.dump(metrics.state,output,sort_keys=True);output.write('\n');output.flush();os.fsync(output.fileno())
        os.replace(temporary,target)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)
    print(json.dumps(report,sort_keys=True))


if __name__=='__main__':main()

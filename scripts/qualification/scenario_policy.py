"""Qualification oracles; no application state changes or worker advancement.

Eligible time is a test deadline measure, not soak active elapsed time. Queue
and provider waits still count towards wall time. Only fresh, explicit host
capacity deferrals receive a separate, bounded allowance.
"""
from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite

CAPACITY_CODES = {'cpu_capacity', 'memory_capacity', 'io_pressure'}
# Both the production host monitor and Rockingest's source-admission reader
# accept snapshots for two minutes. Its native scheduler polls once a minute.
# This is observation freshness, not additional stall or capacity-wait time.
SCHEDULER_SNAPSHOT_FRESHNESS_SECONDS = 120


class ScenarioFailure(RuntimeError):
    def __init__(self, classification, detail, **evidence):
        super().__init__(detail)
        self.classification = classification
        self.evidence = evidence


def admission(observation, activities=None):
    summary = observation.get('schedulerAdmission') or {}
    observed = summary.get('observedAt')
    try:
        age = observation['observedAt'] - datetime.fromisoformat(observed.replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError, AttributeError):
        age = float('inf')
    if summary.get('availability') not in {'current', 'partial'} or not -5 <= age <= SCHEDULER_SNAPSHOT_FRESHNESS_SECONDS:
        return 'unknown', set()
    relevant = lambda row: row.get('applicationKey') == 'climbing-ingest' and (
        activities is None or row.get('activityKey') in activities)
    # Native running work is positive eligibility evidence even if a different
    # application's discovery failed. Incomplete idle discovery remains unknown.
    if any(relevant(row) for row in summary.get('running', [])):
        return 'eligible', set()
    queues = [row for row in summary.get('queue', []) if relevant(row)]
    if summary.get('availability') != 'current' and (not queues or any(
            not row.get('waitReasons') or any(reason['code'] == 'provider_discovery_incomplete'
                for reason in row['waitReasons']) for row in queues)):
        return 'unknown', set()
    # A fresh native decision for every target queue remains observable when
    # another app failed discovery. Failed or unobserved target queues above
    # cannot acquire resource credit from that partial snapshot.
    reasons = {r['code'] for row in queues for r in row.get('waitReasons', [])}
    # An empty or mixed reason set is not proof that all target work is gated.
    if queues and all(row.get('waitReasons') for row in queues) and reasons and reasons <= CAPACITY_CODES:
        return 'capacity', reasons
    state_reasons = {r['code'] for r in summary.get('stateReasons', [])}
    if not queues and state_reasons and state_reasons <= CAPACITY_CODES:
        return 'capacity', state_reasons
    return 'eligible', reasons


@dataclass
class WaitBudget:
    eligible_limit: float
    capacity_limit: float = 900
    wall: float = 0
    eligible: float = 0
    capacity: float = 0
    unknown: float = 0
    reasons: dict = field(default_factory=dict)
    wall_limit: float | None = None

    def tick(self, seconds, state, reasons=()):
        if seconds < 0:
            raise ValueError('Observation clock moved backwards')
        self.wall += seconds
        if state == 'capacity':
            self.capacity += seconds
            for reason in reasons:
                self.reasons[reason] = self.reasons.get(reason, 0) + seconds
        else:
            self.eligible += seconds
            if state == 'unknown':
                self.unknown += seconds

    def failure(self):
        if self.unknown >= 60:
            return 'observation_unavailable'
        if self.wall_limit is not None and self.wall >= self.wall_limit:
            return 'wall_deadline'
        if self.capacity > self.capacity_limit:
            return 'environment_capacity_timeout'
        if self.eligible >= self.eligible_limit:
            return 'progress_deadline'
        if self.wall >= self.eligible_limit + self.capacity_limit:
            return 'wall_deadline'
        return None

    def report(self):
        limits = {'eligibleSeconds': self.eligible_limit, 'capacitySeconds': self.capacity_limit}
        if self.wall_limit is not None:
            limits['wallSeconds'] = self.wall_limit
        return {'wallSeconds': round(self.wall, 3), 'eligibleSeconds': round(self.eligible, 3),
                'capacityWaitSeconds': round(self.capacity, 3), 'unknownSeconds': round(self.unknown, 3),
                'capacityReasonsSeconds': self.reasons,
                'limits': limits}


class ProgressOracle:
    """Per-source counters cannot be refreshed by heartbeats or another stage.

Product-reported defects fail immediately, even if a caller's success predicate
is already true. Injected failures require exact source/stage/code expectations
with a finite expiry; durable-progress stalls are never allowlisted.
    """
    def __init__(self, stall_seconds=900, scope=None):
        self.stall_seconds = stall_seconds
        self.scope = None if scope is None else set(scope)
        self.stages = {}
        self.expected = []
        self.previous_at = None

    def expect(self, source_id, stage, code, until):
        if code == 'durable_progress_stalled':
            raise ValueError('A durable stall cannot be excused')
        if not source_id or not isfinite(until):
            raise ValueError('An expectation requires a source identity and finite expiry')
        self.expected.append((source_id, stage, code, until))

    def observe(self, observation):
        now = observation['observedAt']
        elapsed = 0 if self.previous_at is None else max(0, now - self.previous_at)
        self.previous_at = now
        prep = {}
        for row in observation.get('preparationProgress', []):
            prep.setdefault(row['resource_id'], []).append((row['phase'], row['completed_pages']))
        seen = set()
        for source in observation['sources']:
            progress = source['progress']
            issues = progress['issues']
            for issue in issues:
                if self.scope is not None and issue['stage'] not in self.scope:
                    continue
                if issue['kind'] != 'defect':
                    continue
                expected = any(source['sourceId'] == source_id and issue['stage'] == stage and
                    issue['code'] == code and now < until for source_id, stage, code, until in self.expected)
                if not expected:
                    raise ScenarioFailure('product_defect', 'Unexpected source defect',
                        source=source['displayName'], issue=issue)
            counters = []
            capture = progress['capture']
            extracted, verified = progress['extraction']['completed'], progress['verification']['completed']
            if capture['state'] != 'complete':
                value = tuple(sorted(prep.get(source['sourceId'], []))) if source['sourceKind'] == 'file' else capture['pages']
                counters.append(('Preparation' if source['sourceKind'] == 'file' else 'Capture', value,
                                 'guide-processing' if source['sourceKind'] == 'file' else 'web-captures', 'completed'))
            elif progress['extraction']['total'] is None or extracted < progress['extraction']['total']:
                counters.append(('Extraction', extracted, 'guide-processing', 'completed'))
            if verified < extracted:
                counters.append(('Fact checks', verified, 'content-review', 'completed'))
            if progress['presentation']['completed'] < extracted:
                counters.append(('Evidence presentation', progress['presentation']['completed'], 'guide-processing', 'completed'))
            if (capture['state'] == 'complete' and extracted == progress['extraction']['total'] and
                    verified == extracted and progress['presentation']['completed'] == verified):
                children = [s for s in observation['sources'] if s.get('parentSourceId') == source['sourceId']]
                observed_children = (bool(children) and len(children) == progress.get('linkedSources', {}).get('total') and
                                     any(not child['progress']['automatedComplete'] for child in children))
                # Linked files are a completion barrier, not work on the parent.
                # Each visible child has its own durable stage watchdog. Missing
                # children remain an unexplained obligation and cannot be waived.
                counters += [(row['stage'], -row['count'], 'content-review', 'remaining') for row in progress['remaining']
                             if row['stage'] != 'Linked files' or not observed_children]
            for stage, value, activity, metric in counters:
                if self.scope is not None and stage not in self.scope:
                    continue
                # Page completions and remaining jobs can share a display
                # label. Their units and deadlines must never be conflated.
                key = (source['sourceId'], stage, metric)
                seen.add(key)
                old = self.stages.get(key)
                if old is not None:
                    regressed = (metric == 'completed' and stage in {'Capture','Extraction','Fact checks','Evidence presentation'} and
                        isinstance(value, (int, float)) and isinstance(old['value'], (int, float)) and
                        value < old['value'])
                    if stage == 'Preparation':
                        current_pages = dict(value)
                        regressed = any(current_pages.get(phase, -1) < pages for phase, pages in old['value'])
                    if regressed:
                        raise ScenarioFailure('durable_progress_regressed', 'A durable checkpoint was lost',
                                              source=source['displayName'], stage=stage)
                state, _ = admission(observation, {activity})
                external = any(i['stage'] == stage and i['kind'] == 'external' for i in issues)
                remaining_count=next((row['count'] for row in progress['remaining'] if row['stage']==stage),None)
                prerequisite_count=sum(i.get('count',0) for i in issues if i['stage']==stage and
                    i['kind']=='wait' and i.get('code')=='prerequisites_pending')
                # Waiting finalizers cannot make progress while their upstream
                # tasks or accepted children run. Those tasks have their own
                # watchdogs, and unexpected defects still fail above.
                prerequisites=remaining_count is not None and prerequisite_count>=remaining_count
                waiting = state == 'capacity' or external or prerequisites
                checkpoint_stages={'Extraction':{'PDF processing stages','Extraction checkpoints'},
                    'Fact checks':{'Page review units'}}.get(stage,set())
                checkpoint=max((row.get('updatedAt') or '' for row in progress.get('stageProgress',[])
                    if row['stage'] in checkpoint_stages),default='')
                saved_images=(progress.get('sourceImages') or {}).get('saved',0) if stage=='Extraction' else 0
                saved_passes=max((row.get('completedUnits',0) for row in progress.get('stageProgress',[])
                    if row['stage']=='Source verification passes'),default=0) if stage=='Source verification' else 0
                changed=old is None or old['value']!=value or checkpoint>old.get('checkpoint','') or \
                    saved_images>old.get('savedImages',0) or saved_passes>old.get('savedPasses',0)
                stalled = 0 if changed else old['seconds'] + (
                    elapsed if not waiting and not old['waiting'] else 0)
                self.stages[key] = {'value': value, 'seconds': stalled, 'waiting': waiting,
                    'checkpoint':max(checkpoint,(old or {}).get('checkpoint','')),
                    'savedImages':max(saved_images,(old or {}).get('savedImages',0)),
                    'savedPasses':max(saved_passes,(old or {}).get('savedPasses',0))}
                if stalled >= self.stall_seconds:
                    raise ScenarioFailure('durable_progress_stalled', 'Source stage made no durable progress',
                        source=source['displayName'], stage=stage, eligibleSeconds=stalled, completed=value)
        self.stages = {key: value for key, value in self.stages.items() if key in seen}


def zero_automated_work(observation):
    sources = observation['sources']
    return bool(sources) and bool(observation['jobs']) and all(row['progress']['automatedComplete'] and
        not row['progress']['remaining'] and not row['progress']['issues'] and
        row['progress']['capture']['state'] == 'complete' and
        all(row['progress'][stage]['total'] is not None and
            row['progress'][stage]['completed'] == row['progress'][stage]['total']
            for stage in ['extraction','verification','presentation']) and
        row['progress']['facts']['awaitingVerification'] == 0 for row in sources) and all(
        job[cls][state] == 0 for job in observation['jobs'].values()
        for cls in ['foreground', 'background'] for state in ['queued', 'active', 'blocked'])

"""Independent qualification cases and fail-closed aggregate receipts."""
from datetime import datetime, timezone

SCENARIOS = ('contracts', 'database', 'journey', 'providers', 'scheduler', 'retained-pdfs')
STACK_SCENARIOS = SCENARIOS[2:]
REQUIRED = {
    'contracts': {'native-compose', 'native-scratch-constraints', 'compiled-assets-match', 'typecheck', 'web-typecheck',
        'core-contracts', 'web-contracts', 'api-contracts', 'worker-contracts', 'prepared-text-fidelity', 'review-execution-budget', 'durable-progress',
        'capture-contracts', 'platform-contracts', 'scheduler-starvation-negative-control',
        'stalled-at-27-negative-control'},
    'database': {'runtime-roles', 'migration-ledger', 'migrate-current', 'reconcile-runtime-access',
        'worker-database', 'review-source-fairness', 'evidence-recovery-database', 'capture-database', 'api-database', 'operational-database', 'export-boundary'},
    'journey': {'browser-intake', 'capture-relevance', 'preparation-checkpoint', 'native-canary',
        'zero-automated-work', 'browser-review', 'approved-delivery', 'backup-restore'},
    'providers': {'browser-intake', 'provider-unavailable', 'visible-progress-and-blockers',
        'native-canary', 'provider-recovery', 'zero-automated-work'},
    'scheduler': {'browser-intake', 'native-discovery-under-pressure', 'native-preparation-interrupted',
        'native-api-restart', 'native-pressure-recovery', 'native-scheduler-restart',
        'native-discovery-resumption', 'native-scheduled-completion', 'interruption-recovery',
        'native-canary', 'capture-relevance', 'preparation-checkpoint', 'zero-automated-work'},
    'retained-pdfs': {'retained-pdf-intake', 'large-pdf-preparation-fairness',
        'native-executor-recovery', 'retained-pdf-repair-replay'},
}


def run_cases(names, execute, record):
    """A failed case cannot skip a sibling. Each execute owns fresh resources.

Only this aggregate can qualify a soak. A union of partial runs, missing cases,
different source/image versions, overrides or diagnostic controllers cannot.
    """
    if len(set(names)) != len(names) or any(name not in SCENARIOS for name in names):
        raise ValueError('Distinct known scenarios required')
    report = {'schemaVersion': 'rockingest.qualification-suite.v1', 'scenarios': [],
              'passed': False, 'qualifiedForSoak': False, 'finished': False}
    record(report)
    for name in names:
        row = {'name': name, 'status': 'running'}
        report['scenarios'].append(row)
        record(report)
        try:
            receipt = execute(name)
            passed = {c['name'] for c in receipt['checks'] if c['status'] == 'passed'}
            missing = sorted(REQUIRED[name] - passed)
            valid = receipt.get('finished') is True and receipt['passed'] and not missing and all(
                c['status']=='passed' for c in receipt['checks']) and receipt.get('scenario')==name
            row.update(status='passed' if valid else 'failed',
                       missingChecks=missing, receipt=receipt)
        except Exception as error:
            row.update(status='failed', classification=getattr(error, 'classification', 'harness_error'),
                       error=str(error), evidence=getattr(error, 'evidence', {}))
        except KeyboardInterrupt:
            row.update(status='interrupted', classification='qualification_interrupted')
            report.update(interrupted=True, interruptedAt=datetime.now(timezone.utc).isoformat())
            record(report)
            raise
        record(report)
    report['finished'] = True
    report['finishedAt'] = datetime.now(timezone.utc).isoformat()
    report['passed'] = bool(names) and all(row['status'] == 'passed' for row in report['scenarios'])
    receipts = [row.get('receipt', {}) for row in report['scenarios']]
    same_source = len({r.get('sourceSha256') for r in receipts}) == 1 and bool(receipts[0].get('sourceSha256')) if receipts else False
    same_images = bool(receipts) and bool(receipts[0].get('imageIds')) and all(
        r.get('imageIds') == receipts[0]['imageIds'] for r in receipts)
    clean_resources = all(r.get('resources') is not None and all(x['removed'] for x in r['resources']) for r in receipts)
    report['qualifiedForSoak'] = bool(report['passed'] and set(names) == set(SCENARIOS) and
        same_source and same_images and clean_resources and all(
            r.get('hostPolicyOverride') is None and r.get('legacyController') is False and
            r.get('sourceUnchanged') is True and r.get('fixtureScale') == ('soak' if r.get('scenario') == 'scheduler' else 'smoke')
            for r in receipts))
    report['qualificationConditions'] = {'sameSource': same_source, 'sameImages': same_images,
                                        'resourcesRemoved': clean_resources}
    record(report)
    return report

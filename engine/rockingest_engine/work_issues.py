"""Current work blockers, separate from immutable failure history."""

# The fixed alias is used by both page-progress projections. Double percent
# signs also support parameterized psycopg statements.
CURRENT_ISSUE_SQL="""u.receipt IS NULL AND u.error_code IS NOT NULL
    AND u.error_code<>'guidebook_order_pending' AND NOT (
        u.error_code IN ('provider_rate_limited','subscription_rate_limited')
        AND u.retry_at IS NULL AND (u.workflow_id IS NULL OR u.workflow_id LIKE 'unit:%%'))"""


def current_unit_issue(unit):
    code=unit.get('error_code')
    if unit.get('receipt') is not None or not code or code=='guidebook_order_pending':
        return False
    if code in ('provider_rate_limited','subscription_rate_limited') and unit.get('retry_at') is None:
        workflow=unit.get('workflow_id')
        if workflow is None or workflow.startswith('unit:'):
            # Native recovery has returned this work to normal arbitration.
            return False
    return True

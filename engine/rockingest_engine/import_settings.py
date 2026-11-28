"""The settings RockDev needs to operate imports. Credentials stay with the broker."""
from urllib.parse import urlsplit

from .db import digest as choice_key


def choices(configuration):
    bank = {}
    for policy in configuration['routing']['tasks'].values():
        for item in [policy['primary'], *policy['fallbacks']]:
            if item:
                bank[choice_key(item)] = item
    for account in configuration['connections']:
        if not account['enabled'] or not account.get('credential_file') or account['capabilities'].get('archivedAt'):
            continue
        for check in account['capabilities'].get('verifiedConfigurations', []):
            # Only offer additional configurations that passed the existing structured vision check.
            if check.get('vision') and check.get('nativeContract'):
                item = {'model': check['model'], 'provider': account['provider'], 'accessType': account['access_type'],
                        'endpoint': account.get('endpoint'), 'reasoningSettings': check.get('reasoningSettings', {}),
                        'accountPreferences': [account['id']]}
                bank[choice_key(item)] = item
    return bank


def provider_settings(configuration, health, revision, *, budgets=None, cooldowns=None, profiles=None):
    from .model_policy import policy as adaptive_policy
    from .model_roster import metadata, entries
    from climbing_ingest_worker.agent_catalog import public_identity
    catalog=entries(configuration)
    accounts = []
    names = {account['id']: account['name'] for account in configuration['connections']}
    for account in configuration['connections']:
        if account['capabilities'].get('archivedAt'):
            continue
        state = health.get(account['id'])
        if not account['enabled']:
            state = 'disabled'
        elif not account.get('credential_file'):
            state = 'not_connected'
        identity=public_identity((account.get('capabilities') or {}).get('accountIdentity'))
        accounts.append({'id': account['id'], 'name': account['name'], 'provider': account['provider'],
            'accessType': account['access_type'], 'enabled': account['enabled'], 'state': state or 'connected',
            'connectionState':health.get(account['id']) or ('connected' if account.get('credential_file') else 'not_connected'),
            'identity':{'email':identity.get('email'),'plan':identity.get('plan')},
            'budget':(budgets or {}).get(account['id']), 'cooldown':(cooldowns or {}).get(account['id'])})
    options = []
    for key, choice in choices(configuration).items():
        options.append({'id': key, 'model': choice['model'], 'provider': choice['provider'],
                        'accessType': choice['accessType'], 'preferences': [names.get(i, i) for i in choice.get('accountPreferences', [])],
                        'reasoningSettings': choice.get('reasoningSettings', {}), 'reasoning': [f'{k}={v}' for k, v in sorted(choice.get('reasoningSettings', {}).items())],
                        'host': urlsplit(choice['endpoint']).hostname if choice.get('endpoint') else None,
                        'roster':metadata(choice['provider'],choice['model'],catalog.get((choice['provider'],choice['model'])))})
    tasks = []
    for task, policy in configuration['routing']['tasks'].items():
        ordered = [choice_key(item) for item in [policy['primary'], *policy['fallbacks']] if item]
        count = policy.get('primaryCount', 1)
        tasks.append({'task': task, 'primary': ordered[:count], 'backups': ordered[count:],
                      'adaptive': adaptive_policy(policy),'profiles':(profiles or {}).get(task,[])})
    return {'revision': revision, 'accounts': accounts, 'options': options, 'tasks': tasks,
            'preferredAccountId': configuration['routing'].get('preferredAccountId')}


def change_backups(configuration, task, ordered_ids):
    policy = configuration['routing']['tasks'].get(task)
    if policy is None or not policy['primary'] or not isinstance(ordered_ids, list):
        raise ValueError('invalid_backup_models')
    primary = policy['fallbacks'][:policy.get('primaryCount', 1) - 1]
    primary_ids = {choice_key(item) for item in [policy['primary'], *primary]}
    bank = choices(configuration)
    if (len(ordered_ids) + len(primary) > 11 or
            any(not isinstance(key, str) or key not in bank or key in primary_ids for key in ordered_ids)
            or len(set(ordered_ids)) != len(ordered_ids)):
        raise ValueError('invalid_backup_models')
    backups = [*primary, *(bank[key] for key in ordered_ids)]
    if backups == policy['fallbacks']:
        return False
    policy['fallbacks'] = backups
    return True


def change_routing(configuration, body):
    """Apply one reviewed task edit. Choices come only from saved or commissioned configurations."""
    from .model_policy import policy as adaptive_policy
    routing = configuration['routing']
    task = routing['tasks'][body['task']]
    primary, backups = body['primary'], body['backups']
    ordered = primary + backups
    bank = choices(configuration)
    preferred = body['preferredAccountId']
    if (not primary or len(ordered) > 12 or len(set(ordered)) != len(ordered) or any(key not in bank for key in ordered)
            or preferred is not None and not any(a['id'] == preferred and not a['capabilities'].get('archivedAt')
                                                  for a in configuration['connections'])):
        raise ValueError('invalid_task_configurations')
    adaptive = adaptive_policy({'adaptive': body['adaptive']})
    updated = {**task, 'primary': bank[primary[0]], 'primaryCount': len(primary),
               'fallbacks': [bank[key] for key in ordered[1:]], 'adaptive': adaptive}
    old = {**task, 'primaryCount': task.get('primaryCount', 1), 'adaptive': adaptive_policy(task)}
    if old == updated and preferred == routing.get('preferredAccountId'):
        return False
    routing['tasks'][body['task']] = updated
    routing['preferredAccountId'] = preferred
    return True

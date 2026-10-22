#!/usr/bin/env python3
"""Summarize a model bench: per task and effort tier, each arm's speed, cost and accuracy, plus paired differences.

  bench_report.py BENCH_DIR [--json OUT.json]

Reads items.jsonl, calls.jsonl and scores.jsonl (pure Python, no engine imports).
Paired statistics use only items every compared arm completed; the difference is
first arm minus second arm, with a bootstrap 95% interval and a two-sided sign test.
"""
import argparse
import json
from math import comb
from pathlib import Path
import random
import statistics


def load(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def quantile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


def tokens(usage,provider=None):
    usage = usage or {}
    cached = (usage.get('cache_read_input_tokens') or 0) + (usage.get('cached_input_tokens') or 0)
    total = (usage.get('input_tokens') or 0) if provider=='openai' else (usage.get('input_tokens') or 0) + (usage.get('cache_creation_input_tokens') or 0) + cached
    return total, cached, usage.get('output_tokens') or 0


def accuracy(score):
    """One number per scored call where higher is better (None when not applicable)."""
    if not score or not score.get('scored'): return None
    if score['task'] == 'extraction':
        found = sum(c['found'] for c in score['classes'].values())
        reference = sum(c['reference'] for c in score['classes'].values())
        return found / reference if reference else None
    if score['task'] == 'review':
        if 'detected' in score: return float(score['detected'])
        rejected = score['falseRejections']
        return 1 - rejected['rejected'] / rejected['required'] if rejected['required'] else None
    if score['task'] == 'repair':
        return float(score['restored'] and score['collateral'] == 0)
    if score['task']=='reconciliation_review':return float(score['semanticAccepted']) if score['semanticAccepted'] is not None else None
    return None


def paired(a, b, rng):
    diffs = [x - y for x, y in zip(a, b)]
    if not diffs: return None
    boot = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(2000))
    wins, losses = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
    n = wins + losses
    tail = sum(comb(n, i) for i in range(0, min(wins, losses) + 1)) / 2 ** n if n else 1.0
    return {'n': len(diffs), 'meanDiff': round(statistics.fmean(diffs), 4),
            'ci95': [round(boot[50], 4), round(boot[1949], 4)], 'wins': wins, 'losses': losses,
            'signTestP': round(min(1.0, 2 * tail), 4)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('bench')
    parser.add_argument('--json')
    args = parser.parse_args()
    root = Path(args.bench)
    items = {i['item']: i for i in load(root / 'items.jsonl')}
    calls = load(root / 'calls.jsonl')
    scores = {s['call']: s for s in load(root / 'scores.jsonl')}
    rng = random.Random(0)
    report = {}
    groups = {}
    for call in calls:
        # Admission refusal never started a native call; the receipt remains in
        # calls.jsonl so it can be distinguished from a failed paid attempt.
        if call.get('error')=='host_admission_deferred':continue
        provider, model, effort = call['arm'].split(':')
        groups.setdefault((items[call['item']]['task'], effort), []).append(call)
    for (task, effort), group in sorted(groups.items()):
        arms = sorted({c['arm'] for c in group})
        entry = report.setdefault(task, {}).setdefault(effort, {'arms': {}, 'pairs': {}})
        final = {}  # (arm, item, repeat) -> last attempt
        for call in group: final[(call['arm'], call['item'], call['repeat'])] = call
        for arm in arms:
            mine = [c for c in group if c['arm'] == arm]
            last = [c for key, c in final.items() if key[0] == arm]
            ok = [c for c in last if c['state'] == 'succeeded']
            seconds = [c['seconds'] for c in ok]
            spent = [tokens(c.get('usage'),arm.split(':')[0]) for c in mine]
            values = [v for v in (accuracy(scores.get(c['call'])) for c in ok) if v is not None]
            errors = {}
            for c in mine:
                if c['state'] == 'failed': errors[c['error']] = errors.get(c['error'], 0) + 1
            extra = {}
            if task == 'review':
                seeded = [scores[c['call']] for c in ok if c['call'] in scores and 'detected' in scores[c['call']]]
                clean = [scores[c['call']] for c in ok if c['call'] in scores and 'detected' not in scores[c['call']]]
                extra = {'detected': sum(s['detected'] for s in seeded), 'precise': sum(s['precise'] for s in seeded),
                         'seeded': len(seeded),
                         'bySeed': {seed: [sum(s['detected'] for s in seeded if s['seed'] == seed),
                                           sum(1 for s in seeded if s['seed'] == seed)]
                                    for seed in sorted({s['seed'] for s in seeded})},
                         'cleanFalseRejectionRate': round(sum(s['falseRejections']['rejected'] for s in clean) /
                                                          max(1, sum(s['falseRejections']['required'] for s in clean)), 4)}
            if task == 'repair':
                fixed = [scores[c['call']] for c in ok if c['call'] in scores and scores[c['call']].get('scored')]
                extra = {'restored': sum(s['restored'] for s in fixed), 'scored': len(fixed),
                         'meanCollateral': round(statistics.fmean(s['collateral'] for s in fixed), 2) if fixed else None}
            if task == 'extraction':
                scored = [scores[c['call']] for c in ok if c['call'] in scores and scores[c['call']].get('scored')]
                extra = {'safetyFound': sum(s['safety']['found'] for s in scored),
                         'safetyReference': sum(s['safety']['reference'] for s in scored),
                         'contradictions': sum(c.get('contradict', 0) for s in scored for c in s['classes'].values()),
                         'structuralFindings': sum(s['structuralFindings'] for s in scored),
                         'extraSubjects': sum(s['extraSubjects'] for s in scored),
                         'unscorable': sum(1 for c in ok if c['call'] in scores and not scores[c['call']].get('scored'))}
            entry['arms'][arm] = {
                'calls': len(last), 'attempts': len(mine), 'succeeded': len(ok), 'errors': errors,
                'validJson': sum(1 for c in ok if c.get('validJson')),
                'seconds': {'median': quantile(seconds, .5), 'p90': quantile(seconds, .9),
                            'mean': round(statistics.fmean(seconds), 1) if seconds else None,
                            'totalIncludingFailures': round(sum(c['seconds'] for c in mine), 1)},
                'tokens': {'input': sum(t[0] for t in spent), 'cached': sum(t[1] for t in spent),
                           'output': sum(t[2] for t in spent),'unknownAttempts':sum(not c.get('usageKnown',bool(c.get('usage'))) for c in mine)},
                'accuracy': round(statistics.fmean(values), 4) if values else None, **extra}
        for index, first in enumerate(arms):
            for second in arms[index + 1:]:
                keys = sorted({(i, r) for (a, i, r), c in final.items() if a == first and c['state'] == 'succeeded'} &
                              {(i, r) for (a, i, r), c in final.items() if a == second and c['state'] == 'succeeded'})
                acc_a, acc_b, sec_a, sec_b = [], [], [], []
                for item, repeat in keys:
                    x, y = final[(first, item, repeat)], final[(second, item, repeat)]
                    sec_a.append(x['seconds']); sec_b.append(y['seconds'])
                    va, vb = accuracy(scores.get(x['call'])), accuracy(scores.get(y['call']))
                    if va is not None and vb is not None: acc_a.append(va); acc_b.append(vb)
                entry['pairs'][f'{first} - {second}'] = {'accuracy': paired(acc_a, acc_b, rng),
                                                         'seconds': paired(sec_a, sec_b, rng)}
    if args.json: Path(args.json).write_text(json.dumps(report, indent=1))
    for task, tiers in report.items():
        for effort, entry in tiers.items():
            print(f'\n## {task} ({effort})\n')
            print('| Arm | OK/calls | Median s | p90 s | Accuracy | Input tok | Output tok | Errors |')
            print('|---|---|---|---|---|---|---|---|')
            for arm, a in entry['arms'].items():
                print(f"| {arm} | {a['succeeded']}/{a['calls']} | {a['seconds']['median']} | {a['seconds']['p90']} | "
                      f"{a['accuracy']} | {a['tokens']['input']} | {a['tokens']['output']} | {a['errors'] or ''} |")
            for name, pair in entry['pairs'].items():
                print(f'\n{name}: accuracy {pair["accuracy"]}; seconds {pair["seconds"]}')


if __name__ == '__main__':
    main()

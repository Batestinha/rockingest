"""Self-checks for the model bench, read-only against a finished run (prints counts, never source text).

1. gold_eval.score over the database's ready facts reproduces the harness gold report.
2. bench_facts over each completed root's accepted graph covers every published fact of that root.
3. Every seed changes exactly one record, is undone by restoring it, and is not reported as restored.
"""
import json
from pathlib import Path
import random

from rockingest_engine import blobs, knowledge as k
from rockingest_engine.db import connect

import bench_facts
import gold_eval
import review_seeds

GOLD = Path('/bench/gold')


def main():
    report = {'gold': {}, 'facts': {'roots': 0, 'published': 0, 'covered': 0, 'missingExamples': []},
              'seeds': {}}
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        for source, name in (('Baia do Mexilhoeiro', 'baia.jsonl'), ('Cabo da Roca', 'cabo.jsonl')):
            rows = [json.loads(line) for line in (GOLD / name).read_text().splitlines() if line.strip()]
            facts = db.execute('''SELECT f.field, f.value, f.subject_key, f.citation->'locator'->'subject'->'path' AS path
                FROM facts f JOIN versions v ON v.id=f.version_id AND v.current JOIN sources s ON s.id=v.source_id
                WHERE s.display_name=%s AND f.ready AND NOT f.superseded AND NOT f.removed''', (source,)).fetchall()
            scored = gold_eval.score(rows, facts)
            report['gold'][source] = {'safety': scored['safety'],
                                      'recall': {f: c['recall'] for f, c in scored['classes'].items()}}
        roots = db.execute('''SELECT iu.* FROM interpretation_units iu JOIN versions v ON v.id=iu.version_id AND v.current
            WHERE iu.state='complete' AND iu.revision_id IS NOT NULL ORDER BY iu.ordinal''').fetchall()
        for root in roots:
            packet = json.loads(blobs.read(root['evidence_blob']))
            graph = json.loads(blobs.read(db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s',
                                                     (root['revision_id'],)).fetchone()['graph_blob']))
            ours = {(f['subject_key'], f['field']) for f in bench_facts.facts(root, graph, packet)}
            published = db.execute('''SELECT f.subject_key, f.field FROM facts f JOIN interpretation_publications p
                ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded''', (root['id'],)).fetchall()
            report['facts']['roots'] += 1
            for fact in published:
                # Subject relations and spatial values are re-encoded by the publisher; compare by subject and field.
                field = fact['field']
                report['facts']['published'] += 1
                if (fact['subject_key'], field) in ours:
                    report['facts']['covered'] += 1
                elif len(report['facts']['missingExamples']) < 10:
                    report['facts']['missingExamples'].append({'root': str(root['id']), 'field': field})
            for seed_name, seed in review_seeds.SEEDS.items():
                made = seed(graph, random.Random(seed_name))
                entry = report['seeds'].setdefault(seed_name, {'graphs': 0, 'ok': 0, 'problems': []})
                if not made: continue
                mutated, expectation = made
                entry['graphs'] += 1
                changed = review_seeds.collateral(graph, mutated, None)
                seeded_id = expectation['restore']['record']['id']
                ok = (changed == 1 and review_seeds.collateral(graph, mutated, seeded_id) == 0
                      and review_seeds.restored(graph, expectation) and not review_seeds.restored(mutated, expectation)
                      and all(t.partition(':')[0] in ('entity', 'claim', 'feature', 'coverage') for t in expectation['targets']))
                entry['ok'] += ok
                if not ok and len(entry['problems']) < 3:
                    entry['problems'].append({'root': str(root['id']), 'changed': changed})
    print(json.dumps(report, indent=1, default=str))


if __name__ == '__main__':
    main()

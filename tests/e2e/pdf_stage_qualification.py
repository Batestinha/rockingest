"""Execute only in the pinned worker container, using the retained soak corpus."""
import argparse
import dataclasses
import hashlib
import json
from pathlib import Path
import time

from climbing_ingest_worker.evidence import canonical_json, file_sha256
from climbing_ingest_worker.parsers import DoclingParser
from climbing_ingest_worker.pdf_stages import staged_pdf_page
from test_work_receipts import MemoryReceipts

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['staged', 'baseline'], required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    inputs = json.loads((Path(__file__).parent/'soak-inputs.json').read_text())['inputs']
    baseline_pages = {'baia.pdf': [4, 20], 'praia-da-ursa.pdf': [2, 13],
                      'espinhaco.pdf': [1, 8], 'large-topo.pdf': [1, 29, 57]}
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for name, expected in inputs.items():
        path = args.fixtures/name
        assert file_sha256(path) == expected['sha256'], name
        root = args.output/args.mode/name
        root.mkdir(parents=True, exist_ok=True)
        receipts = MemoryReceipts()
        if args.mode == 'staged':
            pages = (staged_pdf_page(path, root, name, 'qualification', number, receipts)
                     for number in range(1, expected['pages']+1))
        else:
            pages = (page for number in baseline_pages[name] for page in
                     DoclingParser().iter_parse('application/pdf', path, root, name, 'qualification',
                        page_range=(number, number)))
        for page in pages:
            value = dataclasses.asdict(page)
            image = value.pop('image_storage_path')
            image_sha = file_sha256(Path(image)) if image else None
            row = {'source': name, 'page': page.page_number, 'imageSha256': image_sha,
                   'contentSha256': hashlib.sha256(canonical_json(value)).hexdigest(),
                   'peakMemoryBytes': int(Path('/sys/fs/cgroup/memory.peak').read_text())}
            results.append(row)
            print(json.dumps(row), flush=True)
            # A warm/restarted page must reuse every saved stage without a model.
            if args.mode == 'staged':
                from unittest.mock import patch
                with patch('climbing_ingest_worker.pdf_stages.run_stage_process',
                           side_effect=AssertionError('completed PDF stage was rerun')):
                    assert staged_pdf_page(path, root, name, 'qualification', page.page_number, receipts) == page
        assert file_sha256(path) == expected['sha256'], 'source changed'
    events = dict(line.split() for line in Path('/sys/fs/cgroup/memory.events').read_text().splitlines())
    assert int(events['oom_kill']) == 0 and int(events['oom']) == 0, events
    (args.output/(args.mode+'.json')).write_text(json.dumps({'mode': args.mode, 'pages': results,
        'memoryEvents': events, 'finishedAt': time.time()}, indent=2)+'\n')


if __name__ == '__main__':
    main()

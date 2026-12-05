"""Answer-path masking is independent of candidate scope and ordinary code read policy."""
import os
from pathlib import Path
import subprocess
import unittest

from test_engineering_gate import gate
from rockingest_guide_observer import engineering_native_protocol as wire

class BenchmarkReadMask(unittest.TestCase):
    def test_answer_paths_masked_in_gate_and_wire_all_modes(self):
        for path in (
            'scripts/qualification/engineering_benchmark/checks/catalog-photo.json',
            'scripts/qualification/engineering_benchmark/references/semantic_checks.py',
            'scripts/qualification/engineering_benchmark/cases/source-number.json',
            'scripts/qualification/engineering_benchmark_v2/nested/Checks/logic.py',
            'scripts/qualification/engineering-benchmark-v2/nested/frozen_threshold.py',
            'scripts/qualification/engineering_benchmark2/case/observation.json',
            'scripts/qualification/engineering_benchmark/nested/independent_results.json',
            'scripts/qualification/engineering_benchmark/thresholds.json',
        ):
            with self.subTest(path=path):
                self.assertFalse(gate.code_path(path));self.assertFalse(gate.legacy_code_path(path))
                for mode in (None,'search-v1','trace-v1'):self.assertFalse(wire.historical_code_path(gate,path,mode))
                class OpenGate:
                    code_path=staticmethod(lambda _:True)
                    legacy_code_path=staticmethod(lambda _:True)
                self.assertFalse(wire.historical_code_path(OpenGate,path,'trace-v1'))
    def test_ordinary_source_tests_and_answer_free_algorithm_remain_visible(self):
        for path in ('scripts/qualification/engineering_benchmark/runner.py',
                     'scripts/qualification/engineering_benchmark/checker.py',
                     'packages/climb-assembly/test/assemble.test.ts',
                     'engine/rockingest_engine/climb_assets.py',
                     'scripts/qualification/foreground_website_rows.py'):
            with self.subTest(path=path):
                self.assertTrue(gate.code_path(path));self.assertTrue(wire.historical_code_path(gate,path,'trace-v1'))
        # Read visibility is not write authority.
        self.assertNotIn('scripts/qualification/engineering_benchmark/checker.py',gate.extended_paths('website'))
    def test_actual_current_tree_answer_roster_and_historical_tree(self):
        repo=os.environ.get('ROCKINGEST_CURRENT_ANSWER_REPO');commit=os.environ.get('ROCKINGEST_CURRENT_ANSWER_TREE')
        if not repo or not commit:self.skipTest('actual current integrated tree not supplied')
        def paths(ref):
            return subprocess.check_output(['/usr/bin/git','-C',repo,'ls-tree','-r','--name-only',ref],timeout=10).decode().splitlines()
        current=paths(commit);protected=[p for p in current if '/engineering_benchmark/' in p and any('/'+k+'/' in p for k in ('checks','references','cases'))]
        self.assertTrue(protected)
        for path in protected:
            self.assertFalse(gate.code_path(path));self.assertFalse(wire.historical_code_path(gate,path,'trace-v1'))
        historical=paths('49df3d93cad89995af4c58b388f44a5dce138c9e')
        self.assertFalse(any(gate.benchmark_answer_path(p) for p in historical))
        self.assertIn('engine/rockingest_engine/climb_assets.py',historical)
        self.assertTrue(wire.historical_code_path(gate,'engine/rockingest_engine/climb_assets.py','trace-v1'))
if __name__=='__main__':unittest.main()

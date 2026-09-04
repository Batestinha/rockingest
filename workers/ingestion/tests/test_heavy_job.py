from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from climbing_ingest_worker.heavy_job import HostPressure, pressure_reason, read_host_pressure


class HeavyJobPressureTest(unittest.TestCase):
    def test_thresholds_are_exact_and_fail_closed(self) -> None:
        self.assertIsNone(pressure_reason(HostPressure(5.99, 1536)))
        self.assertEqual(pressure_reason(HostPressure(6.0, 4096)), "host_load_not_below_6")
        self.assertEqual(pressure_reason(HostPressure(0.1, 1535)), "memory_available_below_1536mb")

    def test_proc_pressure_parser_uses_mem_available(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            load = root / "loadavg"
            memory = root / "meminfo"
            load.write_text("1.25 2.0 3.0 1/1 1\n", encoding="ascii")
            memory.write_text("MemTotal: 8192000 kB\nMemAvailable: 1572864 kB\n", encoding="ascii")
            self.assertEqual(
                read_host_pressure(loadavg_path=load, meminfo_path=memory),
                HostPressure(1.25, 1536),
            )


if __name__ == "__main__":
    unittest.main()

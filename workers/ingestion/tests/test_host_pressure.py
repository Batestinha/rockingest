from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from climbing_ingest_worker.host_pressure import HostPressure, automation_pause_reason, read_host_pressure


class HostPressureTest(unittest.TestCase):
    def test_reads_proc_style_load_and_memory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            loadavg = root / "loadavg"
            meminfo = root / "meminfo"
            loadavg.write_text("2.75 1.0 0.5 1/100 123\n", encoding="utf-8")
            meminfo.write_text("MemTotal: 4096000 kB\nMemAvailable: 1572864 kB\n", encoding="utf-8")

            self.assertEqual(
                read_host_pressure(loadavg, meminfo),
                HostPressure(load1=2.75, available_memory_mb=1536),
            )

    def test_missing_proc_files_are_non_fatal(self) -> None:
        pressure = read_host_pressure(Path("/tmp/does-not-exist-loadavg"), Path("/tmp/does-not-exist-meminfo"))

        self.assertIsNone(pressure.load1)
        self.assertIsNone(pressure.available_memory_mb)

    def test_safe_mode_takes_precedence(self) -> None:
        self.assertEqual(
            automation_pause_reason(
                safe_mode_enabled=True,
                safe_mode_reason="maintenance",
                max_host_load_1m=0,
                min_available_memory_mb=0,
                pressure=HostPressure(load1=0.1, available_memory_mb=4096),
            ),
            "Automation safe mode is enabled: maintenance",
        )

    def test_pressure_thresholds_pause_automation(self) -> None:
        self.assertIn(
            "one-minute load 4.50",
            automation_pause_reason(
                safe_mode_enabled=False,
                safe_mode_reason=None,
                max_host_load_1m=4,
                min_available_memory_mb=0,
                pressure=HostPressure(load1=4.5, available_memory_mb=4096),
            )
            or "",
        )
        self.assertIn(
            "available memory 512 MB",
            automation_pause_reason(
                safe_mode_enabled=False,
                safe_mode_reason=None,
                max_host_load_1m=0,
                min_available_memory_mb=1024,
                pressure=HostPressure(load1=0.5, available_memory_mb=512),
            )
            or "",
        )


if __name__ == "__main__":
    unittest.main()

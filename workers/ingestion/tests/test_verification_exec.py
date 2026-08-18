from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


VERIFICATION_EXEC = (
    Path(__file__).parents[1]
    / "src"
    / "climbing_ingest_worker"
    / "verification_exec.py"
)


class VerificationExecTest(unittest.TestCase):
    def run_isolated(self, code: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(VERIFICATION_EXEC),
                "--",
                sys.executable,
                "-I",
                "-c",
                code,
            ],
            check=False,
            capture_output=True,
            text=True,
        )

    def test_normal_process_execution_remains_available(self) -> None:
        result = self.run_isolated("print('isolated verification')")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "isolated verification")

    def test_network_socket_creation_is_denied(self) -> None:
        result = self.run_isolated(
            """
import socket
try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except PermissionError:
    raise SystemExit(0)
raise SystemExit(91)
"""
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_local_socketpair_remains_available_for_subprocess_ipc(self) -> None:
        result = self.run_isolated(
            """
import socket
left, right = socket.socketpair()
left.close()
right.close()
"""
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_normal_child_process_spawning_remains_available(self) -> None:
        result = self.run_isolated(
            """
import subprocess
import sys
completed = subprocess.run(
    [sys.executable, "-I", "-c", "print('child process')"],
    check=False,
    capture_output=True,
    text=True,
)
if completed.returncode != 0 or completed.stdout.strip() != "child process":
    raise SystemExit(93)
"""
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_descendant_cannot_detach_from_controller_process_group(self) -> None:
        result = self.run_isolated(
            """
import os
try:
    os.setsid()
except PermissionError:
    raise SystemExit(0)
raise SystemExit(94)
"""
        )

        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

"""Bound sequential evidence I/O without relaxing hash or host pressure gates."""
from __future__ import annotations

import time
from pathlib import Path

LARGE_SOURCE_BYTES = 64 * 1024 * 1024
EVIDENCE_BYTES_PER_SECOND = 3 * 1024 * 1024


class EvidenceIoBudget:
    def __init__(self, bytes_per_second: int = EVIDENCE_BYTES_PER_SECOND) -> None:
        if bytes_per_second <= 0:
            raise ValueError("Evidence I/O rate must be positive")
        self.bytes_per_second = bytes_per_second
        self._deadline = time.monotonic()

    def account(self, byte_count: int) -> None:
        if byte_count < 0:
            raise ValueError("Evidence I/O byte count must be nonnegative")
        now = time.monotonic()
        # Idle time earns no burst credit. Each bounded chunk remains paced.
        self._deadline = max(now, self._deadline) + byte_count / self.bytes_per_second
        delay = self._deadline - now
        if delay > 0:
            time.sleep(delay)

    @classmethod
    def for_source(cls, path: Path) -> EvidenceIoBudget | None:
        return cls() if path.stat().st_size >= LARGE_SOURCE_BYTES else None


class PacedEvidenceWriter:
    """Let raster encoders write bounded chunks through the evidence budget."""
    def __init__(self, stream, budget: EvidenceIoBudget) -> None:
        self.stream, self.budget = stream, budget

    def write(self, data: bytes) -> int:
        result = self.stream.write(data)
        self.budget.account(result)
        return result

    def fileno(self) -> int:
        # Pillow otherwise writes directly to the fd, skipping this adapter.
        raise OSError("Evidence encoder uses paced writes")

    def __getattr__(self, name: str):
        return getattr(self.stream, name)

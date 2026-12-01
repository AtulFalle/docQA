"""Samples a container's memory from its cgroup, in a background thread.

Reads ``/sys/fs/cgroup/memory.stat`` inside the container (cgroup v2, as Docker Desktop and
current Linux use) and keeps two numbers per reading:

- ``anon``: memory the processes themselves hold (heap, stacks). This is what would grow if
  the worker held a whole document in memory, so G1.2b compares it between documents.
- ``total``: anon plus the kernel's file cache charged to the container. The cache can be
  dropped under pressure, but it counts towards the limit, so G1.2a checks it against 1 GiB.
"""

import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

MIB = 1024**2


@dataclass(frozen=True)
class Sample:
    """One memory reading, in MiB."""

    at: datetime
    anon_mib: float
    total_mib: float


def parse_memory_stat(text: str) -> tuple[float, float]:
    """(anon MiB, anon + file MiB) from a cgroup v2 ``memory.stat`` file."""
    values = dict(line.split(maxsplit=1) for line in text.splitlines() if " " in line)
    try:
        anon, file = int(values["anon"]), int(values["file"])
    except KeyError as exc:
        raise ValueError(f"memory.stat has no {exc}") from exc
    return anon / MIB, (anon + file) / MIB


@dataclass
class MemorySampler:
    """Collects ``samples`` of one container until stopped."""

    container: str
    interval_s: float = 0.25
    samples: list[Sample] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def __enter__(self) -> "MemorySampler":
        """Start sampling."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop sampling and wait for the thread."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    @property
    def peak_anon_mib(self) -> float:
        """The highest anon reading, or 0 when nothing was sampled."""
        return max((s.anon_mib for s in self.samples), default=0.0)

    @property
    def peak_total_mib(self) -> float:
        """The highest total reading (anon + file cache), or 0 when nothing was sampled."""
        return max((s.total_mib for s in self.samples), default=0.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            reading = self._read()
            if reading is not None:
                self.samples.append(Sample(datetime.now(UTC), *reading))
            self._stop.wait(max(0.0, self.interval_s - (time.monotonic() - started)))

    def _read(self) -> tuple[float, float] | None:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["docker", "exec", self.container, "cat", "/sys/fs/cgroup/memory.stat"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            return None
        return parse_memory_stat(result.stdout)

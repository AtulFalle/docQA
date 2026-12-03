"""Samples the whole stack's memory with ``docker stats`` and checks for OOM kills (G2.1a).

Every ``interval_s`` the sampler adds up the memory of every running container. Docker
Desktop's limit (11 GB on the test bed) is what the stack must stay under at full index size.
"""

import re
import subprocess
import threading
from dataclasses import dataclass, field

GIB = 1024**3
_UNITS = {"b": 1, "kib": 1024, "mib": 1024**2, "gib": GIB, "kb": 1e3, "mb": 1e6, "gb": 1e9}
_AMOUNT = re.compile(r"([\d.]+)\s*([a-z]+)", re.IGNORECASE)


def parse_bytes(text: str) -> float:
    """``12.5MiB`` (docker stats style) in bytes; 0 for anything unreadable."""
    match = _AMOUNT.match(text.strip())
    if not match:
        return 0.0
    return float(match.group(1)) * _UNITS.get(match.group(2).lower(), 0)


def _docker(*args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.stdout if result.returncode == 0 else ""


def stack_bytes() -> float:
    """The memory all running containers use now, in bytes."""
    lines = _docker("stats", "--no-stream", "--format", "{{.MemUsage}}").splitlines()
    return sum(parse_bytes(line.split("/")[0]) for line in lines if line.strip())


def oom_killed() -> list[str]:
    """Names of containers whose last exit was an OOM kill."""
    ids = _docker("ps", "-aq").split()
    if not ids:
        return []
    out = _docker("inspect", "--format", "{{.Name}} {{.State.OOMKilled}}", *ids)
    return [line.split()[0].lstrip("/") for line in out.splitlines() if line.endswith(" true")]


@dataclass
class StackSampler:
    """Records the peak total memory of the running containers until stopped."""

    interval_s: float = 5.0
    peak_bytes: float = 0.0
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def __enter__(self) -> "StackSampler":
        """Start sampling."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop sampling and wait for the thread."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=60)

    @property
    def peak_gib(self) -> float:
        """The highest total seen, in GiB."""
        return round(self.peak_bytes / GIB, 2)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak_bytes = max(self.peak_bytes, stack_bytes())
            self._stop.wait(self.interval_s)

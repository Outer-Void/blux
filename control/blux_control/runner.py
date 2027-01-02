"""Runs one training job as a separate, limited process that can be stopped from outside at any time."""

from __future__ import annotations

import contextlib
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blux_control.files import read_json, write_json

POLL_SECONDS = 0.05


@dataclass(frozen=True)
class Outcome:
    status: str  # finished, failed, timeout, stopped
    seconds: float
    cpu_seconds: float
    peak_memory_mb: float
    network_isolated: bool
    account_separated: bool


def network_isolation() -> list[str]:
    """The command prefix that takes the network away, or nothing when this system cannot.

    Decided by looking at the result: under PRoot `unshare` reports success and changes nothing.
    """
    tool = shutil.which("unshare")
    if tool is None:
        return []
    prefix = [tool, "--user", "--map-root-user", "--net"]
    probe = [*prefix, sys.executable, "-I", "-c", "import os; print(os.readlink('/proc/self/ns/net'))"]
    try:
        seen = subprocess.run(probe, capture_output=True, text=True, timeout=10, check=True).stdout.strip()  # noqa: S603
        return prefix if seen.startswith("net:") and seen != os.readlink("/proc/self/ns/net") else []
    except (OSError, subprocess.SubprocessError):
        return []


def _limits(limits: dict[str, int]) -> Callable[[], None]:
    def apply() -> None:
        for name, value in (
            (resource.RLIMIT_CPU, limits["cpu_seconds"]),
            (resource.RLIMIT_AS, limits["memory_mb"] << 20),
            (resource.RLIMIT_FSIZE, limits["file_mb"] << 20),
            (resource.RLIMIT_NOFILE, 64),
            (resource.RLIMIT_CORE, 0),
        ):
            resource.setrlimit(name, (value, value))

    return apply


def run(
    worker: Path,
    workdir: Path,
    limits: dict[str, int],
    register: Path,
    stopped: Callable[[], bool],
    isolation: list[str],
    account: int | None,
) -> Outcome:
    """[register] tells `kill_all` which process to end, also when this scheduler is gone."""
    if stopped():
        return Outcome("stopped", 0.0, 0.0, 0.0, bool(isolation), account is not None)
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    with (workdir / "worker.log").open("wb") as log:
        process = subprocess.Popen(  # noqa: S603
            [*isolation, sys.executable, "-I", "-S", str(worker), str(workdir)],
            cwd=workdir,
            # Nothing of this process's environment: it may hold credentials.
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": str(workdir), "OMP_NUM_THREADS": "1"},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            # An account of its own cannot touch the control plane's files. Needs a control plane started as root.
            user=account,
            group=account,
            extra_groups=None if account is None else [],
            preexec_fn=_limits(limits),  # noqa: PLW1509  (this process has one thread)
        )
        status = "failed"
        try:
            write_json(register, {"pid": process.pid, "started": _start_time(process.pid)})
            while process.poll() is None:
                if stopped():
                    status = "stopped"
                    break
                if time.monotonic() - start > limits["wall_seconds"]:
                    status = "timeout"
                    break
                time.sleep(POLL_SECONDS)
            else:
                status = "finished" if process.returncode == 0 else "stopped" if stopped() else "failed"
        finally:
            # The whole group, so that nothing the worker started lives on.
            _kill_group(process.pid)
            process.wait()
            register.unlink(missing_ok=True)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    return Outcome(status, time.monotonic() - start, cpu, after.ru_maxrss / 1024, bool(isolation), account is not None)


def kill_all(directory: Path) -> int:
    """Ends every registered worker. Needs neither the scheduler nor its state, only the register files."""
    killed = 0
    for path in directory.glob("*.json"):
        try:
            entry: Any = read_json(path)
            # A process number can be given to another program later; the start time tells them apart.
            if entry["started"] is not None and _start_time(entry["pid"]) == entry["started"]:
                _kill_group(entry["pid"])
                killed += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return killed


def _kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def _start_time(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return None

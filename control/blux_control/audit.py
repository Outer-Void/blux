"""An append-only record in which every entry carries the digest of the one before it."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from blux_control.files import canonical, digest, locked


class AuditLog:
    """Shows changes and removals inside the log. Someone who may write the file can also rebuild the whole chain or cut
    its end, so the head has to be noted elsewhere now and then (`head`)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line]

    def head(self) -> str | None:
        entries = self.entries()
        return digest(entries[-1]) if entries else None

    def verify(self) -> bool:
        previous = None
        try:
            for number, entry in enumerate(self.entries()):
                if entry["number"] != number or entry["previous"] != previous:
                    return False
                previous = digest(entry)
        except (ValueError, KeyError, TypeError):
            return False
        return True

    def add(self, action: str, result: str, principal: str, target: str = "", **details: Any) -> None:
        """Never pass a signature, a key or a challenge value: only what happened, to what, and by whom."""
        # Two writers that read the same last entry would fork the chain, which looks like tampering.
        with locked(self.path.parent, "audit.lock"):
            self._add(action, result, principal, target, details)

    def _add(self, action: str, result: str, principal: str, target: str, details: dict[str, Any]) -> None:
        try:
            number, previous = len(self.entries()), self.head()
        except ValueError:
            # A damaged log is kept as evidence; stopping work must not depend on it.
            os.replace(self.path, self.path.with_name(f"{self.path.name}.damaged-{time.time_ns()}"))
            number, previous = 0, None
        entry = {
            "number": number,
            "previous": previous,
            "time": int(time.time()),
            "action": action,
            "result": result,
            "principal": principal,
            "target": target,
            "details": details,
        }
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as handle:
            handle.write(canonical(entry) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())

"""Builds, checks and loads the experiments of `lab.py`.

    python -m training.training_policy.dataset build DIR
    python -m training.training_policy.dataset check DIR

The records stay outside Git (training/ARTIFACT-POLICY.md); `manifest.json` next to this file pins them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from training.training_policy import lab

MANIFEST = Path(__file__).with_name("manifest.json")
_FIELDS = {"id", "family", "seed", "run", "before", "outcomes", "cpu"}


def without_times(record: dict[str, Any]) -> dict[str, Any]:
    """What a rebuild must reproduce. Computing times differ between two rebuilds and are evidence only."""
    outcomes = {a: o["loss"] for a, o in record["outcomes"].items()}
    return {**{k: v for k, v in record.items() if k != "cpu"}, "outcomes": outcomes}


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def problems(splits: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Everything that would make a result on these records worthless."""
    found, runs, homes = [], {}, {}
    for split, records in splits.items():
        for record in records:
            name = record.get("id")
            if set(record) != _FIELDS:
                found.append(f"{name}: wrong fields")
                continue
            if homes.setdefault(record["family"], split) != split:
                found.append(f"{name}: its group of tasks is in two splits")
            if other := runs.get(key := _hash(record["run"])):
                found.append(f"{name}: the same run as {other}")
            runs[key] = name
            run = record["run"]
            if set(record["outcomes"]) != set(lab.allowed(run)):
                found.append(f"{name}: the outcomes are not the allowed changes")
            if not all(0 <= o["loss"] <= lab.WORST for o in record["outcomes"].values()):
                found.append(f"{name}: a loss outside its range")
            if any(len(c) != lab.CHECKS for c in run["curves"].values()):
                found.append(f"{name}: a curve of the wrong length")
            if {"family", "seed", "id", "before"} & set(run):
                found.append(f"{name}: the policy would see what it must not know")
        if len(records) != lab.TASKS[split] * len(lab.SPLITS[split]):
            found.append(f"{split}: the number of records is not the planned one")
    return found


def manifest(splits: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    described = {}
    for split, records in splits.items():
        best = [min(r["outcomes"], key=lambda a, r=r: r["outcomes"][a]["loss"]) for r in records]  # type: ignore[misc]
        described[split] = {
            "families": list(lab.SPLITS[split]),
            "records": len(records),
            "measured_continuations": sum(len(r["outcomes"]) for r in records),
            "best_change": {a: best.count(a) for a in lab.ACTIONS},
            "sha256": _hash([without_times(r) for r in records]),
        }
    source = hashlib.sha256(Path(lab.__file__).read_bytes()).hexdigest()
    return {"version": lab.VERSION, "generator_sha256": source, "synthetic": True, "splits": described}


def load(directory: Path, split: str) -> list[dict[str, Any]]:
    """One split, only if it is exactly the pinned one."""
    records = [json.loads(line) for line in (directory / f"{split}.jsonl").read_text().splitlines()]
    pinned = json.loads(MANIFEST.read_text())["splits"][split]["sha256"]
    if _hash([without_times(r) for r in records]) != pinned:
        raise ValueError(f"{split} is not the data this experiment was registered with")
    return records


def build(directory: Path, workers: int) -> dict[str, list[dict[str, Any]]]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    splits = {}
    with ProcessPoolExecutor(workers) as pool:
        for split, families in lab.SPLITS.items():
            plan = [(f, s) for f in families for s in range(lab.TASKS[split])]
            splits[split] = list(pool.map(lab.experiment, *zip(*plan, strict=True), chunksize=4))
            lines = [json.dumps(r, separators=(",", ":"), allow_nan=False) for r in splits[split]]
            (directory / f"{split}.jsonl").write_text("\n".join(lines) + "\n")
    return splits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "check"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.command == "build":
        splits = build(args.directory, args.workers)
        if found := problems(splits):
            sys.stdout.write("\n".join(found) + "\n")
            return 1
        if MANIFEST.exists():
            same = json.loads(MANIFEST.read_text()) == manifest(splits)
            sys.stdout.write("identical to the pinned data\n" if same else "DIFFERENT from the pinned data\n")
            return 0 if same else 1
        MANIFEST.write_text(json.dumps(manifest(splits), indent=1) + "\n")
        return 0
    found = problems({split: load(args.directory, split) for split in lab.SPLITS})
    sys.stdout.write("\n".join(found or ["ok"]) + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())

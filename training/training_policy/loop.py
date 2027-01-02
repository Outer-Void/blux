"""The closed loop: propose, approve, train apart, compare on validation, two rationed looks at unseen tasks, register.

    python -m training.training_policy.loop --data DIR --control DIR --report FILE \\
        --owner-key OWNER.pub --recovery-key RECOVERY.pub

It ends at a registered candidate at most. Using a candidate takes the owner's signature, which nothing here can give.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent.parent), str(HERE.parent.parent / "control")]

from blux_control.files import digest, file_digest, read_json, write_json  # noqa: E402
from blux_control.plane import ControlPlane, Refused  # noqa: E402

from training.training_policy import dataset, evaluate, lab, worker  # noqa: E402

LIMITS = {"cpu_seconds": 120, "wall_seconds": 240, "memory_mb": 1024, "file_mb": 8}
FIRST = {"features": "curves", "trees": 40, "depth": 5, "leaf": 10, "tries": 12, "seed": 1}
WORKER = HERE / "worker.py"


def policy(data: str) -> dict[str, Any]:
    return {
        "tasks": {
            "training-policy": {
                "worker": file_digest(WORKER),
                "datasets": [data],
                "config": {
                    "features": {"values": ["curves", "curves+settings"]},
                    "trees": {"min": 10, "max": 100},
                    "depth": {"min": 2, "max": 12},
                    "leaf": {"min": 2, "max": 40},
                    "tries": {"min": 4, "max": 64},
                    "seed": {"min": 0, "max": 1000},
                },
            }
        },
        "limits": LIMITS,
        "budget": {"experiments": 8, "cpu_seconds": 960, "evaluations": 2},
        "allow_shared_network": True,
        "allow_shared_account": True,
        "worker_account": None,
    }


def propose(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The next experiment: one change to the best one so far. Plain rules, not learned."""
    if not history:
        return {"hypothesis": "The curves alone show which change helps.", "config": FIRST}
    config = max(history, key=lambda h: h["validation"]["mean_gain"])["config"]
    tried = [h["config"] for h in history]
    ideas = [
        ("The settings separate causes that look alike in the curves.", {"features": "curves+settings"}),
        ("Causes depend on more conditions than these trees can hold.", {"depth": 9, "leaf": 5}),
        ("Better cuts are missed; try more of them.", {"tries": 32}),
        ("Larger leaves carry over better to other kinds of task.", {"leaf": 20}),
        ("More trees make the doubt more reliable.", {"trees": 100}),
        ("Another start shows how much of the result is luck.", {"seed": config["seed"] + 1}),
    ]
    for hypothesis, change in ideas:
        if {**config, **change} not in tried:
            return {"hypothesis": hypothesis, "config": {**config, **change}}
    return None


def run(plane: ControlPlane, directory: Path, data: str) -> dict[str, Any]:
    train, validation = (dataset.load(directory, name) for name in ("train", "validation"))
    given = {"actions": list(lab.ACTIONS), "train": train, "validation": validation}
    inputs = {"data.json": json.dumps(given, allow_nan=False).encode()}
    history: list[dict[str, Any]] = []
    best: tuple[Any, str, float] | None = None
    stopped = "no idea left"
    while (idea := propose(history)) is not None:
        try:
            folder, record = plane.experiment(
                {"task": "training-policy", "dataset": data, "limits": LIMITS, **idea}, WORKER, inputs
            )
        except Refused as refusal:
            stopped = str(refusal)
            break
        model = read_json(folder / "model.json", limit=8 << 20) if record["status"] == "finished" else None
        if not evaluate.well_formed(model):
            history.append({**idea, "run": record, "validation": {"mean_gain": -1.0}})
            continue
        result = evaluate.score(validation, chooser(model))
        careful = {k: model[k] for k in ("caution", "threshold")}
        history.append({**idea, "folder": folder.name, "run": record, "careful": careful, "validation": result})
        if best is None or result["mean_gain"] > best[2]:
            best = (model, folder.name, result["mean_gain"])
    others = evaluate.opponents(train)
    report: dict[str, Any] = {
        "dataset": data, "python": platform.python_version(), "machine": platform.machine(),
        "stopped_because": stopped, "experiments": history,
        "validation_opponents": {n: evaluate.score(validation, p) for n, p in others.items()},
    }  # fmt: skip
    if best is None:
        return report
    model, folder_name, _ = best
    verdicts = {}
    for name in ("test", "holdout"):  # the second only for a candidate that passed the first
        plane.count_evaluation()
        verdicts[name] = evaluate.verdict(dataset.load(directory, name), chooser(model), others)
        if not verdicts[name]["accepted"]:
            break
    report.update(verdicts)
    if len(verdicts) == 2 and all(v["accepted"] for v in verdicts.values()):
        summary = {n: v["candidate"] for n, v in verdicts.items()}
        report["registered"] = plane.register(model, folder_name, {"accepted": True, **summary})
    report["promoted"] = plane.active() is not None
    return report


def chooser(model: dict[str, Any]) -> evaluate.Policy:
    return lambda r: worker.choose(model, r["run"], lab.allowed(r["run"]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--owner-key", type=Path, required=True, help="32 raw bytes of the owner's PUBLIC key")
    parser.add_argument("--recovery-key", type=Path, required=True, help="32 raw bytes of the recovery PUBLIC key")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    data = digest(json.loads(dataset.MANIFEST.read_text()))
    plane = ControlPlane(args.control)
    if not args.control.exists():
        plane.create("training-policy", args.owner_key.read_bytes(), args.recovery_key.read_bytes(), policy(data))
    report = run(plane, args.data, data)
    write_json(args.report, report)
    sys.stdout.write(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()

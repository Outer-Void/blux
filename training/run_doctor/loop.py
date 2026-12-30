"""One closed loop: BLUX proposes, the control plane approves and runs, the evaluation decides, the registry records.

    python -m training.run_doctor.loop --control DIR --owner-key OWNER.pub --recovery-key RECOVERY.pub

The proposer is a set of rules that read validation results; it is not a learned model. A model that passes is
registered, never promoted: that takes the owner's signature.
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

from training.run_doctor import data, evaluate, worker  # noqa: E402

LIMITS = {"cpu_seconds": 60, "wall_seconds": 90, "memory_mb": 1024, "file_mb": 4}
FIRST = {"features": "ends", "hidden": 0, "rate": 0.05, "decay": 0.0001, "epochs": 15, "seed": 1}
WORKER = HERE / "worker.py"


def policy(dataset: str) -> dict[str, Any]:
    return {
        "tasks": {
            "run-doctor": {
                "worker": file_digest(WORKER),
                "datasets": [dataset],
                "config": {
                    "features": {"values": ["ends", "ends+shape", "ends+shape+noise"]},
                    "hidden": {"min": 0, "max": 24},
                    "rate": {"min": 0.001, "max": 0.2},
                    "decay": {"min": 0, "max": 0.01},
                    "epochs": {"min": 1, "max": 60},
                    "seed": {"min": 0, "max": 1000},
                },
            }
        },
        "limits": LIMITS,
        "budget": {"experiments": 8, "cpu_seconds": 480, "evaluations": 2},
        # A phone's Debian guest can give neither. A server policy says no to both and names an account.
        "allow_shared_network": True,
        "allow_shared_account": True,
        "worker_account": None,
    }


def propose(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The next experiment from the evidence so far, or nothing when no rule has an idea left."""
    if not history:
        return {"hypothesis": "First and last losses alone already separate the plain cases.", "config": FIRST}
    best = max(history, key=lambda h: h["validation"]["macro_f1"])
    tried = [h["config"] for h in history]
    worst = max(best["validation"]["confusion"].items(), key=lambda i: i[1], default=("nothing", 0))[0]
    gap = best["train"]["macro_f1"] - best["validation"]["macro_f1"]
    config = best["config"]
    ideas = []
    if config["features"] == "ends":
        ideas.append(
            (f"{worst} is the most common mistake; the course of the curve should help.", {"features": "ends+shape"})
        )
    if config["features"] == "ends+shape":
        ideas.append(
            (
                f"{worst} is the most common mistake; how often the loss jumps should help.",
                {"features": "ends+shape+noise"},
            )
        )
    if gap > 0.03:
        ideas.append(
            (
                f"Training is {gap:.3f} better than validation; stronger decay should close it.",
                {"decay": min(0.01, config["decay"] * 5)},
            )
        )
    if config["hidden"] == 0:
        ideas.append((f"{worst} stays; the causes may not be separable by straight lines.", {"hidden": 12}))
    ideas.append(("More passes should help while the gap is small.", {"epochs": min(60, config["epochs"] * 2)}))
    ideas.append(("Another start shows how much of the result is luck.", {"seed": config["seed"] + 1}))
    for hypothesis, change in ideas:
        if {**config, **change} not in tried:
            return {"hypothesis": hypothesis, "config": {**config, **change}}
    return None


def run(plane: ControlPlane, splits: dict[str, list[dict[str, Any]]], dataset: str) -> dict[str, Any]:
    inputs = {"train.json": json.dumps({"runs": splits["train"], "labels": data.LABELS}).encode()}
    history: list[dict[str, Any]] = []
    best_model, stopped = None, "no idea left"
    while (idea := propose(history)) is not None:
        proposal = {"task": "run-doctor", "dataset": dataset, "limits": LIMITS, **idea}
        try:
            folder, record = plane.experiment(proposal, WORKER, inputs)
        except Refused as refusal:
            stopped = str(refusal)
            break
        entry = {**idea, "run": record}
        model = read_json(folder / "model.json", limit=1 << 20) if record["status"] == "finished" else None
        if not evaluate.well_formed(model):
            # Failures stay in the history as evidence, with a score that nothing builds on.
            nothing = {"macro_f1": 0.0, "confusion": {}}
            history.append({**entry, "train": nothing, "validation": nothing})
            continue
        for name in ("train", "validation"):
            entry[name] = evaluate.score(splits[name], lambda r, m=model: worker.predict(m, r))
        if best_model is None or entry["validation"]["macro_f1"] > max(h["validation"]["macro_f1"] for h in history):
            best_model = (model, entry)
        history.append(entry)
    report: dict[str, Any] = {"dataset": dataset, "python": platform.python_version(), "machine": platform.machine(),
                              "stopped_because": stopped, "experiments": history}  # fmt: skip
    if best_model is None:
        return report
    # One look at the held-out runs, for the one candidate that validation chose.
    plane.count_evaluation()
    model, entry = best_model
    common = data.LABELS[0]
    limits = evaluate.tuned_rules(splits["train"])
    baselines = {
        "always the same answer": evaluate.score(splits["test"], lambda _: common),
        "rules with fitted limits": evaluate.score(splits["test"], lambda r: evaluate.rules(r, limits)),
    }
    active = plane.active()
    if active is not None:
        current = plane.load(active)
        baselines["the model in use"] = evaluate.score(splits["test"], lambda r: worker.predict(current, r))
    candidate = evaluate.score(splits["test"], lambda r: worker.predict(model, r))
    verdict = evaluate.verdict(candidate, baselines)
    report["test"] = {"candidate": candidate, "baselines": baselines, "verdict": verdict}
    if verdict["accepted"]:
        lineage = {"parent": active, "dataset": dataset, "worker": file_digest(WORKER), "config": entry["config"]}
        report["registered"] = plane.register(model, lineage, {**verdict, "test": candidate})
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--owner-key", type=Path, required=True, help="32 raw bytes of the owner's PUBLIC key")
    parser.add_argument("--recovery-key", type=Path, required=True, help="32 raw bytes of the recovery PUBLIC key")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    splits = {name: data.split(name) for name in data.SPLITS}
    dataset = digest({"version": data.VERSION, "splits": splits})
    plane = ControlPlane(args.control)
    if not args.control.exists():
        plane.create("run-doctor-local", args.owner_key.read_bytes(), args.recovery_key.read_bytes(), policy(dataset))
    report = run(plane, splits, dataset)
    write_json(args.report, report)
    sys.stdout.write(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()

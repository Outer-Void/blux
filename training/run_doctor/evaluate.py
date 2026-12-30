"""Scores candidates and the rules they must beat. Only the control side calls this; workers never see the test runs."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from typing import Any

from training.run_doctor.data import LABELS

# Fixed before any candidate was trained.
MARGIN = 0.02
LOWEST_RECALL = 0.6


START = {"rises": 0.3, "high": 1.0, "drop": 0.15, "left": 0.4, "turn": 1.15, "apart": 0.5}
STEPS: dict[str, list[float]] = {
    "rises": [0.1, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5], "high": [0.5, 0.7, 0.85, 1.0, 1.5, 2.5, 5.0],
    "drop": [0.05, 0.1, 0.15, 0.25, 0.4, 0.55], "left": [0.2, 0.3, 0.4, 0.5, 0.6],
    "turn": [1.02, 1.05, 1.1, 1.15, 1.25, 1.4], "apart": [0.2, 0.35, 0.5, 0.65, 0.8],
}  # fmt: skip


def rules(run: dict[str, Any], limits: dict[str, float] | None = None) -> str:
    """What an engineer looks for first, as plain rules."""
    limit = limits or START
    train, held = run["train"], run["validation"]
    jumps = sum(b > a for a, b in zip(train, train[1:], strict=False)) / len(train)
    if jumps > limit["rises"]:
        return "diverging" if max(train) > limit["high"] else "unstable"
    if train[0] - train[-1] < limit["drop"] * train[0] and train[-1] > limit["left"]:
        return "too_slow"
    if held[-1] > limit["turn"] * min(held) and train[-1] < limit["apart"] * held[-1]:
        return "overfitting"
    return "healthy"


def tuned_rules(runs: list[dict[str, Any]]) -> dict[str, float]:
    """The same rules with their limits fitted to the training runs: a fair opponent, not one that is easy to beat."""
    best = dict(START)

    def result(limits: dict[str, float]) -> float:
        return float(score(runs, lambda r: rules(r, limits))["macro_f1"])

    top = result(best)
    for _ in range(3):
        for name, values in STEPS.items():
            for value in values:
                attempt = {**best, name: value}
                if (new := result(attempt)) > top:
                    best, top = attempt, new
    return best


def score(runs: list[dict[str, Any]], predict: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
    confusion = Counter((str(r["label"]), predict(r)) for r in runs)
    recall, f1 = {}, []
    for name in LABELS:
        hit = confusion[name, name]
        actual = sum(v for (a, _), v in confusion.items() if a == name)
        said = sum(v for (_, p), v in confusion.items() if p == name)
        recall[name] = round(hit / actual, 4) if actual else 0.0
        f1.append(2 * hit / (actual + said) if actual + said else 0.0)
    n = len(runs)
    accuracy = sum(v for (a, p), v in confusion.items() if a == p) / n
    return {
        "n": n,
        "accuracy": round(accuracy, 4),
        "macro_f1": round(sum(f1) / len(f1), 4),
        "standard_error": round(math.sqrt(accuracy * (1 - accuracy) / n), 4),
        "recall": recall,
        "confusion": {f"{a}->{p}": v for (a, p), v in sorted(confusion.items()) if a != p},
    }


def verdict(candidate: dict[str, Any], baselines: dict[str, dict[str, Any]]) -> dict[str, Any]:
    reasons = []
    for name, base in baselines.items():
        if candidate["macro_f1"] < base["macro_f1"] + MARGIN:
            reasons.append(f"does not beat {name} by {MARGIN}")
    reasons += [f"finds too few runs that are {k}" for k, v in candidate["recall"].items() if v < LOWEST_RECALL]
    return {"accepted": not reasons, "reasons": reasons}


def well_formed(model: Any) -> bool:
    """A checkpoint is untrusted: its shape and numbers are checked before anything is computed with it."""
    sizes = {"ends": 4, "shape": 5, "noise": 3}
    keys = {"format", "labels", "groups", "mean", "scale", "hidden", "output"}
    if not isinstance(model, dict) or set(model) != keys or model["format"] != "blux.run-doctor/1":
        return False
    groups = model["groups"]
    if model["labels"] != list(LABELS) or not isinstance(groups, list) or not all(g in sizes for g in groups):
        return False
    size, width = sum(sizes[g] for g in set(groups)), len(model["hidden"])

    def numbers(value: Any, n: int) -> bool:
        return isinstance(value, list) and len(value) == n and all(
            type(v) in (int, float) and math.isfinite(v) and abs(v) < 1e6 for v in value
        )  # fmt: skip

    return (
        len(groups) == len(set(groups))
        and numbers(model["mean"], size)
        and numbers(model["scale"], size)
        and all(v > 0 for v in model["scale"])
        and width <= 64
        and all(numbers(row, size + 1) for row in model["hidden"])
        and len(model["output"]) == len(LABELS)
        and all(numbers(row, (width or size) + 1) for row in model["output"])
    )

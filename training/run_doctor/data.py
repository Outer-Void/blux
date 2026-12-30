"""Labelled training runs, made by really training small models under known conditions. No outside data is used.

The label is the condition a run was given, not a reading of its curve, so some runs cannot be told apart: a perfect
score is not possible and would point to a leak.
"""

from __future__ import annotations

import math
import random

LABELS = ("healthy", "diverging", "too_slow", "overfitting", "unstable")
EPOCHS = 24
VERSION = "run-doctor-data/1"
# Separate streams of random numbers: no run can be in two splits.
SPLITS = {"train": (11, 500), "validation": (22, 250), "test": (33, 500)}


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-max(-35.0, min(35.0, x))))


def _loss(rows: list[tuple[list[float], int]], w: list[float]) -> float:
    total = 0.0
    for x, y in rows:
        p = min(1 - 1e-12, max(1e-12, _sigmoid(sum(a * b for a, b in zip(w, x, strict=True)))))
        total -= math.log(p if y else 1 - p)
    return total / len(rows)


def simulate(label: str, rng: random.Random) -> dict[str, object]:
    """One logistic regression trained by gradient descent."""
    size = rng.randint(8, 14)
    truth = [rng.gauss(0, 1) for _ in range(size)]
    scale = 1.0
    noise, count, batch = rng.uniform(0.02, 0.12), rng.randint(40, 70), 10
    rate = 10 ** rng.uniform(-1.1, -0.3)
    if label == "diverging":
        rate, scale = 10 ** rng.uniform(0.3, 1.2), rng.uniform(1.5, 3)
    elif label == "too_slow":
        rate = 10 ** rng.uniform(-3.6, -2.2)
    elif label == "overfitting":
        count, noise, rate = rng.randint(12, 20), rng.uniform(0.15, 0.3), 10 ** rng.uniform(-0.6, 0.0)
    elif label == "unstable":
        batch, rate = rng.randint(1, 2), 10 ** rng.uniform(-0.5, 0.2)

    def rows(n: int) -> list[tuple[list[float], int]]:
        out = []
        for _ in range(n):
            x = [rng.gauss(0, scale) for _ in range(size)]
            y = int(sum(a * b for a, b in zip(truth, x, strict=True)) > 0)
            out.append((x, y ^ (rng.random() < noise)))
        return out

    train, held = rows(count), rows(40)
    w = [rng.gauss(0, 0.1) for _ in range(size)]
    curves: tuple[list[float], list[float]] = ([], [])
    for _ in range(EPOCHS):
        rng.shuffle(train)
        for start in range(0, count, batch):
            part = train[start : start + batch]
            step = [0.0] * size
            for x, y in part:
                error = _sigmoid(sum(a * b for a, b in zip(w, x, strict=True))) - y
                step = [s + error * v for s, v in zip(step, x, strict=True)]
            w = [a - rate * s / len(part) for a, s in zip(w, step, strict=True)]
        curves[0].append(round(_loss(train, w), 5))
        curves[1].append(round(_loss(held, w), 5))
    return {"train": curves[0], "validation": curves[1], "label": label}


def split(name: str) -> list[dict[str, object]]:
    seed, count = SPLITS[name]
    rng = random.Random(seed)  # noqa: S311  (reproducible data, not a secret)
    return [simulate(LABELS[i % len(LABELS)], rng) for i in range(count)]

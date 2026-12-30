"""Trains one candidate. Runs alone in the control plane's folder with nothing but the standard library."""

from __future__ import annotations

import json
import math
import random
import sys

GROUPS = {"ends": 4, "shape": 5, "noise": 3}


def features(run: dict, groups: list[str]) -> list[float]:
    """What the curves show, in numbers that do not grow with the loss itself."""
    a, b = [[math.log(v + 1e-3) for v in run[k]] for k in ("train", "validation")]
    n = len(a)
    out: list[float] = []
    if "ends" in groups:
        out += [a[0], a[-1], b[0], b[-1]]
    if "shape" in groups:
        low = min(range(n), key=b.__getitem__)
        out += [a[0] - a[-1], b[-1] - b[low], low / n, b[-1] - a[-1], a[n // 2] - a[-1]]
    if "noise" in groups:
        steps_a = [y - x for x, y in zip(a, a[1:], strict=False)]
        steps_b = [y - x for x, y in zip(b, b[1:], strict=False)]
        out += [sum(max(0.0, s) for s in steps_a), sum(max(0.0, s) for s in steps_b), sum(s > 0 for s in steps_a) / n]
    return out


def forward(model: dict, x: list[float]) -> tuple[list[float], list[float]]:
    x = [(v - m) / s for v, m, s in zip(x, model["mean"], model["scale"], strict=True)]
    hidden = x
    if model["hidden"]:
        hidden = [math.tanh(sum(w * v for w, v in zip(row, [*x, 1.0], strict=True))) for row in model["hidden"]]
    scores = [sum(w * v for w, v in zip(row, [*hidden, 1.0], strict=True)) for row in model["output"]]
    top = max(scores)
    e = [math.exp(s - top) for s in scores]
    return x, [*hidden, *[v / sum(e) for v in e]]


def predict(model: dict, run: dict) -> str:
    probabilities = forward(model, features(run, model["groups"]))[1][-len(model["labels"]) :]
    return model["labels"][max(range(len(probabilities)), key=probabilities.__getitem__)]


def train(rows: list[dict], labels: list[str], config: dict) -> dict:
    rng = random.Random(config["seed"])
    groups = config["features"].split("+")
    xs = [features(r, groups) for r in rows]
    size = len(xs[0])
    mean = [sum(x[i] for x in xs) / len(xs) for i in range(size)]
    scale = [max(1e-6, math.sqrt(sum((x[i] - mean[i]) ** 2 for x in xs) / len(xs))) for i in range(size)]
    width = config["hidden"]
    model = {
        "format": "blux.run-doctor/1", "labels": labels, "groups": groups, "mean": mean, "scale": scale,
        "hidden": [[rng.gauss(0, 0.5) for _ in range(size + 1)] for _ in range(width)],
        "output": [[rng.gauss(0, 0.1) for _ in range((width or size) + 1)] for _ in labels],
    }  # fmt: skip
    order = list(range(len(rows)))
    for epoch in range(config["epochs"]):
        rng.shuffle(order)
        rate = config["rate"] * (1 - epoch / config["epochs"])
        for i in order:
            x, values = forward(model, xs[i])
            inner, p = values[: -len(labels)], values[-len(labels) :]
            error = [v - (rows[i]["label"] == name) for v, name in zip(p, labels, strict=True)]
            back = [sum(e * row[j] for e, row in zip(error, model["output"], strict=True)) for j in range(len(inner))]
            for e, row in zip(error, model["output"], strict=True):
                for j, v in enumerate([*inner, 1.0]):
                    row[j] -= rate * (e * v + config["decay"] * row[j])
            for j, row in enumerate(model["hidden"]):
                slope = back[j] * (1 - inner[j] ** 2)
                for k, v in enumerate([*x, 1.0]):
                    row[k] -= rate * (slope * v + config["decay"] * row[k])
    return model


if __name__ == "__main__":
    folder = sys.argv[1]
    with open(folder + "/train.json") as f:
        data = json.load(f)
    with open(folder + "/config.json") as f:
        settings = json.load(f)
    result = train(data["runs"], data["labels"], settings)
    with open(folder + "/model.json", "w") as f:
        json.dump(result, f, allow_nan=False)

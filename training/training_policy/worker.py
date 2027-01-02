"""Trains one policy. Runs alone in the control plane's folder with nothing but the standard library.

The policy is a forest of regression trees. Each tree estimates, from what is visible at the decision, how much every
possible change would lower the loss. The trees' disagreement is the doubt; with too much doubt the run is left alone.
"""

from __future__ import annotations

import json
import math
import random
import sys

CAUTIONS = [0.0, 0.25, 0.5, 1.0, 1.5]
THRESHOLDS = [0.0, 0.01, 0.02, 0.05, 0.1, 0.2]


def features(run: dict, groups: str) -> list[float]:
    """Numbers a user of the policy has for any run: its curves and its settings. Never the kind of task."""
    a, b, g = [[math.log(v + 1e-3) for v in run["curves"][k]] for k in ("train", "validation", "gradient")]
    n = len(a)
    low = min(range(n), key=b.__getitem__)
    late_a, late_b = a[3 * n // 4 :], b[3 * n // 4 :]
    rises = [max(0.0, y - x) for x, y in zip(a, a[1:], strict=False)]
    out = [
        a[0], a[n // 4], a[n // 2], a[-1], b[0], b[n // 2], b[-1],
        a[0] - a[-1], b[-1] - b[low], low / n, b[-1] - a[-1], b[0] - a[0],
        late_a[0] - late_a[-1], late_b[0] - late_b[-1], sum(rises), sum(r > 0 for r in rises) / n,
        max(a), g[0], g[-1], g[0] - g[-1],
    ]  # fmt: skip
    if groups == "curves+settings":
        out += [
            math.log(run["rate"]), math.log(run["rate"] * run["spread"] ** 2 * run["inputs"]),
            math.log(run["decay"] + 1e-4), math.log(run["rate"] * run["decay"] + 1e-7), math.log(run["batch"]),
            math.log(run["count"]), run["batch"] / run["count"], math.log(run["weights"] / run["count"]),
            float(run["hidden"]), float(run["inputs"]), float(run["classes"]), run["rarest"] * run["classes"],
        ]  # fmt: skip
    return out


def gains(record: dict, actions: list[str]) -> list[float]:
    """How much better each change was than going on. A change that was not possible counts as no change."""
    keep = record["outcomes"]["keep"]["loss"]
    return [
        max(-1.0, min(1.0, keep - record["outcomes"][a]["loss"])) if a in record["outcomes"] else 0.0 for a in actions
    ]


def _mean(rows: list[int], ys: list[list[float]]) -> list[float]:
    return [round(sum(c) / len(rows), 5) for c in zip(*(ys[i] for i in rows), strict=True)]


def _grow(rows: list[int], xs: list, ys: list, depth: int, leaf: int, tries: int, rng: random.Random) -> list:
    """A leaf is its list of means; a branch is [feature, limit, below, above]."""
    best, cut = 1e-9, None
    if depth and len(rows) >= 2 * leaf:
        total = [sum(c) for c in zip(*(ys[i] for i in rows), strict=True)]
        whole = sum(t * t for t in total) / len(rows)
        for _ in range(tries):
            f = rng.randrange(len(xs[0]))
            limit = xs[rng.choice(rows)][f]
            below = [i for i in rows if xs[i][f] <= limit]
            n, m = len(below), len(rows) - len(below)
            if n < leaf or m < leaf:
                continue
            part = [sum(c) for c in zip(*(ys[i] for i in below), strict=True)]
            better = sum(p * p / n + (t - p) ** 2 / m for p, t in zip(part, total, strict=True)) - whole
            if better > best:
                best, cut = better, (f, limit)
    if cut is None:
        return _mean(rows, ys)
    f, limit = cut
    sides = [i for i in rows if xs[i][f] <= limit], [i for i in rows if xs[i][f] > limit]
    return [f, limit, *({"t": _grow(s, xs, ys, depth - 1, leaf, tries, rng)} for s in sides)]


def _leaf(tree: list, x: list[float]) -> list[float]:
    while len(tree) == 4 and isinstance(tree[2], dict):
        tree = tree[2 if x[tree[0]] <= tree[1] else 3]["t"]
    return tree


def estimate(model: dict, run: dict) -> dict[str, tuple[float, float]]:
    """For every change the expected gain and the doubt about it."""
    x = features(run, model["features"])
    votes = list(zip(*(_leaf(t["t"], x) for t in model["trees"]), strict=True))
    out = {}
    for action, v in zip(model["actions"], votes, strict=True):
        mean = sum(v) / len(v)
        out[action] = (mean, math.sqrt(sum((w - mean) ** 2 for w in v) / len(v)))
    return out


def choose(model: dict, run: dict, allowed: list[str], guess: dict | None = None) -> str:
    """The change to make, or `keep` when no allowed change is clearly worth it."""
    guess = guess or estimate(model, run)
    worth = {a: guess[a][0] - model["caution"] * guess[a][1] for a in allowed if a != "keep"}
    best = max(worth, key=worth.__getitem__, default="keep")
    return best if worth.get(best, 0.0) > model["threshold"] else "keep"


def train(data: dict, config: dict) -> dict:
    rng = random.Random(config["seed"])
    actions, rows = data["actions"], data["train"]
    xs, ys = [features(r["run"], config["features"]) for r in rows], [gains(r, actions) for r in rows]
    trees = []
    for _ in range(config["trees"]):
        picked = [rng.randrange(len(rows)) for _ in rows]
        trees.append({"t": _grow(picked, xs, ys, config["depth"], config["leaf"], config["tries"], rng)})
    model = {
        "format": "blux.training-policy/1", "actions": actions, "features": config["features"],
        "caution": 0.0, "threshold": 0.0, "trees": trees,
    }  # fmt: skip
    # How careful to be is chosen on the validation tasks, which no tree has seen.
    known = [(r, estimate(model, r["run"]), gains(r, actions)) for r in data["validation"]]
    best = -math.inf
    for caution in CAUTIONS:
        for threshold in THRESHOLDS:
            attempt = {**model, "caution": caution, "threshold": threshold}
            total = sum(g[actions.index(choose(attempt, r["run"], list(r["outcomes"]), e))] for r, e, g in known)
            if total > best + 1e-9:
                best, model = total, attempt
    return model


if __name__ == "__main__":
    folder = sys.argv[1]
    with open(folder + "/data.json") as f:
        given = json.load(f)
    with open(folder + "/config.json") as f:
        settings = json.load(f)
    result = train(given, settings)
    with open(folder + "/model.json", "w") as f:
        json.dump(result, f, allow_nan=False)

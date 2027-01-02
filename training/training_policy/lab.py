"""Small training runs, really computed: a first part, then the same run continued once under every possible change.

Every continuation gets the same computing budget, counted in weight updates per example, so a change that needs a
larger network or a fresh start pays for it. What a change is worth is measured on examples that neither training nor
the curves shown to the policy contain. Standard library only.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any

VERSION = "training-policy-data/1"
CHECKS = 24  # points of the curves before the decision
AFTER = 24  # budget of a continuation, in the same unit
WORST = 3.0  # losses are relative to always giving the average answer; beyond this a run is simply lost
# Each group of tasks is in one split only. Locked before the first fit.
SPLITS: dict[str, tuple[str, ...]] = {
    "train": ("linear-classes", "linear-regression", "xor-network", "polynomial-classes", "softmax-blobs"),
    "validation": ("sine-network", "sparse-words"),
    "test": ("hinge-classes", "rings-network"),
    "holdout": ("time-series", "three-spirals"),
}
TASKS = {"train": 120, "validation": 90, "test": 100, "holdout": 100}  # for each group
ACTIONS = (
    "keep",
    "lower_rate",
    "raise_rate",
    "restart_lower_rate",
    "more_decay",
    "less_decay",
    "larger_batches",
    "wider_network",
    "stop_at_best",
    "balance_classes",
)
_KIND = {"linear-regression": "mse", "sine-network": "mse", "time-series": "mse", "hinge-classes": "hinge"}
_NETWORK = {"xor-network", "sine-network", "rings-network", "three-spirals"}

Row = tuple[list[float], float]


def _examples(family: str, rng: random.Random, count: int, world: dict[str, Any]) -> list[Row]:
    size, noise, scale, rare = world["size"], world["noise"], world["scale"], world["rare"]
    rows: list[Row] = []
    while len(rows) < count:
        x = [rng.gauss(0, 1) for _ in range(size)]
        y: float
        if family in ("linear-classes", "hinge-classes", "linear-regression"):
            dot = sum(a * b for a, b in zip(world["truth"], x, strict=True))
            y = dot + rng.gauss(0, 3 * noise) if family == "linear-regression" else float(dot > 0)
        elif family == "polynomial-classes":
            a = rng.uniform(-1, 1)
            x = [a**k for k in range(1, size + 1)]
            y = float(math.sin(world["turns"] * a + world["phase"]) > 0)
        elif family == "xor-network":
            y = float((x[0] > 0) != (x[1] > 0))
        elif family == "rings-network":
            y = float(math.sin(world["turns"] * math.hypot(x[0], x[1]) + world["phase"]) > 0)
        elif family == "sine-network":
            y = math.sin(world["turns"] * x[0] + world["phase"]) + rng.gauss(0, 2 * noise)
        elif family == "sparse-words":
            x = [float(rng.random() < 0.15) for _ in range(size)]
            y = float(sum(a * b for a, b in zip(world["truth"], x, strict=True)) > 0)
        elif family == "softmax-blobs":
            y = float(rng.randrange(3))
            x = [v + c for v, c in zip(x, world["centres"][int(y)], strict=True)]
        elif family == "three-spirals":
            y, radius = float(rng.randrange(3)), rng.uniform(0.2, 2)
            angle = world["turns"] * radius + 2.094 * y + rng.gauss(0, 0.15)
            x = [radius * math.cos(angle), radius * math.sin(angle)]
        else:  # time-series: the next value from the ones before
            series = [rng.gauss(0, 1) for _ in range(2)]
            for _ in range(size + 1):
                series.append(world["ar"][0] * series[-1] + world["ar"][1] * series[-2] + rng.gauss(0, 0.3 + noise))
            x, y = series[-size - 1 : -1], series[-1]
        if _KIND.get(family) != "mse":
            if y == 1 and rng.random() < rare:
                continue
            if rng.random() < noise:
                y = float(rng.randrange(world["classes"]))
        rows.append(([v * scale for v in x], y))
    return rows


class Net:
    """One optional hidden layer with tanh units, trained by gradient descent."""

    def __init__(self, rng: random.Random, size: int, hidden: int, outputs: int, kind: str) -> None:
        self.kind, self.hidden = kind, hidden
        self.inner = [[rng.gauss(0, 1 / math.sqrt(size)) for _ in range(size + 1)] for _ in range(hidden)]
        self.outer = [[rng.gauss(0, 0.1) for _ in range((hidden or size) + 1)] for _ in range(outputs)]

    def weights(self) -> int:
        return sum(len(r) for r in self.inner) + sum(len(r) for r in self.outer)

    def copy(self) -> Net:
        other = object.__new__(Net)
        other.kind, other.hidden = self.kind, self.hidden
        other.inner, other.outer = [r[:] for r in self.inner], [r[:] for r in self.outer]
        return other

    def _forward(self, x: list[float]) -> tuple[list[float], list[float], list[float]]:
        given = [*x, 1.0]
        mid = [math.tanh(sum(map(float.__mul__, r, given))) for r in self.inner] if self.hidden else x
        top = [*mid, 1.0]
        return given, top, [sum(map(float.__mul__, r, top)) for r in self.outer]

    def loss(self, x: list[float], y: float) -> tuple[float, list[float], list[float], list[float]]:
        """The loss, its slope for every output, and the two layers' inputs."""
        given, top, out = self._forward(x)
        if self.kind == "mse":
            error = out[0] - y
            return error * error, [2 * error], given, top
        if self.kind == "hinge":
            sign = 1.0 if y else -1.0
            gap = 1 - sign * out[0]
            return max(0.0, gap), [-sign if gap > 0 else 0.0], given, top
        high = max(out)
        raw = [math.exp(o - high) for o in out]
        total = sum(raw)
        p = [v / total for v in raw]
        return -math.log(max(p[int(y)], 1e-12)), [v - (i == int(y)) for i, v in enumerate(p)], given, top

    def step(self, batch: list[Row], rate: float, decay: float, weigh: list[float]) -> float:
        """One update. The answer is the length of the gradient."""
        inner = [[0.0] * len(r) for r in self.inner]
        outer = [[0.0] * len(r) for r in self.outer]
        for x, y in batch:
            _, slope, given, top = self.loss(x, y)
            weight = (weigh[int(y)] if weigh else 1.0) / len(batch)
            slope = [s * weight for s in slope]
            for s, total in zip(slope, outer, strict=True):
                if s:
                    total[:] = [t + s * v for t, v in zip(total, top, strict=True)]
            for j, total in enumerate(inner):
                back = sum(s * r[j] for s, r in zip(slope, self.outer, strict=True)) * (1 - top[j] ** 2)
                total[:] = [t + back * v for t, v in zip(total, given, strict=True)]
        norm = 0.0
        for rows, slopes in ((self.inner, inner), (self.outer, outer)):
            for row, slope_row in zip(rows, slopes, strict=True):
                norm += sum(s * s for s in slope_row)
                last = len(row) - 1
                row[:] = [
                    w - rate * (s + (decay * w if i != last else 0.0))
                    for i, (w, s) in enumerate(zip(row, slope_row, strict=True))
                ]
        return math.sqrt(norm)

    def lost(self) -> bool:
        return any(not abs(w) < 1e6 for rows in (self.inner, self.outer) for r in rows for w in r)


def _balanced(net: Net, rows: list[Row]) -> float:
    """Mean loss, for classes the mean over classes, so that a rare class counts as much as a common one."""
    if net.lost():
        return math.inf
    groups: dict[float, list[float]] = {}
    for x, y in rows:
        groups.setdefault(0.0 if net.kind == "mse" else y, []).append(net.loss(x, y)[0])
    return sum(sum(v) / len(v) for v in groups.values()) / len(groups)


def _average_answer(rows: list[Row], kind: str, classes: int) -> float:
    """The balanced loss of the best answer that ignores the input."""
    if kind == "hinge":
        return 1.0
    if kind == "ce":
        return math.log(classes)
    mean = sum(y for _, y in rows) / len(rows)
    return max(1e-6, sum((y - mean) ** 2 for _, y in rows) / len(rows))


def _train(
    net: Net, rows: list[Row], setting: dict[str, Any], updates: float, rng: random.Random
) -> tuple[float, bool]:
    """Trains until the budget is used. The answer is the mean gradient length and whether the weights ran away."""
    order, norms, position = rows[:], [], len(rows)
    cost = net.weights()
    while updates > 0:
        if position >= len(order):
            rng.shuffle(order)
            position = 0
        batch = order[position : position + setting["batch"]]
        position += setting["batch"]
        try:
            norms.append(net.step(batch, setting["rate"], setting["decay"], setting["weigh"]))
        except OverflowError:
            return 1e6, True
        if net.lost() or not math.isfinite(norms[-1]):
            return 1e6, True
        updates -= cost * len(batch)
    return sum(norms) / len(norms) if norms else 0.0, False


def _setting(family: str, rng: random.Random) -> tuple[dict[str, Any], dict[str, Any]]:
    """A task and the way someone set up its training. There is no label: what is wrong, if anything, is measured."""
    size = {"polynomial-classes": rng.randint(3, 9), "three-spirals": 2, "rings-network": 2}.get(family)
    size = size or (rng.randint(20, 32) if family == "sparse-words" else rng.randint(3, 10))
    classes = 1 if _KIND.get(family) == "mse" else 3 if family in ("softmax-blobs", "three-spirals") else 2
    turn = rng.uniform(0, 2 * math.pi)
    damp = rng.uniform(0.3, 0.85)
    world: dict[str, Any] = {
        "size": size,
        "classes": classes,
        "noise": rng.choice([0.0, 0.03, 0.1, 0.25]),
        "scale": rng.choice([1.0, 1.0, 1.0, 0.3, 3.0]),
        "rare": 0.0 if classes == 1 else rng.choice([0.0, 0.0, 0.6, 0.85]),
        "truth": [rng.gauss(0, 1) for _ in range(size)],
        "turns": rng.uniform(1.5, 4.0),
        "phase": turn,
        "centres": [[rng.gauss(0, 1.3) for _ in range(size)] for _ in range(3)],
        "ar": [2 * damp * math.cos(turn), -damp * damp],
    }
    setting = {
        "count": rng.choice([10, 16, 30, 60, 90]),
        "batch": rng.choice([1, 2, 4, 8, 16]),
        "rate": 10 ** rng.uniform(-3.3, 0.6),
        "decay": rng.choice([0.0, 0.0, 1e-3, 1e-2, 0.1, 0.5]),
        "hidden": rng.choice([2, 4, 8, 12]) if family in _NETWORK else 0,
        "weigh": [],
    }
    return world, setting


def allowed(run: dict[str, Any]) -> list[str]:
    """What can be done with this kind of run at all. Known before anything is tried."""
    no = set()
    if run["classes"] == 1:
        no.add("balance_classes")
    if run["decay"] == 0:
        no.add("less_decay")
    if run["batch"] >= run["count"]:
        no.add("larger_batches")
    return [a for a in ACTIONS if a not in no]


def changed(action: str, run: dict[str, Any], seen: list[int]) -> dict[str, Any]:
    """The settings after [action]. Every change has one fixed size: the policy chooses, it does not invent."""
    new = {k: run[k] for k in ("batch", "rate", "decay", "hidden")} | {"weigh": []}
    match action:
        case "lower_rate" | "restart_lower_rate":
            new["rate"] = run["rate"] / 10
        case "raise_rate":
            new["rate"] = run["rate"] * 10
        case "more_decay":
            new["decay"] = max(0.02, run["decay"] * 10)
        case "less_decay":
            new["decay"] = 0.0
        case "larger_batches":
            new["batch"] = min(run["count"], run["batch"] * 8)
        case "wider_network":
            new["hidden"] = max(8, run["hidden"] * 3)
        case "balance_classes":
            new["weigh"] = [sum(seen) / (len(seen) * max(1, n)) for n in seen]
    return new


def experiment(family: str, seed: int) -> dict[str, Any]:
    """One record: what could be seen at the decision, and what every allowed change then really led to."""
    rng = random.Random(f"{VERSION}/{family}/{seed}")  # noqa: S311  (reproducible data, not a secret)
    world, setting = _setting(family, rng)
    kind, outputs = _KIND.get(family, "ce"), world["classes"]
    train = _examples(family, rng, setting["count"], world)
    shown = _examples(family, rng, 40, world)
    judge = _examples(family, rng, 200, world)
    base, truth = _average_answer(shown, kind, outputs), _average_answer(judge, kind, outputs)
    first = Net(rng, world["size"], setting["hidden"], 1 if kind in ("mse", "hinge") else outputs, kind)
    net, lost = first.copy(), False
    unit = net.weights() * max(setting["count"], 16)  # one point of the curve: a pass over the examples, at least 16
    curves: dict[str, list[float]] = {"train": [], "validation": [], "gradient": []}
    best, best_loss = net.copy(), math.inf
    began = time.process_time()
    for _ in range(CHECKS):
        norm = 1e6
        if not lost:
            norm, lost = _train(net, train, setting, unit, rng)
        a, b = (math.inf, math.inf) if lost else (_balanced(net, train) / base, _balanced(net, shown) / base)
        if b < best_loss:
            best, best_loss = net.copy(), b
        curves["train"].append(round(min(a, 1e3), 5))
        curves["validation"].append(round(min(b, 1e3), 5))
        curves["gradient"].append(round(min(norm, 1e6), 5))
    seen = [sum(y == c for _, y in train) for c in range(outputs)]
    run = {
        "curves": curves,
        "count": setting["count"],
        "inputs": world["size"],
        "weights": net.weights(),
        "classes": outputs,
        "rarest": round(min(seen) / len(train), 4),
        "spread": round(math.sqrt(sum(v * v for x, _ in train for v in x) / (len(train) * world["size"])), 4),
        **{k: setting[k] for k in ("batch", "rate", "decay", "hidden")},
    }

    def result(model: Net) -> float:
        value = _balanced(model, judge) / truth
        return round(min(WORST, value), 5) if math.isfinite(value) else WORST

    outcomes: dict[str, dict[str, float]] = {}
    for action in allowed(run):
        start = time.process_time()
        new = changed(action, run, seen)
        again = random.Random(f"{VERSION}/{family}/{seed}/after")  # noqa: S311  (the same luck for every change)
        if action == "stop_at_best":
            model = best
        else:
            fresh = action in ("restart_lower_rate", "wider_network")
            model = Net(again, world["size"], new["hidden"], len(first.outer), kind) if fresh else net.copy()
            if not model.lost():
                _train(model, train, new, unit * AFTER, again)
        outcomes[action] = {"loss": result(model), "cpu": round(time.process_time() - start, 4)}
    return {
        "id": f"{family}-{seed:04d}",
        "family": family,
        "seed": seed,
        "run": run,
        "before": result(net),
        "outcomes": outcomes,
        "cpu": round(time.process_time() - began, 4),
    }

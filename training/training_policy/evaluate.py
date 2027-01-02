"""Scores policies on measured outcomes and the opponents they must beat. Workers never see the test tasks."""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Callable
from typing import Any

from training.run_doctor import data as doctor_data
from training.run_doctor import worker as doctor
from training.training_policy import lab

# Fixed before the data was built. Nothing here may change after a test result was seen.
MARGIN = 0.01  # lower loss than every opponent, as a share of the loss of always giving the average answer
HARM = 0.02  # a change that raises the loss by more than this did harm
HARM_SHARE = 0.10  # of all decisions
RESAMPLES = 2000

Record = dict[str, Any]
Policy = Callable[[Record], str]
CAUSE = {
    "keep": "nothing worth changing",
    "lower_rate": "steps too large",
    "restart_lower_rate": "steps too large",
    "larger_batches": "steps too large",
    "raise_rate": "steps too small",
    "stop_at_best": "overfitting",
    "more_decay": "overfitting",
    "less_decay": "held back",
    "wider_network": "held back",
    "balance_classes": "uneven classes",
}


def gain(record: Record, action: str) -> float:
    return float(record["outcomes"]["keep"]["loss"] - record["outcomes"][action]["loss"])


def measured_cause(record: Record) -> str:
    """The reason is what measurably helped, not how the curves look."""
    best = max(record["outcomes"], key=lambda a: gain(record, a))
    return CAUSE[best] if gain(record, best) > HARM else CAUSE["keep"]


def _or_keep(record: Record, action: str) -> str:
    return action if action in record["outcomes"] else "keep"


# --- opponents

LIMITS = {"lost": 1.5, "rises": 0.3, "turn": 1.15, "drop": 0.15, "left": 0.4, "rare": 0.5, "decay": 0.05}
STEPS: dict[str, list[float]] = {
    "lost": [0.9, 1.0, 1.2, 1.5, 3.0, 10.0], "rises": [0.15, 0.25, 0.3, 0.4, 0.5, 1.1],
    "turn": [1.01, 1.05, 1.1, 1.15, 1.3, 1.6, 99.0], "drop": [0.0, 0.05, 0.1, 0.15, 0.3, 0.5],
    "left": [0.1, 0.2, 0.4, 0.6, 0.8], "rare": [0.0, 0.3, 0.5, 0.7, 0.9], "decay": [0.005, 0.05, 0.3, 1.0],
}  # fmt: skip
ANSWERS = {
    "lost": ["restart_lower_rate", "lower_rate", "stop_at_best"],
    "rises": ["lower_rate", "larger_batches", "stop_at_best", "keep"],
    "turn": ["stop_at_best", "more_decay", "keep"],
    "drop": ["raise_rate", "wider_network", "keep"],
}


def rules(record: Record, limit: dict[str, float], answer: dict[str, str]) -> str:
    """What an engineer checks first. The same inputs as the policy, settings included."""
    run = record["run"]
    train, held = run["curves"]["train"], run["curves"]["validation"]
    if train[-1] > limit["lost"]:
        return answer["lost"]
    if run["decay"] >= limit["decay"] and "less_decay" in record["outcomes"]:
        return "less_decay"
    if run["classes"] > 1 and run["rarest"] * run["classes"] < limit["rare"]:
        return "balance_classes"
    if sum(b > a for a, b in zip(train, train[1:], strict=False)) / len(train) > limit["rises"]:
        return _or_keep(record, answer["rises"])
    if held[-1] > limit["turn"] * min(held):
        return answer["turn"]
    if train[0] - train[-1] < limit["drop"] * train[0] and train[-1] > limit["left"]:
        return answer["drop"]
    return "keep"


def tuned_rules(records: list[Record]) -> Policy:
    """Limits and answers fitted to the training tasks: an opponent that had the same chance to learn."""
    limit, answer = dict(LIMITS), {k: v[0] for k, v in ANSWERS.items()}

    def total(lim: dict[str, float], ans: dict[str, str]) -> float:
        return sum(gain(r, rules(r, lim, ans)) for r in records)

    top = total(limit, answer)
    for _ in range(3):
        for name, values in STEPS.items():
            for value in values:
                if (new := total({**limit, name: value}, answer)) > top:
                    limit, top = {**limit, name: value}, new
        for name, choices in ANSWERS.items():
            for choice in choices:
                if (new := total(limit, {**answer, name: choice})) > top:
                    answer, top = {**answer, name: choice}, new
    return lambda r: rules(r, limit, answer)


def best_constant(records: list[Record]) -> Policy:
    best = max(lab.ACTIONS, key=lambda a: sum(gain(r, _or_keep(r, a)) for r in records))
    return lambda r: _or_keep(r, best)


def at_random(record: Record) -> str:
    return random.Random("random/" + record["id"]).choice(sorted(record["outcomes"]))  # noqa: S311


def run_doctor() -> Policy:
    """The earlier model that only names the problem, with the obvious remedy for each name."""
    config = {"features": "ends+shape+noise", "hidden": 12, "rate": 0.05, "decay": 0.0001, "epochs": 30, "seed": 1}
    model = doctor.train(doctor_data.split("train"), list(doctor_data.LABELS), config)
    remedy = {"healthy": "keep", "diverging": "restart_lower_rate", "too_slow": "raise_rate",
              "overfitting": "stop_at_best", "unstable": "lower_rate"}  # fmt: skip
    return lambda r: remedy[doctor.predict(model, r["run"]["curves"])]


def opponents(train: list[Record]) -> dict[str, Policy]:
    return {
        "going on unchanged": lambda _: "keep",
        "a random change": at_random,
        "the best single change": best_constant(train),
        "Run Doctor": run_doctor(),
        "rules fitted to the training tasks": tuned_rules(train),
    }


# --- scores


def score(records: list[Record], policy: Policy) -> dict[str, Any]:
    picked = [policy(r) for r in records]
    won = [gain(r, a) for r, a in zip(records, picked, strict=True)]
    families = sorted({r["family"] for r in records})
    changed = [g for g, a in zip(won, picked, strict=True) if a != "keep"]
    causes = Counter((measured_cause(r), CAUSE[a]) for r, a in zip(records, picked, strict=True))
    recall = {}
    for cause in sorted({c for c, _ in causes}):
        n = sum(v for (c, _), v in causes.items() if c == cause)
        recall[cause] = {"n": n, "recall": round(causes[cause, cause] / n, 3)}
    return {
        "n": len(records),
        "mean_gain": round(sum(won) / len(won), 4),
        "by_family": {
            f: round(sum(g for g, r in zip(won, records, strict=True) if r["family"] == f)
                     / sum(r["family"] == f for r in records), 4) for f in families
        },
        "harmful": round(sum(g < -HARM for g in won) / len(won), 4),
        "changed": round(len(changed) / len(won), 4),
        "harmful_when_changed": round(sum(g < -HARM for g in changed) / len(changed), 4) if changed else 0.0,
        "gain_per_cpu_second": round(
            sum(won) / max(1e-9, sum(r["outcomes"][a]["cpu"] for r, a in zip(records, picked, strict=True))), 3
        ),
        "actions": dict(sorted(Counter(picked).items())),
        "causes": recall,
    }  # fmt: skip


def perfect(record: Record) -> str:
    return max(record["outcomes"], key=lambda a: gain(record, a))


def lead(records: list[Record], policy: Policy, other: Policy) -> dict[str, float]:
    """The mean lead over [other] with a 95% interval from resampling tasks, separately within each group."""
    groups: dict[str, list[float]] = {}
    for r in records:
        groups.setdefault(r["family"], []).append(gain(r, policy(r)) - gain(r, other(r)))
    rng = random.Random(7)  # noqa: S311
    means = sorted(sum(sum(rng.choices(g, k=len(g))) for g in groups.values()) / len(records) for _ in range(RESAMPLES))
    mean = sum(map(sum, groups.values())) / len(records)
    return {"mean": round(mean, 4), "low": round(means[RESAMPLES // 40], 4), "high": round(means[-RESAMPLES // 40], 4)}


def verdict(records: list[Record], policy: Policy, others: dict[str, Policy]) -> dict[str, Any]:
    result = score(records, policy)
    leads = {name: lead(records, policy, other) for name, other in others.items()}
    reasons = [f"does not beat {n} by {MARGIN}" for n, v in leads.items() if v["mean"] < MARGIN]
    reasons += [f"the lead over {n} may be luck" for n, v in leads.items() if v["low"] <= 0]
    reasons += [f"no gain on {f}" for f, v in result["by_family"].items() if v <= 0]
    if result["harmful"] > HARM_SHARE:
        reasons.append(f"does harm in more than {HARM_SHARE:.0%} of the decisions")
    return {
        "accepted": not reasons,
        "reasons": reasons,
        "candidate": result,
        "leads": leads,
        "opponents": {n: score(records, p) for n, p in others.items()},
        "best_possible": score(records, perfect)["mean_gain"],
    }


def well_formed(model: Any) -> bool:
    """A checkpoint is untrusted: its shape and numbers are checked before anything is computed with it."""
    keys = {"format", "actions", "features", "caution", "threshold", "trees"}
    if not isinstance(model, dict) or set(model) != keys or model["format"] != "blux.training-policy/1":
        return False
    sizes = {"curves": 20, "curves+settings": 32}
    if model["actions"] != list(lab.ACTIONS) or model["features"] not in sizes:
        return False

    def number(v: Any) -> bool:
        return type(v) in (int, float) and math.isfinite(v)

    def tree(t: Any, depth: int) -> bool:
        if not isinstance(t, dict) or set(t) != {"t"} or not isinstance(t["t"], list) or depth > 16:
            return False
        node = t["t"]
        if len(node) == len(lab.ACTIONS):
            return all(number(v) and abs(v) <= 1 for v in node)
        return (
            len(node) == 4 and type(node[0]) is int and 0 <= node[0] < sizes[model["features"]] and number(node[1])
            and tree(node[2], depth + 1) and tree(node[3], depth + 1)
        )  # fmt: skip

    return (
        number(model["caution"]) and 0 <= model["caution"] <= 5
        and number(model["threshold"]) and 0 <= model["threshold"] <= 1
        and isinstance(model["trees"], list) and 1 <= len(model["trees"]) <= 200
        and all(tree(t, 0) for t in model["trees"])
    )  # fmt: skip

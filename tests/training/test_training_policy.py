"""The training policy: its experiments, its checks on data and checkpoints, and one short governed loop."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from blux_control.plane import ControlPlane
from training.training_policy import dataset, evaluate, lab, loop, worker

SEEDS = range(9000, 9006)  # far from the seeds of the real data


@pytest.fixture(scope="module")
def records():
    return {s: [lab.experiment(f, i) for f in families for i in SEEDS] for s, families in lab.SPLITS.items()}


@pytest.fixture(scope="module")
def model(records):
    given = {"actions": list(lab.ACTIONS), "train": records["train"], "validation": records["validation"]}
    return worker.train(given, {**loop.FIRST, "trees": 10, "leaf": 3})


@pytest.fixture
def small(monkeypatch, tmp_path, records):
    monkeypatch.setattr(lab, "TASKS", dict.fromkeys(lab.SPLITS, len(SEEDS)))
    monkeypatch.setattr(dataset, "MANIFEST", tmp_path / "manifest.json")
    dataset.MANIFEST.write_text(json.dumps(dataset.manifest(records)))
    for name, rows in records.items():
        (tmp_path / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return tmp_path


def test_an_experiment_repeats_exactly(records):
    first = records["test"][0]
    assert dataset.without_times(lab.experiment(first["family"], first["seed"])) == dataset.without_times(first)


def test_every_change_gets_the_same_budget(monkeypatch):
    spent = []
    train = lab._train

    def counted(net, rows, setting, updates, rng):
        spent.append(updates)
        return train(net, rows, setting, updates, rng)

    monkeypatch.setattr(lab, "_train", counted)
    lab.experiment("xor-network", 9001)
    assert len(set(spent[lab.CHECKS :])) == 1 and sum(spent[: lab.CHECKS]) == spent[-1]


def test_the_policy_sees_neither_the_kind_of_task_nor_results(records):
    for record in records["train"]:
        seen = set(record["run"])
        assert not seen & {"family", "seed", "id", "before", "outcomes", "noise", "scale"}
        for groups, size in (("curves", 20), ("curves+settings", 32)):
            assert len(worker.features(record["run"], groups)) == size


def test_no_kind_of_task_is_in_two_splits():
    names = [f for families in lab.SPLITS.values() for f in families]
    assert len(names) == len(set(names))


def test_damaged_data_is_found(small, records):
    assert dataset.problems(records) == []
    same_run = {**records, "test": [*records["test"][:-1], {**records["train"][0], "family": "rings-network"}]}
    assert any("same run" in p for p in dataset.problems(same_run))
    moved = {**records, "test": [*records["test"][:-1], {**records["test"][-1], "family": "xor-network"}]}
    assert any("two splits" in p for p in dataset.problems(moved))
    assert dataset.load(small, "test") == records["test"]
    path = small / "test.jsonl"
    path.write_text(path.read_text().replace('"rate": ', '"rate": 1', 1))
    with pytest.raises(ValueError, match="registered"):
        dataset.load(small, "test")


def test_a_doubtful_policy_leaves_the_run_alone(model, records):
    record = records["test"][0]
    choices = lab.allowed(record["run"])
    assert worker.choose({**model, "threshold": 1.0}, record["run"], choices) == "keep"
    assert worker.choose(model, record["run"], ["keep"]) == "keep"
    assert all(worker.choose(model, r["run"], lab.allowed(r["run"])) in r["outcomes"] for r in records["test"])


@pytest.mark.parametrize(
    "damage",
    [
        lambda m: m.update(caution=float("nan")), lambda m: m.update(threshold=-1), lambda m: m.update(trees=[]),
        lambda m: m.update(actions=["rm"]), lambda m: m.update(extra=1), lambda m: m.update(trees=[{"t": [1, 2]}]),
        lambda m: m.update(trees=[{"t": [99, 0.0, {"t": [0] * 10}, {"t": [0] * 10}]}]),
        lambda m: m.update(features="family"),
    ],
)  # fmt: skip
def test_a_damaged_checkpoint_is_refused(model, damage):
    assert evaluate.well_formed(model)
    other = copy.deepcopy(model)
    damage(other)
    assert not evaluate.well_formed(other)


def test_the_verdict_refuses_a_policy_that_only_equals_an_opponent(records):
    same = evaluate.verdict(records["test"], lambda _: "keep", {"unchanged": lambda _: "keep"})
    assert not same["accepted"]
    best = evaluate.verdict(records["test"], evaluate.perfect, {"unchanged": lambda _: "keep"})
    assert best["accepted"] and best["candidate"]["harmful"] == 0


def test_the_loop_ends_before_promotion(small, tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "FIRST", {**loop.FIRST, "trees": 10, "leaf": 3})
    ideas = loop.propose
    monkeypatch.setattr(loop, "propose", lambda history: ideas(history) if len(history) < 2 else None)
    monkeypatch.setattr(evaluate, "verdict", lambda r, p, o: {"accepted": True, "candidate": evaluate.score(r, p)})
    keys = [Ed25519PrivateKey.generate().public_key().public_bytes_raw() for _ in range(2)]
    plane = ControlPlane(tmp_path / "control")
    plane.create("test", *keys, loop.policy("d"))
    report = loop.run(plane, small, "d")
    assert len(report["experiments"]) == 2 and report["registered"]
    assert report["promoted"] is False and plane.active() is None
    lineage = json.loads((plane.directory / "models" / report["registered"] / "manifest.json").read_text())["lineage"]
    assert lineage["dataset"] == "d" and set(lineage["inputs"]) == {"data.json"}

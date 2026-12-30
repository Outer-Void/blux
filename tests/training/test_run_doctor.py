"""The run doctor's data, its checks on untrusted checkpoints, and one short governed loop."""

from __future__ import annotations

import copy

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from blux_control.plane import ControlPlane
from training.run_doctor import data, evaluate, loop, worker


@pytest.fixture(scope="module")
def splits():
    return {
        "train": data.split("validation"),
        "validation": data.split("train")[:100],
        "test": data.split("test")[:150],
    }


@pytest.fixture(scope="module")
def model(splits):
    return worker.train(splits["train"], list(data.LABELS), loop.FIRST)


def test_data_is_reproducible_and_splits_share_no_run(splits):
    assert data.split("validation") == splits["train"]
    seen = [{str(r["train"]) for r in rows} for rows in splits.values()]
    assert not seen[0] & seen[1] and not seen[0] & seen[2] and not seen[1] & seen[2]


def test_training_is_reproducible(splits, model):
    assert worker.train(splits["train"], list(data.LABELS), loop.FIRST) == model


def test_checkpoints_of_the_wrong_shape_are_refused(model):
    assert evaluate.well_formed(model)
    for change in (
        lambda m: m.update(extra=1),
        lambda m: m["output"][0].append(0.0),
        lambda m: m["output"][0].__setitem__(0, float("inf")),
        lambda m: m["scale"].__setitem__(0, 0),
        lambda m: m.update(groups=["ends", "ends"]),
        lambda m: m.update(labels=["healthy"]),
        lambda m: m.update(hidden=[[0.0] * 5] * 65),
    ):
        bad = copy.deepcopy(model)
        change(bad)
        assert not evaluate.well_formed(bad)
    assert not evaluate.well_formed(None)


def test_a_candidate_that_only_equals_a_baseline_is_rejected():
    same = {"macro_f1": 0.8, "recall": dict.fromkeys(data.LABELS, 0.9)}
    assert not evaluate.verdict(same, {"rules": {"macro_f1": 0.8}})["accepted"]
    assert not evaluate.verdict({**same, "recall": {"healthy": 0.1}}, {"rules": {"macro_f1": 0.1}})["accepted"]
    assert evaluate.verdict(same, {"rules": {"macro_f1": 0.7}})["accepted"]


def test_the_loop_registers_and_never_promotes(splits, tmp_path):
    keys = [Ed25519PrivateKey.generate().public_key().public_bytes_raw() for _ in range(2)]
    plane = ControlPlane(tmp_path / "control")
    rules = loop.policy("d")
    rules["budget"]["experiments"] = 3
    plane.create("test", *keys, rules)
    report = loop.run(plane, splits, "d")
    assert report["stopped_because"] == "no experiments are left in the budget"
    assert [e["run"]["status"] for e in report["experiments"]] == ["finished"] * 3
    assert ("registered" in report) == report["test"]["verdict"]["accepted"]
    assert plane.active() is None and plane.audit.verify()


def test_nothing_starts_after_a_stop(splits, tmp_path):
    keys = [Ed25519PrivateKey.generate().public_key().public_bytes_raw() for _ in range(2)]
    plane = ControlPlane(tmp_path / "control")
    plane.create("test", *keys, loop.policy("d"))
    plane.stop()
    report = loop.run(plane, splits, "d")
    assert report["stopped_because"] == "stopped" and not report["experiments"]

"""The control plane, with keys made for each test and thrown away. No real credential is used or needed."""

from __future__ import annotations

import base64
import json
import os
import threading
import time

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from blux_control import runner
from blux_control.authority import LIFETIME_SECONDS, NotAuthorized, enrollment_target, key_id, signed_bytes
from blux_control.files import digest, file_digest, read_json
from blux_control.plane import ControlPlane, Refused

LIMITS = {"cpu_seconds": 5, "wall_seconds": 5, "memory_mb": 512, "file_mb": 1}
WORKER = "import json,sys\nopen(sys.argv[1]+'/model.json','w').write(json.dumps({'weights':[1]}))\n"
SLEEPER = "import time\ntime.sleep(60)\n"


def public(key):
    return key.public_key().public_bytes_raw()


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class Setup:
    def __init__(self, folder, source=WORKER, **policy):
        self.owner, self.recovery, self.clock = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate(), Clock()
        self.worker = folder / "worker.py"
        self.worker.write_text(source)
        self.policy = {
            "tasks": {
                "t": {
                    "worker": file_digest(self.worker),
                    "datasets": ["d1"],
                    "config": {"lr": {"min": 0, "max": 1}, "kind": {"values": ["a", "b"]}},
                }
            },
            "limits": LIMITS,
            "budget": {"experiments": 3, "cpu_seconds": 12, "evaluations": 2},
            "allow_shared_network": True,
            "allow_shared_account": True,
            "worker_account": None,
            **policy,
        }
        self.directory = folder / "control"
        self.plane = ControlPlane(self.directory, self.clock)
        self.plane.create("test-instance", public(self.owner), public(self.recovery), self.policy)

    def sign(self, action, target="", key=None, plane=None):
        key = key or self.owner
        challenge = (plane or self.plane).challenge(key_id(public(key)), action, target)
        return challenge["nonce"], base64.b64encode(key.sign(signed_bytes(challenge))).decode()

    def owner_does(self, action, target="", value=None, key=None):
        self.plane.perform(action, target, *self.sign(action, target, key), value)

    def proposal(self, **changes):
        proposal = {
            "task": "t",
            "hypothesis": "h",
            "config": {"lr": 0.1, "kind": "a"},
            "dataset": "d1",
            "limits": LIMITS,
        }
        return {**proposal, "limits": LIMITS, **changes}

    def model(self, weight=1):
        return self.plane.register({"weights": [weight]}, {"parent": None}, {"accepted": True})


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path)


# --- owner authority


def test_a_signed_action_works_once(setup):
    setup.plane.stop()
    nonce, signature = setup.sign("resume")
    setup.plane.perform("resume", "", nonce, signature)
    assert not setup.plane.stopped()
    setup.plane.stop()
    with pytest.raises(NotAuthorized):
        setup.plane.perform("resume", "", nonce, signature)
    assert setup.plane.stopped()


def test_two_attempts_at_once_give_one_success(setup):
    nonce, signature = setup.sign("resume")
    results = []

    def attempt():
        try:
            setup.plane.authority.authorize(nonce, signature, "resume", "", setup.plane.session)
            results.append(True)
        except NotAuthorized:
            results.append(False)

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1 and len(results) == 8


def test_an_expired_authorization_is_refused(setup):
    signed = setup.sign("resume")
    setup.clock.now += LIFETIME_SECONDS
    with pytest.raises(NotAuthorized, match="expired"):
        setup.plane.perform("resume", "", *signed)


def test_another_action_target_or_session_is_refused(setup):
    first, second = setup.model(1), setup.model(2)
    with pytest.raises(NotAuthorized):
        setup.plane.perform("promote", second, *setup.sign("promote", first))
    with pytest.raises(NotAuthorized):
        setup.plane.perform("rollback", first, *setup.sign("promote", first))
    other_session = ControlPlane(setup.directory, setup.clock)
    with pytest.raises(NotAuthorized):
        other_session.perform("promote", first, *setup.sign("promote", first))
    assert setup.plane.active() is None


def test_an_authorization_for_another_instance_is_refused(setup, tmp_path):
    (tmp_path / "other").mkdir()
    other = Setup(tmp_path / "other")
    challenge = other.plane.challenge(key_id(public(other.owner)), "resume", "")
    signature = base64.b64encode(setup.owner.sign(signed_bytes(challenge))).decode()
    with pytest.raises(NotAuthorized):
        setup.plane.perform("resume", "", challenge["nonce"], signature)


@pytest.mark.parametrize("signature", ["", "x", "AAAA", base64.b64encode(bytes(64)).decode(), "é"])
def test_malformed_and_wrong_signatures_are_refused(setup, signature):
    nonce, _ = setup.sign("resume")
    with pytest.raises(NotAuthorized):
        setup.plane.perform("resume", "", nonce, signature)


def test_knowing_the_code_and_the_key_name_is_not_enough(setup):
    stranger = Ed25519PrivateKey.generate()
    challenge = setup.plane.challenge(key_id(public(setup.owner)), "resume", "")
    with pytest.raises(NotAuthorized):
        setup.plane.perform(
            "resume", "", challenge["nonce"], base64.b64encode(stranger.sign(signed_bytes(challenge))).decode()
        )
    with pytest.raises(NotAuthorized):
        setup.plane.challenge(key_id(public(setup.owner)), "override", "")


def test_rotation_revocation_and_recovery(setup):
    fresh = Ed25519PrivateKey.generate()
    value = {"public": public(fresh), "scopes": ["operate", "promote", "keys"]}
    # The owner's key is lost: the recovery key, kept elsewhere, brings in a new one and shuts out the old one.
    setup.owner_does("enroll", enrollment_target(value["public"], value["scopes"]), value, key=setup.recovery)
    setup.owner_does("revoke", key_id(public(setup.owner)), key=setup.recovery)
    with pytest.raises(NotAuthorized):
        setup.owner_does("resume")
    setup.owner_does("resume", key=fresh)
    # A revoked key does not come back.
    old = {"public": public(setup.owner), "scopes": ["operate"]}
    with pytest.raises(ValueError):
        setup.owner_does("enroll", enrollment_target(old["public"], old["scopes"]), old, key=fresh)


def test_scopes_hold_and_a_signed_enrollment_cannot_be_widened(setup):
    with pytest.raises(NotAuthorized):
        setup.owner_does("resume", key=setup.recovery)
    small = Ed25519PrivateKey.generate()
    target = enrollment_target(public(small), ["operate"])
    with pytest.raises(NotAuthorized):
        setup.owner_does("enroll", target, {"public": public(small), "scopes": ["operate", "keys"]})
    setup.owner_does("enroll", target, {"public": public(small), "scopes": ["operate"]})
    setup.owner_does("resume", key=small)
    with pytest.raises(NotAuthorized):
        setup.owner_does("promote", setup.model(), key=small)


def test_the_last_key_that_manages_keys_stays(setup):
    setup.owner_does("revoke", key_id(public(setup.recovery)))
    with pytest.raises(ValueError):
        setup.owner_does("revoke", key_id(public(setup.owner)))
    setup.owner_does("resume")


# --- the gate


def test_an_experiment_runs_and_is_recorded(setup):
    folder, record = setup.plane.experiment(setup.proposal(), setup.worker, {"train.json": b"[]"})
    assert record["status"] == "finished" and read_json(folder / "model.json") == {"weights": [1]}
    assert [e["result"] for e in setup.plane.audit.entries()] == ["done", "started", "finished"]
    assert setup.plane.audit.verify()


@pytest.mark.parametrize(
    "change",
    [
        {"task": "other"}, {"dataset": "d2"}, {"config": {"lr": 2, "kind": "a"}}, {"config": {"lr": 0.1, "kind": "c"}},
        {"config": {"lr": 0.1}}, {"config": {"lr": True, "kind": "a"}}, {"config": {"lr": float("nan"), "kind": "a"}},
        {"limits": {**LIMITS, "cpu_seconds": 6}}, {"limits": {**LIMITS, "memory_mb": 0}},
        {"limits": {"cpu_seconds": 1}},
        {"budget": {"cpu_seconds": 10**6}}, {"approved": True},
    ],
)  # fmt: skip
def test_a_proposal_cannot_widen_the_policy(setup, change):
    with pytest.raises(Refused):
        setup.plane.experiment(setup.proposal(**change), setup.worker, {})
    assert not list((setup.directory / "work").iterdir())


def test_changed_training_code_is_refused(setup):
    setup.worker.write_text(WORKER + "# changed\n")
    with pytest.raises(Refused, match="reviewed"):
        setup.plane.experiment(setup.proposal(), setup.worker, {})


def test_the_budget_ends(setup):
    for _ in range(3):
        setup.plane.experiment(setup.proposal(limits={**LIMITS, "cpu_seconds": 1}), setup.worker, {})
    with pytest.raises(Refused, match="no experiments"):
        setup.plane.experiment(setup.proposal(limits={**LIMITS, "cpu_seconds": 1}), setup.worker, {})
    setup.plane.count_evaluation()
    setup.plane.count_evaluation()
    with pytest.raises(Refused):
        setup.plane.count_evaluation()


def test_only_the_owner_changes_the_policy(setup):
    wider = {**setup.policy, "budget": {"experiments": 100, "cpu_seconds": 100, "evaluations": 9}}
    with pytest.raises(NotAuthorized):
        setup.owner_does("policy", digest(setup.policy), wider)
    assert setup.plane.policy() == setup.policy
    setup.owner_does("policy", digest(wider), wider)
    assert setup.plane.policy() == wider


def test_a_system_without_isolation_is_refused_unless_the_policy_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "network_isolation", lambda: [])
    strict = Setup(tmp_path, allow_shared_network=False)
    with pytest.raises(Refused, match="network"):
        strict.plane.experiment(strict.proposal(), strict.worker, {})
    (tmp_path / "b").mkdir()
    strict = Setup(tmp_path / "b", allow_shared_account=False)
    with pytest.raises(Refused, match="account"):
        strict.plane.experiment(strict.proposal(), strict.worker, {})


def test_isolation_is_only_claimed_when_the_namespace_differs(monkeypatch):
    """PRoot's unshare succeeds and changes nothing."""
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/usr/bin/env")
    monkeypatch.setattr(
        runner.subprocess, "run",
        lambda *a, **k: runner.subprocess.CompletedProcess(a, 0, stdout=os.readlink("/proc/self/ns/net") + "\n"),
    )  # fmt: skip
    assert runner.network_isolation() == []


# --- limits and stopping


def test_a_worker_sees_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "synthetic-value")
    setup = Setup(tmp_path, "import json,os,sys\njson.dump(sorted(os.environ),open(sys.argv[1]+'/env.json','w'))\n")
    folder, _ = setup.plane.experiment(setup.proposal(), setup.worker, {})
    assert "SOME_API_KEY" not in read_json(folder / "env.json")


@pytest.mark.parametrize(
    "source,expected",
    [("x=bytearray(900<<20)\n", "failed"), ("open('big','wb').write(bytes(3<<20))\n", "failed"),
     ("while True: pass\n", "failed"), (SLEEPER, "timeout")],
)  # fmt: skip
def test_limits_hold(tmp_path, source, expected):
    setup = Setup(tmp_path, source)
    limits = {**LIMITS, "cpu_seconds": 1, "wall_seconds": 3}
    assert setup.plane.experiment(setup.proposal(limits=limits), setup.worker, {})[1]["status"] == expected


def running(setup):
    result = []
    thread = threading.Thread(
        target=lambda: result.append(setup.plane.experiment(setup.proposal(), setup.worker, {})[1])
    )
    thread.start()
    deadline = time.monotonic() + 5
    while not list((setup.directory / "running").glob("*.json")) and time.monotonic() < deadline:
        time.sleep(0.02)
    return thread, result


def test_stop_ends_running_work_and_only_the_owner_resumes(tmp_path):
    setup = Setup(tmp_path, SLEEPER)
    thread, result = running(setup)
    # Another process of the administrator, without the scheduler's help and without a key.
    assert ControlPlane(setup.directory).stop() == 1
    thread.join(5)
    assert result[0]["status"] == "stopped" and result[0]["seconds"] < 5
    with pytest.raises(Refused, match="stopped"):
        setup.plane.experiment(setup.proposal(), setup.worker, {})
    setup.owner_does("resume")
    assert not setup.plane.stopped()


def test_stop_works_with_damaged_state_and_everything_stays_closed(tmp_path):
    setup = Setup(tmp_path, SLEEPER)
    name = setup.model()
    thread, result = running(setup)
    for file in ("state.json", "audit.jsonl", "keys.json", "policy.json"):
        (setup.directory / file).write_text("{damaged")
    assert ControlPlane(setup.directory).stop() == 1
    thread.join(5)
    assert result[0]["status"] == "stopped"
    assert setup.plane.stopped() and setup.plane.frozen()
    assert list(setup.directory.glob("audit.jsonl.damaged-*")), "the damaged log is kept"
    with pytest.raises(ValueError):
        setup.owner_does("promote", name)


def test_resuming_after_damage_leaves_no_budget_and_no_promotions(setup):
    name = setup.model()
    (setup.directory / "state.json").write_text("[]")
    assert setup.plane.stopped()
    setup.owner_does("resume")
    with pytest.raises(Refused, match="computing time"):
        setup.plane.experiment(setup.proposal(), setup.worker, {})
    with pytest.raises(Refused, match="frozen"):
        setup.owner_does("promote", name)
    setup.owner_does("unfreeze")
    setup.owner_does("promote", name)


def test_a_reused_process_number_is_not_killed(setup):
    (setup.directory / "running" / "old.json").write_text(json.dumps({"pid": os.getpid(), "started": "1"}))
    assert setup.plane.stop() == 0


# --- models


def test_promotion_rollback_and_quarantine(setup):
    first, second = setup.model(1), setup.model(2)
    with pytest.raises(Refused):
        setup.owner_does("rollback", first)
    setup.owner_does("promote", first)
    setup.owner_does("promote", second)
    setup.owner_does("rollback", first)
    assert setup.plane.active() == first
    setup.plane.quarantine(first)
    assert setup.plane.active() is None
    with pytest.raises(Refused, match="quarantine"):
        setup.owner_does("promote", first)
    setup.owner_does("unquarantine", first)
    setup.owner_does("promote", first)
    setup.plane.freeze()
    with pytest.raises(Refused, match="frozen"):
        setup.owner_does("promote", second)


def test_changed_models_and_records_are_refused(setup):
    name = setup.model()
    (setup.directory / "models" / name / "model.json").write_text('{"weights":[9]}')
    with pytest.raises(Refused, match="record"):
        setup.plane.load(name)
    for bad in ("../models", "", "0" * 16):
        with pytest.raises(Refused):
            setup.plane.load(bad)
    with pytest.raises(Refused):
        setup.plane.register({}, {}, {"accepted": False})


def test_checkpoints_are_plain_data(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text("{}")
    (tmp_path / "link.json").symlink_to(secret)
    os.mkfifo(tmp_path / "pipe.json")
    (tmp_path / "nan.json").write_text('{"w": NaN}')
    for name in ("link.json", "pipe.json", "nan.json"):
        with pytest.raises((OSError, ValueError)):
            read_json(tmp_path / name)
    (tmp_path / "large.json").write_text("[" + "1," * 100 + "1]")
    with pytest.raises(ValueError):
        read_json(tmp_path / "large.json", limit=50)


# --- the record


def test_changes_in_the_record_show(setup):
    setup.plane.stop()
    setup.owner_does("resume")
    path = setup.directory / "audit.jsonl"
    lines = path.read_text().splitlines()
    assert setup.plane.audit.verify()
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n")
    assert not setup.plane.audit.verify()
    path.write_text("\n".join([lines[0], lines[1].replace("stop", "stap"), *lines[2:]]) + "\n")
    assert not setup.plane.audit.verify()


def test_nothing_secret_is_written(setup):
    nonce, signature = setup.sign("resume")
    setup.plane.perform("resume", "", nonce, signature)
    with pytest.raises(NotAuthorized):
        setup.plane.perform("resume", "", nonce, signature)
    private = base64.b64encode(setup.owner.private_bytes_raw()).decode()
    for path in setup.directory.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert private not in text and signature not in text and nonce not in text, path.name
    assert setup.directory.stat().st_mode & 0o077 == 0

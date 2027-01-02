"""The gate between a proposed experiment and the machine, and between a trained candidate and its use.

Stopping is easy and starting again is not: `stop` works on the machine itself without a signature, without the
scheduler and with damaged state; resuming, promoting, rolling back and changing the policy need the owner's signature.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import shutil
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from blux_control import runner
from blux_control.audit import AuditLog
from blux_control.authority import Authority, Grant, NotAuthorized
from blux_control.files import digest, file_digest, locked, read_json, write_json

LIMITS = ("cpu_seconds", "wall_seconds", "memory_mb", "file_mb")
_ID = re.compile(r"[0-9a-f]{16}")
# Names the control plane writes into the folder of an experiment itself.
_RESERVED = {"worker.py", "config.json", "model.json", "worker.log"}
_LINEAGE = ("task", "dataset", "config", "worker", "inputs")
_FRESH: dict[str, Any] = {"paused": False, "frozen": False, "cpu_seconds_used": 0.0, "experiments": 0, "evaluations": 0}


class Refused(Exception):
    """The policy, the budget or a stop does not allow it."""


class ControlPlane:
    def __init__(self, directory: Path, clock: Callable[[], float] = time.time) -> None:
        self.directory = directory
        self.authority = Authority(directory, clock)
        self.audit = AuditLog(directory / "audit.jsonl")
        self.session = secrets.token_hex(16)

    # --- setting up

    def create(self, instance: str, owner: bytes, recovery: bytes, policy: dict[str, Any]) -> None:
        check_policy(policy)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        self.authority.create(instance, owner, recovery)
        for name in ("running", "models", "work", "datasets"):
            (self.directory / name).mkdir(mode=0o700)
        if policy["worker_account"] is not None:
            # The worker may pass through to its own folder; every file here stays closed to it.
            os.chmod(self.directory, 0o711)  # noqa: S103
            os.chmod(self.directory / "work", 0o711)  # noqa: S103
        write_json(self.directory / "policy.json", policy)
        write_json(self.directory / "state.json", _FRESH)
        self.audit.add("create", "done", "local administrator", instance, policy=digest(policy))

    # --- stopping: always possible for whoever administers the machine

    @property
    def _stop_mark(self) -> Path:
        return self.directory / "STOP"

    def stop(self) -> int:
        """Nothing new starts and every running worker ends. Returns how many were running."""
        self._stop_mark.touch(mode=0o600)
        killed = runner.kill_all(self.directory / "running")
        self.audit.add("stop", "done", "local administrator", killed=killed)
        return killed

    def freeze(self) -> None:
        (self.directory / "FREEZE").touch(mode=0o600)
        self.audit.add("freeze", "done", "local administrator")

    def quarantine(self, model: str) -> None:
        folder = self._model(model)
        (folder / "QUARANTINE").touch(mode=0o600)
        if self.active() == model:
            (self.directory / "active.json").unlink()
        self.audit.add("quarantine", "done", "local administrator", model)

    def stopped(self) -> bool:
        """Also when the state cannot be read: a damaged control plane allows nothing."""
        try:
            return self._stop_mark.exists() or bool(self._state()["paused"])
        except (OSError, ValueError, KeyError):
            return True

    def frozen(self) -> bool:
        try:
            return (self.directory / "FREEZE").exists() or bool(self._state()["frozen"])
        except (OSError, ValueError, KeyError):
            return True

    # --- what needs the owner

    def challenge(self, key: str, action: str, target: str = "") -> dict[str, Any]:
        return self.authority.challenge(key, action, target, self.session)

    def perform(self, action: str, target: str, nonce: str, signature: str, value: Any = None) -> None:
        """One signed action. [value] carries a new policy or key, whose digest is what was signed as the target."""
        try:
            grant = self.authority.authorize(nonce, signature, action, target, self.session)
        except NotAuthorized as error:
            self.audit.add(action, "refused", "unauthenticated", target[:128], reason=str(error))
            raise
        try:
            self._perform(grant, value)
        except Exception as error:
            self.audit.add(action, "failed", grant.key_id, target, reason=type(error).__name__)
            raise
        self.audit.add(action, "done", grant.key_id, target)

    def _perform(self, grant: Grant, value: Any) -> None:
        match grant.action:
            case "resume":
                self._resume()
            case "unfreeze":
                self._save(frozen=False)
                (self.directory / "FREEZE").unlink(missing_ok=True)
            case "policy":
                check_policy(value)
                if digest(value) != grant.target:
                    raise NotAuthorized("this is not the policy that was signed")
                write_json(self.directory / "policy.json", value)
            case "unquarantine":
                self._verified(grant.target)
                (self._model(grant.target) / "QUARANTINE").unlink(missing_ok=True)
            case "promote" | "rollback":
                self._promote(grant)
            case "enroll":
                self.authority.enroll(grant, value["public"], value["scopes"])
            case "revoke":
                self.authority.revoke(grant, grant.target)
            case _:
                raise NotAuthorized("unknown action")

    def _resume(self) -> None:
        try:
            self._save(paused=False)
        except (OSError, ValueError, KeyError):
            # The counts are lost with the state, so the budget counts as spent and promotions stay frozen.
            used = float(self.policy()["budget"]["cpu_seconds"])
            write_json(self.directory / "state.json", {**_FRESH, "frozen": True, "cpu_seconds_used": used})
        for left in (self.directory / "running").glob("*.json"):
            left.unlink()
        self._stop_mark.unlink(missing_ok=True)

    # --- experiments

    def policy(self) -> dict[str, Any]:
        value = read_json(self.directory / "policy.json")
        check_policy(value)
        return dict(value)

    def approve(self, proposal: dict[str, Any], worker: Path) -> dict[str, int]:
        """The limits the experiment gets, or `Refused`. Nothing in a proposal can widen the policy."""
        if self.stopped():
            raise Refused("stopped")
        policy, state = self.policy(), self._state()
        if set(proposal) != {"task", "hypothesis", "config", "dataset", "limits"}:
            raise Refused("the proposal does not have exactly the fields it needs")
        task = policy["tasks"].get(proposal["task"])
        if task is None:
            raise Refused("the task is not allowed")
        if file_digest(worker) != task["worker"]:
            raise Refused("the training code is not the reviewed one")
        if proposal["dataset"] not in task["datasets"]:
            raise Refused("the dataset is not authorized")
        _check_config(proposal["config"], task["config"])
        limits = proposal["limits"]
        if not _positive(limits, LIMITS):
            raise Refused("the limits are incomplete")
        for name in LIMITS:
            if limits[name] > policy["limits"][name]:
                raise Refused(f"{name} is outside the policy")
        if state["experiments"] >= policy["budget"]["experiments"]:
            raise Refused("no experiments are left in the budget")
        if state["cpu_seconds_used"] + limits["cpu_seconds"] > policy["budget"]["cpu_seconds"]:
            raise Refused("not enough computing time is left in the budget")
        return dict(limits)

    def experiment(
        self, proposal: dict[str, Any], worker: Path, inputs: dict[str, bytes]
    ) -> tuple[Path, dict[str, Any]]:
        """Approves, runs and records one training job. The answer is its folder, whose content is not trusted yet."""
        try:
            names = [Path(file).name for file in inputs]
            if set(names) & _RESERVED or sorted(names) != sorted(set(inputs)):
                raise Refused("an input has a name that is not allowed")
            limits = self.approve(proposal, worker)
            isolation = runner.network_isolation()
            if not isolation and not self.policy()["allow_shared_network"]:
                raise Refused("this system cannot take the network away from a worker")
            account = self.policy()["worker_account"]
            if account is None and not self.policy()["allow_shared_account"]:
                raise Refused("a worker needs an account of its own")
        except Refused as error:
            self.audit.add("experiment", "refused", "scheduler", str(proposal.get("task"))[:64], reason=str(error))
            raise
        name = secrets.token_hex(8)
        folder = self.directory / "work" / name
        folder.mkdir(mode=0o700)
        copy = folder / "worker.py"
        # The copy is what runs, so the copy is what is checked: the original could change after the first check.
        copy.write_bytes(worker.read_bytes())
        for file, data in inputs.items():
            (folder / Path(file).name).write_bytes(data)
        write_json(folder / "config.json", proposal["config"])
        if account is not None:
            for path in (folder, *folder.iterdir()):
                os.chown(path, account, account)
        try:
            # Checked again and counted in one step, so that two schedulers cannot both take the last of the budget.
            # Counted before it runs, so that a crash cannot be used to train for free.
            with self._changing() as state:
                self.approve(proposal, copy)
                state["experiments"] += 1
                state["cpu_seconds_used"] += limits["cpu_seconds"]
        except Refused as error:
            shutil.rmtree(folder)
            self.audit.add("experiment", "refused", "scheduler", str(proposal["task"])[:64], reason=str(error))
            raise
        facts = {k: proposal[k] for k in ("task", "dataset", "config", "hypothesis")}
        given = {n: hashlib.sha256(data).hexdigest() for n, data in zip(names, inputs.values(), strict=True)}
        self.audit.add(
            "experiment", "started", "scheduler", name, **facts, limits=limits, worker=file_digest(copy), inputs=given
        )
        outcome = runner.run(
            copy, folder, limits, self.directory / "running" / f"{name}.json", self.stopped, isolation, account
        )
        # Damaged meanwhile: everything counts as stopped until the owner resumes.
        with contextlib.suppress(OSError, ValueError, KeyError), self._changing() as state:
            state["cpu_seconds_used"] -= max(0.0, limits["cpu_seconds"] - outcome.cpu_seconds)
        record = {k: round(v, 3) if isinstance(v, float) else v for k, v in asdict(outcome).items()}
        facts = {k: v for k, v in record.items() if k != "status"}
        # What the worker left is fixed here: `register` takes nothing that was changed afterwards.
        facts["model"] = _digest_or_none(folder / "model.json") if outcome.status == "finished" else None
        self.audit.add("experiment", outcome.status, "scheduler", name, **facts)
        return folder, record

    def count_evaluation(self) -> None:
        """Each look at the held-out data makes it worth a little less, so looks are rationed."""
        with self._changing() as state:
            if self.stopped():
                raise Refused("stopped")
            if state["evaluations"] >= self.policy()["budget"]["evaluations"]:
                raise Refused("the held-out data was used as often as the policy allows")
            state["evaluations"] += 1
        self.audit.add("evaluation", "counted", "evaluator")

    # --- models

    def register(self, model: Any, run: str, verdict: dict[str, Any]) -> str:
        """Keeps a candidate that passed. Registered is not promoted.

        Where it comes from is read from the record of [run], not claimed by the caller."""
        if verdict.get("accepted") is not True:
            raise Refused("the candidate did not pass its evaluation")
        if self.stopped():
            raise Refused("stopped")
        if not self.audit.verify():
            raise Refused("the record of experiments is damaged")
        found = {
            e["result"]: e["details"] for e in self.audit.entries() if (e["action"], e["target"]) == ("experiment", run)
        }
        if "finished" not in found or found["finished"]["model"] != digest(model):
            raise Refused("the candidate is not what this experiment produced")
        started = found["started"]
        lineage = {"parent": self.active(), "run": run, **{k: started[k] for k in _LINEAGE}}
        manifest = {"model": digest(model), "lineage": lineage, "verdict": verdict, "registered": int(time.time())}
        name = digest(manifest)[:16]
        folder = self.directory / "models" / name
        folder.mkdir(mode=0o700)
        write_json(folder / "model.json", model)
        write_json(folder / "manifest.json", manifest)
        self.audit.add("register", "done", "evaluator", name, model=manifest["model"])
        return name

    def active(self) -> str | None:
        try:
            name = read_json(self.directory / "active.json")["model"]
        except FileNotFoundError:
            return None
        return str(name)

    def load(self, name: str) -> Any:
        """The model itself, after its digests were checked."""
        if (self._model(name) / "QUARANTINE").exists():
            raise Refused("the model is in quarantine")
        return self._verified(name)

    def _promote(self, grant: Grant) -> None:
        if self.frozen():
            raise Refused("promotions are frozen")
        self.load(grant.target)
        history = self._history()
        if grant.action == "rollback" and grant.target not in history:
            raise Refused("only a model that was in use before can be rolled back to")
        write_json(self.directory / "history.json", [*history, grant.target])
        write_json(self.directory / "active.json", {"model": grant.target})

    def _history(self) -> list[str]:
        path = self.directory / "history.json"
        return list(read_json(path)) if path.exists() else []

    def _verified(self, name: str) -> Any:
        folder = self._model(name)
        manifest, model = read_json(folder / "manifest.json"), read_json(folder / "model.json")
        if digest(manifest)[:16] != name or digest(model) != manifest["model"]:
            raise Refused("the model does not match its record")
        return model

    def _model(self, name: str) -> Path:
        folder = self.directory / "models" / name
        if not _ID.fullmatch(name) or not folder.is_dir():
            raise Refused("unknown model")
        return folder

    def _state(self) -> dict[str, Any]:
        value = read_json(self.directory / "state.json")
        if not isinstance(value, dict) or set(value) != set(_FRESH):
            raise ValueError("the state is damaged")
        return value

    def _save(self, **changes: Any) -> None:
        with self._changing() as state:
            state.update(changes)

    @contextlib.contextmanager
    def _changing(self) -> Iterator[dict[str, Any]]:
        """Read, change and write as one step, also between processes. An exception inside changes nothing."""
        with locked(self.directory, "state.lock"):
            state = self._state()
            yield state
            write_json(self.directory / "state.json", state)


def _digest_or_none(path: Path) -> str | None:
    try:
        return digest(read_json(path))
    except (OSError, ValueError, RecursionError):
        return None


def check_policy(policy: Any) -> None:
    ok = (
        isinstance(policy, dict)
        and set(policy)
        == {"tasks", "limits", "budget", "allow_shared_network", "allow_shared_account", "worker_account"}
        and isinstance(policy["allow_shared_network"], bool)
        and isinstance(policy["allow_shared_account"], bool)
        and (
            policy["worker_account"] is None or (type(policy["worker_account"]) is int and policy["worker_account"] > 0)
        )
        and _positive(policy["limits"], LIMITS)
        and _positive(policy["budget"], ("experiments", "cpu_seconds", "evaluations"))
        and isinstance(policy["tasks"], dict)
        and all(isinstance(t, dict) and set(t) == {"worker", "datasets", "config"} for t in policy["tasks"].values())
    )
    if not ok:
        raise ValueError("the policy is not complete")


def _positive(value: Any, names: tuple[str, ...]) -> bool:
    return (
        isinstance(value, dict) and set(value) == set(names) and all(type(v) is int and v > 0 for v in value.values())
    )


def _check_config(config: Any, allowed: dict[str, Any]) -> None:
    """[allowed] gives each setting a list of values or a lowest and highest number."""
    if not isinstance(config, dict) or set(config) != set(allowed):
        raise Refused("the settings are not the ones of this task")
    for name, rule in allowed.items():
        value = config[name]
        if "values" in rule:
            fits = any(type(value) is type(v) and value == v for v in rule["values"])
        else:
            fits = type(value) in (int, float) and rule["min"] <= value <= rule["max"]
        if not fits:
            raise Refused(f"{name} is outside what the policy allows")

"""Owner authority: Ed25519 signatures over fresh challenges. The control plane holds public keys only.

The owner's private key never comes here. A challenge names the exact action, target, instance and session, runs out,
and is used up by the first attempt. Knowing this code, or the name of an action, authorizes nothing.
"""

from __future__ import annotations

import base64
import binascii
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from blux_control.files import canonical, digest, locked, read_json, write_json

DOMAIN = b"blux-owner-authorization/1\n"
LIFETIME_SECONDS = 120
MAX_PENDING = 32
# What each scope may do. Stopping work needs no signature on the machine itself, so it is no scope.
SCOPES: dict[str, frozenset[str]] = {
    "operate": frozenset({"resume", "unfreeze", "unquarantine", "policy"}),
    "promote": frozenset({"promote", "rollback"}),
    "keys": frozenset({"enroll", "revoke"}),
}


class NotAuthorized(Exception):
    """The request did not prove the owner's authority. Different from a control plane that is broken."""


@dataclass(frozen=True)
class Grant:
    """Proof that one action on one target was authorized just now. Made only by `Authority.authorize`."""

    action: str
    target: str
    key_id: str


def key_id(public_key: bytes) -> str:
    return digest(base64.b64encode(public_key).decode())[:16]


def signed_bytes(challenge: dict[str, Any]) -> bytes:
    """What the owner's authenticator signs."""
    return DOMAIN + canonical(challenge)


class Authority:
    def __init__(self, directory: Path, clock: Callable[[], float] = time.time) -> None:
        self.directory = directory
        self.keys_path = directory / "keys.json"
        self.pending_path = directory / "challenges.json"
        self.clock = clock

    def create(self, instance: str, owner: bytes, recovery: bytes) -> None:
        """Only for a new instance: afterwards every key is added by a key that is already there."""
        if self.keys_path.exists():
            raise FileExistsError("this control plane already has an owner")
        if owner == recovery:
            raise ValueError("the recovery key must be a different key, kept elsewhere")
        keys = {
            key_id(owner): _entry(owner, sorted(SCOPES)),
            key_id(recovery): _entry(recovery, ["keys"]),
        }
        write_json(self.keys_path, {"instance": instance, "keys": keys})

    def keyring(self) -> dict[str, Any]:
        value = read_json(self.keys_path)
        if not isinstance(value, dict) or not isinstance(value.get("keys"), dict) or not value.get("instance"):
            raise ValueError("the keyring is damaged")
        return value

    def challenge(self, key: str, action: str, target: str, session: str) -> dict[str, Any]:
        if not any(action in actions for actions in SCOPES.values()):
            raise NotAuthorized("unknown action")
        now = int(self.clock())
        value = {
            "instance": self.keyring()["instance"],
            "session": session,
            "key": key,
            "action": action,
            "target": target,
            "nonce": secrets.token_hex(32),
            "issued": now,
            "expires": now + LIFETIME_SECONDS,
        }
        with locked(self.directory):
            pending = [c for c in self._pending() if c["expires"] > now][-(MAX_PENDING - 1) :]
            write_json(self.pending_path, [*pending, value])
        return value

    def authorize(self, nonce: str, signature: str, action: str, target: str, session: str) -> Grant:
        """[action], [target] and [session] are what is about to happen, not what the request claims."""
        # Used up before anything is checked: a second attempt, also one at the same moment, needs a new challenge.
        with locked(self.directory):
            pending = self._pending()
            challenge = next((c for c in pending if secrets.compare_digest(c["nonce"].encode(), nonce.encode())), None)
            if challenge is None:
                raise NotAuthorized("no such challenge, or it was used already")
            write_json(self.pending_path, [c for c in pending if c is not challenge])
        if self.clock() >= challenge["expires"]:
            raise NotAuthorized("the challenge has expired")
        if (challenge["action"], challenge["target"], challenge["session"]) != (action, target, session):
            raise NotAuthorized("the challenge is for something else")
        keyring = self.keyring()
        entry = keyring["keys"].get(challenge["key"])
        if entry is None or entry["revoked"] or challenge["instance"] != keyring["instance"]:
            raise NotAuthorized("the key is unknown or revoked")
        if not any(action in SCOPES[scope] for scope in entry["scopes"]):
            raise NotAuthorized("the key may not do this")
        try:
            public = Ed25519PublicKey.from_public_bytes(base64.b64decode(entry["public"], validate=True))
            public.verify(base64.b64decode(signature, validate=True), signed_bytes(challenge))
        except (InvalidSignature, binascii.Error, ValueError) as error:
            raise NotAuthorized("the signature is not valid") from error
        return Grant(action, target, challenge["key"])

    def enroll(self, grant: Grant, public_key: bytes, scopes: list[str]) -> str:
        _require(grant, "enroll", enrollment_target(public_key, scopes))
        keyring = self.keyring()
        name = key_id(public_key)
        if name in keyring["keys"]:
            raise ValueError("this key is known already; a revoked key never comes back")
        keyring["keys"][name] = _entry(public_key, scopes)
        write_json(self.keys_path, keyring)
        return name

    def revoke(self, grant: Grant, name: str) -> None:
        _require(grant, "revoke", name)
        keyring = self.keyring()
        if name not in keyring["keys"]:
            raise ValueError("unknown key")
        keyring["keys"][name]["revoked"] = True
        if not any("keys" in k["scopes"] and not k["revoked"] for k in keyring["keys"].values()):
            raise ValueError("this is the last key that can manage keys; enroll another one first")
        write_json(self.keys_path, keyring)

    def _pending(self) -> list[dict[str, Any]]:
        try:
            value = read_json(self.pending_path)
        except (OSError, ValueError):
            # Losing open challenges costs the owner a new one, nothing else.
            return []
        return value if isinstance(value, list) else []


def enrollment_target(public_key: bytes, scopes: list[str]) -> str:
    """The scopes are part of what is signed, so a signed enrollment cannot be widened."""
    return f"{key_id(public_key)}:{','.join(sorted(scopes))}"


def _entry(public_key: bytes, scopes: list[str]) -> dict[str, Any]:
    if len(public_key) != 32 or not scopes or not set(scopes) <= set(SCOPES):
        raise ValueError("an Ed25519 public key and known scopes are needed")
    return {"public": base64.b64encode(public_key).decode(), "scopes": sorted(set(scopes)), "revoked": False}


def _require(grant: Grant, action: str, target: str) -> None:
    if (grant.action, grant.target) != (action, target):
        raise NotAuthorized("the authorization is for something else")

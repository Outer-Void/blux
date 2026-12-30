# blux-control

Stands between a model that proposes experiments and the machine that runs them. Decisions and limits:
[ADR-0017](../docs/adr/0017-control-plane.md). First user: [training/run_doctor](../training/run_doctor/README.md).

```python
plane = ControlPlane(Path("/srv/blux-control"))
plane.create("lab-1", owner_public, recovery_public, policy)  # once
plane.stop()  # always possible on this machine
challenge = plane.challenge(key_id(owner_public), "resume")  # the owner's authenticator signs signed_bytes(challenge)
plane.perform("resume", "", challenge["nonce"], signature)
```

Tests make keys and throw them away: `python -m pytest tests/control`.

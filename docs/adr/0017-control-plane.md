# ADR-0017: Control plane for model development

Status: accepted (2026-12-30, owner directive)

## Context

BLUX is to propose, train and evaluate its own models. Something that is not the model has to decide what may run,
how much it may use, what gets promoted, and has to be able to stop it.

## Decision

`control/` is a distribution of its own (`blux-control`). The BLUX runtime does not import it and it does not import BLUX.

| Question | Answer |
|---|---|
| Who may stop work | Whoever administers the machine, without a key: `stop`, `freeze`, `quarantine`. No scheduler, network or intact state is needed. There is no remote way in |
| Who may start again, promote, roll back, change the policy or keys | Only the owner, by an Ed25519 signature |
| What is signed | A challenge naming action, target, instance and session, with a random number and 120 seconds to live. The first attempt uses it up |
| What the control plane holds | Public keys. A private key never comes near it, the model or a worker |
| Lost or stolen key | A second key, enrolled at the start and kept elsewhere, can only add and revoke keys. A revoked key never comes back |
| What a proposal may ask for | Only tasks, datasets, settings and limits named in the policy. The training code must have the reviewed digest |
| How a worker runs | Separate process, no inherited environment, limits on processor, time, memory and files, own process group |
| What a checkpoint is | JSON of bounded size, checked for shape and finite numbers. Nothing is unpickled |
| What is recorded | Action, result, principal, target, time, in a chain of digests. Never a signature, challenge or key |

Damaged state counts as stopped. When the owner resumes after damage, the budget counts as spent and promotions stay frozen.

Security rests on the private key and on the separation of accounts, not on this code being unknown. No command, phrase or
hidden switch gives access.

## Limits, stated plainly

- **Separate account.** Only a control plane started as root can run a worker under another account (`worker_account`). Without
  one, a hostile worker could write to the control plane's files. The policy must say `allow_shared_account` for that; then only
  reviewed training code keeps the control plane safe. The separate account is implemented and **not tested**: this machine has no root.
- **Network.** `unshare` takes the network away where the kernel allows it. Under PRoot it reports success and changes nothing, so the
  result is checked, not the exit code. Otherwise the policy must say `allow_shared_network`. The evidence records both facts.
- **The record** shows changes inside it. Whoever may write the file can rebuild it whole, so its head should be noted elsewhere.
- **One scheduler** per control plane. Challenges are locked between processes, budgets are not.
- A compromised machine is not repaired by any of this: rotate the keys and rebuild it.

## Owner's steps, none of them done here

1. Make two Ed25519 keys on hardware or an offline machine; copy only the 32 public bytes of each to the control plane.
2. On a server, start the control plane as its own service with a `worker_account` and both `allow_shared_*` set to false.
3. On a test instance: sign a resume, revoke a key, recover with the second key, stop during a job, roll back.

# Changelog

Versioning: the contract version (`MAJOR.MINOR`, see ADR-0005) and package versions (semver) move independently.

## Unreleased: overhaul 2026-12
- **A control plane for model development (ADR-0017).** `control/` (`blux-control`, its own distribution) approves experiments
  against a policy and budget, runs them apart, stops them without a key, and lets only the owner's Ed25519 signature
  resume, promote, roll back or change policy and keys. 55 tests with disposable keys.
- **Control plane, gaps closed.** Experiments, computing time and looks at held-out data are counted under a lock, so two
  schedulers cannot both take the last of a budget; the audit chain no longer forks between writers; an input named
  `worker.py` can no longer replace the reviewed training code after its check; `register` takes only the exact model an
  experiment produced and reads its origin from the record instead of from the caller; nothing registers while stopped.
- **Training policy, protocol** (`training/training_policy`). A learned policy that proposes one bounded change to a training
  run. Data, splits, opponents and pass marks were fixed in a commit before any data was built.
- **Training policy, result: not accepted.** It passed the test, but on the holdout it did not beat an engineer's fitted rules
  (gain 0.474 against 0.480). Nothing is registered or promoted.
- **First governed training loop: Run Doctor** (`training/run_doctor`). A small model names faults in training curves; 0.930
  macro F1 on 500 unseen runs against 0.832 for fitted rules. Registered, not promoted.
- **F148: VoidForge socket failures are structured.** A local socket that cannot be created (SELinux, seccomp:
  `PermissionError`), a reset or broken connection, and a reply that is not a protocol response used to reach the
  runtime as unstructured exceptions, reported as a generic failure without a reason. `device.*` calls now fail
  with `reason: voidforge_unavailable` and `details.cause` (`permission_denied`, `socket_unavailable`,
  `not_reachable`, `connection_error`, `no_response`, `timeout`, `too_large`), or with
  `reason: voidforge_invalid_response`, whose message says the outcome is unknown. Tests: `test_f148_*` in
  `tests/devices/test_voidforge.py` (9 cases fail on b56d06c).
- **The Termux package bundled an older BluxGPT than the integration tests ran.** `packaging/termux/vendor.lock.json`
  and the CI checkout used for the package pinned BluxGPT `4609cd9` while the integration pin was `0175196`, so
  a built package lacked the F118 inline-reasoning filter. Both now use the integration pin, and
  `tools/integration_targets.py check` fails when they differ (`test_the_termux_package_bundles_the_pinned_bluxgpt`).
- **Integration pins:** dat `24a7290` → `eff11ee` (F139 manifest rule, F140 verify-only release workflow) and
  blux-gpt `0175196` → `11b83a4` (F118 inline reasoning filter, F141 private key file). Rerun with every
  `BLUX_REQUIRE_*` set and recorded in Outer-Void/docs `ecosystem/integration-matrix`.

## Unreleased: OV-62
Found by the OV-62 adversarial and fault-injection drills.
- **F95 (owner decision 2026-11-09): every `shell.exec` command needs the person's approval.** With no
  approvals, a drill wrote and deleted outside the workspace (`echo x > ../f`, absolute paths, shell variables,
  an obfuscated `rm -r`). A command now runs only with a one-time approval of that exact command or with YOLO;
  session approvals no longer cover shell commands, and an outside `cwd` is refused first. `blux agent` and the
  scheduler grant no approvals, so they cannot run shell commands unattended. `fs.read`/`fs.write` are
  unchanged. Test: `test_ov62_no_shell_command_runs_without_the_persons_approval`.
- **Receipt store faults.** blux-system now reports a full disk as `STORE_IO_ERROR` (F135); BLUX treats it as
  retryable, so the receipt is spooled. The F114 preflight no longer blocks on a torn tail alone, which the next
  write repairs.

## Unreleased: OV-61
Versioned cross-repository integration. Tests fail on 60ddc76 (`tests/runtime/test_receipt_preflight.py`,
`tests/packaging/test_integration_targets.py`).
- **F114 (owner decision 2026-11-09): external and destructive capabilities check the receipt store first.**
  Before such a capability acts, `BluxSystemSink.preflight()` runs `blux-system verify`; a damaged store or a
  refusal-class error stops it with `EXECUTION_FAILED` (`details.reason = receipt_store_preflight`), so nothing
  irreversible happens without a storable receipt. An unavailable store still lets it run (the receipt is
  spooled). `read` and `write` capabilities are not checked.
- **One pin set for the integration targets.** `integrations/targets.lock.json` replaces the commits CI had
  hard-coded since Stages 02-09 (behind the OV-51/52 fixes; BluxGPT was installed at one commit and checked out at
  another). `tools/integration_targets.py` installs, checks out and requires exactly those commits.

## Unreleased: OV-53
Found by the OV-53 review of the native-model research controls. Each fix has a test that fails on cfd7470
(`tests/training/test_ov53_gates.py`). `blux_training` pipeline version 1.1.0.
- **Fix: reasoning-model output passed the hidden-reasoning gate.** `<think>` blocks (the format of Qwen3, the
  shortlisted base, and DeepSeek-R1), harmony analysis channels and fields such as `reasoning`,
  `reasoning_details`, `thought_process` and `thinking_blocks` were accepted as training data. They are now
  rejected; BLUX's explicit structures (`reasoning_structure`, CogA's `reflection`) are kept.
- **Fix: common personal data passed unredacted.** Look-alike e-mail domains (`notexample.com`), phone numbers
  without a country code or in international groups, IPv6, `/root` and Windows home paths, card numbers and US
  SSNs. Python slices, times, MAC addresses, hashes and ids are not redacted (tested).
- **Fix: reworded siblings of protected items could enter training.** In one build, or in the next version built
  with the previous split lock, a lightly reworded copy of a holdout item was assigned to train. Such records are
  now rejected as contamination; the previous dataset's protected splits are protected automatically.
- **F94:** `training/dataset-program` is formatted and lint-clean (no behaviour change: the preflight's syntax
  tree is unchanged), so `make lint` passes for the whole repository.

## Unreleased: OV-52
Found by the OV-52 review of receipt durability (deep-audit findings F83–F85 and the delta review). Each fix has
a test that fails on 9cd53ef (`tests/runtime/test_receipt_durability.py`, `tests/cli/test_agent_cmd.py`,
`tests/integration/test_blux_system.py`).
- **Fix (F83): an outage lost the receipt of every operation with an artifact.** The artifact upload raised first,
  so the receipt was neither sent nor spooled; every `model.generate` attaches one. The receipt is now always
  attempted, artifacts are spooled with their bytes like receipts, and `sink_error.missing_artifacts` names any
  artifact not stored.
- **Fix (F84): a flush could delete a receipt spooled at the same moment.** Spooling and flushing are now
  serialized with a lock file, and a flush works from `<outbox>.flushing.jsonl`, so a crash mid-flush loses
  nothing (an identical re-send is a duplicate in BLUX System).
- **Fix (F85): spooled receipts were never sent.** New `blux receipts status|flush [--include-refused]`;
  `blux doctor` warns while receipts wait. A refusal without its own code (`SINK_REFUSED`) is no longer retried
  for ever.
- **Fix: a refused receipt was dropped.** A receipt BLUX System refused at emit time (invalid, conflict, corrupt
  store) was kept nowhere. It is now set aside in `<outbox>.refused.jsonl`. The outbox files are owner-only.
- **Fix: `blux agent` kept acting after a receipt was refused.** It now stops before its next step when a
  receipt is neither recorded nor queued (exit 5, `ReceiptNotRecorded`); queued receipts still let it finish.
- `Outcome.receipt_not_queued` tells callers when to stop. New subcommand: the word `receipts` after `blux` is
  no longer read as a prompt (`blux -- receipts ...` still asks).

## Unreleased: OV-51
Found by the OV-51 engine-reliability review through GOD, which reads every project under a root with this
loader (as the runtime does). Each fix has a test that fails on 4163637 (`tests/sdk/test_dot_blux_hostile.py`).
- **Fix: one hostile `.blux/` could hang or crash discovery.** A named pipe blocked `dot_blux.load` for ever, a
  symbolic link was followed out of `.blux/`, a file was read whole before the 1 MiB check, and deeply nested
  YAML raised `RecursionError`. The SDK now opens only regular files (`O_NOFOLLOW`, non-blocking, `fstat`),
  reads at most the limit, and reports `not_a_regular_file` and `nesting_too_deep` as `MALFORMED_INPUT`.
- **Fix: YAML alias bombs.** About 350 bytes of aliases took 24 s to check, and each further level costs nine
  times more. Alias expansion is now bounded by the byte limit (`too_large`); the check is iterative.

## Unreleased: OV-50
Found by the OV-50 delta review of tool approvals, path confinement, timeouts and no-model use; each fix has a
test that fails on 56c9b76 (`tests/runtime/test_tool_hardening.py`, `tests/cli/test_agent_cmd.py`).
- **Fix: `shell.exec` bypassed the file tools' rules.** `cat ~/.ssh/id_ed25519` and `echo ... >> ~/.bashrc` ran
  without approval although `fs.read` and `fs.write` refuse or gate those paths. New rules `credential.path` and
  `autorun.write` require an approval (none of the BLHermes goldens change).
- **Fix: `fs.write` could plant a git hook.** Writes into a workspace's `.git/` or `.blux/` now need an approval.
- **Fix: `shell.exec` buffered all output.** It held the whole output before cutting it to 64 KiB (400 MB of
  output cost about 765 MB of memory). It now keeps 64 KiB per stream while reading.
- **Fix: `shell.exec` ignored cancellation.** A cancelled call ran to the end and reported success. It now
  kills the process group and fails with reason `cancelled`.
- **Fix: `blux agent` hid why the model failed.** With no provider configured it printed only
  `EXECUTION_FAILED` and exited 1. It now prints the routes, hints and receipt as `blux ask` does, with the same
  exit codes (3 configuration, 4 timeout, 130 cancelled).

## Unreleased: Stage 43
- **Fix: `blux agent` records receipts in BLUX System.** It ignored a configured `system_store` (its runtime had
  no receipt sink), so `ax agent` runs left nothing in BLUX System. It now uses the same sink as `blux ask`, links
  each tool call to the model call that requested it (`parent_operation_id`, so `blux-system graph` shows the
  turn), and exits 5 when a receipt was not recorded. Found by the Stage 43 release-candidate run.

## Unreleased: Stage 37
- **Generation 2 readiness gap (`training/GENERATION2.md`).** No coding or reasoning model is trained: per
  target, the missing data, baseline and compute are listed, plus the requirements already met.
- **Logical-model isolation guard (`tests/models/test_logical_model_isolation.py`).** No tracked code may name
  a physical provider model, and every logical model keeps a fallback route, so a native route can be added
  and rolled back through the routing table alone.

## Unreleased: Stage 36
- **Native specialist register (`training/SPECIALISTS.md`, `specialists.json`).** All eight Generation 1
  candidates with the ten required points. None integrated. Rejected with evidence: capability routing
  (Router 0.1 failed protected evaluation; 0.2 blocked on data), risk classification (the deterministic
  rule scores 36/36), verdict classification (DAT is the deterministic authority). Blocked on data:
  intent, tool selection, repair ranking, code-patch ranking.
- **Command risk:** `adb shell recovery --wipe_data` / `--wipe_cache` are now detected as destructive device
  commands (`\bwipe\b` missed `wipe_data`; found by the Gen 0 policy suite). The baseline was regenerated.

## Unreleased: Stage 35
- **Generation 0 evaluation baseline (`evals/`).** A reproducible harness and the committed baseline
  (`evals/reports/gen0/`). MEASURED: policy/risk (36 commands incl. Android/Termux; 1 miss), routing over
  the packaged table (10/10), malformed inputs (10/10 refused, no crashes), CogA reasoning replay (50
  records), cA construction/repair with DAT (61 records, 0 self-certification). BLOCKED: intent, tool
  selection, repository diagnosis (no provider credentials). `--check` fails on any deterministic
  difference.

## Unreleased: Stage 34
- **Training data pipeline (`blux_training`, `training/`).** Turns explicit trajectory sources into versioned
  datasets: eligibility, hidden-reasoning, secret and licence gates; receipt validation; personal-data
  redaction; normalization; quality; exact and near-duplicate removal; contamination checks against protected
  evaluation sets; lock-protected split assignment; manifest, per-input report and `validate`. Private data
  is never training data, secrets are rejected rather than redacted, and provider hidden reasoning is never
  stored. Deterministic builds. Tests: `tests/training/` (22).

## Unreleased: Stage 18
- **`blux agent`.** It runs a task with the BLUX agent loop: tools confined to `--workspace`, no
  approvals (dangerous commands refused), and the same routes and config as `blux ask`. This is what
  `ax agent` routes to (Outer-Void/axiom).

## Unreleased: Stage 16
- **BLHermes decoupling and retirement gate.**
  - **Scan.** `migration/blhermes/decoupling.py` scans every tracked file for source imports, build, CI
    and packaging dependencies, Nous/Hermes URLs, feeds, telemetry, `HERMES_HOME` requirements, command
    identity and stale branding. It finds 0 violations and is enforced in CI by
    `tests/migration/test_blhermes_decoupling.py`, which also checks that docs never link outside the
    repository.
  - **Proof.** An isolated clone with no fork passes everything: 543 passed, 0 failed; wheel, `.deb`
    build and audit, scan, and the DAT release gate (evidence:
    `migration/blhermes/decoupling-evidence.json`).
  - **DAT gate.** `.dat/policy.json` is the BLUX release gate. Its only suppressions are exact
    fingerprints of deliberately fake test credentials.
  - **Report.** `docs/migration/blhermes-deletion-readiness.md` recommends archiving the fork rather
    than deleting it. Nothing was deleted, and the fork is unchanged.
  - **Fixture.** The contract fixture's actor id was renamed `blhermes` → `blux-agent`.

## Unreleased: Stage 15
- **BLUX-owned Termux package** (ADR-0015, packaging/termux/).
  - **Package.** `blux_<version>-<rev>_aarch64.deb` depends on Termux `python` and `python-rpds-py`, and
    bundles BLUX, BluxGPT and sha256-pinned pure-Python dependencies, each with its licence.
  - **Build.** Reproducible; `release.json` says APT owns updates and there is no self-update.
  - **Maintainer scripts.** No network, no automatic migration, and user state is never deleted (prerm
    cleans only package bytecode caches).
  - **Tools.** `audit_deb.py` audits the artifact. `validate_installed.py` checks every runtime area of an
    installed prefix.
  - **`blux doctor`.** Shows the installed package's identity.
  - **Tests.** Audit, reproducibility, and the dpkg lifecycle (install, reinstall, upgrade, remove, purge,
    damage and repair) in a throwaway root. The Bionic runtime is validated under Termux python 3.14
    (evidence in `packaging/termux/acceptance/`).
  - **Device install.** Installing through Termux APT on a device is BLOCKED pending owner acceptance
    (`packaging/termux/ACCEPTANCE.md`).
- **Parity matrix.** BLH-033 is MIGRATED (with the device blocker). BLH-025/034/035 are superseded by BLUX
  packaging.

## Unreleased: Stage 14
- **BLHermes extensions migrated** (ADR-0014). All are clean-room, run without the fork, and go through
  capabilities, policy, Hook System v1 and receipts.
  - **Skills.** SKILL.md compatible; a licence is required; `skill.list` / `skill.get`.
  - **Plugins.** Out-of-process `blux-plugin.json` capabilities plus granted hook subscriptions.
  - **MCP.** A stdio MCP client exposes server tools as `mcp.<server>.<tool>` capabilities, with
    declared credentials only.
  - **Agents.** An agent loop and bounded subagents: a child gets a subset of its parent's tools.
  - **Scheduler.** Matches the cron golden; runs unattended and refuses dangerous commands.
  - **Gateway.** An authenticated loopback execution API.
  - **TUI.** `blux chat` as the TUI.
  - **Parity matrix.** It records the evidence and blockers. A new gate requires evidence for the
    agent, tool, plugin, skills, MCP, subagent, cron, gateway and TUI features.

## Unreleased: Stage 13
- **BLHermes runtime core migrated** (ADR-0013). Clean-room implementations, tested against the Stage 11
  goldens.
  - **State.** `blux_runtime.state` provides `BLUX_HOME`/`BLUX_PROFILE` with profiles under
    `profiles/<name>`.
  - **Compatibility.** `blux_runtime.compat.hermes` (with `blux migrate hermes`) imports legacy sessions
    and, on request, provider keys. It is opt-in, never touches the legacy home, never takes hidden
    reasoning, and expires 2027-04-30.
  - **Tools.** `shell.exec`, `fs.read` and `fs.write` are tool capabilities: confined to the workspace,
    using an allow-list child environment, with redacted output and a deadline kill.
  - **Security.** `blux_runtime.security` provides dangerous-command detection and session approvals
    (device commands need a one-time approval; YOLO never covers them), write safety (symlink-resolved)
    and redaction. It is stricter than BLHermes in listed places.
  - **Sessions.** `blux_runtime.sessions.SessionStore` uses SQLite with FTS and emits `session.*` hook
    events.
  - **Parity matrix.** It gains `evidence`: MIGRATED/IN_PROGRESS features must cite existing BLUX tests.
    MIGRATED: BLH-006, 007, 008, 009, 010, 012. IN_PROGRESS: BLH-002, 004, 011.
  - **Tests.** `tests/core/test_core_migration.py` includes the hard gate: the core runs without
    importing the fork.

## Unreleased: Stage 12
- **BLUX Hook System v1** (ADR-0012, docs/hooks/v1.md). `outervoid-blux` 0.4.0; `blux-sdk` is unchanged.
  - **Contract.** `contracts/hooks/v1/` (own checksum lock, packaged with the runtime) defines 37 typed,
    versioned events in 13 families, plus the audit receipt and subscriber registration schemas.
  - **Bus.** `blux_runtime.hooks.HookBus` runs handlers in a deterministic order (priority, then
    registration), sync or async, each with its own timeout. It isolates failures (quarantine after
    repeated failures), cancels safely (an interrupted guard never approves) and limits recursion
    (depth, re-entry, emit permission).
  - **Permissions.** Permissions are granted per source identity (`builtin`, `project`, `plugin`,
    `skill`, `mcp`). Payloads are secret-scrubbed and sensitive fields masked unless granted. Core
    metadata and payloads are immutable.
  - **Mutation surface.** The only mutable fields are `exclude_providers`, which may only grow, and a
    tool's `timeout_ms`, which may only decrease.
  - **Authorization.** There is no allow result: hooks can veto, never authorize. Policy always decides.
    Device operations accept no hook mutation, and elevation attempts are `security.violation` events.
  - **Receipts.** One `blux.hook-receipt` per emission. An operation's hook receipts are attached to it
    as an artifact and reach BLUX System.
  - **Emitters.** The executor emits the runtime, request, capability, tool, reason, artifact and receipt
    events. The model router emits the `model.*` events and `credential.requested` (names only).
  - **Adapters.** Plugins, skills and MCP servers subscribe through `ExternalSubscribers` (callable or
    credential-free subprocess transport) and never touch the bus.
  - **Tests.** `tests/hooks/` covers unit, ordering, timeout, recursion, permission, failure isolation,
    redaction, receipts, adapters and runtime/router integration. Wheel verification checks the
    packaged hook catalog.

## Unreleased: Stage 11
- **BLHermes forensic inventory and parity matrix** (`migration/blhermes/`). No runtime change.
  - **Scanner and inventory.** `inventory.py` is a read-only scanner. `inventory.json` holds 9,574
    classified references across 26 categories (modules, packages, commands, env vars, paths, URLs,
    updaters, network hooks, providers, tools, skills, plugins, MCP, cron, gateway, TUI, sessions, memory,
    subagents, approval, credentials, Termux, Android, install and attribution), each with the rule that
    classified it.
  - **Parity matrix.** `parity-matrix.json` (with its schema) maps 44 features to their target, tests,
    state, provenance, network dependency, blocker and evidence plan.
  - **Characterization.** 12 probes of retained behaviour, with goldens recorded from the fork at
    `ac51a44f1f` (`tests/migration/test_blhermes_characterization.py`).
  - **Gate tests.** `tests/migration/test_blhermes_matrix.py` checks that every retained feature has a
    target and an evidence plan, that every network hook is owned by a networked feature, that no
    personal data is published, that the fork has no deletions, and that BLUX sources never contact the
    removed Nous services.
  - **Notice.** The upstream MIT notice for the derived data is in `migration/blhermes/UPSTREAM-NOTICE.md`.

## Unreleased: Stage 10
- **Direct `blux` CLI** (ADR-0011, docs/cli.md). `outervoid-blux` 0.3.0; the SDK is unchanged at 0.2.0.
  - `blux "..."` / `blux ask`: a logical model through the Model API, with piped stdin as the input
    (`git diff | blux review`).
  - `blux chat`: interactive on a terminal, one turn per line when piped. Turns share a session, and each
    links to the previous one.
  - `blux doctor`: config, routes, backends and credential presence (never values); `--probe` calls
    every route.
  - `blux config`: effective settings and their sources.
  - **Modes.** Human mode streams to a terminal and prints a footer on stderr. Machine mode (`--json`)
    prints `blux.result` documents.
  - **Exit codes.** 0 ok, 1 model failure, 2 usage, 3 configuration, 4 timeout, 5 receipt not recorded,
    130 cancelled. `--timeout`, and Ctrl-C cancels the backend.
  - **Safety.** Credential-like settings in the config file are refused, and credential-shaped input is
    redacted before sending (`--no-redact`).
  - **Boundary.** No project, device or ecosystem commands: that is `ax`.
  - **Dependencies.** `tomli` on Python 3.10 only.
  - **Tests.** In-process (`tests/cli/test_direct.py`) and a hard gate against the real BluxGPT process
    and BLUX System (`tests/integration/test_cli_direct.py`, plus a REAL provider path with
    `BLUX_REAL_MODELS=1`).

## Unreleased: Stage 09
- **License.** The BLUX Proprietary License applies from 2026-10-25
  (Copyright (c) 2026 Outer-Void / Justadudeinspace (JADIS); contact outervoid.blux@gmail.com, fallback
  theoutervoid@outlook.com). Package metadata declares the matching `LicenseRef`. Copies and releases
  obtained before that date keep the Apache License 2.0.
- **BLUX Model API v1** (ADR-0010, docs/model-api/v1.md, `contracts/model-api/v1/` with its own checksum
  lock).
  - **Logical models.** `blux-main`, `blux-fast`, `blux-reason` and `blux-code`. Callers never name a
    vendor.
  - **Schemas.** Request, response, error, stream-event, routing table and catalog.
  - **Request features.** Messages, system and context; streaming; structured output; tools and tool
    calls; capability requirements; deterministic controls where providers expose them; timeouts;
    cancellation.
  - **Normalized errors.** Each code fixes whether a retry later may succeed and whether another route may
    serve the request now (`retryable`/`fallback`); content filtering never falls back.
- **SDK 0.2.0.** `blux_sdk.model_api` adds validation, error types and a credential scrubber. Contract v1 is
  unchanged: same schemas, same lock.
- **Runtime 0.2.0.**
  - **Router.** `blux_runtime.models.ModelRouter` handles capability-based route selection, explicit
    fallback and degradation, structured-output and tool-call validation, deadlines and cancellation.
  - **Backends.** Subprocess model backends speak a JSON-Lines event protocol; children get a minimal
    environment plus only the route's `credential_env`.
  - **Defaults.** A packaged routing table, and a model policy.
- **Capabilities.** Built-in `model.generate` (`external`, `net:model`) and `model.catalog`. Each
  `model.generate` receipt lists a `model-call` artifact of safe metadata (provider, route, attempts,
  usage, timing, determinism) with no prompt, output text or credentials.
- **Executor (backward compatible).** Handlers may `attach_artifact`, `emit_event` and observe `cancel`;
  `Runtime.execute(on_event=, cancel=)`; sinks may `emit_artifact` (BluxSystemSink ingests the artifact with
  its bytes).
- **CLI.** `blux models`, `blux generate MODEL PROMPT [--events FILE] [--json-schema F] [--deterministic]
  [--no-fallback] [--system-store S]`.
- **Hard gate** (`tests/integration/test_model_api.py`, real BluxGPT backend process):
  - a caller targets a logical model without knowing the provider;
  - provider failures degrade (with every attempt recorded), route around a missing backend, or fail
    explicitly (`ALL_ROUTES_FAILED`, `CONTENT_FILTERED`, a hung backend killed at the deadline);
  - BLUX System holds the receipt and artifact but neither the prompt, the output nor any credential.

  It is mocked by default; `BLUX_REAL_MODELS=1` adds a REAL provider path through the default routes.
  CI installs BluxGPT at a pinned commit and requires the tests.
- `blux capabilities` now lists `model.catalog` and `model.generate`; the reference policy still allows
  only `echo.test`.

## Unreleased: Stage 08
- CI pins cA 2.0.1 (6dcfcd7), which fixes a crash on a path through an existing file; the bug was found by the Stage 08 blux-ca-dataset build.

## Unreleased: Stage 07
- Hard gate: CogA `reason.plan` -> cA `artifact.construct` (from the plan artifact, in plan order) -> DAT `repo.quality` fails the build -> cA `artifact.repair` (attempt 1 of the default 2, from DAT's report) -> DAT `repo.quality` passes, all as parent/child operations in one session; BLUX System reconstructs the chain (one root, four edges, every node SUCCESS, verified log of five records, receipts matching each output). cA's results link back: the construction names the plan's operation and the repair names the DAT audit it worked from (`tests/integration/test_ca.py`). Also: a third repair attempt is refused (`REPAIR_LIMIT_REACHED`, recorded as a failure), agents can check (`artifact.validate`) but not write (`POLICY_DENIED`), and cA's preserved rollback artifacts undo the repair afterwards. CI installs cA at a pinned commit and requires the tests (Python 3.11+).

## Unreleased: Stage 06
- Hard gate: BLUX invokes every CogA `reason.*` capability (analyze, plan, compare, decompose, critique, rank, risk); each artifact validates against the capability's output schema (the schema CogA itself enforces), equals the artifact id standalone CogA pins in its eval suite, and replay-links through BLUX System: `coga replay` recomputes the stored output and `blux-system replay-check` confirms the receipt's input and output hashes (`tests/integration/test_coga.py`). Also: a tampered artifact does not replay, the same request in two operations links by `artifact_id`, and a schema rejection (`rejected`, before CogA runs) stays distinguishable from a CogA failure (`failed`, `provider_code`). CI installs CogA at a pinned commit and requires the tests on every Python version.

## Unreleased: Stage 05
- Hard gate: BLUX starts knowing only GOD, asks it (`capability.discover`) who provides `repo.create`, loads the project GOD names, then LRC creates the reproducible fixture and DAT audits it as linked child operations; BLUX System reconstructs the chain (one root, two edges, timeline, verified log, receipts matching each output) (`tests/integration/test_god.py`). Also: GOD's findings (malformed manifests, duplicates) are results while an ambiguous lookup is a recorded FAILURE, and GOD stays read-only (a discovered program is never run). CI installs GOD at a pinned commit.

## Unreleased: Stage 04
- Hard gate: BLUX -> LRC `repo.create` builds a reproducible fixture repository -> DAT `repo.audit` runs as its child operation (LRC's result names it in `handoff`) -> BLUX System records the chain (`tests/integration/test_lrc.py`). LRC and DAT load into one registry without capability-id collisions. CI installs LRC at a pinned commit and requires the tests.

## Unreleased: Stage 03
- `provider.kind: subprocess` capabilities (ADR-0009): `blux_runtime.subprocess_provider.SubprocessProvider` (argv, stdin request, one JSON object out, minimal env, stderr discarded, timeout kill).
- `blux_runtime.project.register_project` and `blux run|exec|capabilities --project DIR` load a repository's `.blux/` capabilities; the project policy applies unless `--policy` is given.
- Handlers may raise `OUTPUT_VALIDATION_FAILED` (a failure, still never a rejection).
- Hard-gate integration tests with DAT and BLUX System (`tests/integration/test_dat.py`); CI requires them.

## Unreleased: Stage 02
- `blux_runtime.system_sink.BluxSystemSink` records receipts in BLUX System through the `blux-system` CLI. It spools to a local outbox when the store is unavailable, `flush()` retries, and refused receipts are kept in `*.refused.jsonl`.
- `Runtime.execute` never loses a result when a sink fails. `Outcome.sink_error` reports the failure.
- `blux run|exec --system-store DIR` records the receipt and fails closed (exit 1, result still on stdout) if it cannot.
- Integration tests (`tests/integration/`) run echo.test → BLUX System → graph/timeline/replay, plus failed, denied and cancelled operations and secret redaction. CI requires them.
- Tag `blux-sdk-v0.1.0` marks the SDK commit pinned by blux-system 2.0.0.

## Stage 01
### Contract v1.0
- Schemas: capability, capability-set, execution, result, receipt, artifact, model, project, policy, error, plus common definitions.
- Universal IDs: `op_`/`rcpt_`/`art_`/`ses_` ULIDs; declared `project_id`, `capability_id`, `model_id`.
- Schema checksum lock (`contracts/v1/CHECKSUMS.sha256`).

### blux-sdk 0.1.0
- Envelope gate with explicit codes for malformed and unsupported versions.
- Strict JSON/YAML parsing, canonical JSON + SHA-256, ULID generation, envelope builders, error normalization, `CapabilityDescriptor`, `.blux/` loader.
- Schemas shipped as package data.

### outervoid-blux 0.1.0
- Reference runtime: registry, default-deny policy engine, executor that always emits a result and a receipt, `echo.test`.
- `blux` CLI: `run`, `exec`, `validate`, `capabilities`, `project`, `id`, `version`.

### Stage 00
- Ecosystem baseline in `docs/ecosystem/`.

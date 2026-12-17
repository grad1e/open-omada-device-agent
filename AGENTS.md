# Agent guide

Instructions for AI coding agents (and humans) working in this repository.
Read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) too.

## What this is

An open-source agent that makes an OpenWrt access point look like an Omada
EAP to an Omada controller: discovery, adoption, config (SET), and telemetry
(INFORM) over TP-Link's ECSP protocol. Python 3.11+, no runtime dependencies
beyond `python-dotenv` and `psutil`.

## Commands

```bash
scripts/check.sh          # run before every commit: ruff, pytest, bash -n
python -m pip install -e '.[dev]'
pytest -q                 # tests only
ruff check .              # lint only
```

`scripts/check.sh` is what CI runs. It uses `.venv` if there is one (in a
worktree, the main checkout's `.venv`) and exits non-zero on any failure.
In Claude Code, a Stop hook runs it when `src/` or `tests/` has uncommitted
changes.

Deploy to a lab AP: `scripts/deploy-openwrt.sh --host root@<ap> [--env FILE]`
(see [docs/install-openwrt.md](docs/install-openwrt.md)). Agent log on the AP:
`logread -e open_omada`.

## Layout

- `src/open_omada_device_agent/adapters/inbound/ecsp/` — controller messages
  to domain objects (`mappers/configuration.py` parses SET bodies).
- `src/open_omada_device_agent/adapters/outbound/openwrt/` — applies config to
  OpenWrt (`uci.py` wireless, split into `uci_radio.py`, `uci_security.py`,
  `uci_rates.py` and others; `uci_batch.py` runs `uci batch` and checks the
  commit happened; `command_runner.py` runs commands; `telemetry.py` reads
  clients and radios for INFORM; `ip_settings.py`, `snmp.py`, `opennds.py`
  with its ThemeSpec in `opennds_themespec.py`, ...). `capabilities.py` here
  decides which `OMADA_CAP_*` features are on.
- `src/open_omada_device_agent/contexts/` — domain models per area.
- `src/open_omada_device_agent/application/` — use cases and ports.
- `src/open_omada_device_agent/adoption.py`, `discovery.py` — the ECSP session
  (`adoption_handlers.py` sends replies, `adoption_messages.py` builds bodies,
  `set_results.py` keeps per-section SET results for `cfgResults`).
- `src/open_omada_device_agent/capabilities.py` — the components and devCap
  the agent reports (Rule 3).
- `src/open_omada_device_agent/bootstrap/runtime.py` — wires the adapters
  together. Most features touch it.
- `src/open_omada_device_agent/projections/inform.py` — builds the INFORM body.
- `tests/` — one test file per feature; no network or device needed.
- `docs/protocol-status.md` — what is implemented; update it with every
  feature. It is large (about 1500 lines): grep for the feature's `###`
  heading and read only that section.

## Recipes

Check the controller's field names, types and units before you write code.
Past bugs came from a wrong unit (kbit/s vs 10 bit/s), a wrong key (`vid`
for `vlan`) and a misread field (`aTime`).

Add a SET key (see commit 8d7c991, IPv6):

1. Parse it in `adapters/inbound/ecsp/mappers/configuration.py` into a
   dataclass in `contexts/<area>/domain.py`, and add it to
   `application/commands.py`.
2. Apply it in an adapter under `adapters/outbound/openwrt/`, with a
   rollback if it can cut the AP off (Rule 5).
3. Add a `supports_*` flag in `application/contracts.py` and an
   `OMADA_CAP_*` switch in `adapters/outbound/openwrt/capabilities.py`.
   Report the component in `capabilities.py` only when the flag is on
   (Rule 3).
4. Wire the adapter in `bootstrap/runtime.py`.
5. Tests, then docs: protocol-status (section and "Features at a glance"),
   `docs/configuration.md`, `.env.example`, CHANGELOG.

Add an INFORM field (see commit 8ce3bed):

1. Collect the value in an OpenWrt adapter (`telemetry.py`, or a new module
   such as `lan_traffic.py`).
2. Add it to the body in `projections/inform.py` and wire it in
   `bootstrap/runtime.py`.
3. Test it in `tests/test_inform_projection.py`, then update the docs.

## Rules

1. **No vendor material.** Never add TP-Link source, decompiled code,
   firmware, certificates, keys or controller data. Implement from observed
   behavior only. The agent never downloads or applies TP-Link firmware.
   One exception: the AP model table (`contexts/device/omada_models_data.py`)
   holds a few facts per model (bands, streams, power range, widest channel,
   Wi-Fi generation, DFS, the model and hardware versions a device reports)
   generated from a controller's model templates by
   `scripts/gen_omada_models.py`. The file names its source and controller
   version, NOTICE credits it, and it is only changed by regenerating it.
   Where it disagrees with TP-Link's published datasheet, the datasheet wins:
   fix it in the generator with a comment citing the datasheet. More facts
   may be added when a feature needs them; device identifiers (hwId, oemId,
   MACs, IPs), firmware files, feature lists and raw template exports may
   not.
2. **No real identifiers.** Use `02:aa:bb:cc:dd:01`-style MACs, `192.0.2.x`
   / `198.51.100.x` addresses and made-up SSIDs in code, tests and docs. Never
   write passwords, Wi-Fi keys or tokens anywhere, including logs you paste.
3. **Advertise only what works.** Do not add a capability, component or
   config key to what the agent reports unless the agent actually applies it.
4. **Label evidence** in docs and PRs: Observed, Validated, Inferred or Unknown
   (see CONTRIBUTING.md).
5. **Once adopted, the controller is in charge.** The AP should act like an
   EAP, not like OpenWrt. A setting a real EAP applies is applied by default,
   even one that can cut the AP off its network (IP, VLAN). Add a rollback
   where it is cheap, and an `OMADA_CAP_*` switch to turn it off. If a wrong
   setting cuts the AP off, the user resets it, as with an EAP. Two
   exceptions stay off or refused: changes no EAP makes (a portal on the
   uplink bridge), and controller defaults that would lock users out of
   OpenWrt itself (SSH).
6. **Write docs in plain, simple English.** This covers README, `docs/`,
   CHANGELOG, PR descriptions and code comments. Use short sentences and
   common words, and say what to do first. No filler intros or summaries,
   no marketing words (seamless, robust, powerful, leverage), no em-dash or
   semicolon chains, no bold on every other phrase. Keep the facts, hedges
   ("may", "only") and evidence labels exact.

## Commits

- Never commit to `develop` directly; it is protected. Branch from it
  (`feat/`, `fix/`, `docs/`, `refactor/`, `chore/` + short name), open a PR
  into `develop`, and merge with Rebase and merge once CI passes. `main`
  mirrors upstream. Details: CONTRIBUTING.md, "Branches and merging".
- Push branches to the fork and open pull requests there:
  `grad1e/open-omada-device-agent` (`gh pr create -R grad1e/open-omada-device-agent
  --base develop`; without `-R`, `gh` may target upstream). Never push to,
  open pull requests on, or comment on upstream
  (`adryanalencar/open-omada-device-agent`). In a clone where `origin` is
  upstream, block it: `git remote set-url --push origin no-push`.
- One logical change per commit, with its tests in the same commit. Each
  commit must pass `scripts/check.sh`.
- [Conventional Commits](https://www.conventionalcommits.org/):
  `feat(scope): ...`, `fix(scope): ...`, `docs(scope): ...`, imperative mood.
- Add a `CHANGELOG.md` entry under **Unreleased** for every user-visible
  change.
- Every pull request updates the docs before it merges, so anyone can see
  where things stand and pick the work up. In the same pull request:
  - `docs/protocol-status.md`: the feature's section (what it does, the wire
    format seen, what was tested and how, with evidence labels), what is not
    tested, and known limits.
  - The "Parked work" and "Waiting for a real EAP or switch" lists: add or
    update open items with why, what would unblock them, the steps and an
    estimate. Remove items the pull request finishes.
  - The "Features at a glance" table in `docs/protocol-status.md`,
    `docs/configuration.md` and `.env.example` when they change. The README
    has only a short summary: change it when a whole area is added or removed.
- Stage files by name (`git add <file>`), not `git add .`, and read
  `git diff --cached` before committing.
- Keep refactors, formatting and features in separate commits.
- Never rewrite `develop` or `main`, force-push them, or run `git reset --hard`,
  `git clean` or `git checkout -- .` without the owner's say-so. Leave changes
  you did not make alone.
- Do not commit `.env*` (except `.env.example`), `.omada-*` state files,
  packet captures, dumps or other temporary files.

## Reviewing pull requests

Every AI agent that opens a pull request must review it right after
creating it, before doing anything else:

1. Read the diff: `gh pr diff <number> -R <owner>/<repo>`.
2. Look for correctness bugs, controller-protocol mismatches (field names,
   types, units), OpenWrt changes that could cut the AP off its network,
   shell injection in commands run on the device, secrets in code or logs,
   and missing tests. Check the Rules and Commits sections above.
3. Sort what you found with "Which findings to fix" below. Report only the
   findings worth fixing, with file and line, to the person you are working
   with. Say in one line how many you left out and why. Do not post PR
   comments or push fixes unless they ask.

Claude Code runs this automatically through `.claude/hooks/review-new-pr.sh`;
other agents follow this section.

### Which findings to fix

This applies to your own reviews and to findings from an outside reviewer.
Check each finding against the code first. For each one, name the trigger,
how many separate failures it needs, and what happens then.

Fix a finding when one of these is true:

- It happens in normal use, or it was seen in real logs (lab or home).
- An attacker can reach it: injection, a bypass, a leaked secret.
- One ordinary failure on its own, such as a crash, a full disk or a network
  drop, can lose data, cut the AP off its network or leave a revoked key
  working.
- The fix is small and clear, such as a wrong message or a missing check.

Do not fix a finding, and say why, when it:

- needs two or more rare failures at the same time
- needs a race in a window of milliseconds
- needs an attacker who is already root on the AP
- is style or taste that no rule here asks for
- would add more code and risk than the problem it prevents

When it is not clear, fix it only if how likely it is, times how bad it is,
is more than what the fix costs. When the same area gives new findings round
after round, stop adding fixes. Make the area simpler, or write its limits in
`docs/protocol-status.md`.

Why: in December 2026, seven rounds of outside review fixed rare cases in the
IP rollback, UCI saving and PPSK code. None had been seen on an AP. Each
round's fixes led to the next round's findings, and all of it was reverted
(PR 332).

## Verifying on hardware

Tests do not cover the controller. For behavior changes, check on a lab
controller and AP: deploy, watch for `INFORM_RESPONSE` in the agent log, look
for `ERROR`/`Exception` in the controller's `server.log`, and confirm the
effect on the AP (`uci`, `iw`, `ip`). Never test on a production controller.
Step by step: [docs/lab-testing.md](docs/lab-testing.md).

## Long tasks and handoffs

Agent sessions get compacted or restarted in the middle of a task. Work so
that nothing is lost when that happens:

1. **Keep a handoff note** outside the repository (your agent's memory or
   a local notes file, never a committed file). Keep it short: the task, the
   branch and PR, what you found so far, and the next step. Update it in
   place; don't append a growing log.
2. **Write findings down as you find them.** During research or a
   multi-step change, add each finding and the next step to the note right
   away, not at the end.
3. **After a reset, re-check before continuing:** read the note, then
   `git status`, the current branch, `git log --oneline develop..HEAD`, the
   PR's state, and whether the test access point still reports to the
   controller. Say where things stand before you carry on.
4. **One worktree per parallel session.** When more than one agent session
   works on the repository at once, each one works in its own git worktree
   (`git worktree add ../<name> -b <branch> develop`; Claude Code puts its
   own under `.claude/worktrees/`). Never switch the
   branch of the main checkout or of another session's worktree, and do not
   edit files in them.

### Delegating to sub-agents

- Hand read-heavy work to a separate agent: searching a large codebase,
  reading protocol captures or package docs, and reviewing a pull request
  with fresh eyes. This keeps the main session's context small.
- Give it a self-contained brief: what is known, the exact questions, where
  to look, and that it must only read.
- Check the findings you build on yourself before using them; a sub-agent's
  mistakes read as confidently as its facts.
- Keep changes to the lab (deploys, network changes, controller settings)
  and anything needing a sign-in in the main session, where the person you
  work with can see them.

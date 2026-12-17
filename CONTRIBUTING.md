# Contributing to Open Omada Device Agent

This repository is a fork of
[adryanalencar/open-omada-device-agent](https://github.com/adryanalencar/open-omada-device-agent),
developed independently under the same Apache-2.0 license. `develop` is the
main branch; `main` mirrors upstream.

## Principles

Write your own implementation, based on protocol behavior that you can observe
and that others can reproduce. Don't submit proprietary vendor source code,
decompiled source files, firmware images, private keys, certificates or
confidential controller data. The only data taken from a controller is the AP
model table, which `scripts/gen_omada_models.py` generates (facts per model
only; see AGENTS.md rule 1 and NOTICE).

When you document a protocol field or state transition, label the evidence
with one of these:

- **Observed**: directly seen on the wire or in controller/device output.
- **Validated**: reproduced in a controlled interoperability test.
- **Inferred**: strongly suggested by behavior but not yet independently proven.
- **Unknown**: field or behavior exists, but semantics are not established.

## Feature switches (`OMADA_CAP_*`)

With no `OMADA_CAP_*` line in `.env`, the agent should act as an EAP would:
it reports every feature the AP can apply and applies what the controller
sends, with the two exceptions in AGENTS.md rule 5 (no portal on the uplink
bridge, and no controller SSH settings). A switch is only there to override
that default.

- A feature is on by default when the AP has what it needs (packages, kernel,
  hardware). The agent checks this at startup, so a missing tool turns the
  feature off without a switch.
- A new feature starts off by default, until it is Validated with a real
  client on a real AP. Say in its `docs/configuration.md` row why it is off
  and what test turns it on.
- Once that test passes, make it on by default in its own pull request. Its
  switch stays, as a way to turn it off.
- A feature that can harm the AP (for example one that crashes hostapd)
  stays off until it is fixed.
- The agent only reads `.env`. Settings the controller sends go to UCI and
  the agent's state files, never to `.env`.
- A switch never makes the agent report a feature it cannot apply (AGENTS.md
  rule 3). Turning one on where a check fails leaves the feature off.

## AI-assisted changes

Changes written with AI coding tools are welcome. If you submit one, you are
responsible for it, as for any other change. Before you open the PR, check
that:

- you have read and understood every line
- the tests cover the change and pass
- you tried behavior changes on a real controller and access point, and the
  PR says what you tested (see below)
- protocol claims carry an evidence label, not the tool's guess

Agents should follow [AGENTS.md](AGENTS.md).

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Before every commit, run:

```bash
scripts/check.sh
```

It runs `ruff check .`, `pytest -q` and `bash -n` on every script in
`scripts/`, and exits non-zero if any fails. CI runs the same script.

## Testing on hardware

Unit tests do not talk to a controller. For a behavior change, install the
agent on a lab access point with `scripts/deploy-openwrt.sh` (see
[docs/install-openwrt.md](docs/install-openwrt.md)) and check:

1. The agent log (`logread -e open_omada`) shows `INFORM_RESPONSE` and no
   tracebacks.
2. The controller log has no new `ERROR` or `Exception` lines.
3. The change took effect on the AP (`uci show`, `iw dev`, `ip addr`).

Use a lab controller, never a production one. Step by step:
[docs/lab-testing.md](docs/lab-testing.md).

## Branches and merging

`develop` is protected. Every change, however small, goes through a pull
request, and its CI checks must pass. Nobody pushes to it directly.

1. Branch from the latest `develop`:
   `git switch -c fix/short-name develop` (prefixes `feat/`, `fix/`, `docs/`,
   `refactor/`, `chore/`).
2. Commit there (see [Commit style](#commit-style)). Rewriting history with
   `git commit --fixup` and `git rebase -i --autosquash` is fine on your own
   branch until it is merged.
3. Push the branch to this fork (`grad1e/open-omada-device-agent`, never
   upstream) and open a pull request into `develop` here.
4. When CI passes, merge with **Rebase and merge**, the only method enabled.
   It keeps every commit and a linear history. The branch is deleted
   automatically.

If `develop` moved on while your PR was open, rebase the branch on it
(`git rebase develop`) and force-push the branch. CI must pass on the
rebased commits.

`main` mirrors upstream. To bring in upstream changes, update `main` from
upstream, then merge it into `develop` through a `chore/sync-upstream`
branch and pull request.

## Pull requests

Keep protocol changes small enough to review. A good PR has:

1. A short description of the observed behavior.
2. A test or a lab procedure someone else can repeat.
3. The implementation change.
4. Documentation updates in the same PR: the feature's section in
   `docs/protocol-status.md` (with evidence labels, what is not tested and
   known limits), the "Features at a glance" table and the Parked and Waiting
   lists there, and `docs/configuration.md` and `.env.example` when they
   change. AGENTS.md, "Commits", has the full list.
5. A `CHANGELOG.md` entry under **Unreleased** for user-visible changes.
6. What it was tested on: controller version, AP hardware, OpenWrt version.

Review findings are fixed only when they matter in real use. See "Which
findings to fix" in AGENTS.md.

Don't include real controller addresses, MAC addresses, SSIDs, account names,
passwords, session cookies, tokens or production packet captures. Use
`02:aa:bb:cc:dd:01`-style MACs and `192.0.2.x` addresses in examples.

## Commit style

Use [Conventional Commits](https://www.conventionalcommits.org/), one logical
change per commit, with its tests in the same commit. Examples:

```text
feat(protocol): handle incremental SET config versions
fix(reconnect): recover stale controller context with rediscovery
docs(ecsp): document PRE_CONNECT negotiation
```

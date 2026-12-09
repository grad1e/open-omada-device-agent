# Development Guide

## Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## Tests

Before every commit, run `scripts/check.sh`. It runs lint, the tests and
`bash -n` on the scripts, the same as CI. To run only the tests:

```bash
pytest
```

The tests live in `tests/`, one file per feature. None of them needs a
network or a device.

## Lint

```bash
ruff check .
```

## Test on a lab AP

Tests do not cover the controller. To check a behavior change on a lab AP and
controller, see [Testing a change on a lab AP](lab-testing.md).

## Run from source

```bash
cp .env.example .env
open-omada-agent
```

Run it on the same network (LAN) as the controller: the agent finds the
controller by broadcast. You don't need a password in `.env`. Leave
`OMADA_CONTROLLER_ID` and `OMADA_SITE_ID` commented out, as they are in the
example: the controller fills these in at adoption. A new device is adopted
with `admin` / `admin`. After
adoption the controller sends the site Device Account and the agent saves it
(see [Device Account authentication](configuration.md#device-account-authentication)).
The password is never written to the managed-state file.

Use a dedicated lab controller. `--dump-tx` logs complete ECSP JSON, including
Wi-Fi passwords from the controller's config, so remove those before you share
a log. To run on an access point, see
[Install on an OpenWrt access point](install-openwrt.md).

The legacy launcher `python agent.py` is kept for migration. Add `--debug` for
more log output.

## Boot service without the deploy script

`scripts/deploy-openwrt.sh` installs the boot service for you (see
[Install on an OpenWrt access point](install-openwrt.md)). To install it by
hand from the checkout that holds your `.env` (procd restarts the agent after
a crash):

```bash
cp scripts/openwrt/open-omada-agent.init /etc/init.d/open-omada-agent
chmod +x /etc/init.d/open-omada-agent
/etc/init.d/open-omada-agent enable
/etc/init.d/open-omada-agent start
```

Edit `AGENT_DIR` and `AGENT_ARGS` at the top of the script if your checkout is
not `/root/open-omada-device-agent`. The service starts the agent with
`--workdir "$AGENT_DIR"`, which loads `.env` and the managed state file from
that folder. Output goes to the system log; read it with
`logread -e open_omada`. Add `--debug` to `AGENT_ARGS` only while
troubleshooting. Restart with `/etc/init.d/open-omada-agent restart`.

## Adding a message family

A suggested order:

1. Add or check the numeric message type in `adapters/inbound/ecsp/protocol.py`.
2. Capture a minimal request and response pair.
3. Write a validator or model for the body.
4. Write a handler that does not acknowledge behavior the agent doesn't support.
5. Add tests.
6. Update `protocol-status.md`.
7. Advertise the matching component only when that is appropriate.

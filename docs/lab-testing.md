# Testing a change on a lab AP

Unit tests do not talk to a controller. For a behavior change, check it on a
lab controller and a lab access point. Never test on a production controller.

The examples use `192.0.2.10` for the AP, `02:aa:bb:cc:dd:01` for a client and
`phy0-ap0` for a hostapd interface. Use your own values.

## 1. Note the time and deploy

Note the time on the controller's clock first. You will count controller
errors after this time. The controller's clock and time zone may differ from
your computer's, so read it from the controller host:

```bash
docker exec <container> date +%H:%M:%S
scripts/deploy-openwrt.sh --host root@192.0.2.10
```

Add `--env FILE` only to replace the `.env` on the AP. See
[Install on an OpenWrt access point](install-openwrt.md).

## 2. Watch the agent log

```bash
ssh root@192.0.2.10 'logread -e open_omada | tail -n 50'
```

Look for these lines:

| Line | What it means |
|------|---------------|
| `TX/TCP INFORM_REQUEST type=256` | The agent sent telemetry. Once adopted, one every 3 seconds by default (`OMADA_INFORM_INTERVAL`). |
| `RX/TCP INFORM_RESPONSE type=512` | The controller parsed the inform. Only the first inform after each connect asks for a reply, so expect one per connect, not one per inform. |
| `Parsed AP SET_REQUEST domains: ...` | The controller sent config. It lists each part, for example `clientOperation=2[6,6]`: two client operations, both code 6. |
| `AP configuration reconciliation completed: changed=True` | The agent applied the SET. `changed=False` means nothing needed to change. |

A traceback, or no `INFORM_RESPONSE` after the agent connects, means
something is wrong.

`--dump-tx` logs the full JSON, which can hold Wi-Fi keys. Remove them before
you share a log.

## 3. Count controller errors

Count the `ERROR` and `Exception` lines in the controller's `server.log`
written after the time you noted. On the Docker image the log is
`/opt/tplink/EAPController/logs/server.log`. List the recent ones:

```bash
docker exec <container> sh -c \
  'tail -n 3000 /opt/tplink/EAPController/logs/server.log' \
  | grep -nE 'ERROR|Exception' | tail -n 20
```

Count the lines with a time after the one you noted, and read each one. One
status error while the agent restarts is normal.

## 4. Check the effect on the AP

| Area | Command |
|------|---------|
| Wireless config | `uci show wireless` |
| Radio state | `iw dev phy0-ap0 info` |
| Network | `ip addr`, `uci show network` |
| hostapd interfaces | `ubus list 'hostapd.*'` |
| Blocked clients | `ubus call hostapd.phy0-ap0 list_bans` |

Also check the controller UI shows what you expect.

## 5. Force a full sync

Most changes send an incremental SET. To make the controller send the whole
config, open Devices, select the AP, and click Force Provision. Use it to test
what the agent does on a full sync (`configVersion`), for example removing
things the controller no longer lists.

## Tests with two APs

Some features act on one AP because of another: Lock to AP, roaming, mesh.
Testing them needs a second real AP that reports to the same lab controller.
Say in the PR when a test needed one and you did not have it.

## ECSP codes

These are the codes the agent already handles. If this table and the source
disagree, the source is right.

| Field | Code | Meaning | Source |
|-------|------|---------|--------|
| `clientOperation` | 0 / 1 | Block / Unblock | `contexts/clients/domain.py` `ClientOperationCode` |
| `clientOperation` | 2 | Reconnect | same |
| `clientOperation` | 3 | Portal Unauthorize | same |
| `clientOperation` | 6 / 7 | Lock to AP block / unblock | same |
| `clientOperation` | 10 | Lock to AP allow on this AP | same |
| SSID `operation` | 1 / 3 / 2 | Add / edit / delete | [protocol-status.md](protocol-status.md) |
| Message `type` | 256 / 512 | `INFORM_REQUEST` / `INFORM_RESPONSE` | `adapters/inbound/ecsp/protocol.py` `MessageType` |
| Message `type` | 4096 / 8192 | `SET_REQUEST` / `SET_RESPONSE` | same |

[protocol-status.md](protocol-status.md) lists more codes, with evidence
labels.

## Write down what you tested

In the PR, say what you tested in the lab, the controller version, and what
you saw. Label each claim Observed, Validated, Inferred or Unknown (see
[CONTRIBUTING.md](../CONTRIBUTING.md)).

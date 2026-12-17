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
| `TX/TCP INFORM_REQUEST type=256` | The agent sent telemetry. Once adopted, one about every 30 seconds (the controller's `informInterval`), and one right after each SET. |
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

## When a reset AP does not show as Pending

An AP waiting to be adopted finds the controller with broadcasts (UDP port
29810). Some home routers do not pass broadcasts from their LAN ports to
their Wi-Fi clients. A controller on such a Wi-Fi network then never sees
the AP. Adopted APs are not affected, because they talk to the controller
directly.

Observed (lab, Controller 6.3.0.112 in Docker on a Mac, 2026-12-17): the
Mac was on the parent router's Wi-Fi. After a Forget, a real EAP225 and a
Jio with the agent both sent discovery every 5 to 10 s. The broadcasts left
their LAN ports, but the controller saw neither AP. ARP broadcasts were lost
the same way. With the Mac cabled to a LAN port, both showed as Pending at
once.

To adopt:

1. Cable the controller's computer to the same LAN as the AP, for example
   into a free LAN port of an adopted AP.
2. Or, on an AP with the agent, point discovery at the controller until the
   next reboot. The value is the controller's IPv4 address in hex
   (`c000020a` is 192.0.2.10):

   ```sh
   mkdir -p /tmp/open-omada-agent
   echo c000020a > /tmp/open-omada-agent/dhcp-option-138
   ```

## Read a real EAP's messages

A real EAP encrypts its ECSP messages, so a packet capture does not show them.
The controller decrypts them, and it can write each one to `server.log`. Turn
this on in a lab controller to compare the agent with a real EAP. Never turn
it on in a production controller.

This was tested on the Docker image with Controller 6.3.0.112 (Observed). All
three settings are needed:

1. Add a Java option to the container, for example in `docker-compose.yml`:

   ```yaml
   environment:
     - JAVA_TOOL_OPTIONS=-Ddebug.device.msg.enable=true -Ddebug.device.inform.enable=true
   ```

2. In `/opt/tplink/EAPController/properties/log4j2.properties` in the
   container, set:

   ```properties
   logger.ecsp.level = debug
   ```

3. In `/opt/tplink/EAPController/properties/omada.properties` in the
   container, set the line below. Without it the controller turns the
   setting off again when it starts.

   ```properties
   debug.device.msg.enable=true
   ```

Edits inside the container are lost when the container is recreated. Mount
the files from the host, or make the edits again after each recreate.

Recreate the container for step 1, or restart it after steps 2 and 3. Then
each message is one line in `server.log`:

- `READ: ecsp message = {...}`: a message from the device.
- `WRITE: ecsp message = {...}`: a message from the controller.

```bash
docker exec <container> sh -c \
  'grep "ecsp message =" /opt/tplink/EAPController/logs/server.log' | tail -n 20
```

The controller replaces MACs, IPs and device names with short hashes in these
lines. Each device keeps the same hash, so you can tell devices apart.

SET messages still hold Wi-Fi keys and RADIUS secrets in plain text. Do not
share these logs, and do not commit them. Copy only the keys you need into a
PR or issue, with made-up values.

To turn it off, undo the three settings and recreate the container.

After a controller upgrade the setting names may change. To find them again,
search the controller's `ecsp-server-core` jar for the text "Exception
occured when trying to log received ecsp v2 manage message" (the spelling is
the controller's).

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

## Read another AP's beacon rates from the lab AP

You can read the rates a nearby EAP puts in its beacons without a separate
sniffer. Add a monitor interface on the same radio, then run a short scan of
the EAP's channel while `tcpdump` listens. Replace `2437` with the EAP's
frequency and the MAC with its BSSID.

```sh
iw phy phy0 interface add omon0 type monitor && ip link set omon0 up
( tcpdump -i omon0 -vv -e -c 400 type mgt subtype beacon </dev/null >/tmp/bcn.txt 2>&1 & )
for i in 1 2 3; do iw dev phy0-ap0 scan freq 2437 ap-force >/dev/null 2>&1; done
killall tcpdump; ip link set omon0 down; iw dev omon0 del
grep -i "SA:02:aa:bb:cc:dd:01" /tmp/bcn.txt
```

Each line shows the rate the frame was sent at (`6.0 Mb/s`) and the rate list,
with `*` on basic rates. Each scan takes the AP off its own channel for a
moment.

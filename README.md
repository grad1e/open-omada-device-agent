# Open Omada Device Agent

Run your own OpenWrt access point under a TP-Link Omada controller, as if
it were an Omada EAP. Adopt it, set its Wi-Fi and see its clients from the
controller, next to your real Omada gear.

> [!WARNING]
> Unofficial, alpha software. Not affiliated with or endorsed by TP-Link. Try
> it on a lab or home network first.

## Tested devices

| Device | OpenWrt | Shows up as | Notes |
| --- | --- | --- | --- |
| JioRouter AX6000 JIDU6101 | 25.12.6 | EAP683 UR | Main development device |
| JioRouter AX6000 JIDU6J01 (sold as JIDU6201, JIDU6401, JIDU6601, JIDU6701) | 25.12.6 | EAP683 UR | Tested on a JIDU6401 |
| D-Link AQUILA PRO AI M30 A1 | 25.12-SNAPSHOT (OpenWrt U-Boot layout) | EAP650 | Image from eko.one.pl |

Controllers tested: Omada Network Application 6.3.0.112 (software
controller) on all three, and 6.3.14.2 (built into an Omada gateway) on the
JIDU6101. Each device has its own notes in the
[install guide](docs/install-openwrt.md).

The agent only uses standard OpenWrt tools (`uci`, `hostapd`, `iw`, `ubus`),
so other OpenWrt access points will probably work too, but nobody has
checked them yet. If you run it on another device, please open a pull
request with what you changed and what you tested: model, OpenWrt version
and controller version. Fixes and device notes for other hardware are very
welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## What works

- **Setup and adoption:** a setup wizard, one-click adopt, automatic
  reconnect, and factory reset on Forget.
- **Wi-Fi:** SSIDs with WPA2, WPA3, WPA-Enterprise and PPSK, channels, power,
  schedules, VLANs, MAC filtering and rate limits.
- **Guests:** Guest Network and the controller's captive portal.
- **Roaming:** 802.11r, Band Steering and Non-Stick Roaming.
- **Monitoring and tools:** clients, traffic, channel use, Network Check,
  Packet Capture and channel scans.

Not built: mesh, and switch or gateway devices. The agent never installs
TP-Link firmware.

Some features are not fully tested, and a few are off by default. See
**[Feature status](docs/protocol-status.md#features-at-a-glance)** for every
feature, its limits and how it was tested.

## Install

You need an OpenWrt access point, a computer with `git`, `bash` and `ssh`,
and an Omada controller the access point can reach.

The setup wizard asks a few questions and does the rest:

```bash
git clone https://github.com/grad1e/open-omada-device-agent.git
cd open-omada-device-agent
scripts/setup-openwrt.sh
```

Reset the access point to plain OpenWrt and cable your computer to one of
its LAN ports first. The wizard finds out what the access point is, sets a
root password if there is none, writes the settings file (`.env.ap`) and
installs the agent. If the access point has no internet, your computer
downloads its packages. Then the access point goes to factory state like a
new EAP (open `Omada_` SSIDs, DHCP) and reboots. Plug it into your network
and adopt it in the controller. Nothing on the access point changes before
you confirm.

To do each step yourself, follow the full guide:
**[Install on an OpenWrt access point](docs/install-openwrt.md)**.

## How it works

Omada devices talk to the controller over TP-Link's ECSP protocol: UDP for
discovery, then TLS for adoption, configuration and status reports. This
agent implements the access-point side of that protocol from observed
behavior, and turns the controller's settings into OpenWrt configuration.

## Documentation

| Read this | For |
| --- | --- |
| [Install on OpenWrt](docs/install-openwrt.md) | Step-by-step setup, updates, JioRouter notes |
| [Configuration](docs/configuration.md) | Every setting in `.env` |
| [Captive portal](docs/captive-portal.md) | Portal SSIDs with openNDS |
| [Feature status](docs/protocol-status.md) | What is implemented, in detail |
| [Development](docs/development.md) | Running tests and the agent from source |
| [Protocol](docs/protocol-overview.md), [lifecycle](docs/device-lifecycle.md), [architecture](docs/architecture.md) | How ECSP and the code fit together |

## Contributing

Pull requests go to the `develop` branch. Read [CONTRIBUTING.md](CONTRIBUTING.md)
first. It covers device support, testing on hardware and AI-assisted changes.
Report security problems privately as described in
[SECURITY.md](SECURITY.md).

## Credits and license

This is an independently developed fork of
[adryanalencar/open-omada-device-agent](https://github.com/adryanalencar/open-omada-device-agent).
It contains no TP-Link firmware, source code, keys or other proprietary
material. Apache License 2.0; see [LICENSE](LICENSE) and [NOTICE](NOTICE).

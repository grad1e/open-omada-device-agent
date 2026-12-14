# Open Omada Device Agent

Run your own OpenWrt access point under a TP-Link Omada controller, as if
it were an Omada EAP. Adopt it, set its Wi-Fi and see its clients from the
controller, next to your real Omada gear.

> [!WARNING]
> Unofficial, alpha software. Not affiliated with or endorsed by TP-Link. Try
> it on a lab or home network first.

## Built for the JioRouter AX6000 (JIDU6101)

This project is developed and tested on one device:

| | |
| --- | --- |
| Hardware | JioRouter AX6000 (JIDU6101), dual-band Wi-Fi 6 |
| Firmware | OpenWrt 25.12.6 |
| Controller | Omada Network Application 6.3.0.112 (software controller) and 6.3.14.2 (built into an Omada gateway) |
| Shows up as | EAP683 UR |

The agent only uses standard OpenWrt tools (`uci`, `hostapd`, `iw`, `ubus`),
so other OpenWrt access points will probably work too, but nobody has
checked them yet. If you run it on another device, please open a pull
request with what you changed and what you tested: model, OpenWrt version
and controller version. Fixes and device notes for other hardware are very
welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## What works

✅ works · 🧪 built, waiting for a test on a real network · ⏳ not yet · ⛔ not planned

| Area | Status | Details |
| --- | --- | --- |
| Setup | ✅ | Setup wizard (`scripts/setup-openwrt.sh`) or step-by-step guide. A new AP comes up like a new EAP: open `Omada_` SSIDs, DHCP, Pending in the controller. The AP needs no internet: your computer fetches its packages |
| Adoption | ✅ | Shows as Pending, adopts with one click, reconnects by itself after a restart or a lost connection. Keeps the site Device Account the controller sends, so no password goes in `.env`. Finds the controller on the same LAN by broadcast, as an EAP does, so there is no controller address to set. A controller in another subnet is found through DHCP option 138, as with an EAP. A cloud controller cannot find it yet. Forget resets it to factory state as an EAP does: open `Omada_...` SSIDs, DHCP, then a reboot |
| Radios | ✅ | Channel (including Auto), width up to 160 MHz, transmit power, wireless mode, country, client limit, minimum RSSI |
| SSIDs | ✅ | WPA2/WPA3, PMF, per-AP SSID on/off, WLAN schedules (checked while the controller is connected). Adding, editing or deleting one SSID changes only that one |
| OWE (Enhanced Open) | 🧪 | An open SSID plus a hidden OWE one (needs OpenWrt 25.12). Tested: a phone joins the OWE one and a laptop the open one |
| MAC filtering | ✅ | Deny and Allow lists from MAC groups. Tested with a phone: a Deny List drops and refuses it, an Allow List lets only listed devices in |
| Rate control | 🧪 | Set on the AP; not checked on the air yet |
| Fast roaming (802.11r) | 🧪 | Applied to the SSID. A phone roamed from an EAP to the agent with 802.11r on WPA2-PSK. The other direction is not tested |
| Monitoring | ✅ | Clients with IP, name, SNR, rate and join steps, traffic, live channel, channel use and noise floor per radio, temperatures and CPU use per core |
| Configuration Result | ✅ | Each section of a change shows as applied, failed or not supported, as on an EAP. Results lost in a disconnect are sent again after reconnect |
| Guest Network | ✅ | Guest SSIDs keep their clients off private addresses (DNS and DHCP still work), and the controller sees them as guests |
| Client actions | ✅ | Reconnect, Block and Unblock, on every SSID and band. Lock to AP keeps the client off the other APs |
| Tools | ✅ | Locate (blinks an LED), Network Check (ping, traceroute, DNS, ARP), wireless Packet Capture, interference scan |
| Channel Scanning | ✅ | Statistics → Channel Scanning scans every channel and reports channel use and nearby networks; the chart shows both bands |
| Reboot | 🧪 | Reboot from the device list and Reboot Schedule |
| EAP ACL | 🧪 | Deny and Permit rules from SSIDs, networks and IP groups. Rules load on the AP; not yet tested with a client |
| EAP URL filtering | 🧪 | Off by default (`OMADA_CAP_URL_FILTER`). Blocks domains by answering the SSID's DNS queries. Not yet tested by opening a blocked site |
| SSID multicast options | 🧪 | Off by default (`OMADA_CAP_MCAST_MGMT`). Multicast-to-Unicast limit, ARP-to-Unicast and Multicast Filtering. Applied on the AP; not yet tested with a client |
| Conditional SSID Broadcast | 🧪 | Off by default (`OMADA_CAP_SSID_CONDITION`). Pauses an SSID while the gateway or the internet is unreachable. Tested on the lab AP with a blocked ping, not yet with a real outage |
| WLAN Optimization | 🧪 | Optimize Now scans the AP and applies the new channel, width and power. Tested in the lab with an EAP; Adaptive mode not tested |
| IP Settings | ✅ | On by default, as on an EAP; rolls back if the controller can't be reached from the new address, also when the AP reboots during the change |
| IPv6 | ✅ | Dynamic (DHCPv6/SLAAC), Static or off, on an interface of its own; addresses reported to the controller |
| Client rate limits | ✅ | On by default when the kernel supports it; tested with a phone |
| SSID rate limits | 🧪 | Client Rate Limit and SSID Rate Limit of an SSID; on by default with Linux 5.16 or newer. Not yet tested with a phone |
| Fixed-IP reservation | 🧪 | Uses the LAN MAC, so the controller's reservation should match |
| SNMP | ✅ | Optional |
| Disable Hardware Reset | ✅ | Config → General. The reset button does nothing. Recovery mode at boot still works |
| LLDP | 🧪 | Turns on from the controller and sends the AP's controller name; neighbours with an Omada switch not tested yet |
| VLANs | 🧪 | SSID VLANs and the management VLAN on by default, tagged on the LAN ports; the management VLAN rolls back if the controller is unreachable. A phone on an SSID VLAN was tested; an uplink that serves the VLAN was not. An SSID with a VLAN pool of more than one VLAN is refused |
| DHCP Option 82 | 🟡 | Adds Option 82 to client DHCP requests on the SSID (ASCII fields). Tested with a phone. `OMADA_CAP_OPTION82=false` turns it off |
| Captive portal | ✅ | openNDS on a guest network that the agent builds itself (the setup wizard turns this on). Tested with a phone: login page, browsing, and Unauthorize in the controller logs it out |
| Portal guest logout | ✅ | A guest who opens the logout domain (default `portal.tplink.net/portal/logout`) is sent to the controller's Log Out page. Needs a guest network and a portal with Portal Logout on (voucher, local user or RADIUS). Validated on a Jio with a voucher portal. Unauthorize from the controller works too |
| Band steering, Non-Stick Roaming | 🧪 | Use the full `wpad` and `usteer`, which the deploy script installs. Non-Stick requests list nearby APs of the same SSID. In a test with an EAP, a phone accepted one and moved to the EAP |
| WPA-Enterprise with RADIUS | 🧪 | Needs the full `wpad` package. WPA2-Enterprise tested with a phone (PEAP) and RADIUS accounting with interim updates; WPA3-Enterprise not tested yet. RADIUS CoA (Disconnect) tested with a phone on both radios. RADIUS Proxy goes through the controller (tested with a phone and MAC authentication). RadSec is refused |
| RADIUS MAC authentication | 🧪 | Open and WPA-Personal SSIDs, MAC format `aabbccddeeff` with the MAC as password. Other formats, Empty Password and VLAN Assignment are refused. Tested with a phone |
| PPSK without RADIUS | 🧪 | One key per client or group, each key optionally on its own VLAN. PPSK v3 adds the profile's rate limit per client and key expiry (Permanent, Valid Dates, Validity Length, Daily) |
| Dynamic VLAN (RADIUS VLAN Assignment) | 🧪 | WPA-Enterprise SSIDs. hostapd puts each client on the VLAN its RADIUS server names |
| Prohibit Wi-Fi Sharing | 🧪 | IPv4 packets to the SSID's clients get TTL 1, as on an EAP, so a client cannot share the Wi-Fi as a hotspot. Not yet tested with a hotspot on the AP |
| Conditional SSID broadcast | ⏳ | |
| Mesh | ⏳ | |
| Switch or gateway devices | ⏳ | This agent is for access points |
| Firmware upgrade | ⛔ | The agent never downloads or applies TP-Link firmware |

The full list, with the evidence for each item, is in
[docs/protocol-status.md](docs/protocol-status.md).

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

### Set it up with an AI agent

If you use an AI coding agent that can run commands on your computer (Claude
Code, Codex, Gemini CLI or similar), start it in an empty folder and paste
this prompt. The agent runs the wizard with you and helps if a step fails.

```text
Help me install Open Omada Device Agent on my OpenWrt access point.

1. Clone https://github.com/grad1e/open-omada-device-agent and read
   README.md and docs/install-openwrt.md.
2. Tell me to run scripts/setup-openwrt.sh myself in a terminal, from the
   cloned folder. It asks questions and needs my passwords, so don't run it
   for me.
3. When I paste output or an error from the wizard, explain it in plain
   words and suggest one fix at a time, using the install guide.
4. Never ask me for a password, and don't change my Omada controller's
   settings. Show me each command before you run it.
```

## How it works

Omada devices talk to the controller over TP-Link's ECSP protocol: UDP for
discovery, then TLS for adoption, configuration and status reports. This
agent implements the access-point side of that protocol from observed
behavior, and turns the controller's settings into OpenWrt configuration.

## Documentation

| Read this | For |
| --- | --- |
| [Install on OpenWrt](docs/install-openwrt.md) | Step-by-step setup, updates, JIDU6101 notes |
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

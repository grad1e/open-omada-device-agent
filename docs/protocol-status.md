# Protocol Support Matrix

Each feature has its own section below, with one fact per bullet.
To change a fact, edit its bullet. Keep each evidence label (Observed,
Validated, Inferred or Unknown) with the fact it belongs to. A new feature
gets a row in the tables and its own section.

## Features at a glance

The reference implementation targets the ECSP V2 family. It was first built
against Omada Network Application `6.2.14.11` with an EAP110 v4-compatible AP
profile, and has since been validated against Controller `6.3.0.111` with a
dual-band Wi-Fi 6 OpenWrt AP advertised as an EAP model of the same generation
(`OMADA_DEVICE_MODEL`, or `auto` to pick the closest model from the radios;
see the [configuration reference](configuration.md#device-identity)).

✅ works · 🟡 works, with limits or tests left (see its section) · 🧪 built, not fully tested · 🚧 not built · ⛔ not planned

| Area | Status | Details |
| --- | --- | --- |
| UDP discovery / site-scoped discovery | ✅ Working | [Discovery](#discovery) |
| `PRE_ADOPT_REQUEST` handling | ✅ Working | [Pre-adopt](#pre-adopt) |
| TLS management channel | ✅ Working | [Pre-connect](#pre-connect) |
| Legacy V2 mutual Device Account verification | ✅ Working | [Device verification](#device-verification) |
| Device/system negotiation | ✅ Working | [Device negotiation](#device-negotiation) |
| Initial sync | ✅ Working | [Initial sync result](#initial-sync-result) |
| Managed state persistence | ✅ Working | [Pre-connect](#pre-connect) |
| Restart without another manual Adopt | ✅ Working | [Pre-connect](#pre-connect) |
| Managed rediscovery / stale-context recovery | ✅ Working | [Pre-connect](#pre-connect) |
| Periodic device informs | ✅ Working; telemetry in the formats Controller 6.3 parses | [Inform](#inform) |
| Device IP shown in the controller | ✅ `OMADA_DEVICE_IP=local` reports the address used to reach the controller (IPv4 or IPv6) | [Inform](#inform) |
| Radio capability advertisement | ✅ From `iw list`: channels, widths up to 160 MHz, antennas, wireless modes; DFS channels when the regulatory domain supports radar detection | [Device negotiation](#device-negotiation) |
| `SET_REQUEST` acknowledgement | ✅ Applies the supported keys, then reports unsupported ones as an error | [SET](#set) |
| Max clients, RSSI threshold, U-APSD | 🟡 Per radio from Wireless → Advanced; OFDMA is always on (checkbox hidden; OpenWrt has no switch for it) | [Radio advanced](#radio-advanced) |
| Reboot | ✅ The device list's Reboot and Reboot Schedule reboot the AP | [Reboot](#reboot) |
| EAP ACL | ✅ Deny and Permit rules from SSIDs, networks and IP groups, applied with nftables on the SSID interfaces | [EAP ACL](#eap-acl) |
| EAP URL filtering | 🟡 Blocks domains by answering the SSID's DNS queries, IPv4 and IPv6. A phone that uses DNS over HTTPS gets past it | [EAP URL filtering](#eap-url-filtering) |
| Network Check (Tools) | ✅ Ping, Traceroute, DNS Lookup and ARP Table run on the AP with BusyBox; output streams into the controller's Device Output | [Network Check](#network-check) |
| Packet Capture (Tools) | ✅ Wireless capture on one SSID and band with `tcpdump`, downloaded from the controller. Wired capture is refused | [Packet Capture](#packet-capture) |
| IP Settings | ✅ DHCP (with fallback address) or static LAN address, gateway and DNS, with automatic rollback if the controller becomes unreachable; on by default, `OMADA_CAP_IP_SETTINGS=false` turns it off | [IP Settings](#ip-settings) |
| SNMP (Services) | ✅ Location, Contact, v1/v2c community and a read-only SNMPv3 user written to OpenWrt's `snmpd`; snmpd runs only while SNMP is on | [SNMP](#snmp) |
| Site time zone | ✅ The site's time zone and daylight saving become OpenWrt's system time zone (as a UTC offset with daylight-saving rules; zone names are not sent) | [Site time zone](#site-time-zone) |
| LLDP (Services) | 🟡 `lldpd` runs LLDP on the LAN ports while LLDP is on; neighbours are reported to the controller | [LLDP](#lldp) |
| WLAN Optimization | 🟡 Optimize Now sends one background scan; the agent scans every channel off channel with `iw` and reports load, noise and nearby APs. The new channel, width and power plan arrives as normal radio settings. Adaptive mode is not built | [WLAN Optimization](#wlan-optimization) |
| Interference Detection scan | ✅ On-demand neighbour scan with `iw`; shows in Statistics → Interference Detection | [Rogue AP / interference scan](#rogue-ap--interference-scan) |
| Channel Scanning (RF scan) | ✅ Statistics → Channel Scanning scans every channel with `iw` and reports channel use and nearby networks per channel | [Channel Scanning (RF scan)](#channel-scanning-rf-scan) |
| Radio/SSID configuration | 🟡 OpenWrt UCI adapter: SSIDs, wireless mode, channel, width (20–160 MHz), Tx power up to the radio's limit, Auto channel range, Wi-Fi country (`OMADA_WIFI_COUNTRY`, or the site country) | [WLAN/radio config](#wlanradio-config) |
| SSID security | 🟡 WPA-PSK, WPA2-PSK, WPA/WPA2-PSK and WPA2-PSK/WPA3-SAE, PMF and 802.11r; Load Balance advertises 802.11k; site Non-Stick Roaming (802.11v requests sent by the agent) and Band Steering through `usteer` | [WLAN/radio config](#wlanradio-config) |
| MAC filtering | ✅ Deny and Allow lists from MAC groups, per SSID and band, kept across restarts | [MAC filtering](#mac-filtering) |
| Conditional SSID Broadcast | 🟡 Off by default (`OMADA_CAP_SSID_CONDITION`). Pauses an SSID while the gateway or the internet is unreachable. Only some Wi-Fi 7 EAPs have it, and it was not compared with one | [Conditional SSID Broadcast](#conditional-ssid-broadcast) |
| SSID multicast options | 🧪 Off by default (`OMADA_CAP_MCAST_MGMT`). Multicast-to-Unicast limit, ARP-to-Unicast and Multicast Filtering per SSID; not yet tested with clients | [SSID multicast options](#ssid-multicast-options) |
| DHCP Option 82 | 🟡 Adds Option 82 to client DHCP requests on the SSID (ASCII fields), on by default; tested with a phone | [DHCP Option 82 config](#dhcp-option-82-config) |
| WLAN schedule | ✅ Time ranges turn SSIDs off or on, checked once a minute, also while the controller is away | [WLAN schedule](#wlan-schedule) |
| 802.11 Rate Control | 🟡 Minimum and management rates and low-rate beacons (1 Mbps on 2.4 GHz, 6 Mbps on 5 GHz), set per radio (OpenWrt has no per-SSID rates) | [802.11 Rate Control](#80211-rate-control) |
| SSID VLAN configuration | ✅ One VLAN per SSID, or a VLAN pool with the EAP's rule for each client | [SSID VLAN config](#ssid-vlan-config) |
| Management VLAN configuration | 🟡 On by default, with the IP Settings rollback | [Management VLAN config](#management-vlan-config) |
| Client IP/name reporting | 🟡 hostapd association is the source of truth; IPs come from DHCP leases, openNDS and passive DHCP/ARP/NDP/mDNS listening on the bridges; names from DHCP only | [Client telemetry](#client-telemetry) |
| OpenWrt radio/SSID telemetry | ✅ Live channel, width and mode, per-SSID stats and channel utilisation via `ubus`, hostapd and `iw` | [Radio telemetry](#radio-telemetry) |
| Client operations and rate limits | ✅ `ubus` and nftables; rate limits on by default when the kernel accepts the table | [Client operations](#client-operations) |
| LED enable/disable/locate | ✅ Optional sysfs adapter; state survives Locate and agent restarts | [LED config](#led-config) |
| FORGET / forget-no-reset response | ✅ Working | [FORGET](#forget) |
| Captive portal sessions/enforcement | 🟡 openNDS on a routed guest network, which the agent can build itself (`OMADA_OPENWRT_BOOTSTRAP_GUEST`, on in the setup wizard); controller built-in portal and External Portal redirects, free-policy walled garden, session length and client auth state are wired; guest logins by voucher, local user and RADIUS work, and so does guest Log Out (Validated: Jio) | [Captive portal](#captive-portal) |
| `GET_REQUEST` | ✅ Answers `pktCapStatus` (Packet Capture). Any other key gets an unsupported reply | [GET](#get) |
| Notify families | ✅ Replies that the subject is unsupported. The controller sent none to an AP in four days of lab logs | [NOTIFY](#notify) |
| Report family | 🚧 Envelope and protobuf DTOs identified; `reportData` serializer not implemented | [REPORT](#report) |
| Configuration Result | ✅ Each section of a change shows as applied, failed or not supported, as on an EAP. Results lost in a disconnect are sent again after reconnect | [SET](#set) |
| Guest Network | ✅ Guest SSIDs keep their clients off private addresses (DNS and DHCP still work), and the controller sees them as guests | [Guest Network SSIDs](#guest-network-ssids) |
| OWE (Enhanced Open) | ✅ An open SSID plus a hidden OWE one (needs OpenWrt 25.12). Tested: a phone joins the OWE one and a laptop the open one | [WLAN/radio config](#wlanradio-config) |
| WPA-Enterprise with RADIUS | 🟡 Needs the full `wpad` package. WPA2-Enterprise tested with a phone (PEAP) and RADIUS accounting with interim updates; WPA3-Enterprise, a backup server and 802.11r tested with virtual clients. WPA3 192-bit is not tested. RADIUS CoA (Disconnect) tested with a phone on both radios. RADIUS Proxy goes through the controller (tested with a phone and MAC authentication). RadSec is refused | [WPA-Enterprise and RADIUS](#wpa-enterprise-and-radius) |
| RADIUS MAC authentication | 🟡 Open and WPA-Personal SSIDs, all six MAC formats, Empty Password and VLAN Assignment. Tested with a phone and virtual clients. Refused with LDAP, a portal, PPSK or WPA-Enterprise | [WLAN/radio config](#wlanradio-config) |
| PPSK without RADIUS | ✅ One key per client or group, each key optionally on its own VLAN. PPSK v3 adds the profile's rate limit per client and key expiry (Permanent, Valid Dates, Validity Length, Daily) | [PPSK config](#ppsk-config) |
| Dynamic VLAN (RADIUS VLAN Assignment) | ✅ WPA-Enterprise SSIDs and SSIDs with RADIUS MAC authentication. hostapd puts each client on the VLAN its RADIUS server names | [Dynamic VLAN config](#dynamic-vlan-config) |
| Prohibit Wi-Fi Sharing | ✅ IPv4 packets to the SSID's clients get TTL 1, as on an EAP, so a client cannot share the Wi-Fi as a hotspot. Tested with a phone hotspot on a Jio | [Prohibit Wi-Fi Sharing](#prohibit-wi-fi-sharing) |
| IPv6 | ✅ Dynamic (DHCPv6/SLAAC), Static or off, on an interface of its own; addresses reported to the controller | [IPv6 (`lanv6Setting` and `ipv6List`)](#ipv6-lanv6setting-and-ipv6list) |
| Fixed-IP reservation | ✅ Uses the LAN MAC. A Jio on DHCP got its reserved address on the first lease | [Fixed-IP reservation](#fixed-ip-reservation) |
| Disable Hardware Reset | ✅ Config → General. The reset button does nothing. Recovery mode at boot still works | [Disable Hardware Reset](#disable-hardware-reset) |
| Mesh | 🚧 Not built | [Mesh](#mesh) |
| Firmware upgrade | ⛔ Not planned. The agent never downloads or applies TP-Link firmware | [Upgrade](#upgrade) |
| Switch/gateway/OLT device profiles | 🚧 Planned | [Switch profile](#switch-profile) |

The capability table is conservative on purpose. The agent advertises only
components whose lifecycle is understood well enough not to mislead the
controller. On OpenWrt, `OMADA_MAX_SSIDS` is a manual upper bound. When
`iw list` reports no valid multi-interface combinations, the agent caps the
advertised and applied SSID count to one AP interface so hostapd does not fail
the whole radio.

## By message family

This table tracks implementation status, not which numeric message
identifiers are known.

| Family | Status |
| --- | --- |
| [Discovery](#discovery) | ✅ |
| [Pre-adopt](#pre-adopt) | ✅ |
| [Pre-connect](#pre-connect) | ✅ |
| [Device verification](#device-verification) | ✅ |
| [System verification](#system-verification) | ✅ |
| [Device negotiation](#device-negotiation) | ✅ |
| [System negotiation](#system-negotiation) | ✅ |
| [Initial sync result](#initial-sync-result) | ✅ |
| [Inform](#inform) | 🟡 |
| [SET](#set) | ✅ |
| [WLAN/radio config](#wlanradio-config) | 🟡 |
| [SSID VLAN config](#ssid-vlan-config) | ✅ |
| [Management VLAN config](#management-vlan-config) | 🟡 |
| [Client operations](#client-operations) | ✅ |
| [LED config](#led-config) | ✅ |
| [FORGET](#forget) | ✅ |
| [GET](#get) | ✅ |
| [NOTIFY](#notify) | ✅ |
| [REPORT](#report) | 🚧 |
| [Upgrade](#upgrade) | 🚧 |
| [File transfer](#file-transfer) | 🚧 |
| [Remote terminal](#remote-terminal) | 🚧 |
| [Radio telemetry](#radio-telemetry) | ✅ |
| [SSID telemetry](#ssid-telemetry) | ✅ |
| [Client telemetry](#client-telemetry) | 🟡 |
| [Captive portal](#captive-portal) | 🟡 |
| [MAC filtering](#mac-filtering) | ✅ |
| [Per-AP SSID switch](#per-ap-ssid-switch) | ✅ |
| [SSID add, edit, delete](#ssid-add-edit-delete) | ✅ |
| [WLAN schedule](#wlan-schedule) | ✅ |
| [802.11 Rate Control](#80211-rate-control) | 🟡 |
| [Radio advanced](#radio-advanced) | 🟡 |
| [Network Check](#network-check) | ✅ |
| [Packet Capture](#packet-capture) | ✅ |
| [SNMP](#snmp) | ✅ |
| [LLDP](#lldp) | 🟡 |
| [Site time zone](#site-time-zone) | ✅ |
| [IP Settings](#ip-settings) | ✅ |
| [SSH](#ssh) | ⏸️ Not applied by design |
| [Rogue AP / interference scan](#rogue-ap--interference-scan) | ✅ |
| [Channel Scanning (RF scan)](#channel-scanning-rf-scan) | ✅ |
| [Mesh](#mesh) | 🚧 |
| [Switch profile](#switch-profile) | 🚧 |
| [Gateway profile](#gateway-profile) | 🚧 |
| [OLT profile](#olt-profile) | 🚧 |

### Discovery

Status: ✅

- Site-scoped UDP discovery is implemented.
- Broadcast discovery: DISCOVERY goes to `255.255.255.255:29810` with `SO_BROADCAST`, as a real EAP finds its controller. There is no controller address setting. `OMADA_CONTROLLER_HOST` from older versions is ignored with a warning.
  - The agent adopts with the host that sent the `PRE_ADOPT_REQUEST` (the UDP source address), and asks that host for `/api/info` when `header.dest` is missing.
  - The adopting controller's address goes into the state file. A restart reconnects to it over TCP, without a broadcast.
  - If that controller stops answering, managed rediscovery sends each DISCOVERY to the saved address and also to the broadcast address. A PRE_ADOPT from a new address is followed, and the new address is saved. Tested: unit tests only. Whether a controller whose address changed sends PRE_ADOPT to an AP it still lists as adopted is Inferred from the managed rediscovery design, not tested.
  - Removed: the bootstrap reconnect for agents adopted before the state file existed. It needed a set host. Such an AP now starts as a factory device and may need a Forget and a new Adopt (Inferred: not tested; no agent this old is known to be in use).
  - Validated (lab, Controller 6.3.0.112 in Docker on a Mac, the agent on the same Mac as a test AP, no host set): the controller logged the device as discovered on the first broadcast and listed it as Pending with the Mac's LAN address. The PRE_ADOPT came from the Mac's LAN address, the AP adopted on the first Adopt click, and the state file held that address. After an agent restart it reconnected to that address without a broadcast or an Adopt click. The controller logged no errors, only the `CONNECTED_ERROR` status blip at restart.
  - Validated (same lab, after the setting was removed): with a leftover `OMADA_CONTROLLER_HOST=192.0.2.1` the agent logged the warning, broadcast, adopted on the first click and saved the lab controller's address, not 192.0.2.1.
  - Validated (same lab, the Jio on OpenWrt 25.12, on the same LAN as the Mac): after a Forget the Jio broadcast as a factory device, the controller in Docker on the Mac listed it as Pending, and it adopted on the first click. So a LAN broadcast from another host reaches a controller in Docker on a Mac (its UDP 29810 is published on the host).
  - Observed: the home controller (6.3.14.2, a gateway on the same LAN) also listed a broadcasting test AP as Pending. Any controller on the LAN sees the AP, as with an EAP.
  - Not tested: on OpenWrt, and with two controllers that both send PRE_ADOPT (the agent takes the first; the other is not answered while the first session runs, Inferred from the code).
  - The AP's own address in DISCOVERY and INFORM is the source address the kernel picks for the controller (or the broadcast address). It is cached for 60 s. If no address can be found, the agent sends 0.0.0.0 and tries again after 5 s. Tested: unit tests only.
    - Before, it kept 0.0.0.0 for the full 60 s. So a new AP whose first discovery ran before its network was up showed 0.0.0.0 in the Pending list for up to a minute (Observed: JioRouter AX6000 after a wpad swap, lab 6.3.0.112).
  - DHCP option 138: the agent also sends each DISCOVERY by unicast to every IPv4 address in the AP's DHCP option 138 (CAPWAP access controller, RFC 5417), so a controller in another subnet can find the AP. TP-Link documents option 138 for Omada controller discovery. On OpenWrt the deploy script adds `138` to `network.lan.reqopts` and installs `/etc/udhcpc.user.d/open-omada-option-138`, which writes udhcpc's `opt138` hex value to `/tmp/open-omada-agent/dhcp-option-138`. The agent reads it before each DISCOVERY, so a lease that arrives later is used.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): after the deploy, udhcpc ran with `-O 138`. With a simulated option 138 naming the controller's address, a one-shot discovery with a test MAC went out by unicast and by broadcast (tcpdump on the Jio), and the controller logged the test AP as discovered. 0 controller errors.
    - Observed: the first deploy restarted the LAN for about 7 s. The agent's start reloads the network config, which applied the new DHCP request.
    - Not tested: a real DHCP server sending option 138 (the lab router can't be changed; the home Omada gateway can), and a controller that is really in another subnet.
  - On the fallback address (no DHCP answer, so no default route), Linux refuses to send to 255.255.255.255. The agent then sends each DISCOVERY to the subnet broadcast of the management LAN (for example `192.168.0.255`), so a controller on that subnet still finds the AP, as it finds an EAP on 192.168.0.254. Only the management LAN's device is used (`ifstatus lan`), never a guest or client network.
    - Validated (lab Jio, 2026-12-13, cabled only to the Mac, on 192.168.0.254): before, every DISCOVERY failed with `Network unreachable`. After, the log shows each one sent to `192.168.0.255:29810`, and none to the guest network `br-guest`.
    - Not tested: a controller on 192.168.0.x receiving it. The Mac on the cable had no address in that subnet.
  - Limit: a cloud controller still cannot find the AP. An EAP learns that from its own settings or the Discovery Utility.
- Malformed messages are dropped and discovery goes on: a wrong JSON type, a number that is not finite (`1e999`), or a garbled reply while the AP is being adopted. Tested with unit tests.

### Pre-adopt

Status: ✅

- The agent uses the `adoptPort` the controller sends.
- The controller ID comes from `header.dest`. The PRE_ADOPT_REQUEST body has only `mac`, `ip` and `adoptPort` (Inferred from the controller's message class).
- Controller 6.3.14.2 left `header.dest` out (Observed: JioRouter AX6000, a fresh adopt after Forget). With no `header.dest` and no `OMADA_CONTROLLER_ID`, the agent reads `result.omadacId` from `https://<controller>/api/info`, trying port 443 and then 8043. That page answers without a sign-in. It follows `OMADA_TLS_VERIFY` and `OMADA_TLS_CA_FILE`.
  - Validated: `omadacId` from `/api/info` equals the `header.dest` that Controller 6.3.0.112 sends (lab, port 8043). 6.3.14.2 answers on port 443 (home controller).
  - Validated (Controller 6.3.14.2, JioRouter AX6000, no `OMADA_CONTROLLER_ID`): the PRE_ADOPT had no `header.dest`, the agent read the ID from port 443 and the AP adopted on the first Adopt click.
  - If no port gives an ID, adoption stops with an error that says to set `OMADA_CONTROLLER_ID`.
- A controller ID in `header.dest` of the PRE_ADOPT_REQUEST wins over a saved ID and over `OMADA_CONTROLLER_ID`. The controller that sends PRE_ADOPT is the one adopting the AP.
  - Before this fix, an adopted AP kept the old controller's ID when a new controller on the same address adopted it. The new controller then closed every session about 0.2 s after the initial sync, so the AP stayed in "Configuring". Its `server.log` said `disconnect device ... because deviceImage is missing` (Observed: Controller 6.4.0.41 replacing 6.3.0.112 on the same address).
  - With no `header.dest` during managed rediscovery, the agent asks the sending host's `/api/info` instead of keeping the saved ID. If that gives no ID, the saved one is kept.
  - Validated (lab, Controller 6.4.0.41, JioRouter AX6000): with the old ID in the state file, Forget and Adopt in the new controller. The PRE_ADOPT carried the new ID in `header.dest`, the agent adopted with it, both state files were saved with it, and the AP reconnected after an agent restart. 6.4.0.41 sends `header.dest`.
  - Not tested on hardware: the `/api/info` path during managed rediscovery (unit tests only).
- An AP that already holds a wrong controller ID recovers by itself. Its direct reconnect gets through the initial sync, then the controller closes the session before it answers the first INFORM (Observed: 6.3.0.112 and 6.4.0.41). When a session ends that way, the agent reads `result.omadacId` from the saved controller's `/api/info`, at most once a minute. If it differs from the saved ID, the agent moves the state file and the saved Device Account to the new ID and reconnects. The controller accepted that account, since the session got through verification.
  - A session that ends after the controller answered an INFORM does not trigger the lookup. If `/api/info` gives no ID or the same ID, nothing changes.
  - Validated (lab, Controller 6.3.0.112, JioRouter AX6000): with another controller's ID in both state files, the first session was closed right after the sync with no INFORM_RESPONSE. The agent read the right ID, moved both files to it, and the next session got INFORM_RESPONSE about 4 s later. It stayed connected, and an agent restart reconnected with the moved account.

### Pre-connect

Status: ✅

- Handles the first adoption and the `rebuild=1` managed reconnect.

### Device verification

Status: ✅

- Legacy V2 `cipherType=5` branch.
- Which account the agent uses: `admin` / `admin` with no managed state, else the saved site Device Account, else `OMADA_DEVICE_USERNAME` / `OMADA_DEVICE_PASSWORD`.
- The site account comes from `userAccount` in SYSTEM_NEGOTIATION.
  - Observed (lab, Controller 6.3.0.112, test AP): fields `curUsername`, `curPassword`, `newUsername`, `newPassword`. Both passwords are 32 upper-case hex digits, the MD5 of the password. The class also has `curCipher`, `newCipher`, `newSalt`, `compatiblePassword` and three `sp*` fields (Inferred from the controller's message class). They were not sent.
  - The agent saves `newUsername`, `newPassword` and the controller ID to `.omada-device-account-<mac>.json` (mode 600) and uses the hash in place of `MD5(password)`, only with that controller. It never logs the hash. When a new controller adopts the AP, the agent still verifies with the saved account (it is looked up by the saved controller ID), then saves the new controller's account under the new ID.
  - It refuses to save an account with `newCipher` other than 5 or a non-empty `newSalt` (Inferred: those would not be a plain MD5).
  - `userAccount` in a SET is saved the same way, only when the SET is applied (Inferred: the controller sends it when Site Settings → Device Account changes; not seen yet).
  - Validated (lab, 6.3.0.112, the agent running on a Mac as a test AP): adopted with `admin` / `admin`, saved the site account, then reconnected after a restart with `OMADA_DEVICE_PASSWORD` set to a wrong value.
  - Validated (home, Controller 6.3.14.2, JioRouter AX6000 on OpenWrt 25.12): adopted with `admin` / `admin`, saved the site account (mode 600, the controller's ID), then reconnected after an agent restart. So 6.3.14.2 also sends `newPassword` as a plain MD5. The AP's `.env` still held `admin`, which is not the site password.
  - Not tested: changing the site Device Account while the AP is connected.

### System verification

Status: ✅

- The agent checks mutual authentication before it reports success.

### Device negotiation

- Unknown: the controller marks devices on legacy firmware with a "!" and says they will not be supported from controller 6.4. Adoption on 6.4.0.41 works (see below), but whether a Jio shows the "!" was not checked.
Status: ✅

- The agent reports a conservative AP component map.
- `devCap` (mimo, supportRadioMode, supportOFDMA), `radioCap` (mimo, ofdma, mcsLevel, `maxPow` = highest usable channel `mPow` from `iw phy`; the controller's Tx Power range and High/Auto use it) and `channelInfo` (channels, width/band/DFS flags, max power) are built from `iw list` and `iw reg get`.
- Values follow real EAPs of the same Wi-Fi generation (Observed: EAP650 adopt data; Validated: lab adoption as EAP683 UR on Controller 6.3.0.111).

### System negotiation

Status: ✅

- The agent reads the config and version metadata.

### Initial sync result

Status: ✅

- ACK validated.

### Session rebuild

Status: 🟡

- On a managed reconnect the agent sends REBUILD_REQUEST (`0x9000`, body `{"configVersion": N}`) after VERIFY_RESULT_ACK, instead of DEVICE_NEGOTIATION, as an EAP650 does. The controller answers REBUILD_RESPONSE (`0xA000`) with the full config, and the agent applies it like a full-sync SET. It sends no reply, as the EAP650 does not, and goes on with INFORMs.
  - Wire format (Observed: home EAP650 after Force Provision, Controller 6.3.0.112, 2026-12-12): the controller logs "handle v2 rebuild request", marks the AP CONNECTED and sends "v2 rebuild reply[reset=true]". The reply holds the SET keys plus `configVersion`, `errorCode`, `reset`, `timeSetting`, `dst`, `userAccount`, `controllerInfo` and `dhcpSrvChanged`. The EAP650's next INFORM came 16 s later with `cfgResults`.
  - Why: a negotiation takes the controller's adoption path. That path sends an open device panel a radio update with only channel, max rate and Tx power, so the panel showed Mode "802.11undefined" and Channel Width "-" until it was reopened (Observed: home Jio after Force Provision, 2026-12-12). The EAP650 panel kept its mode.
- The agent negotiates instead when it has no saved config version, when its components changed (a full sync is needed), on a first adoption, or with `OMADA_ECSP_REBUILD=false`.
- It also negotiates once when the device facts it reports changed since the last negotiation: `channelInfo`, `radioCap`, `devCap`, `components_v2`, `deviceMisc` (with `customizeRegion`), and the model, model version, firmware and hardware versions. Only DEVICE_NEGOTIATION sends them. The controller builds each radio's channel and width choices from the channel list, and shows the model's region from `customizeRegion` (Observed: home, 2026-12-12; before this, a changed `OMADA_CUSTOMIZE_REGION` kept the old region after a rebuild). Uptime, CPU and memory are left out, as they change all the time. The agent saves a hash of these facts in the state file. Validated (home Jio .8, Controller 6.3.0.112, 2026-12-12): a plain restart rebuilt the session. Setting `OMADA_CUSTOMIZE_REGION` 276 and restarting negotiated, and the controller listed EAP683 UR(EU). Removing it and restarting negotiated again, and it listed EAP683 UR(US). No controller errors. This keeps the config version, so it is not a full sync. A state file without this hash (from before this change) makes the first reconnect after an update negotiate once.
- If the controller rejects the rebuild or does not answer, the agent negotiates on every reconnect for the next hour.
- If the config in the reply fails to apply, the next reconnect asks for a full sync.
- When the reply holds a config, the agent reports its result in the next INFORM's `cfgResults.setResults`, as the EAP650 does. The entry has `errcode` and one `{"errCode": n}` per key of the reply, with SSID and item ids as for a SET, and no `sequenceId` or `configVersion` (Observed: home EAP650, its first INFORM after a Force Provision rebuild, 2026-12-12). A reply with no config gets no entry.
  - Why: without it the controller waited 10 minutes, then marked every feature of the Jio as failed with "Device response timed out. (ErrorCode: ap_-6)" on the Configuration Result page (Observed: home Jio .8, Force Provision at 17:45, failures at 17:55, 2026-12-12).
  - Validated (home Jio .8, Controller 6.3.0.112, 2026-12-12): after a Force Provision at 18:11, the Jio applied `configVersion` 28 and sent the entry in its next INFORM (31 sections, all `errCode` 0, `limits_*` with their entries). The controller logged no errors, and 10 minutes later the Jio was not on the Configuration Result page's Failed list.
- A rebuild gets no SYSTEM_NEGOTIATION, so the agent saves `informInterval` from the last one in the managed state file and uses it on a rebuild, also after an agent restart. A state file from before this change has none: then the agent negotiates once instead of rebuilding, which saves one.
- What the four dropped keys do:
  - `errorCode`: the result. The agent checks it before it applies anything.
  - `reset`: Unknown. The Jio got `reset` 1 with no config (agent restart, version current) and 0 with the full config (Force Provision). The controller's own log line "reset=" is a different flag. It picks whether the controller waits for a config result (Inferred: controller 6.3.0.112 code). No controller error was logged after either reply, but the full config reply was later marked as timed out on the Configuration Result page (see above).
  - `controllerInfo`: the controller's IP, ports, ID and `rollback`. Not used: the agent already follows a controller that moves, through discovery and `/api/info`.
  - `dhcpSrvChanged`: whether the controller's DHCP server changed. Not used: it is for a gateway, not an AP.
- Just after the lab controller restarted, it answered with only `errCode` and `resetConfig` (Observed: lab Jio, 6.3.0.112, 2026-12-14). Their values were not logged; Unknown. The controller closed the session right after, and the next reconnect did a full sync within a second. The agent now treats them like `errorCode` and `reset`: a non-zero `errCode` is a refused rebuild, and the values are logged.
- The agent drops `errorCode`, `errCode`, `reset`, `resetConfig`, `controllerInfo` and `dhcpSrvChanged` before it applies the config. The SET parser does not know them and would fail the whole config.
- Validated (home Jio .5, Controller 6.3.0.112, 2026-12-12):
  - After an agent restart at the current version, the reply held only `errorCode` and `reset`. The controller logged "handle v2 rebuild request" and "status to CONNECTED", with no errors.
  - After Force Provision, the reply held the full config at `configVersion` 20. The open device panel kept Mode "802.11b/g/n/ax mixed" and Channel Width 20MHz.

### Inform

Status: 🟡

- `upTime` as `"<days> days HH:MM:SS"` and `lanInfo.rate` as an integer string (Validated: lab, no controller errors).
- Clients without `rssi` are left out until hostapd reports one.
- With no client at all, the agent sends `clients: []` and `portalAuthClients: []`, as the EAP225 does (Observed: lab, 6.3.0.112). When there are clients but none has an `rssi` yet, both lists are left out, so a client that is still joining does not drop off the controller and come back. Both lists are also left out when the client read fails, or finds no hostapd interface during a Wi-Fi reload, so a failed read does not tell the controller every client left. `portalAuthClients` is left out when no client is logged in to the portal, so a failed openNDS read cannot log guests out.
  - Validated (lab Jio, 6.3.0.112, 2026-12-10): a full `wifi` restart dropped both phones 1 s before an INFORM, and the controller kept listing them. After both phones were kicked and banned, the Jio sent empty lists and the controller dropped its last client about 5 minutes later, as it does for a real EAP.
- Every INFORM sets `needReply` 1, as the EAP225 does. After 6 unanswered INFORMs in a row (about 3 minutes) the agent drops the session and reconnects, so a controller that went away without closing the connection is noticed.
  - Validated (lab Jio, 6.3.0.112, 2026-12-10): every INFORM got an INFORM_RESPONSE, with no new controller errors. With the controller's replies dropped on the Jio for 5 minutes, the agent gave up after 6 unanswered INFORMs (about 3 minutes), kept trying, and was back in session within a minute of the replies coming through again.
- Interval: the agent sends an INFORM every `informInterval.base` × 10 s, from SYSTEM_NEGOTIATION, and a small one about 1 s after each SET reply so the SET's `cfgResults` are not held back. The small one holds only `deviceInfo` and `cfgResults`, as on the EAP225, and the regular INFORMs keep their times (Validated: lab Jio, 2026-12-12, a Network Check ping SET, then an INFORM with only `deviceInfo` 1 s later and the next regular one on time).
  - Wire format (Observed: lab, 6.3.0.112): `informInterval` is a map of steps per INFORM key, for example `{"base": 3, "wSettings_2G": 15, "chanRec": 6, "bSteerRec": 30, ...}`.
  - One step is 10 s (Inferred: the EAP225, given that map, sends about every 30 s, `chanRec` about every 60 s, `wSettings_*` about every 150 s and `bSteerRec` about every 300 s).
  - Without a usable `base` the agent uses 30 s. `OMADA_INFORM_INTERVAL` overrides it.
  - Per key: each key goes out only as often as its value in the map asks, as on the EAP225. With the 6.3 map, `deviceInfo`, `clients`, `portalAuthClients`, `radioAccess` and `lanMCastStat` go in every INFORM (30 s). `wSettings_*`, `ssidStats_*`, `radioTraffic_*`, `lanTraffic` and `connRec` go about every 150 s. `lanInfo` goes in the first three INFORMs of a session and again every 10 minutes (see [Missing lan info for a wired AP](#missing-lan-info-for-a-wired-ap)). `lldp` goes once per session and again when it changes, because `lldpd` may not answer or know the uplink switch at first. A key the map does not name (`rogueApList`) goes in every INFORM. Without a map, every key goes in every INFORM.
  - A collector whose key is not due is not run. So counts kept since the last read (`badfcs`, channel use, `connRec`) cover the whole 150 s, like the EAP225's `badfcs`. `deviceInfo` keeps the last `nf`, `temp`, `txRate` and `rxRate` from the wireless read in between.
  - After a SET that changes SSIDs, `ssidStats_*` can be up to 150 s old until the next radio read. Unknown whether an EAP sends them sooner.
  - The 5-minute charts and the SSID client counts are right with 150 s `wSettings`, `ssidStats` and `radioTraffic` (Validated, see [Radio telemetry](#radio-telemetry)). The EAP225 sends them at the same pace. Unknown: whether a SET can change `informInterval` (the controller has an `InformIntervalConfig`); the agent reads it only at negotiation.
- Observed before the interval change (home, three Jios on OpenWrt 25.12, gateway controller 6.3.14.2, 2026-12-08 20:11 to 2026-12-09 12:36 IST, agent logs sent to a syslog server): about 18,800 INFORMs per Jio, a median 3 s apart, with no gap over 15 s. No agent `ERROR` or traceback. Each Jio reconnected 4 times, at the same minutes on all three, which were deploys.
- Client fields for the controller's client health score (controller 6.3.0.112 health code read with `javap`, Observed):
  - `snr`: the controller scores it only when it is above 0. hostapd reports no SNR, so the agent sends signal minus the noise floor of the channel in use (`iw dev <iface> survey dump`, the `[in use]` entry). If the survey has no noise, `snr` is left out.
  - `rxR`, `txR`: kbit/s. hostapd's `get_clients` reports units of 10 bit/s, so the agent divides by 100.
    - Validated: hostapd 120090000 and 1800000 matched `iw station dump` 1200.9 and 18.0 Mbit/s for the same clients. Before the fix the controller showed a phone's rate as 72060 Mbps.
    - hostapd's rate is the last one used, so an idle phone can show a low rate (18 Mbit/s seen).
    - Observed: the EAP225 also sends its current rate, not a fixed maximum. An idle iPhone 1 m from it, at a steady -28 dBm, showed `txR` 650000, then 702000, 780000 and 866000 kbit/s over 4 minutes in the lab client list. With the phone locked to the EAP225 and moved to a far room (-71 to -78 dBm), the same values fell to 108000 to 390000 kbit/s.
  - `aTime`: how long the association took, in ms. The score is 10 under 2000 ms and drops to 1 at 11000 ms (Observed: controller 6.3.0.112 health code).
    - hostapd's `get_clients` does not report it. So the agent subscribes to hostapd's ubus events on each interface and times each client from its first `auth` or `assoc` request to `sta-authorized` (the end of the WPA handshake). It keeps that value while the client stays connected.
    - Observed: an EAP225 in the lab reported 10 to 90 ms (lab controller health records, 2026-12-05 to 2026-12-07). Inferred: an EAP measures the same span, without DHCP.
    - A client that joined before the agent started, or whose join spans the watcher's 1-minute renewal, has no `aTime` until it joins again.
    - Validated (lab, 2026-12-08, lab Jio, 6.3.0.112): the agent timed three joins at 93, 107 and 2451 ms (the slow one finished its WPA handshake 2 s after associating, while moving between bands). In the next 10-minute health slot both phones on the Jio got `associationTimeScore` 10, with `avgAssociationTime` 515 and 77. In every earlier slot it was -1.
    - Observed (home, three Jios on OpenWrt 25.12, gateway controller 6.3.14.2, 2026-12-08 20:11 to 2026-12-09 12:36 IST, agent logs sent to a syslog server): 57 joins timed, with a median of 25 to 27 ms per Jio. One took 7718 ms, and the rest were under 300 ms.
    - Unknown: how the controller turns the sent values into its average.
  - `pm` and `txT`: the client's Wi-Fi mode and activity. The controller stores `pm` as `wifiMode` and `txT` as `activity` (Observed: controller 6.3.0.112 client code read with `javap`).
    - The `wifiMode` numbers are 0 11a, 1 11b, 2 11g, 3 11na, 4 11ng, 5 11ac, 6 11axa, 7 11axg, 8 11beg, 9 11bea (Observed: the controller's enum).
    - The agent takes `pm` from the band and hostapd's `get_clients` flags `ht`, `vht`, `he` and `eht`. hostapd does not tell 11b from 11g, so a 2.4 GHz client without HT is sent as 11g.
    - `txT` is the bytes per second sent to the client since the previous read, from the same counter as `down`. A client gets no `txT` on its first read or when its counter went down.
    - The EAP225 sent `pm` 5 for an 11ac phone on 5 GHz (Observed, 140 samples). Its `txT` did not follow the 30-second average of its own byte counters, so it is likely a short-term rate (Inferred).
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): four clients got `pm` 5, 6, 4 and 7 (11ac and 11ax on 5 GHz, an 11n smart plug and an 11ax phone on 2.4 GHz), `txT` was 0 to 54 bytes/s for idle clients, and the controller logged no errors.
    - Not tested: how the controller shows them.
  - `vlan`: the VLAN the client is on, or 0 without one. An EAP225 sends the same: 0, the VLAN of the client's PPSK key, or the VLAN it picked from a pool (Observed: lab, 6.3.0.112, 2026-12-15). The controller keeps it as the client's VLAN.
    - The agent takes the SSID's VLAN. A client that hostapd put on its own VLAN (a PPSK key or RADIUS) is on interface `<ifname>.<vlan>`, and gets that VLAN. The kernel lists such a client only there, so before this its connected time and retries were missing too.
    - Validated (lab Jio, OpenWrt 25.12.6, 2026-12-15): two virtual clients (`mac80211-hwsim`) on a hostapd with a key on VLAN 20 and one without. The agent's code read `vlan` 20 and 0, each with its connected time. After the deploy the controller stored VLAN 0 for the Jio's real clients, where it had stored none.
    - Not tested: a real client on a VLAN of the agent's AP, shown in the controller.
    - Known limit: the radio's byte and packet counters leave out clients on their own VLAN (Inferred: they are read from the SSID's interface only).
    - See [Other client keys](#other-client-keys) for the keys the agent does not send.
  - `connRec`: one record per finished join, sent once in the next INFORM, as an EAP does (Observed: the EAP225-Outdoor's INFORMs read on the lab controller, 2026-12-08).
    - Shape: `{ssidTbl: [{index, ssid}], bssidTbl: [], record: [{mac, items: [{rid, ssidIndex, bssidIndex, step, totalDur, errItems}]}]}`. Each `errItems` entry is `{errCode, t, dur, srvDelay, rssi, srvIp}`, with `t` the step's start in epoch ms and `dur` in ms.
    - The top 4 bits of `errCode` name the step and the low bits the result, 1 for success (Observed: controller 6.3.0.112 anomaly code read with `javap`): `0x10000001` authentication, `0x20000001` association, `0x50000001` 4-way handshake.
    - The EAP225 sends all three for an open SSID too, with `bssidIndex` 0, an empty `bssidTbl`, `step` 1 and 0 in `srvDelay`, `rssi` and `srvIp`. The agent copies that.
    - The agent's steps come from the same hostapd events as `aTime`. Authentication takes 0 ms, the association runs from the first `auth` to the first `assoc`, and the handshake from there to `sta-authorized`. A join without an `auth` event has no authentication step.
    - Up to 64 joins wait for the next INFORM, and a lost INFORM loses its records.
    - `step` is the kind of record: 1 a Wi-Fi join, 2 DHCP, 3 the client leaving (Observed: EAP225, 2026-12-09; it matches the order of the controller's step names).
    - Validated (lab, 2026-12-08, lab Jio and EAP225, 6.3.0.112): a phone rejoined the EAP225 (record 0, 11 and 47 ms) and 2 minutes later the Jio (record 0, 8 and 87 ms, sent 1 s after the join). Both records have the same shape, and the controller logged no errors. In the phone's next 10-minute health slot the controller changed `assocTime` and `authTime` from 5 and 47 (an older EAP join) to 9 and 71, between the EAP's and the Jio's values. So it uses the agent's record.
    - Unknown: how it combines two records in one slot.
  - `connRec` for a wrong Wi-Fi password: this is sent too.
    - Observed (EAP225, three wrong tries on a WPA2 SSID): one `step` 1 record per try, with the handshake step `0x50000072` and `dur` about 4040 ms. The low bits 0x72 = 114 are `INCORRECT_PASSWORD` in the controller's code.
    - hostapd sends a `key-mismatch` event for each handshake try with a wrong key (Observed: OpenWrt 25.12 `wpad`, up to 4 per try about 1 s apart, then nothing or `local-deauth`).
    - The agent ends the try at the client's next `auth` or `assoc`, at `deauth`, `disassoc` or `local-deauth`, or after 30 s. Its handshake runs from `assoc` to the last `key-mismatch`, so it is about 1 s shorter than the EAP's (Inferred: the EAP's includes its last retry timeout).
    - A try with a wrong key gives no `aTime`, and the next try starts a new timer.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): three wrong tries from a phone gave three records with `0x50000072` and a handshake of about 3010 ms, then the right try gave a normal record. The controller logged no errors.
    - Unknown: where the controller shows failed joins. For the EAP225's wrong tries as for the agent's, the client health slot kept `connectScore` 0 and `onboardingTimeScore` 10, and the lab's anomaly log had no new events.
  - `connRec` records not sent yet (see [Other `connRec` records](#other-connrec-records)): DHCP, the client leaving, and other failures.
  - `radioAccess`: one entry per radio, `{rid, devNum, probeReqNum, authNum}`, counted since the last INFORM (Observed: EAP225-Outdoor INFORMs on the lab controller, 2026-12-09; the counts start again each INFORM, both radios are listed with zeros when nothing was heard).
    - The controller reads `devNum` as the number of devices around the AP and `authNum` in its client association and connection anomaly checks. `probeReqNum` goes only to TP-Link's usage statistics upload (Observed: controller 6.3.0.112 code).
    - The agent counts hostapd `probe` events for `probeReqNum` and `auth` events for `authNum`.
    - `devNum` is the number of MACs that sent a probe and are not connected to the AP (Inferred: the EAP225 kept `devNum` 0 on its 5 GHz radio while it heard 0 to 40 probes there, which fits probes from its own connected client).
    - A broadcast probe reaches every SSID of a radio, so the agent counts probes on one interface per radio. Only the sender of a probe is read, without parsing the rest of its line. At most 1024 senders per radio are kept between INFORMs.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): the Jio sent `radioAccess` with both radios, and the controller logged no errors. Its counts are lower than the EAP225's in the same room: about 1 probe and 1 device per 3-second INFORM on 2.4 GHz, against about 80 probes and 3 to 4 devices per 30-second INFORM on the EAP.
    - Known limit: hostapd sends a `probe` event only for a probe it answers, so probes that name another network are not counted.
      - Observed (lab Jio, channel 1, 60 s, a monitor interface next to `ubus subscribe`): 104 probe frames in the air, of which 10 asked for any network and 93 named another network (91 of those from one device). hostapd sent 10 `probe` events, from 6 senders against 8 in the air.
      - So `probeReqNum` can be much lower than an EAP's, and `devNum` a little lower. Counting every frame would need a monitor interface running all the time, and the agent does not do that. `probeReqNum` only goes to the usage statistics upload, and `devNum` was close.
    - Not tested: whether the anomaly checks fire from the agent's numbers.
    - Unknown: whether the EAP counts `devNum` the same way.
  - `roamRec`: how clients answered this AP's roam requests, sent when there is at least one. Shape: `[{mac, succCnt, failCnt, items: [{tBSSID, rid, t}]}]` (Observed: EAP225-Outdoor, lab controller message log, 2026-12-09). The EAP sent `roamRec` about every 2.5 minutes, nearly always as an empty list. It held a record three times, each for a phone that left it for the lab Jio: twice `succCnt` 1 with one item naming the Jio's BSSID, `rid` 0 and the time in epoch ms, and once `failCnt` 1 with no items. The controller keeps these as the client's roaming records (Observed: controller 6.3.0.112 client code; each item may also carry `before_rssi` and `after_rssi`). The agent counts the answers to its own Non-Stick roam requests from hostapd's `bss-transition-response` event: accepted is a success, rejected a failure (Inferred: which roams an EAP counts is Unknown; two forced roams away from the EAP225 at low power gave no record). hostapd's ubus event gives `status-code` as true or false, not the number its system log shows (Observed: OpenWrt 25.12 `wpad`, log `status_code=7` with event `true`). An item is added only when an accepted answer names its target BSSID. `rid` is the radio the client was on. Up to 64 clients and 16 items per client wait for the next INFORM. Validated (lab Jio, 2026-12-09, 6.3.0.112): Non-Stick asked a phone at -73 dBm to roam twice, it rejected both (`status_code=7` in the log), and each next INFORM carried `{succCnt: 0, failCnt: 1, items: []}` for it, the same shape as the EAP's failure record. The controller logged no errors. Validated (home Jio .5, Controller 6.3.0.112, 2026-12-12): a phone at -75 dBm accepted a Non-Stick request at 17:56:59 and moved to an EAP650. The INFORM at 17:57:45 carried `{succCnt: 1, failCnt: 1, items: [{tBSSID, rid: 1, t}]}` for it, with no controller errors. The client's Logs, Roaming tab then listed the roam from the Jio to the EAP650 with both signals. It also lists the phone's band changes on the same Jio, which had no roam request, so the controller builds that list from client moves. Unknown: what `roamRec` adds to it. A record can be sent only on the `roamRec` schedule (about every 150 s). Half of the accepted requests seen at home went to the same Jio's other band, so `tBSSID` can be this AP's own other radio. Not sent: `bSteerRec` (band steering records, `[{mac, ssid, count}]` in the DTO). The EAP225 always sent it empty, and the agent has no band steering yet.
  - `lanTraffic`: counters of the AP's wired uplink, `{rxP, txP, rx, tx, rxDP, txDP, rxEP, txEP, rxRP, txRP, uti}` (packets, bytes, dropped and errored packets, each way, and link use).
    - The EAP225-Outdoor sends running totals since boot, `uti` 0 and no `port` (Observed: lab controller log, 2026-12-09). The controller reads all of these keys and `port` (Observed: controller 6.3.0.112 code).
    - The agent reads `/sys/class/net/<port>/statistics` of the uplink port. It sends `uti` 0, as the EAP225 did.
    - The uplink is the wired bridge port the default gateway's MAC is learned on (from `/proc/net/route`, `/proc/net/arp` and the bridge's `brforward` table), so a busy PC on another port is not taken for it. This also works with Management VLAN on, where the default route is on `br-ovlan<id>`.
    - Without that (no default route, gateway behind Wi-Fi), the last uplink is kept while it is up. Else the wired port that is up and has moved the most bytes is used.
    - With no wired port up, `lanTraffic` is left out. Moving the cable to another port moves the counters to that port, so the totals drop.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): the Jio picked `lan1` by its gateway, sent its totals, they matched `/sys`, and the controller logged no errors.
    - Not tested: a cable moved to another port; where the controller shows these numbers.
  - `lanMCastStat`: broadcast and multicast packets received on the uplink, per kind: `{"ARP", "IPV4": {"IGMP", "MDNS", "SSDP", "DHCP"}, "IPV6": {"MLD", "MDNS", "SSDP", "NS/NA", "RS/RA", "REDIRECT", "DHCPv6"}, "other_bcast", "other_mcast"}`.
    - The EAP225 sends running totals (Observed: lab controller log, 2026-12-09), and the controller reads every key for its statistics (Observed: controller 6.3.0.112 code).
    - Linux has no count per kind, so the agent loads its own nftables table `netdev openomada_lan_mcast` with one counter per kind on the ingress hook of the uplink port. The rules only count and accept. They never drop a frame.
    - A firewall reload leaves the table alone (Observed: OpenWrt 25.12). The table is loaded again when the uplink port changes or the agent restarts, which starts the totals from 0.
    - Each frame is counted once, in the first matching kind. Which frames the EAP counts is Inferred: the agent counts frames received from the uplink.
    - Needs `nft`. Without it the key is left out.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): the Jio sent the counts, the controller logged no errors, and the rates were close to the EAP225's in the same LAN (about 1 other broadcast per second on both).
  - `deviceInfo.nf`: noise floor in dBm per radio, in the order 2.4 GHz, 5 GHz, second 5 GHz, 6 GHz, with 0 for a radio the AP lacks.
    - The EAP225 sends `[-109, -101, 0, 0]` (Observed: lab controller log, 2026-12-09). The controller stores the four entries as the noise floor of those bands for its AP statistics (Observed: controller 6.3.0.112 code).
    - The agent reads the noise of the channel in use from `iw dev <if> survey dump`, which it already reads for channel use. A radio with no noise value sends 0.
    - Validated (lab Jio, 2026-12-09, 6.3.0.112): the Jio sent `[-92, -92, 0, 0]` and the controller logged no errors.
    - The controller UI has a "Noise Floor" metric next to CPU, memory and channel use, an "Average Noise Floor" report, and a noise floor chart in one Intelligent O&M incident (Observed: controller 6.3.0.112 UI code). It is not in the device Statistics tab. The Jio's values have not been seen in those views yet.
  - `deviceInfo.temp`: temperatures in whole degrees C, 0 where there is no sensor.
    - The EAP225 sends `[0, 0, 72]` (Observed: lab controller log, 2026-12-09). Its CPU and 2.4 GHz radio share a chip with no sensor, and its 5 GHz radio chip has one, so the agent takes the order to be CPU, 2.4 GHz, 5 GHz (Inferred).
    - The agent reads the CPU from the `thermal_zone` whose type has "cpu" in it, and each radio from `phy80211/hwmon*/temp1_input` of its interface.
    - The controller only passes it to its usage analytics (Observed: controller 6.3.0.112 code).
    - Validated (lab Jio, 2026-12-09): `[55, 69, 58]`, no controller errors.
  - `deviceInfo.cpuDetail`: `{"cpuNum": N, "cpuUtiArray": [...]}`, use per core in whole percent, as the EAP225 sends (`{"cpuNum": 1, "cpuUtiArray": [2]}`, Observed). Read with psutil. Analytics only, like `temp`. Validated (lab Jio, 2026-12-09): 4 cores sent.
  - `deviceInfo.txRate` and `rxRate`: Wi-Fi bytes per second sent and received since the last INFORM, all radios together.
    - On an idle EAP225 they track its `radioTraffic` byte counters: `rxRate` about 3200 to 3800 against 3100 to 3500 B/s from the counters, `txRate` about 700 against 800 (Observed: lab controller log, 2026-12-09, 2.5-minute samples). Busy values jump more than the counters, which fits a rate over each INFORM. So the unit is taken to be bytes per second (Inferred).
    - The controller stores them with the device and uses them for mesh links.
    - The first INFORM after a start, and one after the counters go back, leave them out.
    - Validated (lab Jio, 2026-12-09): 19 and 126 B/s while idle, no controller errors.
  - `radioTraffic_*` `badfcs`: frames with a bad checksum the radio received since the last INFORM.
    - The EAP225's values rise and fall between INFORMs, so it is a count per INFORM, not a total (Observed: lab controller log, 2026-12-09).
    - The agent reads mac80211's total `dot11FCSErrorCount` in debugfs and sends the change since the last INFORM. The first reading after a start is not sent.
    - Validated (lab Jio, 2026-12-09): about 730 per 3-second INFORM on 2.4 GHz, against about 8000 per 30-second INFORM on the EAP225 in the same room.
    - Not sent: `cckphyerror` and `ofdmphyerror` (the Jio's mt76 driver has no PHY error counter; the EAP225 sends real values on 2.4 GHz and 0 on 5 GHz) and `txMulP`/`txMulB` (see Parked work).
  - Unknown: which of `rxR` and `txR` the controller shows as upload and which as download. The agent sends hostapd's `rate.rx` (client to AP) as `rxR`. The UI showed that value as Download, so the direction may be swapped.
  - Lab result (Validated, 2026-12-07, lab Jio, 10-minute slot from 15:10 UTC): both phones on the Jio got `avgSnr` 38 and 25 and `snrScore` 9 and 6. Before, `snrScore` was -1 with no `avgSnr`. `associationTimeScore` stays -1 as expected.
- INFORM also carries the device, the wired LAN, active hostapd clients with DHCP and openNDS details, portal auth clients, hostapd station metrics, OpenWrt `wSettings_*`, `ssidStats_*` and `radioTraffic_*` from the interface counters, when `ubus` is available.

### SET

Status: ✅

- The agent ACKs the envelope and version, and parses the AP domains.
- One-off commands without a version (`rogueApScan`) keep the current version.
- Unsupported keys return a local error instead of fake success, after the supported keys in the same SET are applied (Validated: a SET with `macFilterAssoc` and an SSID change used to leave the SSID unchanged).
- A SET whose `sequenceId` or version cannot be used is refused before anything is applied. Without a usable `sequenceId` the agent cannot send a reply. Tested with unit tests only; no controller was seen sending one.
- Work that failed after the config was saved is run again. Tested with unit tests only.
  - A failed network or Wi-Fi reload fails the SET and is run again about once a minute, or with the next SET. While only the network reload fails, Wi-Fi is not reloaded again. A note in `/tmp/open-omada-reload` keeps a reload that is due over an agent restart. When one batch saved `network` but not `wireless`, the network reload is still due. A batch that was stopped or timed out, or a commit the agent cannot check, counts as failed. The agent reverts what is only staged and runs the reload, because it does not know what was saved. A wrong line does not make `uci batch` fail: it exits 0 and goes on (Observed: OpenWrt 25.12.6). The agent removes that directory and makes it again when another user owns it or can write to it.
  - An nftables table that did not load (ACL, SSID and PPSK rate limits, multicast filter, Prohibit Wi-Fi Sharing) is tried again after 30 s, then after twice as long each time, up to 10 minutes. New rules or a changed interface list are tried at once.
- A failed full sync (`configVersion`) is retried.
  - Observed (lab, 6.3.0.112): the Jio refused a full sync because of a WPA-Enterprise SSID it could not run. The controller did not resend it. The next incremental SET (`configVersionInc` 1) was answered with the old version plus 1, so the controller treated the AP as in sync. An SSID from the failed sync only arrived after Force Provision.
  - Now the agent saves version 0 after a failed full sync, so a restart asks for a full sync. After the next incremental SET that applies, it reconnects and asks for a full sync again. Reporting version 0 at reconnect brings a full sync (Observed, see [Site roaming settings](#site-roaming-settings-wireless-features)).
  - Validated (lab, Controller 6.3.0.112, Jio on OpenWrt 25.12): an SSID with a VLAN pool of `20,21` made a Force Provision full sync (`configVersion` 3) fail, and the agent saved version 0. After the pool was removed, the next incremental SET (`configVersionInc` 1) applied, the agent reconnected 3 s later with version 0, and the controller sent a full sync (`configVersion` 4) that applied. The agent saved version 4 and did not reconnect again. The controller logged no errors, only the `CONNECTED_ERROR` status blip at each reconnect.
  - It retries at most once every 10 minutes, so a full sync that keeps failing does not turn every change into a reconnect. Each retry shows a short disconnect in the controller.
  - A one-off command (`rogueApScan`) does not start a retry.
  - The agent also asks for a full sync when a PPSK write was cut off (see [PPSK v3](#ppsk-v3-rate-limits-and-expiry)).
  - This also works when the full sync at adoption fails. The agent has no version yet, so it answers the next incremental SET from version 0 instead of failing it.
- A few keys are accepted and acknowledged but change nothing on OpenWrt: `controllerSetting`, `ipGroup`, `ipv6Group`, `logSetting`, `ssh`, `rogueApGlobal`, `rogueApSetting` and `userAccount` (saved as the Device Account, nothing to apply). `lldp`, `lanSetting` and the scheduler keys are applied (see their sections).
- Per-section results and config sync (`uiConfigSync` 1.1):
  - The SET reply lists each section it was sent with `{"errCode": n}`, and an SSID section also lists each SSID id: `{"ssid_2G": {"ssid": [{"id": 5, "errCode": 0}], "errCode": 0}}`. This is what an EAP225 replies (Observed: lab controller log, 2026-12-09). SSID rate limits (`limits_2G`, `limits_5G`) come as a list, and their result lists each entry's `id` and `limitType`: `{"limits_2G": {"settings": [{"id": 5, "limitType": 0, "errCode": 0}], "errCode": 0}}`, as the EAP650 reports them after a rebuild (Observed: home, 2026-12-12). The agent used to leave them out. Each section gets the SET's own result, with one exception. When the SET failed only because of keys the agent does not support (unknown or ack-only keys), the agent has applied the other sections first, so those get `errCode` 0 and only the unsupported ones get the error. The SET's `errcode` stays 1. When a port reports an error, every section gets it, since the error can't be tied to one section. Not tested on the controller: unit tests only. Whether an EAP sends a mixed reply like this is Unknown.
  - The agent reports the `uiConfigSync` component at 1.1, as the EAP225 does. With it the controller marks each section listed in a SET reply as applied or failed (Observed: controller 6.3.0.112 code). Sections the controller never sends to the AP show as "not supported" (status INFO) instead of success.
  - `cfgResults` in INFORM: `{"setResults": [<SET reply>, ...]}`. The EAP225 sent it after a reconnect, with the result of a `lanSetting` SET whose reply never reached the controller (Observed: lab controller log, 2026-12-09). The agent keeps each SET reply until the controller answers an INFORM sent after it. TCP delivers in order, so that answer proves the reply arrived. The first INFORM after a SET reply asks for an answer for this reason. Replies still unconfirmed when a session ends are sent in the next session's first INFORM. At most 16 are kept. When an EAP sends `cfgResults` in other cases is Unknown.
  - Validated (lab Jio, 2026-12-09, 6.3.0.112): after the change the controller sent a full sync, and every section in the reply ended as success or "not supported", none as failed or configuring. Then the Jio's packets to the controller were dropped right after a full-sync SET arrived, so its reply was lost. After the drop was lifted, the first INFORM of the new session carried `cfgResults` with that reply, the controller answered it, and later INFORMs left it out. No controller errors.

### WLAN/radio config

Status: 🟡

- An OpenWrt UCI adapter applies basic radio settings and PSK SSIDs.

#### Radio matching

- Radios are matched by their UCI `band` option (`2g`, `5g`, `6g`), not by number, since many boards have radio0 = 5 GHz: the controller's 2.4 GHz settings and SSIDs go to the `2g` radio, and a second `5g` radio (by name order) is 5 GHz-2.
- A SET for a band no radio has is refused, and the radio number is used only when no `wifi-device` has a `band`.
- Telemetry reports each radio under the band in its `ubus` `config.band` by the same rule.
- Once any radio has a band, a radio without one is left out of telemetry, as its settings are refused.
- Startup pruning of stale Auto channel lists uses the same rule, so each 5 GHz radio keeps its own channels.
  - Validated: lab AP (radio0 = 2.4 GHz), a full sync applies each band to its radio and telemetry matches.
  - Inferred (tests only): boards with radio0 = 5 GHz or two 5 GHz radios.

#### UCI values

- Values are written in single quotes with only `'` escaped, so a backslash in an SSID or key is kept (Validated: lab AP, libuci reads them back unchanged).

#### WPA mode, PMF and Security

- WPA Mode, PMF and 802.11r from the SSID editor map to `encryption` (`psk`/`psk2`/`psk-mixed` + `+tkip+ccmp` or `+ccmp`, `sae-mixed`), `ieee80211w` and `ieee80211r`.
  - Observed, lab: `pskVer` 1 WPA-PSK, 2 WPA2-PSK, 3 WPA/WPA2-PSK, 4 WPA2-PSK/WPA3-SAE; `pskCipher` 1 Auto, 3 AES; `pmfMode` 1 Mandatory, 2 Capable, 3 Disable; `fastTransition` {`enable11r`, `mobilityDomain`, `keyRrb`}.
  - Configuration Result still lists PMF as not supported. Inferred: on an EAP the controller ties it to the `mdns` component, which the agent does not report because it has no mDNS support. Observed: lab, 6.3.0.111, the controller sends `pmfMode` anyway and it is applied.
- The SSID's Security (`securityMode`) decides whether a key is used: None (0) is open even if an old key is still sent, WPA-Personal (3, Observed) needs its key, WPA-Enterprise (2, Observed) needs a RADIUS server (see [WPA-Enterprise and RADIUS](#wpa-enterprise-and-radius)), PPSK without RADIUS (4, Observed) needs at least one key (see [PPSK config](#ppsk-config)), and PPSK with RADIUS (5, Inferred from the controller's Security list) is refused rather than created open.

#### WPA-Enterprise and RADIUS

- An SSID with Security WPA-Enterprise (`securityMode` 2) gets its RADIUS servers from the site's RADIUS profile.
- Wire format (Observed: lab, Controller 6.3.0.112):
  - `radiusAuth` {`servers`: [{`ip`, `port`, `pwd`}]}. `wpaServer`, `wpaPort` and `wpaKey` repeat the first server. The agent uses them only when there is no `servers` list.
  - `radiusAccounting` {`enable`: false} when off. When on it has the same `servers` list as `radiusAuth`.
  - `macAuth` {`enable`}. See [RADIUS MAC authentication](#radius-mac-authentication) for its other fields.
  - `wpaVer` 1 WPA, 2 WPA2, 3 WPA/WPA2, 4 WPA3. `wpaCipher` 1 Auto (TKIP+AES), 3 AES. With WPA3: 3 Transition, 6 Only CCMP-128, 4 Only GCMP-256, 5 192-bit.
  - The controller's plain "WPA-Enterprise" mode is WPA1 (`wpaVer` 1). The UI warns that it is not secure.
  - `wpaKeyUpdate`: group key rekey period in seconds, 0 for off (UI range 30–86400).
  - `wpaEntNasid` {`mode`}: 0 Default (MAC), 1 device name, 2 Custom with `nasid`.
- RADIUS profile options (Observed: lab, toggling each one in the LabRadius profile and capturing the SET, unless marked otherwise):
  - Interim Update: `radiusAccounting` gets `updateEnable` and `updateInterval` (seconds, UI range 60–86400). The agent writes `acct_interval`.
  - RADIUS CoA: a new SSID field `radiusCoa` {`servers`: [{`pwd`}]}, left out when off. It has no client address and no port. The agent accepts CoA from the first authentication server, which must be an IP address (Inferred: an EAP accepts CoA from its RADIUS server on the RFC 5176 port 3799). Turn it off with `OMADA_CAP_RADIUS_COA=false`.
    - How it is applied: each SSID section with CoA gets its own hostapd listener on a local port from 3800 up (`dae_client` 127.0.0.1, `dae_port`, `dae_secret`, and `openomada_coa_client` for the real server). The agent listens on UDP 3799, passes each request unchanged to every listener for that server, and sends back the first ACK. If none has the client, it sends back the NAK. Requests from other addresses are dropped.
    - Why (Observed: lab, OpenWrt 25.12.6, `wpad-mbedtls` 2025.08.26): with the SSID on two radios both listening on 3799, a Disconnect-Request dropped the phone and then crashed hostapd, so all Wi-Fi was down for about 25 s. With one listener, a request for a client on the other radio got Disconnect-NAK Session-Context-Not-Found: each listener finds only its own clients. Two listeners on different ports both worked with no crash.
    - Validated (lab, 2026-12-11, phone on RadiusTest with PEAP): through the relay, a Disconnect-Request to port 3799 got a Disconnect-ACK and dropped the phone, once on 5 GHz and once on 2.4 GHz. hostapd kept running (same process IDs).
    - hostapd answered only requests that carry Message-Authenticator. Without it, it sent no reply.
  - Require Message-Authenticator (on by default) and the accounting Timeout are not sent to the AP at all.
  - VLAN Assignment for Wireless sets `dyVlanMode` 1. It is applied for WPA-Enterprise SSIDs (see [Dynamic VLAN config](#dynamic-vlan-config)).
  - RadSec (`radSecEnable` per server, name Inferred from the controller's message classes) is refused. RadSec could not be saved without certificates.
  - RADIUS Proxy is applied (see [RADIUS Proxy](#radius-proxy)).
- The agent writes OpenWrt's `encryption` (`wpa`, `wpa2`, `wpa-mixed` with `+tkip+ccmp` or `+ccmp`; `wpa3-mixed`, `wpa3+ccmp`, `wpa3+gcmp256`, `wpa3-192`), `auth_server` (a list), `auth_port`, `auth_secret`, the same `acct_*` options for accounting, `nasid`, `wpa_group_rekey` and `ieee80211w`.
- WPA3 Transition on 6 GHz is written as WPA3 only, as for WPA3-Personal.
- The default NAS-ID is the AP's MAC as `AA-BB-CC-DD-EE-FF` (Inferred: format a real EAP uses unknown).
- "Follow Device Name" uses `OMADA_DEVICE_NAME`, the name the agent reports at adoption. A name set later in the controller is not used.
- PMF "Disable" is not written for WPA3 modes, since WPA3 needs PMF. WPA3-only modes always get PMF mandatory from OpenWrt.
- With 802.11r on, it writes FT over the air with key holders from the controller's key, or OpenWrt's own derivation when there is none (tests only).
- It is refused, and the SET fails with a message naming the SSID, when:
  - hostapd has no EAP (`wpad-basic`). `OMADA_CAP_WPA_ENTERPRISE` and `OMADA_CAP_RADIUS` default to `hostapd -veap`.
  - the running wpad is an old build that was replaced on disk. This happens after swapping `wpad-basic` for full `wpad`, or upgrading wpad, without restarting it. That hostapd rejects the RADIUS options and the whole radio stays down (Observed: lab, OpenWrt 25.12.6). The agent logs a warning to run `/etc/init.d/wpad restart`.
  - WPA3 192-bit is chosen and `OMADA_CAP_WPA3_ENTERPRISE_192` is off (auto when `hostapd -vsuiteb192` succeeds).
  - there is no server, a server has a bad address, port or secret, or the servers have different ports or secrets. OpenWrt has one port and one secret for all servers of an SSID.
  - accounting is on but no server could be read, or RADIUS MAC authentication is on. MAC authentication is applied on open and WPA-Personal SSIDs only.
  - RadSec is on, CoA is on together with RADIUS Proxy, or CoA is on and `OMADA_CAP_RADIUS_COA` is off. CoA has no password, or the first authentication server is a host name.
  - the interim update period is outside 60–86400.
  - the rekey period or NAS-ID is out of range.
- Secrets are not logged, and the SET body is kept out of debug output. Before this change the debug text of a SET included Wi-Fi keys.
- Validated: lab, Jio AP (OpenWrt 25.12.6, `wpad-mbedtls`), Controller 6.3.0.112, FreeRADIUS 3.2.7 on the lab Mac:
  - A WPA2-Enterprise / AES SSID with a custom NAS-ID and a 3600 s rekey came up on both radios.
  - A phone joined with PEAP/MSCHAPv2: the server sent Access-Accept, hostapd logged EAP success and the 4-way handshake.
  - With accounting on in the RADIUS profile, hostapd sent Accounting-Request Start for the phone.
- Validated (lab Jio, OpenWrt 25.12.6, virtual clients with PEAP, 2026-12-15 and 2026-12-16, with the hostapd settings OpenWrt wrote):
  - WPA3 Only CCMP-128, WPA3 Only GCMP-256 and WPA3 Transition (one client with WPA3, one with WPA2). A wrong password was refused in each mode, and a WPA2 client could not join WPA3 Only.
  - Two authentication servers with the first one dead: the client joined after 51 s, through hostapd's own failover. An SSID with a VLAN pool goes through the agent, which does it in 10 s.
  - 802.11r between two virtual APs, WPA2 and WPA3: the client moved in about 0.5 s, the new AP sent no RADIUS request, and no ping was lost. A client with a VLAN from RADIUS stayed on it.
  - Observed (same test): a client with a VLAN from RADIUS sometimes had its fast move rejected (status 55), because hostapd answered its first message twice. It then tried a full login. Unknown whether this happens on a real radio.
- Not tested: WPA3 192-bit, a roam between two real APs with Enterprise, and how a real EAP formats the default NAS-ID.
- Validated: lab, interim updates. `acct_interval` 120 was written for both radios, RadiusTest stayed up, and the lab RADIUS server received Interim-Update packets for the phone. Interim Update on without an interval is refused.
- Not tested: CoA-Request (change of authorization, not Disconnect), and CoA on an SSID with RADIUS MAC authentication.
- Known limits: CoA is taken from one server only, so with two authentication servers only the first can send CoA. Each request waits up to 1 s per SSID listener that does not answer.

#### RADIUS MAC authentication

- The controller sets it under Network Config > Authentication > MAC-Based Authentication, for the SSIDs chosen there. It sends it in each chosen SSID item as `macAuth` (Observed: lab, Controller 6.3.0.112, an open SSID, incremental SET with `operation` 3).
- Wire format (Observed):
  - `enable`, `authType` (0 RADIUS; LDAP is another choice in the UI, Inferred 1).
  - `ip`, `port`, `pwd` and `radiusServer` [{`ip`, `port`, `pwd`}] from the RADIUS profile.
  - `acctEnable`, `acctIp`, `acctPort`, `acctPwd`, `radiusAcctServer` [...], `acctUpdateEnable`, `acctUpdateInterval` (seconds).
  - `macFmt`: 0 `aabbccddeeff`, 1 `aa-bb-cc-dd-ee-ff`, 2 `aa:bb:cc:dd:ee:ff` (the UI default), 3 `AABBCCDDEEFF`, 4 `AA-BB-CC-DD-EE-FF`, 5 `AA:BB:CC:DD:EE:FF` (Observed).
  - `emptyPwd` (UI "Empty Password": on sends an empty password, off sends the MAC as password), `macFailOver` (UI "MAC-Based Authentication Fallback", for SSIDs with a portal), `requireMessageAuthenticator`.
  - `nasId` only when the NAS ID field is filled in.
- The agent writes the servers as OpenWrt `auth_server`, `auth_port`, `auth_secret` (and `acct_*`, `acct_interval`, `nasid`) on the SSID. For an open or WPA-Personal SSID with a RADIUS server, OpenWrt then sets hostapd's `macaddr_acl 2`: hostapd asks the RADIUS server about each client before it may join (Observed: OpenWrt 25.12 `ap.uc` `iface_ppsk`).
- Validated (lab, Jio AP, OpenWrt 25.12.6, `wpad-mbedtls`): the SET was applied with error 0, and `/var/run/hostapd-phy0.conf` had `macaddr_acl=2` and the lab RADIUS server. No controller errors.
- Validated (lab, 2026-12-11, Android phone, open SSID, Jio AP, RADIUS through the controller's proxy): with the phone's MAC unknown to the lab RADIUS server, each attempt got an Access-Reject and the phone did not join. After the MAC was added as a user (password the same MAC), the phone got an Access-Accept and joined, and the accounting Start was answered.
- Observed (lab EAP225-Outdoor v3, firmware 5.3.2, 2026-12-15): with each of the six formats the EAP sends the client's MAC in that format as User-Name, and the same text as User-Password. With Empty Password on, the password is one block of 16 zero bytes.
- hostapd can only send `aabbccddeeff`, with the same text as password. For another format or Empty Password the SSID's requests go through the agent's own RADIUS server on loopback (the one [VLAN pools](#vlan-pools) use), which writes the name and password as the EAP does and passes the request on. New clients cannot join such an SSID while the agent is stopped. Format 0 with a password goes straight to the server.
- With VLAN Assignment on in the RADIUS profile (`dyVlanMode` 1), a client gets the VLAN the server names. OpenWrt leaves the VLAN options out for open SSIDs, so the agent writes them as hostapd lines. See [Dynamic VLAN config](#dynamic-vlan-config).
- Validated (lab Jio, OpenWrt 25.12.6, 2026-12-16, three virtual clients, with the hostapd settings OpenWrt wrote): format 5, format 0 with Empty Password and format 0 on open SSIDs, and format 1 on a WPA2 SSID, all with VLAN Assignment. The server got the right name and password. A client with a VLAN got an address on it, one without stayed on the SSID's network, and a rejected one did not join.
- Validated (lab Jio, 6.3.0.112, 2026-12-16): an open SSID with Empty Password set in the controller was applied on both radios, and the agent answered with error 0.
- hostapd does not log the ACL reject at its normal log level. Use the RADIUS server's log to see it.
- It is refused, with a message naming the SSID, when:
  - the format is not one of the six.
  - the type is LDAP, the SSID has a portal, or RadSec is on.
  - the SSID is WPA-Enterprise or PPSK.
  - VLAN Assignment is on and `OMADA_CAP_DYNAMIC_VLAN` is off.
  - the server, port or secret is bad, as for WPA-Enterprise.
- When MAC authentication of an open SSID is refused, the agent removes that SSID from the AP, so it does not stay up open with no MAC check. A WPA-Personal SSID keeps its key.
- Turn it off with `OMADA_CAP_RADIUS_MAC_AUTH=false`. It is on when hostapd has EAP (full `wpad`).

#### RADIUS Proxy

- RADIUS Proxy in a RADIUS profile makes the AP send its RADIUS to the controller. The controller's RADIUS Proxy Server (Global > Settings > Server Settings) then forwards it to the profile's server. The controller refuses to save the profile until that server runs (Observed).
- Wire format (Observed: lab, Controller 6.3.0.112): `radiusAuth`, `radiusAccounting` and `macAuth` get `proxyId` (the profile's id, 24 hex digits) and `proxyPort` (the proxy server's port). The real server's `ip`, `port` and `pwd` stay in the SET.
- What the proxy server expects (Observed: Access-Request and Accounting-Request sent by hand with `radclient` to the controller's proxy port):
  - the profile's secret.
  - a TP-Link Vendor-Specific attribute (vendor 11863) with sub-attribute 11 the `proxyId` (text), 12 the real server's address (text) and 13 its port (integer). Without 11 or 12 it drops the request.
  - It forwarded both and relayed the Access-Accept and Accounting-Response back. It also accepted all three sub-attributes in one attribute.
- The agent writes the controller's address as `auth_server` (and `acct_server`) with `proxyPort` and the profile secret. It adds the attribute with OpenWrt's `radius_auth_req_attr` and `radius_acct_req_attr`. OpenWrt joins list items with spaces on one hostapd line, so the three sub-attributes go into one attribute (Observed: OpenWrt 25.12 `common.uc`).
- It works for WPA-Enterprise SSIDs and for RADIUS MAC authentication.
- Validated (lab, Jio AP, OpenWrt 25.12.6): the SET was applied with error 0, and hostapd came up with `auth_server_addr` the controller, port 1912 and the attribute. An Access-Request with the attribute the AP wrote, sent through the controller's proxy port, got an Access-Accept from the lab RADIUS server.
- Validated (lab, 2026-12-11): a phone joined the MAC authentication SSID through the proxy. Access-Reject, Access-Accept and accounting all came back (see [RADIUS MAC authentication](#radius-mac-authentication)).
- Known limits:
  - The attribute names the first server only. With two servers in the profile, the controller does not fail over to the second (Inferred).
  - The controller's address is the one the agent found by discovery. The agent refuses the SSID until it knows it.
  - RADIUS CoA together with Proxy is refused. How CoA reaches the AP through the controller is Unknown.
- Turn it off with `OMADA_CAP_RADIUS_PROXY=false`. It is on when hostapd has EAP.
- Lab note: the controller runs in Docker, so its proxy port must be published to the LAN.

#### OWE

- OWE (Enhanced Open) is Security None with OWE ticked. The controller sends it only to an AP whose adoption `devCap` has `supportOwe: true`. Otherwise it sends plain None (Observed: lab, Controller 6.3.0.112).
- The agent reports `supportOwe` when `OMADA_CAP_OWE` is on (auto when `hostapd -vowe` succeeds and OpenWrt's `ap.uc` has `owe-transition`).
- On 2.4 and 5 GHz the SSID then arrives as `securityMode` 9 with `oweSsidName` `_owe2_<name>` and no `oweEnable` (Observed: lab).
- The SSID config also has `oweEnable`, which the controller may send with `securityMode` 0 on 6 GHz (Inferred). The agent takes either as OWE.
- It is written as `encryption owe` plus `owe_transition 1`. OpenWrt then runs an open SSID with the name and a hidden OWE SSID named `<name>OWE`, and forces PMF on the OWE one (Observed: OpenWrt 25.12 `ap.uc` and `hostapd.uc`).
- This matches the controller's help text, which says an OWE SSID counts as two SSIDs and stays open on firmware without OWE (Observed).
- So an OWE SSID uses two of `OMADA_MAX_SSIDS`. One that does not fit is left out like any other extra SSID.
- The name must be 29 bytes or less, so `<name>OWE` fits in 32.
- Hide SSID is refused, since OpenWrt always broadcasts the open SSID.
- On 6 GHz it gets OWE only, with no open SSID (Inferred: 6 GHz allows no open networks).
- `oweSsidName` is logged but not used, because OpenWrt picks the OWE SSID's name itself (Inferred: a real EAP uses the controller's `_owe2_<name>`).
- The SSID limit (`OMADA_MAX_SSIDS`, reported as `supportSsidNum`) counts per radio.
  - Validated: lab AP (OpenWrt 25.12.6, wpad-basic-mbedtls), Controller 6.3.0.112: each band runs the open SSID and the hidden `<name>OWE` SSID (OWE, `ieee80211w=2`) linked to each other, a phone joined the OWE SSID with PMF, the agent reported the phone under the SSID's name, and the controller logged no errors.
- netifd does not list the open SSID's interface, so the agent finds it among hostapd's ubus objects (`ubus list hostapd.*`) by SSID name, and adds its clients to the client list and SSID stats (Validated: lab, a laptop joined the open SSID and the agent reported it under the SSID's name with a count of 1).
- Reconnect finds the client on the open SSID's interface too (see Client operations).
- With the capability off, OWE SSIDs are refused as before.
- If an earlier agent version already created such an SSID open, the refusal removes its section (also when it is off, since the WLAN schedule could turn it back on) until a SET the agent can apply rebuilds it (Validated: lab AP with a test section; the controller path for Enterprise/PPSK is Inferred, tests only).

#### Wi-Fi key and cipher

- The Wi-Fi key must be 8-63 bytes or 64 characters (Observed: OpenWrt 25.12 `ap.uc`/`hostapd.sh` fail the interface with `INVALID_WPA_PSK` otherwise).
- Unknown: when a bad key fails one interface, whether the other SSIDs on the same radio go down with it.
- A 64-character key must be hex, since hostapd reads it as a raw PSK, and a line break or NUL is refused because hostapd's config is line based (Inferred).
- Such keys are refused without echoing them.
  - Unknown: whether WPA3 clients can join a WPA2-PSK/WPA3-SAE SSID whose key is a 64-hex raw PSK.
- `pskCipher` 2 (TKIP only, not offered by the editor) and other unknown codes are refused.
- A leftover `enable11r` on a WPA-PSK SSID is ignored.

#### 802.11r

- 802.11r on WPA2-PSK and WPA/WPA2-PSK uses `ft_psk_generate_local=1` (each AP derives the FT keys from the PSK).
- On WPA2-PSK/WPA3-SAE it uses `ft_psk_generate_local=0` with `r0kh`/`r1kh` built from `keyRrb`, because OpenWrt reads the key holders only when local generation is off and FT-SAE cannot derive keys locally (Observed: OpenWrt 25.12 `/usr/share/ucode/wifi/ap.uc` and `/lib/netifd/hostapd.sh`).
  - Validated: lab, hostapd runs SAE FT-SAE WPA-PSK FT-PSK, the generated hostapd config holds one `r0kh` and one `r1kh` per radio, and clients connect.
  - Validated (home test, lab controller 6.3.0.112, Jio and an EAP225-Outdoor v3 on fw 5.x): on WPA2-PSK with 802.11r and PMF off, a phone roamed from the EAP225 to the Jio with `auth_alg=ft` and no 4-way handshake. The Jio to EAP direction was not visible, since the EAP225 has no log to read.
  - Observed (same test, WPA2-PSK/WPA3-SAE): the EAP225-Outdoor v3 is Wi-Fi 5 and broadcast only PSK and FT-PSK on that SSID, no SAE. The Jio offered SAE, FT-SAE, PSK and FT-PSK. The phone joined the Jio with a full SAE join (`auth_alg=sae` and a 4-way handshake), not FT, because its key management changed from PSK to SAE. So FT across the two APs needs both to offer the same key management. Roaming between two Wi-Fi 6 APs on WPA3 is not tested.
  - Observed: the phone stayed on the EAP225 until about -84 dBm before it moved to the Jio. 802.11r makes the move fast, but does not make the phone move sooner.
  - Unknown: whether a real EAP uses the same key holders for FT-SAE (see below).

#### Load Balance

- SSID Load Balance (`loadBalance` 0/1, Observed) writes `ieee80211k=1` (neighbour and beacon reports), plus `bss_transition=1` (802.11v) only when hostapd has WNM: `wpad-basic` refuses `bss_transition` and the radio stays down (Observed: lab, wpad-basic-mbedtls 2025.08.26; Validated: 802.11k only, radios up).
- Load Balance itself moves no clients. When usteer runs for site Band Steering, it may steer clients on these SSIDs too (see [Site roaming settings](#site-roaming-settings-wireless-features)). Unknown: how a real EAP picks which clients to move.

#### Channel, width and mode

- The Radios panel shows Mode as "802.11" + inform `wSettings_*.rdMode`, and Channel Width from `bw`. During `wifi reload` the radio status briefly has no `htmode`, and the panel showed "802.11undefined" and "-" (Observed: home Jio after Force Provision, 2026-12-12). The agent now sends the last values it saw.
- `chanWidth` enum codes map to `htmode` (Observed: 2=20, 3=40, 4=20/40, 5=80, 6=20/40/80, 7=160 MHz).
- Auto channel uses ACS limited to `channelRange` and usable channels.
- `OMADA_WIFI_COUNTRY` sets the country at startup. The site country from the controller replaces it (see [Site country](#site-country)).
  - At start, the agent checks that the kernel uses that country before it reads the channel list for the controller. OpenWrt applies the country only when it brings a radio up. A fresh image has its radios disabled, so the kernel stayed on the world domain ("00") and channels 149-165 were left out until the agent restarted (Observed: JioRouter AX6000, OpenWrt 25.12.6). The agent now runs `iw reg set <country>` when the kernel has not switched.
  - Validated (JioRouter AX6000, radios disabled, kernel on "00"): after an agent restart the kernel was on IN and channel 149 was usable before the channel list was read.
- `wirelessMode` codes (3 b/g, 4 b/g/n, 13 b/g/n/ax, 7 a/n, 10 a/n/ac, 16 a/n/ac/ax; Auto = key absent) select the htmode family, capped at the hardware (Validated: lab, b/g → `NOHT`/`hw_mode=g`, a/n/ac → `VHT80`, Auto → `HE`).

### SSID VLAN config

Status: ✅

- On by default on OpenWrt with `uci`. Set `OMADA_CAP_SSID_VLAN=false` to refuse SSIDs with a VLAN.
- The controller sends `vlanId` and `vlanPoolIds` in each SSID (Observed: lab, 6.3.0.112, VLAN 20 by VLAN ID sent `"vlanId": 20, "vlanPoolIds": ["20"]`).
- Picking a LAN network instead (VLAN → Custom → By Network) sends VLAN numbers too, not network IDs (Observed: lab, 6.3.0.112, network on VLAN 23 sent `"vlanId": 23, "vlanPoolIds": ["23"]`, applied).
- An SSID with more than one VLAN has a VLAN pool. See [VLAN pools](#vlan-pools). A pool entry that is not an ID or a range is refused.
- For each VLAN the agent adds bridge `br-ovlan<id>` with one port, `br-lan.<id>`. netifd makes that port an 802.1Q device on top of br-lan, so frames from the SSID leave the LAN ports tagged. br-lan itself is not changed, so this cannot cut the AP off its network.
- The agent reloads netifd before `wifi reload`, so the bridge exists when the SSID joins it.
- When an SSID is changed or deleted, VLAN bridges that no SSID uses any more are removed.
- Validated: lab, an open SSID on VLAN 20 joined `br-ovlan20` on both radios, and ARP sent from the bridge left through `br-lan.20`. Changing the SSID to VLAN 21 removed the VLAN 20 bridge, and deleting the SSID removed VLAN 21. No controller `ERROR` lines.
- Validated with a client (lab AP, OpenWrt 25.12.6, 6.3.0.112, Android phone): a WPA2-PSK SSID on VLAN 20, with a temporary DHCP server on `br-ovlan20` on the AP. The phone joined, got an address from it and answered ping from the AP. Frames sent by the phone itself (ARP, IGMP and mDNS from its VLAN 20 address) left the uplink port tagged with VLAN 20 (`tcpdump` on `lan1`, filtered on the phone's MAC). Setting the SSID back to Default removed the bridge.
  - Not tested: a VLAN 20 network upstream (DHCP and internet from the router), because the lab uplink does not carry VLAN 20.
  - For such a test, note that the OpenWrt firewall drops input on `br-ovlan<id>` (it is in no zone). That does not affect clients, whose traffic is bridged to the uplink, but a DHCP server on the AP itself needs an accept rule.
- DHCP Option 82: see [DHCP Option 82 config](#dhcp-option-82-config).
- Dynamic VLAN: see [Dynamic VLAN config](#dynamic-vlan-config).
- PPSK: see [PPSK config](#ppsk-config).

#### VLAN pools

- SSID editor → VLAN → Custom → By VLAN ID, for example `20,21-22`. Each client gets one VLAN of the pool.
- On by default with `uci` and a hostapd with EAP (the full `wpad` package). Set `OMADA_CAP_VLAN_POOL=false` to refuse it.
- The controller sends the pool sorted, ranges included, and the lowest ID as `vlanId` (Observed: lab, 6.3.0.112): `50,31-35,40` was sent as `"vlanId": 31, "vlanPoolIds": ["31-35", "40", "50"]`.
- How an EAP picks the VLAN (Observed: EAP225-Outdoor v3 firmware 5.3.2, 6.3.0.112, 2026-12-15, 2.4 GHz, a PPSK SSID and a key without a VLAN):
  - The VLAN depends only on the client's MAC. Sort the pool and write out its ranges. Add the first 3 bytes of the MAC to the last 3 bytes, both read as numbers, and divide by the number of VLANs. The remainder is the position in the pool, from 0.
  - This matched all 30 results, from pools of 4 (`31-33,40`) and 7 (`50,31-35,40`) VLANs and 28 made-up MACs. Two clients that joined again got the same VLAN.
  - The VLANs are the ones the EAP reported in INFORM. Tagged frames were not seen, because the lab router drops them.
- What the agent does:
  - hostapd takes a client's VLAN only from RADIUS, a PPSK key or a MAC list. So the agent runs a small RADIUS server on loopback (UDP 18120 and up, one port per SSID) and names it as the SSID's server. It uses the EAP's rule, and `dynamic_vlan` puts the client on `br-ovlan<id>`, as for [Dynamic VLAN](#dynamic-vlan-config).
  - Open, WPA-Personal and PPSK SSIDs: hostapd asks about the client's MAC, and the agent answers with the VLAN. A PPSK key with its own VLAN keeps it (Inferred for an EAP).
  - WPA-Enterprise and RADIUS MAC authentication: the agent passes each request on to the real server and adds the VLAN to its yes. It checks the server's signature first. NAS-IP-Address is the AP's address, not loopback. With VLAN Assignment on, a VLAN from the server stays (Inferred for an EAP).
  - With two servers the agent does the failover. If a server does not answer, hostapd sends the request again after 3 seconds, and the agent gives it to the next server. It tries the first one again after 10 minutes. With a dead first server, a virtual client joined after 10 s (Validated: lab Jio, 2026-12-15).
  - MAC filter: a Deny List is checked before the pool. With an Allow List the agent writes each client's VLAN in the list.
- Validated (lab Jio, OpenWrt 25.12.6, 2026-12-15, four virtual clients, a tagged link with a DHCP server on each VLAN, with the hostapd settings OpenWrt wrote for each SSID): open, WPA2, WPA2/WPA3 (PSK and SAE), PPSK, WPA2-Enterprise (PEAP), a Deny List and an Allow List. Each client got the VLAN of the rule and an address on it. A wrong Wi-Fi key, a wrong password, a client on the Deny List and one not on the Allow List were refused.
- Validated (lab Jio, 6.3.0.112, 2026-12-15): pool `31-33,40` set on a PPSK SSID in the controller was applied on both radios, and the agent answered with error 0.
- Known limits:
  - New clients cannot join such an SSID while the agent is stopped. Clients that are already on it stay.
  - A pool together with a portal, or with OWE transition, is refused.
- Not tested: a real phone, and whether an EAP keeps a PPSK key's or RADIUS server's VLAN when the SSID has a pool.

### DHCP Option 82 config

Status: 🟡

- SSID editor → DHCP Option 82. On by default where the AP has `uci` and `nft`. `OMADA_CAP_OPTION82=false` turns it off, and then an SSID with Option 82 on is refused.
- The SSID item carries `dhcpOp82` (Observed: lab, 6.3.0.112, 2026-12-11, SSID Name as Circuit-ID, AP Radio MAC as Remote-ID, ASCII, delimiter `:`): `{"option82En": true, "option82Format": 0, "delimiter": ":", "circuitId": [4], "remoteId": [2], "siteName": "Default"}`.
- Field codes (Observed, UI order and the capture): 1 Wireless VLAN ID, 2 AP Radio MAC, 3 SSID Type, 4 SSID Name, 5 AP Ethernet MAC, 6 Site Name. `option82Format` 0 is ASCII (Observed), 1 is Binary (Inferred).
- OpenWrt has no setting for it, so the agent does it itself:
  - The SSID section keeps the settings (`openomada_opt82_*`).
  - An nftables netdev table (`openomada_opt82`) drops client DHCP requests (UDP port 67) as they come in on the SSID's interfaces, before the bridge sees them.
  - A packet socket on the same interface gets a copy first. The agent adds Option 82 as the last option, replaces any Option 82 the client sent, fixes the lengths and checksums, and sends the request out through the interface's bridge with the client's MAC.
  - The drop only matches while the interface is in a set whose elements time out after 30 s. The agent renews them every 10 s, so if the agent stops, DHCP works again without Option 82 within 30 s.
- Each field is written as text and joined by the delimiter. SSID Name and Site Name are sent as named. Wireless VLAN ID is the SSID's VLAN, or 1 without one. MACs are written as `AA-BB-CC-DD-EE-FF`, the radio MAC being the SSID interface's MAC. How an EAP writes MACs and VLAN 1 is Unknown (Inferred from how the controller shows them).
- Refused: the binary format, the SSID Type field, unknown field codes, and Option 82 on a portal SSID (its DHCP server runs on the AP, which a request sent out through the bridge never reaches).
- After a `wifi reload` makes an interface again under the same name, the agent opens its socket again and reloads the table within 10 s. The kernel removes a netdev chain when its device goes away. Validated: lab Jio, 2026-12-11. `wifi down radio0; wifi up radio0` gave `phy0-ap1` a new ifindex (165 to 169). The agent opened its socket again, and the table had both chains again.
- Validated (lab Jio, 2026-12-11, with the switch on and Option 82 on a test SSID):
  - The table and the alive set load on both radios' interfaces, the controller logs no errors, and the other SSIDs are not affected.
  - A DHCP Discover built by the agent's code and sent through `br-lan` left the uplink with `Agent-Information (82)`, Circuit-ID the SSID name and Remote-ID the radio MAC, and a valid UDP checksum. The lab DHCP server answered with an Offer.
  - The packet filter passes incoming UDP to port 67 and nothing else.
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-11 20:46, phone on the test SSID on 5 GHz, Wi-Fi turned off and on):
  - Each of the phone's three DHCP Requests left the uplink with `Agent-Information (82)`: Circuit-ID the SSID name, Remote-ID the 5 GHz SSID interface's MAC (`AA-BB-CC-DD-EE-FF`). The lab DHCP server sent an ACK each time, and the phone answered ping.
  - The client's own request did not reach the uplink a second time, so the drop at the ingress hook worked.
  - A client on another SSID without Option 82 sent requests in the same window without the option.
- An EAP225-Outdoor v3 (firmware 5.3.2) gets the same `dhcpOp82`, answers with no error, and adds nothing: a client's DHCP Discover and Request left it without Option 82 (Observed: lab, 6.3.0.112, 2026-12-15, two captures, fields `[4, 1]` and `[2, 5]`). It cannot show the format an EAP writes. A newer model may.
- Validated (lab Jio, 2026-12-15, two virtual clients): both requests of each client reached the DHCP server with Option 82. The client with a key on VLAN 20 sent Wireless VLAN ID 20, the other 1.
- Not tested: a DHCP server that echoes Option 82 (the lab server sent none back).
- Known limits:
  - The server's replies keep the Option 82 it echoes. An EAP may remove it (Unknown).
  - The first client on a VLAN of its own may send its first request without Option 82, because the agent looks for new interfaces once a second.
  - A DHCP server on the AP itself does not see the requests, because they are sent out through the bridge, not up to the AP. The agent is for APs, not routers.
  - The relayed request leaves through the bridge device, so a broadcast Discover also goes back out the SSID it came from. A normal bridge does not send a frame back to its own port.

### Dynamic VLAN config

Status: ✅

- The RADIUS profile's "VLAN Assignment for Wireless Network" sends `dyVlanMode` 1 in each SSID item that uses the profile (Observed: lab, 6.3.0.112). With it, the RADIUS server can put each client on its own VLAN.
- On by default on OpenWrt with `uci` and a hostapd with EAP. Set `OMADA_CAP_DYNAMIC_VLAN=false` to refuse it.
- The agent sets `dynamic_vlan` 1, `vlan_tagged_interface` `br-lan`, `vlan_bridge` `br-ovlan` and `vlan_naming` 0 on the SSID. For a client the RADIUS server puts on VLAN `<id>` (`Tunnel-Private-Group-Id`), hostapd adds the client's interface `<ifname>.<id>` to bridge `br-ovlan<id>`, the bridge [SSID VLAN config](#ssid-vlan-config) uses. If there is none, hostapd creates it with port `vlan<id>` on `br-lan`, and removes both when the last client on that VLAN leaves.
- A client the RADIUS server gives no VLAN stays on the SSID's own network (Inferred from hostapd's `dynamic_vlan` 1). Unknown whether a real EAP does the same or refuses the client.
- Refused: `dyVlanMode` other than 0 or 1 (Unknown meaning), and VLAN Assignment on an SSID without WPA-Enterprise, RADIUS MAC authentication or PPSK. PPSK sends `dyVlanMode` 1 too, for keys with a VLAN.
- Validated (lab Jio, OpenWrt 25.12, wpad-mbedtls 2025.08.26, 6.3.0.112, 2026-12-09): with VLAN Assignment on, the SET for a WPA-Enterprise SSID applied, and hostapd on both radios ran with `dynamic_vlan=1`, `vlan_bridge=br-ovlan` and `vlan_tagged_interface=br-lan`. 0 controller errors. The wpad build has full dynamic VLAN support.
- Validated with a client (same lab, Android phone, FreeRADIUS 3.2.7 returning VLAN 20 for the test user over PEAP): hostapd logged `RADIUS: VLAN ID 20` and `AP-STA-CONNECTED ... vlanid=20`. It created `phy1-ap1.20`, `br-ovlan20` and `br-lan.20`, with both ports in `br-ovlan20`. The phone's frames left through `br-lan.20` (its transmit counter rose), so the uplink carries them tagged with VLAN 20. Turning the SSID off removed all three interfaces. 0 controller errors.
  - FreeRADIUS sends the VLAN in the outer Access-Accept only when the inner reply is copied out. With the default PEAP setup it is not, and hostapd puts the client on the SSID's own network. This is RADIUS server setup, not agent behaviour.
  - Not tested: DHCP and internet on VLAN 20, because the lab uplink does not carry VLAN 20.
- An SSID with a fixed VLAN can share that VLAN with RADIUS or PPSK clients. Validated (lab Jio, two virtual clients, 2026-12-15): one client on an SSID with VLAN 31, the other put on VLAN 31 by its PPSK key. Both got an address on VLAN 31, and the first still reached its gateway after the second left.
  - Before this fix the agent set `vlan_naming` 1. Then hostapd took `br-lan.31` out of the bridge when the second client left, and the SSID lost its network (Observed). An SSID set up by an older version changes with its next SET (Force Provision sends one).
  - hostapd's `vlan<id>` blocks `br-lan.<id>`, because the kernel allows one device per VLAN. So the agent removes it before it gives an SSID or the management VLAN a fixed bridge (Validated: lab Jio, netifd then added its port). Clients that were on that VLAN through another radio may have to join again (Inferred).
- Validated (lab Jio, virtual clients, 2026-12-16): a WPA-Enterprise SSID with its own VLAN 31. A user with VLAN 45 from RADIUS got an address on VLAN 45, and a user without one got an address on VLAN 31. SSIDs with [RADIUS MAC authentication](#radius-mac-authentication) were tested the same way.
- Not tested: Guest Network isolation for clients moved to a VLAN.

### PPSK config

Status: ✅

- PPSK without RADIUS gives one SSID many Wi-Fi keys. Each key may be tied to one client MAC and may put its clients on a VLAN.
- On by default on OpenWrt with `uci`. Set `OMADA_CAP_PPSK=false` to refuse it.
- The agent reports devCap `supportPPSK` 1 and `ppskNum` 128, as EAP model templates do (Observed: controller 6.3.0.112). Without them the controller leaves PPSK SSIDs out of the SET (Observed: lab).
- The SSID item has `securityMode` 4, `dyVlanMode` 1, `pskVer`, `pskCipher`, `pmfMode` and `ppsk` `{"psks": [{"pwd": ...}]}`. Each entry may also have `mac` and `vlan` (Observed: lab, 6.3.0.112, a profile with 2 keys and one key on VLAN 20).
- The agent writes one OpenWrt `wifi-station` section per key: `iface` is the SSID's section, `key` the key, `mac` the client (00:00:00:00:00:00 for any client) and `vid` the VLAN. OpenWrt writes them into hostapd's `wpa_psk_file`. The SSID itself gets no main key. A key with a VLAN uses the same `br-ovlan<id>` bridges as [Dynamic VLAN config](#dynamic-vlan-config).
- Stations of an SSID are deleted and written again each time the SSID is rebuilt, and deleted with the SSID.
- `dyVlanMode` 1 comes with every PPSK SSID, even when no key has a VLAN (Observed: lab). The agent turns on dynamic VLAN for the SSID only when the dynamic VLAN capability is on. Without it, PPSK still works for keys without a VLAN.
- Refused: PPSK with RADIUS (`securityMode` 5), WPA3 (`pskVer` 4), 802.11r, 6 GHz (OpenWrt uses SAE there and skips the PSK file), no keys, more than 128 keys, a key OpenWrt would reject, a bad MAC, a VLAN outside 1-4094, and a key with a VLAN when the dynamic VLAN capability is off. Errors name the key's position, never the key.
- Validated (lab Jio, OpenWrt 25.12, wpad-mbedtls 2025.08.26, 6.3.0.112, 2026-12-09): the PpskTest SSID with 2 keys applied on both bands. Each band's PSK file had 2 entries. An Android phone joined with the first key and the handshake completed. It rejoined by itself after a Wi-Fi reload. With VLAN 20 on the second key, joining with that key logged `Assigned VLAN ID 20 from wpa_psk_file` and `AP-STA-CONNECTED ... vlanid=20`, and created `phy1-ap1.20` and `br-ovlan20`. The phone got no address, because the lab has no DHCP on VLAN 20. 0 controller errors.
- Force Provision with this SSID reloads Wi-Fi, and the lab Jio did not answer ping for about 25 seconds. It did not reboot.
- Validated (lab Jio, OpenWrt 25.12.6, 2026-12-15, six virtual clients from `mac80211-hwsim`, hostapd with the settings the agent wrote for PpskTest and a test key file of 128 keys):
  - A key without a VLAN, a key on VLAN 20, a key tied to the client's MAC and the last of the 128 keys all joined.
  - The tied key from another MAC, and a wrong key, were refused.
  - The VLAN 20 client got its DHCP address over a tagged link from a server on VLAN 20. The others got theirs from the untagged network.
- Not tested: internet on a PPSK VLAN through a real router.
- Rate limits and expiry come only with PPSK v3, below.

#### PPSK v3 (rate limits and expiry)

- On by default when PPSK is on, `nft` is installed and the kernel is 5.16 or newer (the netdev egress hook; OpenWrt 23.05 has 5.15). Set `OMADA_CAP_PPSK_V3=false` to turn it off. The agent then reports no `ppskV3` component and gets the keys in the SSID, as above, without limits or expiry.
- The agent reports component `ppskV3` 1.0. The controller then sends the keys in SET `ppskV3`, and the SSID's `ppsk` holds only `{"psksProfileId": <id>}` (Observed: lab, 6.3.0.112, 2026-12-10).
- Wire format (Observed): `{"ppskV3": {"ppsks": [{"id", "operation", "ssidId", "psks": [{"psk", "pmk", "vlan", "downLimit", "upLimit", "expiration"}]}]}}`. A full sync sends every profile with `operation` 1. A profile edit sends the whole profile with `operation` 3, together with `ssid_2G` and `ssid_5G`. A key without a VLAN has no `vlan`. `ssidId` is the SSID's `id`.
- Rate limit and expiry are set once per profile in the UI and copied into every key (Observed). `downLimit` and `upLimit` are in Kbps: 3 Mbps arrived as 3072, 2000 Kbps as 2000. 0 is no limit.
- `expiration` (Observed unless noted): `{"type": 0}` Permanent. `{"type": 2, "start", "end"}` Validity Length: epoch seconds, `start` when the key was made and `end` that plus the length (5 hours gave 18000 s). `{"type": 3, "dayStart", "dayEnd"}` Daily: seconds since midnight (05:07-07:04 gave 18420-25440). Type 1, Valid Dates, is `start` and `end` in epoch seconds (Inferred: controller code; not captured). The agent treats a type it does not know as permanent, so it never locks clients out.
- A key on a VLAN is refused when an existing portal SSID uses the profile, also when the SET carries only the profile. Such a SET is also refused when the AP's SSIDs cannot be read. The keys of a profile sent alone are written to the SSIDs that use it, and clients are disconnected when a key is gone. A deleted profile leaves its SSIDs with no known key. The controller was not seen to send a profile alone (Inferred case, tested with unit tests and the real `uci` on a copy of the lab Jio's config).
- Before the SSIDs are written, the agent creates `<state file>.resync`. It removes the file once the profiles are saved. When the agent is stopped in between, when nobody can tell if the wireless commit happened, or when the profile file cannot be written, the file stays. While it is there, the agent asks the controller for a full sync: on its next connect it reports config version 0, and after a SET it reconnects at once (at most once every 10 minutes). Only a full sync that is applied and saved removes it. Until then the AP keeps the keys that are in its wireless config. A `.staged` file from an older agent version also leads to a full sync. A change of rate limits alone reloads nothing. Tested with unit tests. Validated (lab Jio, 6.3.0.112, 2026-12-17): with the file planted and the agent restarted, the agent negotiated with config version 0, the controller sent the full config (`configVersion` 60), the profile was saved and the file removed. The wireless config stayed the same, and the controller logged no errors.
- The agent saves every profile once its SET is checked (`OMADA_PPSK_STATE_FILE`, mode 0600, as it holds the keys) and fills each SSID's keys from its profile before the SSID is written. A later SSID edit, or an agent restart without a full sync, uses the saved profile. A full sync replaces the list; `operation` 2 removes a profile (Inferred). An SSID whose profile the agent does not have is refused rather than created open. The SET checks every key of the profile, also keys that become active only later, because the expiry check below writes them without checks of its own.
- Expiry: only the keys active now are written as stations. The SSID section gets `openomada_ppsk_profile` and `openomada_ppsk_active` (the active key numbers, such as `0,1`). Once a minute the agent compares that with the time now. When it changes, it writes the stations again and reloads Wi-Fi. When a key was removed, about 5 seconds later it disconnects every client of that SSID through hostapd `ubus`, because it cannot tell which key a client used. Clients with a valid key join again. Daily uses the AP's local time, which follows the site time zone.
- When no key of a profile is active, the SSID keeps one random 63-character key that is never shown or sent anywhere. The SSID stays on the air, and no client can join. With no key at all, hostapd would not start the SSID. The random key is saved, so a restart does not change it.
- Rate limits: the profile's limit applies to each client of the SSID sections the agent wrote with that profile (`openomada_ppsk_profile`), by MAC, in the nftables netdev table `openomada_ppsk_rates`. An SSID that leaves PPSK loses the limit when it is rebuilt. A per-client meter (`update @set { ether saddr limit rate over N bytes/second }`) gives each client its own limit, so no client list is needed. Upload is counted on ingress of the SSID interfaces and download on egress. A key with a VLAN puts its clients on an interface hostapd adds, such as `phy1-ap1.20` (Observed), so the table also hooks those that exist, and is rebuilt when one appears. Broadcast and multicast frames are not limited. Kbps convert to bytes as for per-client limits (`kbps * 1000 / 8`). If keys of one profile ever had different limits, the lowest is used. A background check loads the table again whenever the interfaces change (name or ifindex), as for the EAP ACL. A per-client limit from the client's own Rate Limit applies too, and the lower one wins.
- The SET reply lists each profile: `{"ppskV3": {"errCode": 0, "ppsks": [{"id", "errCode"}]}}` (Inferred: controller reply class; it also has `errmsg` and `ssidId`, which the agent leaves out).
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): after the deploy the full sync sent `ppskV3` and the agent wrote both keys of PpskTest from the profile, the second on VLAN 20, on both bands. hostapd's PSK files had 2 entries each. The rate table loaded with 2000 Kbps down and 3 Mbps up on `phy0-ap1` and `phy1-ap1`. The state file was mode 0600. Daily 00:00-01:20: at 01:20:50 the once-a-minute check wrote `none` on both bands, and each PSK file kept one random key, with both SSIDs still on the air. Daily from 01:26: the SET wrote `none`, and at 01:26:52 the check wrote both keys back, with no disconnect. Setting Permanent and the Default limit removed the rate table. 0 new controller errors (only the restart's `CONNECTED_ERROR`).
- Validated (phone test, lab Jio, 6.3.0.112, 2026-12-10): a phone joined PpskTest with a key from PPSK v3. With the profile at 2000 Kbps down and 1000 up, a speed test gave 1.9 Mbps down and 1 Mbps up. With Daily ending at 23:14, the agent wrote `none` on both bands at 23:14, the phone dropped at that minute, and it could not join again ("wrong password"). Set back to Permanent, the keys were written again and the phone joined. The Wi-Fi reload had already dropped the phone, so the agent's own disconnect found 0 clients.
- Not tested: a key that expires while another key of the same profile stays active.

#### SSID rate limits

- On by default when `nft` is installed and the kernel is 5.16 or newer (the netdev egress hook), as for PPSK v3. Set `OMADA_CAP_SSID_RATE_LIMITS=false` to turn it off.
- The agent reports component `ssidRateLimit` 2.1. The controller sends `limits_2G` and `limits_5G` only to an AP with `ssidRateLimit` 1.0 or later, and the SSID Rate Limit entries only with 2.1 or later (Inferred: controller code). Both arrive with 2.1 (Observed: lab, 6.3.0.112, 2026-12-10).
- The UI: an SSID's Advanced Settings → Client Rate Limit Profile and SSID Rate Limit Profile, each Default, Custom or a profile, with a download and an upload limit.
- Wire format (Observed): each key is a list for one band, with two entries per SSID: `{"id": <SSID id>, "enable", "downLimit", "upLimit", "limitType"}`. `limitType` 0 is the Client Rate Limit, 1 the SSID Rate Limit. A full sync lists every SSID, with `enable` false when there is no limit. An SSID edit sends only that SSID's entries, with `ssid_2G` and `ssid_5G`. Custom 3000 Kbps down and 1500 up arrived as 3000 and 1500. Mbps is sent as Kbps times 1024 (Inferred: controller code).
- The agent refuses a `limitType` it does not know.
- Client Rate Limit: each client of the SSID gets its own limit through a per-client meter, as for PPSK v3. SSID Rate Limit: one limit for all clients of the SSID on that band of this AP. What a real EAP counts is Unknown. Both are in the nftables netdev table `openomada_ssid_rates`, on the SSID's interfaces and the per-VLAN interfaces hostapd adds. Upload is counted on ingress, download on egress. Broadcast and multicast frames are not limited. Kbps convert to bytes as for per-client limits (`kbps * 1000 / 8`). Excess traffic is dropped. A client's own Rate Limit and a PPSK v3 limit apply too, and the lowest wins.
- The agent saves the limits in `.omada-ssid-rates-<mac>.json`, because an SSID edit sends only that SSID. A full sync replaces them. A background check loads the table again when the interfaces change, as for PPSK v3.
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): with a Custom Client Rate Limit of 3000 Kbps down and 1600 up and a Custom SSID Rate Limit of 20000 Kbps down on PpskTest, the SET got error 0. The table had a per-client meter of 375000 and 200000 bytes/s and an SSID limit of 2500000 bytes/s on `phy0-ap1` and `phy1-ap1`. After the table was deleted and the agent restarted, it came back from the saved file. 0 controller errors.
- Validated (phone test, lab Jio, 2026-12-10): with a Client Rate Limit of 3000 Kbps down and 1600 up, a phone measured 2.9 Mbps down and 1.6 Mbps up. With only an SSID Rate Limit of 5000 Kbps down, it measured 4.8 Mbps down, and upload was not limited.
- Validated (simulated clients, same setup as the [EAP ACL](#eap-acl) test, 2026-12-15): with an SSID Rate Limit of 10 Mbps down and 6 up, one client got 9.5 down and 5.8 up. Two clients at once got 9.5 down and 5.8 to 5.9 up together. A client on another SSID was not slowed. Not tested with two real Wi-Fi clients.

### Management VLAN config

Status: 🟡

- On by default on OpenWrt with `uci`. Set `OMADA_CAP_MANAGEMENT_VLAN=false` to refuse it.
- The controller sends `{"managementVlanEnable": "on", "managementVlanId": 30}` when a LAN network is picked under the AP's Config → General → Management VLAN, and `{"managementVlanEnable": "off"}` with no ID on every full sync while it is off (Observed: lab, 6.3.0.112).
- The agent moves `network.lan` to bridge `br-ovlan<id>`, the same bridge an SSID on that VLAN uses, with port `br-lan.<id>`. The AP's address, firewall zone and IP Settings stay on `lan`, so its traffic leaves the LAN ports tagged.
- SSIDs without a VLAN move to a new interface, `openomada_untagged`, on br-lan, so they stay untagged, as on an EAP (Inferred: an EAP keeps them untagged).
- The old device is saved in `network.lan.openomada_mvlan_device`. "off" puts everything back only when that option is there, so a full sync does not touch an AP the agent did not change.
- `network.lan` must be on br-lan, and `OMADA_OPENWRT_LAN_INTERFACE` and `OMADA_OPENWRT_LAN_BRIDGE` must keep their defaults (`lan`, `br-lan`). If not, the agent refuses the setting.
- If `uci show network` fails during an SSID change, the agent keeps SSIDs without a VLAN on `openomada_untagged` when the current SSIDs are there.
- With the VLAN on, br-lan carries the uplink too, so openNDS is never started on it.
- The change uses the IP Settings rollback: the agent answers the SET first, copies the network and wireless config, and puts them back after 3 minutes if it cannot reach the controller. It then does not apply the same change again until the AP reboots.
- The watchdog puts back the whole wireless config. If an SSID or radio changes in those 3 minutes and the rollback then runs, that change is undone too.
- Validated: lab, OpenWrt 25.12.6, uplink without VLAN 30. Setting VLAN 30 moved the AP's address to `br-ovlan30` (port `br-lan.30`) and the AP dropped off the network. Both SSIDs stayed on br-lan (bridge membership checked during the change; their clients were still connected after the rollback). After 3 minutes the watchdog put the network and wireless config back, the agent reconnected, and no VLAN device was left. Setting Default afterwards changed nothing. No controller `ERROR` lines.
- Validated: same lab, agent restarted 25 seconds after the change. After the restart, `network.lan` stayed on `br-ovlan30` and both SSIDs stayed on `openomada_untagged`. The watchdog still put the config back after 3 minutes. On reconnect the controller sent VLAN 30 again, and the agent did not apply it, as expected after a rollback.
- Validated (home Jio, OpenWrt 25.12.6, Controller 6.3.0.112, 2026-12-12): the uplink carried VLAN 20 (ER605 network on VLAN 20 with DHCP, switch ports tagged). With the AP on DHCP, setting Management VLAN 20 moved its address to `br-ovlan20`. It got a VLAN 20 address from the ER605, reached the controller through the router, and kept the change. The SSID without a VLAN stayed untagged on `openomada_untagged`, and a phone on a VLAN 20 SSID stayed connected. Setting Default put the AP back on `br-lan` with its old address, and the change was kept. No controller `ERROR` lines.
- A full sync with the VLAN on left `uci show network`, `uci show wireless` and both files byte for byte the same (Validated, same test). The agent still logs `changed=True` and reloads the Wi-Fi on every full sync. The first full sync after the change did change the files, but what changed is Unknown (no copy was taken before it).

### Client operations

Status: ✅

#### Reconnect

- Reconnect/deauth through hostapd `ubus`: the agent finds the interface that has the client among `ubus list hostapd.*` (every SSID and band, including the open SSID of an OWE pair), unless `OMADA_HOSTAPD_UBUS_IFACE` names one.
- A client on no interface is treated as already gone.
- The agent reports the `clientAct` component (1.1, Inferred from the controller's component table).
- Without it the controller sends no client actions (Observed: lab, 6.3.0.112).
  - Validated: lab, Reconnect on a laptop on the open SSID of an OWE pair disconnected it on that interface and it rejoined.
- The component also makes the controller send Block, Unblock and Lock to AP.

#### Block and Unblock

- Block bans the MAC in hostapd on every interface (`del_client` with `ban_time`), so the client cannot join any SSID on any band, and Unblock lifts it.
- No setting is needed.
- hostapd checks the ban on probe, authentication and association and answers "unable to handle new station" (Inferred: OpenWrt 25.12 hostapd `src/ap/ubus.c`).
  - Validated: lab (OpenWrt 25.12.6, `wpad-basic-mbedtls`, controller 6.3.0.112), Block banned a phone on all 6 interfaces and it could not rejoin any SSID.
  - After a `wifi reload` the bans were back on the new interfaces within about 25 seconds with only the 30 second check.
  - With the hostapd start watch, after `wifi down` and `wifi up` each interface was banned in the same second hostapd logged `AP-ENABLED`.
  - After an agent restart the bans were back within 5 seconds.
  - Unblock lifted them and the phone rejoined.
- hostapd keeps bans in memory only and each one ends after about 33 minutes, so the agent saves the list to `.omada-client-blocks-<mac>.json` and puts it back after an agent restart and after a `wifi reload`.
- It bans the list on each hostapd interface as soon as the interface's ubus object appears (`ubus listen ubus.object.add`; Validated: lab with `wifi down` and `wifi up`, see above, and with an SSID edit from the controller, where both bands were recreated and banned in the same second hostapd logged `AP-ENABLED`), and checks every 30 seconds as a fallback.
- `OMADA_CLIENT_BLOCK_INTERFACE` is removed. Its nftables rule matched `iifname` in a bridge table, which never loads on OpenWrt without kmod-nft-bridge (Observed: OpenWrt 25.12), so Block and Unblock failed when it was set.
- Broadcast and multicast MACs are refused.

#### Lock to AP

- Lock to AP (client Config → Lock to Wireless Device) uses the same bans.
- The controller sends operation 6 (LOCK_TO_AP_BLOCK) to each AP the client is not locked to, and operation 7 (LOCK_TO_AP_UNBLOCK) when the lock ends.
- It treats an AP as able to do this when it reports `clientAct` 1.1 or later (Inferred: controller code).
- When the lock is set, the AP the client is locked to gets nothing (Observed: lab, 6.3.0.112, the lock was saved and the Jio got no SET).
- The agent keeps Block and Lock to AP apart in the same state file, so ending one does not lift the other, and Lock to AP adds no nftables rule.
  - Validated: lab (Jio plus a second test agent on a Mac, controller 6.3.0.112), locking the phone to the second AP sent `clientOperation` `[6]` to the Jio, which banned the phone on all 4 interfaces and dropped it.
  - Ending the lock sent `[7]` and the bans were lifted.
- The controller also puts the current lock (operation 6) in an AP's full config sync, so it comes back after an agent restart or Force Provision (Observed).
- A full sync (`configVersion`) lists every current lock for this AP as operation 6 and never sends operation 7. With no lock it has no `clientOperation` key (Inferred: controller 6.3.0.112 code; Observed: lab).
- So on a full sync the agent lifts every Lock to AP ban it does not list. Block entries are left alone.
  - Validated: lab (Jio plus the second test agent, 6.3.0.112).
  - With the phone locked to the second AP, a forced full sync carried `[6]` and the ban stayed.
  - With the Jio agent stopped (controller showed Heartbeat Missed), ending the lock sent nothing to the Jio.
  - When the agent came back, the controller sent a full sync with a new config version and no `clientOperation`, and the agent dropped the ban from its file and from every interface.
  - Before this change the ban stayed.
- Operation 10 (LOCK_ALLOW) lifts a Lock to AP ban on this AP.
  - The controller code has a path that sends it to the AP a client is locked to, but the lab never saw it. With the phone locked to the Jio, a forced full sync and a Force Provision had no `clientOperation` (Observed). The same was true with the phone connected to the Jio when it was locked and during the Force Provision (Observed: lab, 6.3.0.112).
  - So what makes the controller send operation 10 is Unknown.
  - Ending that lock sent `[7]` to the Jio itself (Observed).
- A full sync does not list a lock whose target AP is offline (Observed: home test, lab controller 6.3.0.112).
  - The phone was locked to an EAP225, and the Jio got `[6]` and banned it.
  - With the EAP225 unplugged and shown disconnected, a Force Provision on the Jio sent a full sync with no `clientOperation`. The agent logged "full sync: dropped 1 Lock to AP ban(s)", and the phone joined the Jio 10 s later.
  - So while the target AP is offline, the client can join the other APs. A real EAP gets the same full sync, so it likely does the same (Inferred). The agent needs no change.

#### Random MACs

- Block and Lock to AP match the MAC address only.
- Many phones and laptops use a random MAC for each network, and newer privacy modes change it from time to time, so such a client can come back under a new MAC and get past the ban (Inferred: vendor behavior).
  - Observed: lab, a locked Android phone rejoined under a new random MAC.

#### Rate limits

- Clients → a client → Config → Rate Limit sends `clientRateConfig` once the agent reports the `clientRateLimit` component (1.0).
- A change sends `action` 0 with only that client. A full config sync sends `action` 1 with every limited client. `down` and `up` 0 mean no limit (Observed: lab, 6.3.0.112, two clients, profiles in Kbps and Mbps).
- A full config sync with no limited client leaves `clientRateConfig` out (Observed). The agent then clears its saved list, so a limit removed while the AP was away does not stay.
- `down` and `up` are in Kbps (Validated: lab, a phone limited to 2048 down and 1024 up measured 2 and 1 Mbps).
- The agent keeps every client's limit, merges each change into it and saves the list in `.omada-client-rates-<mac>.json`. A reconnect sends no limits and a reboot empties the kernel table, so the list is loaded again at start (Validated: lab, two clients kept their limits after one changed, and after the table was deleted and the agent restarted).
- Limits are an nftables `bridge` table matched by MAC only: upload in prerouting, download in postrouting, so clients on a routed guest bridge are limited too. Excess traffic is dropped, not queued.
- The earlier rules matched `iifname` and never loaded on OpenWrt: the bridge family needs kmod-nft-bridge for interface matches, and OpenWrt does not install it (Observed: OpenWrt 25.12).
- On by default when `nft -c` accepts such a table. `OMADA_CAP_CLIENT_RATE_LIMITS=false` turns it off.

#### Portal Unauthorize

- Portal Unauthorize (Authorized Clients → Unauthorize) sends `clientOperation` with operation 3 once per SSID and band, then operation 2 (Observed: lab, 6.3.0.112, `[3,3,3,3,2]`).
- The agent logs the client out of openNDS (`ndsctl deauth`) on operation 3, so it gets the portal page again. It drops the client off Wi-Fi, and clears its conntrack entries, on the operation 2 that follows. Waiting for 2 lets a guest's own Log Out page get its answer (see [Guest logout](#guest-logout-portal-logout-domain)).
- Before, only the Wi-Fi drop was done and the client came straight back still logged in (Observed).
  - Validated: lab Jio, the phone was gone from openNDS within 2 seconds.

### LED config

Status: ✅

- A sysfs brightness adapter applies `led.enable`. Without `OMADA_LED_*_PATH` the agent uses the status LED the device tree names (alias `led-running`, else `led-boot`). Validated (lab Jio, 2026-12-09, no LED lines in `.env`): the agent found `red:status`, and Locate on and off from the controller set the trigger to `timer` and back to `none` with brightness 1.
- An optional trigger adapter applies `led.locate`, written in the order Linux LED rules need so the LED keeps its On/Off state after Locate (Validated: lab, Controller 6.3.0.111).
- `wifiControlLed` is still rejected.

### FORGET

Status: ✅

- `FORGET_REQUEST` and its no-reset variant are ACKed, and both clear the local reconnect state.
- `FORGET_REQUEST` (the resetting kind) also resets the AP to factory state, as an EAP does (`OMADA_CAP_FACTORY_RESET`, on with OpenWrt, `factory_reset.py`). A few seconds after the answer, the agent:
  1. Applies a factory SET through the normal SET path: a full sync with one open SSID per band, `Omada_2.4GHz_<last 6 of MAC>` and `Omada_5GHz_<...>`, bridged to the LAN. Every SSID the controller made is removed, with its PPSK, portal, VLAN, schedule and MAC filter settings.
  2. Sets the LAN to DHCP with the EAP's fallback 192.168.0.254/24, and turns the management VLAN off. This skips the IP Settings rollback, because there is no controller to confirm against. The reboot applies it.
  3. Deletes the files that keep controller settings: ACL, URL filter, client blocks, client and SSID rate limits, PPSK, roaming, Wi-Fi country and the Device Account. The Device Account goes back to the one in `.env`.
  4. Reboots. Rules loaded at run time (ACL, URL filter, rate limits) are gone after it.
- It keeps the OpenWrt root password, SSH, the agent, its `.env` and other OpenWrt interfaces (Rule 5).
- `FORGET_REQUEST_NO_RESET` keeps everything, as its name says.
- After the reboot the agent sends discovery with `isFactory` true, as before.
- Validated (lab Jio, Controller 6.3.0.112, 2026-12-13): Forget at 21:09. The Jio rebooted and was back at the same address about 2 minutes later. Only `Omada_2.4GHz_<last 6 of MAC>` and `Omada_5GHz_<...>` were on air, open. The LAN was on DHCP with the fallback, and only the wireless state and the device MAC files were left. The controller listed it as Pending, and Adopt with admin / admin brought back the site's SSIDs. No errors on the Jio or the controller.
- Radios go back to defaults too: on, Auto channel from every channel, full power (no `txpower`), and the band's default width in the radio's own mode (20 MHz on 2.4 GHz, 80 MHz on 5 GHz, 160 MHz on 6 GHz; OpenWrt's defaults, Inferred to match an EAP). The country stays.
- The LAN's DHCP server is turned off too (`dhcp.lan.ignore`, no DHCPv6 or RA), as an EAP never hands out addresses.
- Not done: the time zone, LED, SNMP and LLDP settings stay until the controller sends them again. The factory controller id (MD5 of `default`) is not sent; the agent's discovery with empty ids already shows as Pending.
- Fresh install: `scripts/deploy-openwrt.sh --factory-reset` (and the setup wizard) runs the same reset after installing, so a new AP comes up like a new EAP. The script first checks that the agent runs, and leaves the AP as it is if not. See [docs/install-openwrt.md](install-openwrt.md).
  - Validated (lab Jio, 2026-12-13, runs 1 and 2): `firstboot` to plain OpenWrt 25.12.6, cabled only to the Mac, no internet. The install took about 3.5 minutes, fetching 57 packages through the Mac. After the reboot: LAN on DHCP, DHCP server off, only the two open `Omada_` SSIDs on air, fallback 192.168.0.254 after 30 s, and discovery to `192.168.0.255`.
  - Run 3 (after the fix below): all 60 packages installed on the first try. The Jio then hung at the factory reboot: no reply on the cable for over 8 minutes, LED solid red. After a power cycle it came up in the right factory state. Two more factory resets on it rebooted by themselves in about 60 s. Cause Unknown (the logs were lost with the power cycle). The script and the install guide say to power-cycle an AP that is not back within 3 minutes.
  - Validated (same Jio, then cabled to the lab router): it got its address by DHCP and showed as Pending (discovery reached the controller in Docker through the DHCP option 138 file, see Discovery). Adopt worked with admin / admin, the site SSIDs and Device Account came back, INFORMs were answered, and neither side logged an error.
  - The first two runs missed 3 packages, because apk pads short counters (`( 1/50) Installing ...`) and the script read the name by position. Fixed. The script also retries the fetch once if the install fails.
  - Not tested: the offline fetch with `opkg`. It is not supported: the AP needs internet there.
- What a real EAP225 does after a Forget:
  - A Forget click sends `FORGET_REQUEST` (type 16384), the resetting kind. A real EAP then resets to factory defaults. The lab EAP225 came back with two open SSIDs, `Omada_2.4GHz_<last 6 of MAC>` and `Omada_5GHz_<...>`, with no encryption (Observed: lab, Controller 6.3.0.112, EAP225 5.3.2, 2026-12-12).
  - Second Forget, 2026-12-13 (Observed: lab EAP225, Controller 6.3.0.112, captured from the lab Jio on the same LAN):
    - The controller sent `FORGET_REQUEST` and logged `isResetConfig=true`. The EAP's managed SSIDs were gone 30 to 50 s later, and it was back on the LAN after about 25 s.
    - It asked for an address with a fresh DHCP Discover, not a renew, and got its old lease back. The request asks for option 43 and option 138 (the controller address), sends option 60 `Omada Wireless EAP225-Outdoor`, and sends the host name `<model>-<MAC>`.
    - About 85 s after the Forget it began UDP discovery to 255.255.255.255 port 29810, every 10 s. The body has `isFactory` true, its IP address and netmask, the name `<model>-<MAC>`, and the factory controller id `c21f969b5f03d33d43e04f8f136e7682` (the MD5 of `default`) in `dest` and `controllerSetting`.
    - At the same time it started the open `Omada_5GHz_<...>` SSID again.
    - So a reset EAP takes DHCP, and its discovery tells the controller which subnet it is on. If no DHCP server answers, an EAP falls back to 192.168.0.254 (the default shown in its IP settings, Inferred: not tested).
    - It did not show as Pending on the lab controller, because Docker on the Mac does not pass LAN broadcasts on. A small relay on the lab Jio sent its discovery to the controller as unicast with the EAP's own source address. The controller then listed it as Pending, and Adopt worked with no password typed.

### GET

Status: ✅

- The agent answers `pktCapStatus` (see [Packet Capture](#packet-capture)). For any other key it sends a correlated `GET_RESPONSE` that marks the key as unsupported.

### NOTIFY

Status: ✅

- The handler replies to v1/v2 notify requests unless `nre=1`.
- There are no handlers for specific payloads yet.

### REPORT

Status: 🚧

- The ECSP identifier and the `Report.reportData` envelope are known.
- AP client report protobuf DTOs were identified (`MonitorMessageDTO`, `ComponentDTO`, `ApClientReportDTO`, `WirelessClientDTO`), but the exact `reportData` string serializer used by device-side REPORT is not implemented yet.

### Upgrade

Status: 🚧

- Not implemented.

### File transfer

Status: 🚧

- Not implemented.

### Remote terminal

Status: 🚧

- Not implemented.

### Radio telemetry

Status: ✅

- `wSettings_*` with the operating `ch`/`bw` from `iw dev <if> info`, `rdMode` (e.g. `a/n/ac/ax mixed`), `txPower` as `"<n>dBm"`, `txR` (the radio's top PHY rate at that width, as text such as `"866.7Mbps"`), and `busyUti`/`txUti`/`rxUti`/`interUti` from `iw survey dump` between informs (Validated: lab UI shows mode/channel/width).
- `radioTraffic_*` `txRP` (the clients' `tx retries`) and the client part of `rxDP` (`rx drop misc`) come from `iw station dump`, as running totals per radio.
- `radioTraffic_*` byte, packet, drop and error counters are the kernel's interface counters (`/sys/class/net/<ifname>/statistics`), summed over the radio's AP interfaces. They only grow while an interface is up, as a counter should. Before, the agent summed the current clients' counters, which dropped each time a client left. Without sysfs it falls back to that sum. The counters start again from 0 when Wi-Fi reloads an interface. Validated (lab Jio, 2026-12-09, 6.3.0.112): the controller's debug log showed `radioTraffic_5G` tx 354,646,148, and sysfs read 354,686,653 a few seconds later. 0 controller errors.
- Validated (lab Jio and EAP225, 6.3.0.112, 2026-12-15, read from the controller's database and log): the controller stores the same chart fields for both APs, one point every 5 minutes. It splits a radio's packets into client packets and multicast. For 15 of the 16 points from 20:35 to 21:50 (the one at 21:20 had no retries to match it by) the two added up exactly to the difference between two of the Jio's `radioTraffic_5G` reports, and the retries matched exactly too. The traffic bytes in the chart are a little lower than the radio's, as they leave multicast out.

### SSID telemetry

Status: ✅

- `ssidStats_*.id` is the controller SSID id (uci `openomada_ssid_id`), `-1` for SSIDs it does not manage (Validated: lab).
- `ssidStats_*.bssid` is the SSID's MAC. netifd reports it only when `macaddr` is set, so the agent falls back to the interface's sysfs address, as an EAP225 always sends one (Observed). `clntNum` leaves out stations hostapd still lists with `assoc: false` (unit tests only). With two clients on the lab Jio the controller stored 1 on 2.4 GHz and 1 on 5 GHz, as `iw` listed (Validated, 2026-12-15).
- Also sent: OpenWrt SSID and client counts, the BSSID in Omada MAC format, optional interface counters and hostapd traffic counters.

### Client telemetry

Status: 🟡

- Active hostapd stations are reported with RSSI, SNR, rate and traffic, plus the IP and host name from DHCP and the portal state from openNDS.
- Stale clients that only DHCP or openNDS still list are filtered out.

#### Client names

- The agent learns names from DHCP only (option 12), as OpenWrt does. mDNS and ARP packets give only addresses.
- The controller takes `name` from each AP's INFORM and keeps one host name per client. A non-blank `name` from any AP replaces it.
  - With a missing or blank `name`, the name the controller shows stays as it was, but the stored `hostname` field is removed (Observed: lab, 2026-12-08).
  - A user alias set in the controller is never replaced by an INFORM (Observed: controller 6.3.0.112 client code; `name` is `ClientStats.deviceName`).
  - So when the agent has no good name it leaves `name` out.
- Before this fix the name changed as a phone roamed between the AP and an EAP. A vivo phone showed as "V2514", "Android_<random>" and "JMDNS-192-0-2-122" (Observed: lab walk tests, 2026-12-06). Two causes (Validated in the agent's code):
  - An mDNS name replaced a DHCP name five minutes after the DHCP packet, the same rule used for addresses. A phone renews its lease only hours apart, so the mDNS name won after each renewal.
  - An Android app using the JmDNS library announces `JMDNS-<ip with dashes>`. After a roam the phone keeps its address and sends no DHCP to the new AP, so that name was often the only one the AP heard.
- First fix (PR 117): skip mDNS names that contain the sender's address or look like a MAC, and let a worse name replace a better one only after 24 hours.
- That was not enough. An Android phone announces a new random mDNS name, `Android_` and 8 characters, on each join and every few minutes: 4 names in 3 minutes (Observed: lab, vivo phone, 2026-12-08 tcpdump). After an agent restart, the controller host name for that phone went from its DHCP name to `Android_<random>` and then to another `Android_<random>` within 2 minutes (Observed: lab controller 6.3.0.112 Mongo `client.hostname`).
- Now: names come from DHCP only. mDNS gives only addresses. When the agent has not seen the DHCP name (after a restart or a roam), it sends no name and the controller keeps the last one. This matches OpenWrt, which shows names only from its own DHCP leases. Whether a real EAP uses mDNS names is Unknown.
- Validated (lab Jio, controller 6.3.0.112, 2026-12-08): the restart test repeated with this change. For 3 minutes no `Android_<random>` name reached the controller. The client's shown `name` stayed (`OnePlus-Nord`, a client with no alias), while the stored `hostname` field was removed from its Mongo `client` record once the agent sent no name. So the controller keeps the shown name but not the host name field (Observed).
- Not tested: the home walk test, AP → EAP → AP, watching the name in the controller.
- Known limit: a device that never sends a DHCP name (some Macs and IoT devices) shows no name from the agent. A device that sends a DHCP name only at join shows its name after its next join or lease renewal. An alias in the controller pins a name.

### Captive portal

Status: 🟡

- openNDS enforcement, free-policy walled garden, TP-Link EAP External Portal query redirects, `clientConfig.unauth`, and client-state reporting are available on OpenWrt.
- Hosted portal UI and Controller `/hotspot/extPortal/auth` submission are external to the agent.
- The portal page is on the controller's portal port. SYSTEM_NEGOTIATION carries it in `controllerSetting` as `portalHttpPort` and `portalHttpsPort` (Observed: 18088 and 18843 from a Docker controller, home, 6.3.0.112, 2026-12-12). The agent saves both with its session state and uses them for the openNDS redirect. Before, it always used 8088, and a phone on a Jio got "connection refused" from the controller.
- The SET that adds a portal SSID carries only the SSID, with no portal policy or portal list (Observed: home, Controller 6.3.0.112, 2026-12-12). A full sync with no portal SSID leaves openNDS alone. So after a move to a new controller, openNDS kept the redirect to the old one. The agent now keeps the portal policy from the last full sync and rebuilds openNDS with the current controller when a portal SSID arrives (unit test; hardware check below).
- Validated (home Jio, Controller 6.3.0.112 in Docker, 2026-12-12, No Authentication portal, one phone): the phone joined the portal SSID on a Jio, saw the controller's portal page, logged in, and browsed. openNDS marked it Authenticated, and the controller's `EVENT_PORTAL_AUTH` reached the agent. This needed the two fixes above.
- Validated (lab Jio, Controller 6.3.0.112, 2026-12-16, one Android phone): a Hotspot portal with Voucher, Local User and RADIUS on one open SSID. The phone logged in with each one and browsed. openNDS got the session length from the controller: 8 hours for the voucher and for RADIUS, and the user's own expiry date for the local user. Not tested with a phone: Simple Password, SMS, Form Auth and LDAP.
- A portal SSID with a VLAN is refused: a fixed VLAN, a VLAN from RADIUS, or a VLAN on a PPSK key. openNDS only listens on the portal network, so clients on a VLAN bridge would get online with no login page. An SSID an older agent set up this way is removed when the controller sends it again, with or without a password. A portal SSID that is already on the portal network stays as it was. An SSID with a password that had no portal yet is removed too when a portal and a VLAN are set together. The check was run on the lab Jio without writing (2026-12-17). The removal is tested with unit tests only. Not built: a portal on a VLAN, which would need openNDS on each VLAN bridge.
- An External LDAP Server portal arrives as the SSID's `portal` true and `authType` 15, with no `ldap` key (Observed: lab Jio, 2026-12-12). The agent applied it. Not tested with a phone.

- openNDS 10.3.1 can stop answering `ndsctl` (Observed: lab Jio, 2026-12-16, about 21:59 to 22:08, starting about a minute after a guest logged out). It logged "Socket is not ready for communication", and `ndsctl` hung or said "ndsctl thread is busy". Why is Unknown. The agent then waited 120 s before each INFORM.
  - The agent now gives each `ndsctl` call at most 10 s. When openNDS does not answer, it checks for new guests again after 60 s instead of 2 s.
  - Tested (lab Jio, 2026-12-16): with a stand-in on the openNDS control socket that never answered for 100 s, INFORMs went out every 30 to 40 s and the controller answered them.
  - After 2 minutes without one good answer (a timeout or "busy"), the agent restarts openNDS. It does so at most every 10 minutes, and never on the AP's uplink.
  - Validated (lab Jio, 2026-12-16): openNDS was frozen with `kill -STOP`, with a temporary port on `br-guest` in place of a portal SSID. The agent restarted it after 130 s. procd needed another 70 s to kill the frozen process, and openNDS was running again 3 min 39 s after the freeze. INFORMs kept going out.
  - Validated (lab Jio, 2026-12-16, one Android phone, No Authentication portal): a logged-in guest gets access back without a new login. After the restart openNDS knows no guests. It adds a phone when the phone next asks for a plain HTTP page. The agent then asks the controller, which still knows the guest. The phone had access 6 s after its first request. Until that request the guest has no internet (Inferred).

#### Guest network

- With `OMADA_OPENWRT_BOOTSTRAP_GUEST=true` the agent builds `br-guest`, network `guest` and its DHCP. It also adds a firewall zone that allows only DHCP, DNS and the openNDS port to the AP, forwarding to the `lan` zone, and a `nat` section (MASQUERADE for the guest subnet; the `lan` zone is not changed).
- Existing guest sections are only added to.
- It refuses to build it when:
  - the uplink is unknown;
  - the subnet is narrower than /24, overlaps an address on the AP or holds the controller;
  - `guest` already exists on another device;
  - or no zone holds `lan`.
- It removes what it created if a step fails or the uplink or the route to the controller changes afterwards.
- Portal SSIDs use `guest` only once it exists.
  - Validated: lab Jio (OpenWrt 25.12, fw4), Controller 6.3.0.112, starting from no guest network.
  - The agent built every section, openNDS ran on `br-guest`, a phone on the portal SSID got a `10.77.0.x` lease, was Authenticated and its traffic went through the NAT rule.
  - Validated (lab Jio, 2026-12-09): the refusals for a bridge that is the LAN, a subnet narrower than /24, a subnet that overlaps the LAN, and a network name already on another device. Each logged its warning and left `network`, `dhcp` and `firewall` byte for byte the same.
  - The agent's guest sections have fixed names, so a guest network built earlier for another name, bridge or subnet owns them. The agent now refuses to build a second one instead of rewriting them.
    - Observed before the fix (lab Jio, 2026-12-09): with `OMADA_PORTAL_NETWORK=guest2`, the old bridge lost its device section and openNDS could not start.
    - Validated after the fix: the agent refused and changed nothing.
  - Rollback after a failed step: Validated (lab Jio, 2026-12-09) only after a fix.
    - `uci batch` exits 0 even when a commit inside it cannot write the file (it prints `uci: I/O error` and leaves the changes staged). So with `/etc/config/firewall` mounted read-only, the agent logged the guest network as ready and kept the new network and DHCP sections.
    - Every `uci batch` the agent runs now checks `uci changes` for each committed config, and reverts and fails when some are left (unit tests for the guest rollback; on the lab Jio a read-only `/etc/config/wireless` made an SSID SET fail with "uci commit failed for wireless; staged changes reverted" and nothing staged).
  - Not tested on hardware: the rollback when the uplink or the route to the controller changes in the 3 s after the build.

### MAC filtering

Status: ✅

- SSID editor → MAC Filtering with a MAC group.
- Three SET keys (Observed: lab, 6.3.0.111):
  - `macFilterGlobal` {`enable`}.
  - `macFilterList` rules {`operation`, `listId`, `ruleId`, `mac`} (a rule without `ruleId` is the group itself).
  - `macFilterAssoc` rules {`operation`, `ssidId`, `band` 0 = 2.4 GHz / 1 = 5 GHz, `listId`, `action` 0 = Deny / 1 = Allow, `type` 0 = MAC group}.
- `operation` 1 = add, 2 = delete, 3 = update (unchanged members are resent as 3).
- A delete with `listId` -1 removes every list from that SSID and band.
- An add or update rule with no `listId` means no list on that SSID and band. The agent clears that SSID and band.
  - Observed (lab, 6.3.0.112): changing the bands of an SSID that has no MAC filter sends update rules {`operation` 3, `ssidId`, `band`, `action` 0, `type` 0} with no `listId`, one per band.
  - Before the fix, the agent refused the whole SET ("macFilterAssoc rule has no listId"). The band change was applied only at the next full sync.
  - Validated (lab AP, OpenWrt 25.12.6, 6.3.0.112): with the fix, removing 2.4 GHz from a WPA-Enterprise SSID and adding it back were both applied at once (`SET_RESPONSE` error 0), and the controller logged no errors.
  - Observed (lab, 6.3.0.112): with a filter on, a band change sends a delete with `listId` -1 and an add with the group's `listId` for each band that stays. It sends no rule without a `listId`. The filter stayed on both bands after 2.4 GHz was removed and added back (Validated: lab AP, `macfilter` deny on each band).
- Edits arrive as changes (`configVersionInc`).
- A full sync (`configVersion`) resends everything with operation 1, so the agent keeps the state, saves it to `.omada-wireless-state-<mac>.json` once `uci batch` succeeds (so a restart keeps it), and resets it on a full sync.
- A link to a deleted group filters nothing.
- With an Allow List linked, Deny Lists on the same SSID are ignored (Inferred: the UI offers one mode per SSID).
- An Allow List with an empty group blocks every client (Unknown whether a real EAP does the same).
- Applied as UCI `macfilter` allow/deny plus `maclist` on each SSID section.
- A change rewrites every agent SSID, including ones not in that SET.
- `type` 1 in `macFilterAssoc` links an SSID's multicast filter exception MAC group, not a client filter. It carries no `action` (Observed: lab, 6.3.0.112: `{operation, ssidId, band, listId, type: 1}` per band). The agent keeps it apart from the client filter and uses it only for [SSID multicast options](#ssid-multicast-options). Tested: unit tests only.
- Refused: other `type` values, other bands (Unknown), unknown codes and malformed MACs.
  - Validated: lab, deny and allow lists reach hostapd (`deny_mac_file` / `accept_mac_file`, `macaddr_acl` 0/1), a group edit alone updates both SSIDs, filter off and group delete clear them.
  - Validated (lab AP, OpenWrt 25.12.6, 6.3.0.112, Android phone): with the phone on a Deny List, hostapd dropped it 2 s after Apply and refused it when it tried to join again. With an Allow List holding only the phone, the phone joined and a second device was refused. Turning the filter off cleared it on both bands.

### Conditional SSID Broadcast

Off by default. Turn it on with `OMADA_CAP_SSID_CONDITION=true`. It needs `uci` and `ping`. It stays off because most EAPs do not offer it, and how one that does behaves is Unknown.

- The controller counts the option as supported only on an AP whose `ssid` component is 2.22 or later. The SSID editor shows it whatever the APs support (Observed: controller 6.3.0.112 web code). TP-Link's release notes list both this option and Enhanced IoT Connectivity as new in EAP653 UR V2 firmware 1.10.1, and in the 1.10.0 pre-release firmware for the EAP650 V2 and V3, EAP650-Desktop, EAP650-Wall V2.20, EAP653, EAP653 UR and EAP603-Outdoor (read 2026-12-16). The notes for the newest US EAP683 UR firmware, 1.4.42, list neither and say it is adapted to controller 6.1. In controller 6.3.0.112's model data only the EAP723, EAP770 and EAP775-Wall report 2.22 (Observed). An EAP225-Outdoor v3 on 5.3.2 reports 2.19 and an EAP650 on 1.3.13 reports 2.16, and the controller lists both this option and Enhanced IoT Connectivity as unsupported on the EAP225 (Observed: lab and home, 2026-12-16). Earlier versions of this page said the EAP225 reports 2.22, which was wrong. With the switch on, the agent reports 2.22 instead of 2.20. The controller then sent the SSID's settings at once (Observed: lab, 6.3.0.112).
- With the switch off, the agent ignores the option, logs "Conditional SSID Broadcast ignored", and applies the rest of the SET. The SSID then stays on. The controller sends `ssidCondCtrl` also to an AP that does not support it, and an EAP225 answers error 0 (Observed: lab). Before 2026-12-16 the agent refused the whole SET with errcode 1 (Observed: lab Jio, 6.3.0.112).
- 2.21 also counts as support for [Enhanced IoT Connectivity](#enhanced-iot-connectivity), so it comes with the same switch.
- Wire format (Observed: lab, 6.3.0.112, 2026-12-10): the SSID item carries `ssidCondCtrl: {ssidCtrlEnable, uplinkTrackType, upDelayTime, downDelayTime}`. Off is sent as `{"ssidCtrlEnable": false}` alone. `uplinkTrackType` 0 is Uplink and 1 is Internet. The delays are in seconds (UI: 10 to 300, default 30).
- UI tooltips: the AP "pauses SSID broadcast" after connectivity to the uplink gateway or the internet fails, and resumes it after it recovers. Up Delay: "Resume SSID broadcast once a link remains stable for the set duration."
- What the agent does:
  - Every 5 s it checks the link. In both modes it counts as up while the controller session is up, with no ping. Otherwise Uplink pings the default IPv4 gateway, and Internet pings 1.1.1.1 and then 8.8.8.8, where one answer is enough. The controller rule was copied from an EAP225, but that EAP does the same for SSIDs without this option (see [Conditional SSID Broadcast Control](#conditional-ssid-broadcast-control) in Waiting for a real EAP). Whether an EAP with this option does it is Unknown. The session counts as up from the first INFORM_RESPONSE until it ends.
  - Once the link has failed for the Down Delay, the SSID gets `disabled` 1 and the marker `openomada_cond_off`, then `wifi reload`. Once the link has answered for the Up Delay, both are removed. The WLAN schedule and this check each keep their own marker, so the SSID comes back only when neither holds it off.
  - The SSID is fully off while paused. Its clients are disconnected, so they can move to another AP.
  - The check runs on its own thread, also while the controller is unreachable. A lock keeps it from writing UCI during a SET or the schedule tick. The pings run with the lock released, so a SET does not wait for them. A SET that rebuilds a paused SSID keeps it paused (unit tests only).
  - Pausing one SSID with `ip link set down` does not work: after `up`, the SSID stayed off until the radio restarted (Observed: lab Jio, OpenWrt 25.12). That is why it uses UCI and `wifi reload`, as the schedule does.
- Tested:
  - Unit tests: parsing, the checks on values, UCI lines, the delays, the schedule interplay, the probes and the UCI apply.
  - Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): with Internet, Up Delay 40 s and Down Delay 50 s, the Jio's pings to 1.1.1.1 and 8.8.8.8 were blocked with nftables. The SSID went off on both bands 52 s later. After the block was lifted it came back 41 s later, with `disabled` and the marker removed. The other SSID on the radio stayed up. The controller logged no errors.
  - Validated (lab Jio, 2026-12-13, controller session): with the Jio's pings to 1.1.1.1 and 8.8.8.8 blocked, the SSID stayed on for 90 s while the controller was connected. The lab controller was stopped, the session ended at 19:46:46, and the SSID paused 54 s later. With the pings still blocked, the controller was started again: the first INFORM_RESPONSE came at 19:48:17 and the SSID resumed 48 s later (Up Delay 41 s).
  - Validated (lab Jio, 2026-12-13, Uplink with the controller session): the SSID was set to Uplink on the Jio by hand and its pings to the gateway were blocked. It stayed on for 90 s while the controller was connected. The lab controller was stopped, the session ended at 20:33:29, and the SSID paused 51 s later. The resume was not checked in Uplink mode: the controller's SET on reconnect set the SSID back to Internet, and it resumed from that.
  - Validated (lab Jio, 6.3.0.112, 2026-12-16, switch off): with the option on for one SSID, the old agent refused the whole SET with errcode 1. The new one applied the same config with error 0, and the SSIDs were on air.
  - Validated (lab Jio, 2026-12-10, SET while paused): PpskTest paused 56 s after its pings were blocked. Changing its Up Delay in the controller sent a SET that rebuilt the SSID, and it stayed off air on both bands with the marker kept. It came back 51 s after the block was lifted.
- Not tested: an outage at the router itself. The tests above blocked the AP's pings and stopped the controller.
- Known limits:
  - `wifi reload` may briefly drop clients of the other SSIDs on the same radio.
  - With Uplink, an AP with no IPv4 default gateway counts as down, so the SSID stays paused. Set a gateway or use Internet.

### Enhanced IoT Connectivity

SSID item `iotEnhancedEn` (SSID editor → Advanced → Enhanced IoT Connectivity). It is for a 2.4 GHz SSID for smart-home devices. The agent reports support for it with `OMADA_CAP_SSID_CONDITION=true`, so not by default. A SET with it on is accepted either way. The SSID editor always shows it, but it can be ticked only for a 2.4 GHz SSID without WPA3 (Observed: controller 6.3.0.112 web code).

- TP-Link's guide (document 127809, controller 6.3 or later) says it turns off and locks Hotspot, 5 and 6 GHz, WPA3, Band Steering, ARP-to-Unicast, Group Key Update Period, MLO, Load Balance, 802.11r and PMF. It does not say that the AP changes anything else.
- The controller refuses to save it while Band Steering, ARP-to-Unicast or Load Balance is on for the SSID (Observed: lab, 6.3.0.112, 2026-12-16).
- Wire format (Observed, same test): turning it on changes only `iotEnhancedEn` from `false` to `true`. The options it turns off are sent in their own fields.
- What the agent does: it applies those fields as for any SSID. `iotEnhancedEn` itself changes nothing. A SET that has it on together with another band, 802.11r, PMF, Load Balance or ARP-to-Unicast is refused.
- Validated (lab Jio, 6.3.0.112, 2026-12-16): the SET was applied with error 0 and the SSID was on air.
- Observed (lab EAP225-Outdoor v3, 2026-12-16): it answers error 0, and its beacons and probe responses are the same with the option on and off. It does not support the option (it reports `ssid` 2.19), so this says nothing about an EAP that does.
- Unknown: whether an EAP that supports it also changes its radio settings, for example Wi-Fi 6 off. The UI text says devices "adjust their wireless parameters". See [Enhanced IoT Connectivity on a real EAP](#enhanced-iot-connectivity-on-a-real-eap).
- Not tested: a real smart-home device.

### Prohibit Wi-Fi Sharing

SSID item `prohibitWifiShare` (SSID editor → Advanced → Prohibit Wi-Fi Sharing). It stops a client from sharing the Wi-Fi onward, for example as a phone hotspot.

- Wire format (Observed: lab, 6.3.0.112, 2026-12-11): `prohibitWifiShare: true` in the SSID item when the option is on, `false` when off. The controller sends it to the agent too.
- How an EAP enforces it (Validated: lab EAP225-Outdoor v3, controller 6.3.0.112, 2026-12-15): the EAP sets the TTL of every IPv4 packet it sends to clients on that SSID to 1. A client gets its own packets. A client that shares the Wi-Fi as a hotspot must lower the TTL to pass a packet on, so the packet dies there.
  - Test: an open SSID on the EAP225 only. Phone A (mobile data off) joined it and ran a hotspot, and device B joined the hotspot. With the option off, B loaded sites and a speed test. With it on, A kept working and B loaded nothing.
  - Packet capture on the EAP225 (Packet Capture tool, 5 GHz, option on): 2062 of 2062 IPv4 packets to phone A and 74 of 74 broadcast and multicast packets had TTL 1. Phone A sent 529 ICMP "time exceeded" messages, one for each packet it could not pass on to B. Packets from the clients were not changed (A sent TTL 64, B through A's hotspot TTL 63).
  - Same capture with the option off: TTLs as they arrive (56 to 123, mDNS 255), and 1 "time exceeded".
  - IPv6 hop limits were not changed (58, 59, 64 with the option on). A hotspot that passes IPv6 on may still work (Inferred, not tested).
- What the agent does: the SSID's `wifi-iface` section gets `openomada_no_share '1'`. A background thread (`wifi_sharing.py`) reads the marks every 10 s and loads the nftables table `netdev openomada_noshare`, with one egress chain per marked Wi-Fi interface that sets `ip ttl` to 1. IPv6 is left alone, as on the EAP. The table follows Wi-Fi reloads and is removed when no SSID has the option on.
- `OMADA_CAP_PROHIBIT_WIFI_SHARE` (auto: on with `uci`, `nft` and `ubus`). Off: a SET with the option on is refused.
- Tested: unit tests (`tests/test_wifi_sharing.py`). Validated on the lab Jio (2026-12-15): turning the option on for a WPA-Personal SSID on both bands loaded the table with chains on `phy0-ap1` and `phy1-ap1`, and turning it off removed it. The first load failed while the Wi-Fi reload was still recreating the interfaces, and the next check 10 s later succeeded. The controller logged no errors.
- Phone test on the Jio (Validated, 2026-12-15 20:30; option set with `uci` because the lab controller was signed out): phone A on the SSID with mobile data off ran a hotspot, and device B joined it. With the option off, B loaded sites. With it on, B loaded nothing and A kept working. Phone A sent 133 ICMP "time exceeded" in 40 s. A YouTube video on phone A ran over IPv6 (3745 IPv6 and 33 IPv4 packets in 30 s), which the option does not change, as on the EAP.
- Fraglist GRO: in that test, 30 of 273 IPv4 packets to phone A kept their TTL (59). All were QUIC bursts, and `rx-gro-list` was on for `lan1` and `eth0` (Observed). The likely cause (Inferred) is fraglist GRO: it merges a burst into one packet list, and the egress rule changes only the first packet. A UDP burst sent from a Mac over Wi-Fi did not reproduce it (5000 of 5000 packets had TTL 1 with `rx-gro-list` on and off). With the change below, later captures had no leaks (77 of 77 and 87 of 87 IPv4 packets at TTL 1) but carried no QUIC bursts, so the fix is not proven. While the table is loaded, the agent turns `rx-gro-list` off with `ethtool` on the wired ports of the SSIDs' bridges and their DSA conduit (lab Jio: `lan1` to `lan4` and `eth0`), and back on when the table is removed. The installer now installs `ethtool`. Without it, the agent logs a warning and some packets keep their TTL.
- Clients on their own VLAN (Dynamic VLAN or a PPSK key) are covered too, on their interface (such as `phy1-ap1.20`). Validated (lab Jio, 2026-12-15, two virtual clients): pings to both came back with TTL 1.
- Known limits: forwarding with `rx-gro-list` off may use a little more CPU, only while the option is on.

### SSID multicast options

Off by default. Turn it on with `OMADA_CAP_MCAST_MGMT=true`. It needs `uci` and `nft`.

- Wire format: each SSID item carries `multiCast: {multiCastEn, ipv6CastEn, chUtil, arpCastEn, mode}` (Observed: lab, 6.3.0.112, 2026-12-10). The UI fields map as follows:
  - Multicast-to-Unicast Conversion IPv4 and IPv6 boxes: `multiCastEn` and `ipv6CastEn`.
  - "Converse multicast to unicast when the channel utilization is below N %": `chUtil` (0 to 100, default 100).
  - ARP-to-Unicast Conversion: `arpCastEn`.
  - Multicast Filtering protocols: `mode` bits IGMP 1, mDNS 2, Others 4, ND 8. ND alone sent 8, and IGMP + mDNS + Others sent 7. Filtering off sends 0.
  - MAC Group: a `macFilterAssoc` rule with `type` 1 and the group's `listId`, one per band. Multicast from those source MACs still reaches the clients (UI tooltip).
- The controller sends an SSID's own values only to an AP whose `devCap` has `supportMcastMgmt` 1, and its defaults to others (Observed: controller 6.3.0.112 code and lab SETs). With the switch on, the agent reports `supportMcastMgmt` 1 and the `multicastFilter` 1.0 component, as the EAP225 does.
- What the agent does on OpenWrt:
  - Conversion: OpenWrt already converts multicast to unicast on every SSID (the bridge port's `multicast_to_unicast` is 1, Observed: OpenWrt 25.12). With both boxes off the agent sets `multicast_to_unicast` 0. The bridge cannot convert only one family, so one box on means both are converted.
  - Channel limit: below 100, a background check every 10 s reads the channel's busy time (`iw survey dump`) and turns the bridge port's conversion off while the channel is at or above the limit, and on again below it.
  - ARP-to-Unicast: `proxy_arp` 1. OpenWrt also turns on `ap_isolate` with it, so clients on the SSID reach each other only through the bridge.
  - Filtering: an nftables table `netdev openomada_mcast` with an egress chain on each of the SSID's interfaces. It drops the chosen multicast by IP destination, so frames the bridge converted to unicast are still caught. IGMP also covers MLD. "Others" is any other IPv4 or IPv6 multicast, and leaves the protocols not chosen alone. The exception group's MACs are accepted first. The netdev family is used because OpenWrt has no nftables bridge module by default (Observed: the lab Jio refused a bridge table).
- Tested:
  - Unit tests: parsing, UCI lines, the exception link and its saved state, the table, and the channel limit.
  - Validated (lab Jio, 2026-12-15, two virtual clients, one with a key on VLAN 20): with mode 7, none of five mDNS packets reached either client. Without the table all five did.
  - Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): a SET with `chUtil` 60, `arpCastEn` true and `mode` 7 wrote `proxy_arp`, the limit and the mode on both bands, `SET_RESPONSE` error 0, and the table loaded on `phy0-ap1` and `phy1-ap1`. Temporary counters showed the egress chain sees the SSID's traffic and drops only multicast. The table loads again after an agent restart.
- Observed (lab Jio, 2026-12-10): with mode 7 (IGMP, mDNS, Others) on PpskTest, the Mac on the LAN announced an mDNS service. In 14 seconds 23 mDNS packets went out on the 5 GHz interface of an unfiltered SSID and 1 on PpskTest's. An iPhone on PpskTest still listed the Mac for Screen Mirroring. iPhones can also find a Mac over AWDL, Apple's direct Wi-Fi link, which does not pass through the AP, so this does not show the filter failed (Inferred).
- Not tested: discovery from a client on the SSID with a device that has no direct link, IPv6 with ND filtered, clients reaching each other with `ap_isolate`, the channel limit under real load, and the exception group on the AP. See [SSID multicast phone test](#ssid-multicast-phone-test).
- Known limits:
  - A MAC group linked before this version (or while the switch was off) arrives only with the next full sync or group change.
  - Unknown: how a real EAP treats the exception group with each protocol, and whether its limit counts all channel use or only Wi-Fi.

### Per-AP SSID switch

Status: ✅

- Devices → AP → Config → Wireless → WLANs → Enable.
  - Observed (lab, 6.3.0.111): an SSID switched off for one AP is sent with `operation` 2 (1 when on).
  - The SSID item's `override`, `ssidEnable` and `ssidEnableChanged` fields stay absent.
  - A full sync leaves out a band's `ssid_*` key when no SSID is on there for the AP.
- The agent removes the SSID's section in both cases and rebuilds it when it is switched back on.
  - Validated: lab AP, switch off (incremental and full sync) removes both bands' SSID, switch on brings them back with their key.

### SSID add, edit, delete

Status: ✅

- Observed (lab, 6.3.0.112): adding, editing or deleting a WLAN in the AP's WLAN group sends an incremental SET (`configVersionInc` 1) that carries only that SSID, once per band.
- Each item has every field, with `operation` 1 for add, 3 for edit (rename and SSID Broadcast off were tested) and 2 for delete (the same code as the per-AP switch above).
- A full sync (`configVersion`) lists every SSID on the AP with `operation` 1.
- So the agent removes SSIDs a SET leaves out only on a full sync, and on an incremental SET only removes SSIDs sent with `operation` 2.
  - Validated: lab AP, add, edit and delete of a test WLAN change only that SSID, and the other three stay up.
- A full sync is not sent on every reconnect: three agent restarts whose saved `configVersion` matched the controller's got none (Observed).
- Devices → AP → Force Provision sends one (Validated: it brought back two SSIDs an older agent version had removed).
- Each SSID item is logged with its index, name, `operation` and field names, never the values.
- On an incremental add, the per-radio SSID limit also counts the agent SSIDs the SET does not carry (an OWE SSID takes two slots).
- Observed (lab, 6.3.0.112): the controller lets you add more SSIDs than the AP's `supportSsidNum`. It counted an OWE SSID, a plain SSID and a third plain SSID as 4 and allowed them, but the AP needs 5 slots.
- Known limit (Observed: lab, 6.3.0.112): once the controller lowered a Jio's SSID limit to 1, it kept showing 1 after the Jio reported 4 again. The limit hint in the UI can be wrong. How to reset it is Unknown.
- An add or edit that does not fit is refused: the SET gets a failed response that names the SSID, band, limit and slots used, and nothing on the AP changes (Observed, lab 6.3.0.112: the agent logged `does not fit`, the AP kept its 4 slots, and the controller log showed a failed set request).
- A full sync that lists more SSIDs than fit applies everything that fits and then fails the SET with the same message.
  - Validated (lab, 6.3.0.112): with an OWE SSID and two plain SSIDs filling 4 slots and a fifth SSID in the controller, a Force Provision ran `wifi reload` (the batch was applied), kept the 4 SSIDs that fit, and answered errcode 1 naming the left-out SSID.
  - Observed (lab, 6.3.0.112) before this change: refusing the whole full sync left the AP's settings out of date, and Configuration Result marked every feature failed with `ap_1`. There was no retry loop, and the AP stayed Connected. Deleting the extra SSID and a Force Provision cleared it.
  - The count includes the agent SSIDs the SET does not carry, and an OWE SSID takes two slots.
  - An edit to an existing SSID that now needs more slots (for example turning on OWE) is refused the same way.
- The portal setup runs after the SSID step, so a refused portal SSID does not set up openNDS.
  - Validated (lab Jio with `OMADA_MAX_SSIDS=1`, 6.3.0.112, 2026-12-09): a new open SSID and then a No Authentication portal on it were both refused with `does not fit: 2g allows 1 SSIDs per radio`. The openNDS config was unchanged (same checksum before and after), no portal network was added, and the Jio kept only its first SSID. No controller `ERROR` lines.
- Inferred: the controller keeps showing the refused SSID until you delete it there.
  - Unknown: whether 6.3.0.111 and older behave the same.

### WLAN schedule

Status: ✅

- Profiles → Time Range, linked in the SSID editor (WLAN Schedule).
- Three SET keys (Observed: lab, 6.3.0.111):
  - `schedulerGlobal` {`enable`, `mode` 0 (meaning Unknown)}.
  - `schedulerList` rules {`operation`, `profileId`, `ruleId`, `type`, `day`, `startH`, `startM`, `endH`, `endM`}. A rule without `ruleId` is the time range itself.
    - `type` is "Everyday", "Weekday" or "Weekend" with `day` 0, or "Select Days" with `day` 1 = Monday … 7 = Sunday. Customized sends one "Select Days" rule per ticked day.
    - An edit arrives as `operation` 2 for the old rules plus 1 for the new ones. Deleting a range sends one `operation` 2 rule for the range alone.
  - `schedulerAssoc` rules {`ssidId`, `band` 0/1, `profileId`, `action` 0 = radio off during the range / 1 = radio on during the range}, with no `operation`. Each rule is the SSID's whole schedule, and no `profileId` means none.
  - Inferred: `operation` 3 = update as for the MAC filter, Weekday = Mon–Fri, Weekend = Sat–Sun, an end before the start runs past midnight, start = end means the whole day.
- The agent keeps the state, saved with the MAC filter state. Once a minute, also while the controller is away, it sets `disabled` on agent SSIDs in the site's local time. It marks them `openomada_schedule_off`, so it only turns back on what it turned off.
  - The running agent follows a site time zone change, because OpenWrt's libc re-reads `/etc/TZ` (Observed).
- Changes happen up to a minute after the range edge.
  - An EAP keeps its schedule while the controller is down, and so does the agent (since 2026-12-12). Observed: lab, 2026-12-11. With the controller stopped from 23:45 to 23:53, the EAP225 turned a "Radio On 18:00–23:50" SSID off at 23:50 and kept its other SSIDs on air (scans from the lab Jio at 23:51, 23:52 and 23:52). The agent then checked only while connected, and turned it off at 23:53 after it reconnected.
  - Validated: lab Jio, 2026-12-12. With the controller stopped, the Jio's clock zone was shifted so its local time crossed 18:00. The agent turned the SSID back on at 18:00:45 local, and off again at the next check after the zone was put back.
  - PPSK key expiry runs on the same check, so it also keeps working while the controller is away.
- Refused: other `type`/`day` codes, times outside 00:00–24:00, other bands and actions.
  - Validated: lab, a "Radio On" range outside the current time turns both SSIDs off at once, an edit that covers now turns them back on, the minute check turns them off at the range end (13:05 → 13:05:35), and unlinking or deleting the range leaves them on.
- The agent reports the `scheduler` component (`1.0`) with WLAN config.
- Without it the controller lists WLAN Schedule as not supported on Configuration Result although it still sends the schedule (Validated: lab, the entry is gone after the change and schedule SETs still apply).

### 802.11 Rate Control

Status: 🟡

- SSID editor → 802.11 Rate Control.
- Each SSID item carries `rateCtl` and `manageRateCtl` (Observed: lab, 6.3.0.111). 0 = off.
- Bits 0–11 are the allowed legacy rates (1, 2, 5.5, 6, 9, 11, 12, 18, 24, 36, 48, 54 Mbps, slowest first), bit 16 = on.
- `rateCtl` bit 17 = "Require Clients to Use Rates at or Above the Minimum Rate", bit 18 = "Send Beacons at 1 Mbps" on 2.4 GHz and "Send Beacons at 6 Mbps" on 5 GHz.
- `manageRateCtl` carries one rate bit, the management rate (samples: 24 Mbps minimum with CCK off and require = `0x30F00`, management 18 Mbps = `0x10080`, 5 GHz 36 Mbps = `0x10E00`).
  - Validated (lab, 6.3.0.112): bits 3–5 are 6, 9 and 11 Mbps.
  - "Disable CCK Rates" with a 6 Mbps minimum sends `0x10FD8` (bits 3, 4 and 6–11), and the 5 GHz management slider at 6 Mbps sends `0x10008` (bit 3).
- Agent versions before this fix read bits 3–5 as 11, 6 and 9 Mbps.
  - Validated (lab, 6.3.0.112, after the fix): 5 GHz management at 6 Mbps with "Send Beacons at 6 Mbps" gives hostapd `basic_rates=60` and `beacon_rate=60`, and both APs come back up.
  - Observed: with "Disable CCK Rates" ticked and the 2.4 GHz management slider showing 6 Mbps, the controller still sends 5.5 Mbps (bit 2) as the management rate, so the agent adds 5.5 Mbps back as a basic rate.
  - Observed (lab, 6.3.0.112, EAP225-Outdoor v3, 2026-12-11): a real EAP keeps 5.5 Mbps too, so the agent stays as it is. Its beacons and probe responses, captured from the lab Jio's radio during a channel 6 scan, listed `1* 2* 5.5* 11* 6* 9 12* 18` (`*` = basic) both before and after "Disable CCK Rates" plus a 6 Mbps management rate. Only the rate it sent them at changed: 12 Mbps (minimum rate 12) before, 6 Mbps after.
- OpenWrt sets rates per radio, not per SSID: the agent writes `supported_rates` (allowed rates plus the management rate), `basic_rate` (the management rate, else the lowest allowed rate; with require, every allowed rate too) and `beacon_rate` (`10` on 2.4 GHz, `60` on 5 GHz) on the `wifi-device`, marked `openomada_rates`, and removes only its own options when the control is off.
- When SSIDs on one radio ask for different settings, the radio keeps its defaults and the agent logs a warning.
- Each agent SSID stores its own setting as `openomada_rate_ctl` (`rateCtl,manageRateCtl`), so an incremental SET that carries only one SSID still counts the others on the radio.
- An SSID built by an older agent version has no stored setting. Then the radio keeps its rates until the next full sync.
  - Validated (lab Jio, 6.3.0.112, 2026-12-09): with a disabled agent SSID on radio0 that had no `openomada_rate_ctl`, an SSID edit that changed the 2.4 GHz minimum rate left radio0's rates as they were and logged the warning. Force Provision then removed that SSID, applied the new rates and stored the setting on every SSID.
  - Validated (lab, 6.3.0.112): Force Provision stores the setting on every SSID.
  - Two SSIDs at a 36 Mbps minimum with a third off leave the radio on defaults with the warning.
  - Switching the third off for the AP (an incremental SET with only that SSID) gives hostapd `supported_rates=360 480 540`.
  - Turning the control off again restores OpenWrt's defaults.
  - Observed (lab, 6.3.0.112): with "require", hostapd gets every allowed rate as a basic rate on both radios.
  - Inferred: that this matches an EAP, and the basic-rate mapping of the management rate.
- Without the beacon bit on 5 GHz, hostapd sends beacons at the lowest basic rate (Inferred).
- Refused: unknown bits, a control that leaves no rate on the band.
  - Validated: lab, hostapd gets the rates on both radios (2.4 GHz 18–54 Mbps with 1 Mbps beacons, 5 GHz 36–54 Mbps) and both APs stay up.
  - Turning it off restores OpenWrt's defaults.
- OpenWrt's default already leaves out 802.11b rates (`legacy_rates` 0), unlike an EAP.
  - Not checked: rates on the air (needs a sniffer).

### Radio advanced

Status: 🟡

- `loadBalance_*` → UCI `maxassoc` (hostapd `iface_max_num_sta`), `rssi_*` → `rssi_reject_assoc_rssi`, `qosConfig_*.uapsdEnable` → `uapsd` on agent-managed SSIDs.
- Disabled limits remove the option.
  - Validated: lab, values reach `/var/run/hostapd-phy0.conf` and are removed again.
- DTIM Period (`wirelessAdv_*` `dtimPeriod`, 1 to 255) sets `dtim_period` on the managed SSIDs of that radio. The agent keeps the value on the radio as `openomada_dtim` and sets it again when SSIDs are rebuilt. A value outside 1 to 255 is ignored and the current value stays.
  - Observed: lab, 6.3.0.112. The setting is on the site page, Wireless Features, Management Frame Control, per band. The section is collapsed until you click its title. The controller sent `dtimPeriod` 3 for 2.4 GHz and 1 for 5 GHz, in the same SET as `beaconInterval` 300, `beaconIntvMode` 0 (Inferred: Auto), `rtsThreshold` 2347 and `fragThreshold` 2346.
  - Validated: lab, DTIM 4 reaches `wireless.openomada_2g_1.dtim_period` and `/var/run/hostapd-phy0.conf`, and the radios stay up.
  - Observed: lab. The reconnect sync after an agent restart carried no `wirelessAdv_*`, so nothing was applied until the next SET with it. A full sync with a config change did carry it.
  - The controller lists Management Frame Control as Incompatible for this AP, yet it still sent the SET.
- Beacon Interval (`beaconIntvMode` 1 = Custom, 0 = Auto; `beaconInterval` 40 to 500 ms) sets `beacon_int` on the radio in Custom mode, with the marker `openomada_beacon_int`. Auto removes the option only when the marker is there. A value outside 40 to 500 is ignored.
  - Observed: lab, 6.3.0.112. Custom 200 arrived as mode 1 with `beaconInterval` 200. Auto arrived as mode 0 with 300.
  - Validated: lab, Custom 250 reaches `beacon_int=250` in `/var/run/hostapd-phy0.conf`, and Auto removes it again. The radio restarts for about 10 seconds when the value changes.
- RTS Threshold (`rtsThreshold`, 1 to 2347, where 2347 means off) is not applied.
  - Observed: lab. With `rts` set to 1400 and after a manual `iw phy phy0 set rts 1400` (exit code 0), the driver value in `/sys/kernel/debug/ieee80211/phy0/rts_threshold` stayed `-1` (off). The MediaTek driver seems to ignore it (Inferred). The `command failed: Not supported (-95)` line in the netifd log is not about RTS: it also appears on radio restarts that set nothing.
- Fragmentation (`fragThreshold`) is not applied. The controller UI has no field for it and always sends 2346 (Observed: lab).
  - Observed: controller 6.3.0.112 jar and web code. The site settings form model and the internal web API carry `fragmentationThreshold2g`, `5g` and `6g` (256 to 2346). The public Open API does not. The page shows no control for it.
- Airtime Fairness (`airtimeFairness`, true or false) sets `airtime_mode` to 1 on the radio (hostapd shares airtime between stations by weight, equal by default), with the marker `openomada_airtime_mode`. Off removes the option only when the marker is there.
  - Observed: lab, 6.3.0.112. The controller sent `airtimeFairness` true for 2.4 GHz and false for 5 GHz.
  - Validated: lab, on reaches `airtime_mode=1` in `/var/run/hostapd-phy0.conf` (5 GHz unchanged) and off removes it. The radio restarts briefly when it changes.
  - Unknown: how much the setting changes real throughput. It was not measured.
- Probe Response Threshold (`probeRespMode` 0 = off, 1 = Auto, 2 = Custom; `probeRespThres` -95 to 0 dBm) sets `rssi_ignore_probe_request` on the radio in Custom mode, with the marker `openomada_rssi_ignore_probe_request`. Off and Auto remove the option only when the marker is there. hostapd then ignores probe requests weaker than the threshold.
  - Observed: lab, 6.3.0.112. Custom -80 arrived as mode 2 with `probeRespThres` -80. Auto arrived as mode 1 with -95. Off arrived as mode 0 with -95.
  - Validated: lab, Custom -80 reaches `rssi_ignore_probe_request=-80` in `/var/run/hostapd-phy0.conf` (5 GHz keeps OpenWrt's default of 0), and off removes it. The radio restarts briefly when it changes.
  - Inferred: the controller's Auto threshold is not known, so Auto is handled like off.
- Probe Response Maximum Retransmission (`maxProbeRespTimes`, 0 to 3) is not applied. Observed: lab, the controller sends it (2 arrived for 2 and 1 is the default). No matching OpenWrt or hostapd option was found in `hostapd.sh` or `mac80211.sh` on the lab AP.
- The per-rate switches (`rate1` to `rate54`, `bRate1` to `bRate54`) and `mcsIndex` are not applied.
  - Observed: controller 6.3.0.112 web code. None of these names appears in it, so no screen sets them. The SSID Rate Control feature uses the different SSID keys `rateCtl` and `manageRateCtl`, so the two do not overlap.
- OFDMA (`ofdma`) is not applied. The agent hides the controller's OFDMA checkbox and reports OFDMA as on for Wi-Fi 6 radios, so the key is not expected. OpenWrt has no switch for it.
- Other `qosConfig_*` WMM/EDCA fields are accepted without local changes.

### Site roaming settings (Wireless Features)

Non-Stick Roaming is applied by the agent itself and needs hostapd with 802.11v (full `wpad`). Band Steering is applied through `usteer` and also needs 802.11v. `OMADA_CAP_ROAMING` is on by default when either can work.

- The gate is the component list, not `devMisc.supportRoaming`.
  - Observed: lab, 6.3.0.112. With neither component, no save sent a roaming key. With `supportRoaming` 1 alone, still nothing.
  - Observed: with component `roaming` the controller sends SET key `roaming`. With `bandSteer` it sends `bandSteering`. `supportRoaming` can stay 0.
  - The agent advertises `roaming` 1.3 and `bandSteer` 1.1, the EAP683 UR template's versions. `roaming` is advertised when hostapd has 802.11v (full `wpad`). `bandSteer` also needs `usteer` and both a 2.4 GHz and a 5 GHz radio.
  - An AP that already advertised `roaming` before the agent applied Non-Stick itself gets no full sync from the update, so the setting arrives at the next save of Wireless Features.
- `roaming` body (Observed): `fastRoaming`, `dualBand`, `forceDisassoc`, `nonPingpangRoaming`, `aiRoaming`, `nonStickRoaming` (0 or 1). With Ping-Pong on it also carries `pingpangParameter` (15 thresholds, for example `unstableConnectCntTh` 4 for the UI's "events within 5 minutes").
  - These wire names differ from the field names in the controller's message classes.
- `bandSteering` body with `bandSteer` 1.1 (Observed): `{"mode": 0}` Disable, `1` Prefer 5 GHz / 6 GHz, `2` Balance.
  - With 1.0 the body is `enable` plus `connectionThreshold` 30, `differenceThreshold` 4 and `maxFailures` 5, and Prefer and Balance send the same body. The agent reads it as on or off.
- A full sync (adoption, or `configVersion` 0) carries both keys. A reconnect that reports the saved `configVersion` gets nothing. When the component list changed since the last session, the agent reports `configVersion` 0 once to get them (Observed). It saves the new list only after a full SET is applied, so a failed sync is asked for again.
- Non-Stick Roaming (the agent's own code; client reaction is Inferred from one phone test):
  - On an EAP it seems to send an 802.11v roam suggestion below a built-in level and let the client choose (Inferred: TP-Link community posts, which put the level near -70 dBm on 2.4 GHz and -74 dBm on 5 GHz).
  - Every 5 s the agent reads each hostapd interface's clients (`ubus call hostapd.<iface> get_clients`). A client whose `signal` stays below -72 dBm for three reads in a row (about 10 s) gets `bss_transition_request` with `disassociation_imminent` false. A client gets a minute after joining first, and at most one request a minute.
  - Only clients that are authorized, not WDS, and announce BSS Transition (extended capability bit 19) are asked.
  - Before each read the agent calls `bss_mgmt_enable` with `bss_transition` true on each interface, as usteer does, so the beacons announce BSS Transition. OpenWrt sets `bss_transition` only on SSIDs with Load Balance, and a client may ignore a request from an AP that does not announce it (Inferred). The call drops no clients and does nothing when it is already on. It stays on until hostapd restarts, also after Non-Stick is turned off.
  - The request carries up to 4 candidates in `neighbors`: other APs with the same SSID (the interface's `ssid` from `get_status`), strongest first, with preference 255, 254 and so on.
    - Each is a Neighbor Report element body in hex (BSSID, BSSID info with reachable, security and the HT/VHT/HE bits, operating class, channel, PHY type, and subelement 3 with the preference). hostapd adds the element header and sets the "preferred candidate list included" bit. The format follows hostapd's `ubus.c` and usteer.
    - Validated (lab, see below): a phone accepted such a request and moved to the first candidate.
  - A request with candidates also sets `abridged`, so the client treats APs not in the list as not preferred.
    - Observed (lab Jio, 2026-12-08, before this flag): clients accepted requests whose only candidates were the EAP225's radios, then moved to the Jio's own 2.4 GHz radio. About 2 minutes later Band Steering (usteer) moved them back to 5 GHz, so one client switched bands every 2 to 4 minutes. The Jio's scans never listed its own radios, so the client chose that BSS itself.
    - Observed (lab Jio, 2026-12-08 22:48 to 23:18 IST, with this flag): the only accepted request moved the client to the EAP225, and no client moved to the Jio's other band.
    - The flag is a hint. A client may still pick another BSS (Unknown per client).
  - The candidates come from the same scan as the Rogue AP view (`iw dev <if> scan ap-force`).
    - The scan runs in the background when a client first reads weak, at most once every 10 minutes. So it has usually finished when the client is asked about 10 s later. If not, the request goes out with no candidates.
    - A scan that finds nothing, or fails (for example while a Rogue AP scan holds the radio), is retried after 2 minutes.
  - Order: APs on the client's band first (from the interface's `freq`), then by the signal the AP hears from them. Without the band rule a 5 GHz client would often be sent to 2.4 GHz, which carries farther. Inferred: the AP's signal is only a guess at what the client hears. The client may still pick an AP that is not listed.
  - The Security bit is always set. Inferred: an AP with the same SSID uses the same security. A same-name SSID with other security is listed as a match.
  - Without a candidate list the client scans and picks any AP of the SSID, a real EAP too. Observed: lab, a phone at -63 dBm answered a bare request with status 7 ("no suitable candidate") and stayed connected.
  - Observed (home test, lab controller 6.3.0.112, Jio and an EAP225-Outdoor v3 on one SSID, no Band Steering since usteer was not installed, Load Balance not checked): a phone next to the EAP225 stayed on the Jio's 5 GHz radio at -60 to -74 dBm. At -72 dBm it never had three weak reads in a row, so no request was sent. With a test level of -60 dBm, one request went out at -63 dBm. The phone stayed, and hostapd logged no BSS Transition response.
  - Inferred: a request without a candidate list is too weak to move this phone. The candidate list was added for this.
  - Observed (lab walk test with candidates, lab controller 6.3.0.112, Jio and EAP225-Outdoor v3 on one open SSID, usteer running): the Jio's scan found both EAP radios of the SSID (5 GHz channel 44 and 2.4 GHz channel 6, -66 dBm each). With a test level of -30 dBm, a phone at -35 dBm next to the Jio got a request with 2 candidates and answered at once with status 7. So the phone reads requests that carry the list. It rejected them because the EAP was much weaker there.
  - Observed: walking away, the phone first moved to the EAP by itself about 20 s after joining, before any request, and without telling the Jio. The Jio then sent requests to the stale entry, with no answer, until hostapd dropped it.
  - Validated (same setup, test level -60 dBm, rescans every minute): the phone stayed on the Jio's 5 GHz at -64 dBm while standing near the EAP. The agent sent a request with 2 candidates (the EAP's 5 GHz first). The phone answered at once with `BSS-TM-RESP status_code=0 target_bssid=<EAP 5 GHz BSSID>` and stopped sending to the Jio the same second. Before the candidate list, the same phone ignored or rejected every request.
  - A client that accepts leaves without telling the old AP. hostapd then keeps its entry until it times out (`ap_max_inactivity`, 300 s by default).
    - Observed (lab, 2026-12-06): a phone accepted at 12:19:12 and moved to the EAP. The Jio kept it until 12:24:32 ("disassociated due to inactivity"). In that time the agent still listed it in each INFORM with frozen counters, and Non-Stick asked it to roam twice more on the stale signal. The controller kept showing it on the Jio, with its uptime frozen at the Jio's last report.
  - Fix: the agent subscribes to each hostapd interface (`ubus -t 60 subscribe hostapd.<iface>`, one process per interface). Each run ends after a minute and the agent subscribes again, so a wifi reload cannot leave it attached to an old hostapd object. With no roam answers, a 20 s run printed nothing (Observed: Jio), so other notifications add little load.
  - Inferred: hostapd sends a `bss-transition-response` notification for each answer, with `address`, `status-code` and `target-bssid`. The names are in the `wpad` 25.12 binary, and the same answer shows in the system log as `BSS-TM-RESP ... status_code=0` (Observed). No notification has been seen yet.
  - Any other answer is logged with its status and, when the client sends one, its own candidate list (`candidate-list` in the notification, Neighbor Report elements in hex; the field name is in the `wpad` 25.12 binary). The request log also names the candidates sent, as BSSID, channel and preference. This shows where a client wants to go without moving it.
    - Observed (lab Jio, 2026-12-11): `ubus subscribe` prints `status-code` as `true` or `false`, not a number, because it is an 8-bit field. So the agent knows only accepted or refused; the exact code is in the system log line `BSS-TM-RESP ... status_code=`. A lab phone's two refusals carried no candidate list.
  - With `status-code` 0 (accepted), the agent notes the client's `packets.rx` at the next 5 s read. If the count has not changed at the read after that, the client has left: the agent calls `del_client` with reason 12 (BSS Transition), `deauth` false and `ban_time` 0. A client that keeps sending is left alone, and is watched for at most a minute. This runs only while Non-Stick is on.
    - Validated (home, three Jios on OpenWrt 25.12, gateway controller 6.3.14.2, 2026-12-08 20:11 to 2026-12-09 12:36 IST, agent logs sent to a syslog server): a client accepted a request at 11:31:53 and the agent logged "left phy1-ap0 after accepting a roam request; removed it" at 11:32:03, 10 s later, as designed. Two other accepts (06:36:02 and 06:43:05, same client) logged no removal: the client kept sending to the Jio, once from the Jio's other band. Not checked then: when the controller showed the client on its new AP.
    - Validated (lab, Jio and EAP225, controller 6.3.0.112, 2026-12-15, trigger raised to -45 dBm for the test): a phone on the Jio was asked at 00:38:17 (-55 dBm), accepted in under 1 s with the EAP225's 5 GHz as target, and the agent removed it at 00:38:27. The Jio's next INFORM (00:39:05) carried `roamRec` with one success to that BSSID, and the controller's Clients page showed the phone on the EAP225 by 00:39:07, at most 40 s after the removal. On a first try (00:34:25) the same phone did not answer the request at all, then left on its own 38 s later and joined the first candidate.
    - Observed (same home logs): one client never answered. It got a request every 60 s for 20 minutes on one Jio (06:03 to 06:24, at -74 to -79 dBm), 24 requests in 16 hours there, and more from the other two Jios. Whether an EAP backs off from such a client is Unknown. See [Ping-Pong Suppression](#ping-pong-suppression).
    - Back-off: after 3 requests in a row that a client does not act on, the agent waits 10 minutes before the next one, then 20 and 40 minutes, then at most an hour. An accepted roam starts the count again. The count follows the client's MAC across this AP's radios. It is dropped when the client has been away from this AP for 10 minutes, because each AP runs its own agent and that means it roamed, and after 2 hours without a request. A client that re-joins sooner keeps its count and its wait. Before 2026-12-14 the count was dropped as soon as the client left, so a phone that refused and re-joined the same Jio within seconds was asked again and again: 46 requests to one phone on one Jio (Observed: home, 2026-12-11). The values are a guess (Inferred).
    - What real EAPs do (Observed: home controller 6.3.0.112, `roamRec` in INFORMs, 2026-12-12 to 2026-12-14, Non-Stick on): the two EAP650s reported no roam request, and the EAP225-Outdoor reported two (one accepted). The three Jios reported about 50 in the same days. So a real EAP asks far less often. Its trigger is Unknown.
    - Not tested: the back-off on a real client that ignores requests. Unit tests cover it.
  - After a disassociation hostapd may keep the entry for a while with `assoc` false. The agent no longer reports such entries to the controller.
  - Lab run (2026-12-06, 13:03 to 13:16, test level -60 dBm): the fix did not run. The phone moved to the EAP by itself at about 13:05:39, before any request, so no client accepted anything. Two requests (13:05:50 and 13:06:50) went to the stale entry and got no answer. hostapd dropped the entry at 13:11:02 (inactivity). Observed. The subscription itself ran (`ubus -t 60 subscribe` processes on both interfaces) with no controller `ERROR` lines.
  - Known limit: a client that roams away by itself is still kept by hostapd for 5 minutes, and the agent reports it and sends it requests until then. In two of three walk tests the phone did this. The removal only covers clients that accept a request. A real EAP drops such a client within seconds (Observed, see [Non-Stick Roaming with two APs](#non-stick-roaming-with-two-aps)).
  - Fix: every agent SSID now sets `max_inactivity` 30 in UCI (hostapd `ap_max_inactivity`).
    - After 30 silent seconds hostapd sends the client a null frame and drops it when the frame is not acknowledged (`skip_inactivity_poll` stays 0, Observed in the Jio's hostapd config).
    - A client still in range acknowledges it, also in power save, so it stays (Inferred: hostapd and 802.11 behaviour).
    - The option is written with the SSID, so it reaches the AP at the next SSID apply or full sync.
    - Inferred risk: a client at the edge of range that misses the frame and all its retries is dropped, and joins again.
  - Validated (lab, 6.3.0.112, 2026-12-06, after Force Provision put `ap_max_inactivity=30` in both hostapd configs): a phone left locked next to the Jio for 4 minutes stayed connected. Walking to the EAP225, its last frame to the Jio was at about 14:07:59 and the Jio dropped it at 14:08:38 ("disassociated due to inactivity"), 39 s later instead of 5 minutes.
  - Not tested: devices that sleep for long stretches, such as IoT sensors and some smart plugs. Only an idle phone was tested. If such a device misses hostapd's null-frame check, it is dropped after 30 s and has to reconnect (Unknown). To test, leave one on an agent SSID for an hour and look for "disassociated due to inactivity" in `logread`.
  - Observed: the controller still kept the phone on the Jio until about 14:14 (between 14:13:44 and 14:14:58), about 6 minutes after the Jio dropped it, although the EAP listed it from about 14:08. When the phone left the EAP225 for the Jio, the controller moved it within about 9 s. So a real EAP tells the controller something when a client leaves that the agent does not.
    - The Jio's INFORM then carried no `clients` list, so one guess was that the controller ignored it. That guess is wrong. Observed (lab, 2026-12-06): a second phone stayed on the Jio so its `clients` list was never empty. The first phone was walked to the EAP225, joined it at about 14:36:54, and the Jio dropped it at 14:37:17. The controller still showed it on the Jio at 14:40:10 and showed it on the EAP225 at 14:42:53, so it moved 3 to 5.5 minutes after the drop, the same as before.
    - Inferred: an EAP sends something else when a client leaves, perhaps a record in `connRec`, `clientConnection` or `roamRec` (6.3 INFORM keys the agent did not send at the time). Checked: those keys hold connection-failure and roam-count statistics, not a "client left" record (Observed: controller 6.3.0.112 DTOs).
  - Cause (Validated by the fix, see the lab test below): the agent sent no `time` for a client.
    - For an INFORM client, the controller sets the connection start to the INFORM time minus `time` in seconds, and a missing `time` counts as 0 (Observed: controller 6.3.0.112 client code read with `javap`; `time` is a string of days, hours, minutes and seconds). So each agent INFORM may tell the controller the client connected "now".
    - The controller has a rule that ignores another AP's report when the current connection started more than 10 s later (Observed: bytecode, log text "current short connection is newer"). But that rule is only on the newer monitor (DMP) channel. The INFORM-side rule that decides between two APs was not found (Unknown). If the INFORM side compares start times the same way, it would explain all four lab runs: the Jio always looks newer, so the EAP's report loses until the Jio entry ages out, and in the other direction the Jio wins at once.
    - Against this: the controller's displayed uptime for an agent client keeps growing (an iPhone on the Jio went from 6m59s to 10m14s), so the displayed uptime does not come from this start time.
    - Lab test of sending `time` (Validated, two runs, 2026-12-06): with `time` sent, the controller moved the phone from the Jio to the EAP225 while the Jio still listed it. Run 1: last frame to the Jio about 14:58:54, shown on the EAP225 at 14:59:42, dropped by the Jio at 14:59:43. Run 2: last frame to the Jio about 15:02:09, shown on the EAP225 at about 15:02:30, still listed by the Jio. In the four earlier runs without `time`, the move came 3 to 10 minutes after the Jio dropped the phone.
    - The controller's Uptime column counts the whole time a client has been on the network, not the time on one AP (Observed: the phone showed 25 minutes 18 s after joining the Jio). The exact INFORM-side rule is still Unknown.
    - The connected time is in `iw dev <iface> station dump` (`connected time: N seconds`). This wpad's `get_clients` has no such field. `aTime` is not uptime: it is the association time (see the `aTime` entry under INFORM).
  - The controller keeps a client for about 5 minutes after the last AP stops listing it, for a real EAP too.
    - Observed (lab, 6.3.0.112, 2026-12-06): Wi-Fi off on a phone next to the EAP225 at 13:18, gone from the Clients page by 13:23. Wi-Fi off on the same phone on the Jio at 13:24:20 (hostapd dropped it that second), gone by 13:29:56. In the roam test, the Jio dropped its stale entry at 13:11:02 and the controller moved the phone to the EAP at about 13:16, although the EAP listed the phone the whole time. So the second delay is the controller's own, not the agent's.
    - Controller 6.3.0.112 client code (read with `javap`) treats an INFORM with no `clients` key and one with an empty list the same way: neither changes the client records (Inferred). So sending `"clients": []` would not help, and the agent still leaves the key out when nobody is connected.
    - Unknown: whether a real EAP also keeps a client that roamed away from it without telling it.
  - The controller's `Client:<mac> have no wifiMode property!` warnings for agent clients come from web UI requests (`https-jsse` threads), not from INFORM handling (Observed: `server.log`). The INFORM client entry (`ClientStats` in 6.3.0.112) has no `wifiMode` key. It has keys the agent does not send, among them `pm` (PHY mode), `ps`, `bw`, `rate`, `ccq`, `time`, `duration`, `type` and `guest`. Whether one of them would fill `wifiMode` is Unknown.
  - Observed: three back-to-back neighbour scans (about 5 s each) did not disconnect a phone on the Jio.
  - `disassociation_timer` stays 0, because hostapd disconnects the client itself when a non-zero timer runs out (hostapd `wnm_send_bss_tm_req`). Only Force Disassociation (`forceDisassoc` 1) sets it, to 100 beacon intervals (about 10 s). A client disconnected this way gets only soft requests for the next 5 minutes, so a weak client with nowhere else to go is disconnected at most once every 5 minutes. Inferred: the Force path has not been run on hardware.
  - The level and timings are the agent's choice. The controller sends none.
  - The setting is kept in `.omada-roaming-<mac>.json` and works while the controller is away.
  - Validated: lab, OpenWrt 25.12, `wpad-mbedtls`. The agent's poller, run with a test level of -50 dBm, sent one request to a phone at -53 dBm after its first minute and none in the next 20 s. The phone answered status 7 and stayed. hostapd's `bss_transition_request_tx` and `bss_transition_response_rx` counters went up by one. The SSID had Load Balance on (so `bss_transition=1`) and usteer was running for Band Steering. A phone's reaction without them is not tested.
  - Validated: lab, 6.3.0.112. Turning Non-Stick on in Site Settings sent SET key `roaming` with `nonStickRoaming` 1. The agent logged "Non-Stick Roaming on", saved the state file and answered `error=0`. After an agent restart the poller ran again without a new SET (seen with `ubus monitor`). Turning it off stopped the polling. No controller `ERROR` lines.
  - Observed: controller 6.3.0.112 web code. The site settings page keeps `forceDisassociationEnable` (default off) in its data model but shows no control for it, so from the UI `forceDisassoc` is always 0.
- Band Steering (usteer 2025.10.04, read from its source):
  - Band Steering Prefer sets `band_steering_interval` 120000. Every 2 minutes usteer asks 2.4 GHz clients with a good signal to move to a 5 GHz radio of the same AP with an 802.11v BSS Transition request. It never kicks. It needs full `wpad`, both bands and clients that support 802.11v.
  - Balance is applied like Prefer. usteer only balances by client count by refusing associations, with no way back for the client.
  - usteer is not used for Non-Stick. Its `roam_trigger_snr` suggests only other usteer APs, and its `min_snr` kicks clients and refuses weak ones. An earlier version set `min_snr` -75 dBm for Non-Stick with Force Disassociation. The agent removes it at start.
- Ping-Pong Suppression and AI Roaming are sent but not applied. Nothing on OpenWrt matches them. They are logged.
- Fast Roaming is still applied per SSID (802.11r). The site checkbox changes nothing on the AP.
- When Band Steering is off, usteer is stopped and its `enabled` option is 0. A running usteer changes the AP even with every policy off: it adds 802.11k/v to the beacons, delays probes and associations up to 100 ms, and replaces hostapd's neighbour list.
  - Right after usteer is installed, the agent stops it until the controller turns Band Steering on (Validated: lab).
- Validated: lab, 6.3.0.112, OpenWrt 25.12, `wpad-mbedtls` and `usteer` 2025.10.04. Each save reached the AP and `ubus call usteer get_config` showed the new values. Everything off stopped `usteerd`. No controller `ERROR` lines.
- Unknown: how clients react, and whether a real EAP uses the ping-pong thresholds or reports roaming data (`roamingInform` 2.0 in the template; not advertised).

### EAP ACL

Status: ✅

- On by default on OpenWrt with `uci` and `nft`. Set `OMADA_CAP_ACL=false` to refuse ACL rules.
- The agent reports component `acl` 2.1 and `ipGroup`, `ipPortGroup`, `ipv6Group` and `ipv6PortGroup` 1.0, as the EAP225 on 5.3.2 does. Without `acl` the controller does not send the rules ("all setting null"). With `acl` alone a full sync sent the rules but not the groups they name (Observed: lab, 6.3.0.112).
- Network Config → ACL → EAP ACL sends SET `acl` (Observed: lab, EAP225 and Jio):
  - `{"acls": [{"id", "priority", "operation", "policy", "service", "srcType", "source", "dstType", "destination"}]}` with `configVersionInc`. A full sync adds `"action": 1` and lists every rule.
  - `policy`: 0 Deny, 1 Permit. `service`: IP protocol numbers, 256 for all. `operation`: 1 add, 2 delete, 3 edit (Inferred from controller code).
  - `srcType`/`dstType`: 0 network (subnets as strings, IPv6 in `sourceIpv6`/`destinationIpv6`), 1 IP group, 2 IP-Port group, 4 SSID (source only, `[{"ssidId", "radioId"}]`), 6 IPv6 group, 7 IPv6-Port group (Inferred from controller code, types 1 and 4 Observed).
  - Groups come as their own keys: `ipGroup.ipGroups[{id, operation, ipSubnets}]`, `ipPortGroup.ipPortGroups[{.., portRanges}]` and the IPv6 forms.
  - The controller lists only SSIDs that are on for this AP. A rule whose only SSID was off on the EAP225 was not sent to it at all (Observed).
  - The EAP225 answers `{"acl": {"acls": [{"id", "errCode"}], "errCode"}}` (Observed). The agent answers the same way, and lists group ids for the group keys.
- The agent builds the nftables netdev table `openomada_acl` on ingress of every SSID interface it manages:
  - One line per rule and address family, in priority order. The first match wins and unmatched traffic passes.
  - SSID rules match the SSID's interfaces. Network and group sources match the source address on every SSID.
  - Port groups match TCP and UDP ports: destination ports for a destination group, source ports for a source group (Inferred). Each port group gets its own line, so a port of one group is not matched with an address of another.
  - Overlapping subnets and port ranges are merged, because nft refuses overlaps in one set.
  - Only traffic that clients send is checked. Replies to a client's own connection are not.
  - A Permit rule ends the ACL check only. The Guest Network table still keeps guest clients off the LAN.
  - A Wi-Fi reload recreates the interfaces, so a background check rebuilds the table when they change (once a second). It also reads the SSID-to-interface map again every 30 seconds. A table nft refuses is tried again after 30 seconds, then less often, or at once when the rules or the interfaces change. The table is loaded again even when its text is the same: the kernel drops a netdev chain's hook when its interface goes away, and does not add it back for the new one (Validated: lab Jio, Linux 6.12, `wifi down radio0; wifi up radio0` gave `phy0-ap1` a new ifindex, the table was loaded again, and it hooked all four interfaces; before this fix the PPSK rate table lost `phy0-ap1` this way).
- Rules and groups are saved in `.omada-acl-<mac>.json`, because a reconnect does not send them again and a reboot empties the table.
- Refused: a rule that names an unknown group, a group with port masks (`portMasks`), a bad subnet or protocol, and any rule while `OMADA_CAP_ACL=false`. Groups alone are always accepted, because every full sync sends them.
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): a Permit rule from two SSIDs to `IPGroup_Any` came in a full sync, loaded as one line on the 4 SSID interfaces, and was saved. The agent answered with no error.
- Validated (same Jio): `nft -c` accepted the tables built for SSID, network, IP group, IP-Port group and IPv6-Port group rules with TCP, UDP and ICMP.
- Validated (lab Jio, 2026-12-12): the controller sent an IPv6-Port group and an IP-Port group, and a rule for each. The SETs matched the parser, the agent answered with no error, and nft loaded one line per rule:
  - Deny from one SSID to an IPv6-Port group (`2001:db8:1::/48`, ports 8443 and 9000–9001): `ip6 daddr` with TCP/UDP `dport { 8443, 9000-9001 }` on that SSID's 2 interfaces.
  - Deny from `IPGroup_Any` to an IP-Port group (`198.51.100.0/24`, port 8080): `ip daddr` with `dport 8080` on all 4 interfaces, with no source match.
  - The IPv6-Port group carries `"portType": 0` next to `portRanges`. The IPv4 IP-Port group has no `portType` (Observed). The UI offers only "IP-Port Range" for both, so the agent refuses any other `portType` as a port mask.
- Validated (phone test, lab Jio, 2026-12-10): with the lab rule set to Deny, an Android phone on the SSID could not open an IPv4-only site. Set back to Permit, the site opened again.
- Validated (simulated clients, Linux 7.2 container, nftables 1.1.6, 2026-12-15): the agent's own table was loaded on a bridge with three clients in network namespaces and a server with two IPv4 and two IPv6 addresses. All 27 checks passed, with TCP, UDP and ping:
  - A Deny to an IPv6-Port group blocked only its address and ports, only from that SSID. A Deny to an IPv6 group blocked all traffic to it.
  - A Deny to an IP-Port group blocked only that address and port. Two port groups in one rule did not mix addresses and ports.
  - A Permit before a Deny let its port through. A TCP-only rule left UDP alone.

Not tested:

- IPv6 and port-group rules with a real Wi-Fi client. They were tested with simulated clients (above).
- A full sync with no `acl` key clears all rules. That the controller leaves the key out when there are no rules is Inferred.
- What a real EAP does with replies, and with traffic between two of its own clients.
- Rules also apply to clients on their own VLAN (Dynamic VLAN or a PPSK key). Before 2026-12-15 those clients were not filtered. Validated (lab Jio, two virtual clients): with a Deny rule for the SSID, neither client could ping its gateway.
  - Known limit: the first client on a VLAN is not filtered for up to a second after it joins, until the agent sees its interface.

### EAP URL filtering

On by default since 2026-12-16. Turn it off with `OMADA_CAP_URL_FILTER=false`. It needs `nft` and `dnsmasq`. Nothing changes for clients until the controller sends a rule.

- Wire format (Observed: lab, EAP225, 6.3.0.112): `urlFiltering: {"rules": [{"id", "index", "operation", "policy", "sources": [{"ssidId", "radioId"}], "urls": [...]}]}`. Changes arrive with `configVersionInc`, and the reply is `{"rules": [{"id", "errCode"}], "errCode"}`. `policy` 0 is Deny (Observed). 1 is Permit (Inferred, as for the EAP ACL). With the switch on, the agent reports the `urlFiltering` 1.0 component. The controller sends the key only to an AP with this component (Inferred: controller code).
- An AP that only bridges cannot read HTTP or TLS host names with nftables, so the agent filters DNS:
  - One dnsmasq instance per set of rules, on port 5354 and up, on `br-lan`. It answers 0.0.0.0 and :: for a blocked domain and sends other queries to the AP's own upstream DNS servers.
  - An nftables netdev table on each filtered SSID interface gives client DNS queries (port 53) the bridge's MAC and a mark, so the bridge hands them to the AP. An inet table redirects the marked queries to the instance's port. Conntrack puts the original DNS server back as the answer's source.
  - DNS over TLS (port 853) from a filtered SSID is dropped. The lab phones sent only port 853 at first, so without this nothing was filtered (Observed). Android falls back to port 53 when 853 fails.
- Matching follows dnsmasq (Observed: dnsmasq 2.93 on the Jio). `example.com` blocks the domain and its subdomains. `*.example.com` blocks the subdomains only. A scheme, port or path is dropped. The most specific domain wins, so a Permit rule for `a.example.com` beats a Deny rule for `example.com`. For the same domain, the lower `index` wins. What an EAP matches is Unknown.
- Rules are saved to `.omada-url-filter-<mac>.json`, so the filter works again after a restart before the controller is back. Instances left by an earlier run are stopped at start. Every 5 s the agent lists the Wi-Fi interfaces in sysfs. It reads ubus and UCI and reloads the tables only when an interface changed or an instance stopped, and every 30 s in case ubus was late.
- Tested:
  - Unit tests: parsing, the saved state, URL parsing, rule order, instances, tables, and the cases below.
  - Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): the lab rule (Deny `blocked.example.com` and `*.example.net` on one SSID) started one instance and loaded the tables on both of the SSID's interfaces, with `SET_RESPONSE` error 0. The instance answered 0.0.0.0 for both blocked names, and real addresses for `example.net` and `openwrt.org`. Two phones on the SSID first sent only DNS over TLS. Once port 853 was dropped they sent plain DNS: 13 queries in about a minute were redirected and each got an answer from the instance (conntrack), and the phones stayed connected. A restart left the old instance running, so the agent now stops it at start (BusyBox has no `pkill`). The controller logged no errors.
  - Validated (lab Jio, 2026-12-10, polling and hardening fixes): after a full `wifi` restart the filter was back 7 s later. A killed filter dnsmasq was started again. Adding a URL to the rule gave SET error 0, with one instance on port 5354 that answered `::` for the new name.
- Permit (Observed: lab Jio, 6.3.0.112, 2026-12-10): switching the lab rule to Permit sent `policy` 1, and the SET reply had no error. With only Permit rules on an SSID the agent stops filtering it, because the default is to allow (logged `URL filter: off`).
- Validated (phone test, lab Jio, 2026-12-10): with `example.org` added to the rule, an Android phone on the SSID could not open it. Android had to have Private DNS set to Automatic, as a fixed Private DNS server failed on the SSID ("private DNS server cannot be accessed").
- Observed (same test): an iPhone on the SSID still opened `example.org`. It had a DNS app and profile (removed for the test) and sent DNS to public resolvers on port 853, which was dropped, and port 53, which went to the filter. It never asked for `example.org` in plain DNS, so it most likely got the address over DNS over HTTPS or from a cache (Inferred). A phone that uses its own encrypted DNS gets past this filter.
- Observed: `*.example.net` does not block `example.net` itself. Browsers asked only for `example.net` when `www.example.net` was typed, so the site opened. Add both names to block both.
- Validated (lab Jio, OpenWrt 25.12.6, a virtual client and a test DNS server, 2026-12-16): Deny `example.com` and `*.example.net`, Permit `a.example.com`. Over IPv4 and over IPv6 DNS, `example.com` and `www.example.com` were blocked, `a.example.com` and `b.a.example.com` were not, `www.example.net` was blocked, and `example.net` and `example.org` were not. Port 853 was blocked. With the rules removed everything opened again.
- Known limits:
  - Only SSIDs bridged into the LAN bridge (`OMADA_OPENWRT_LAN_BRIDGE`, default `br-lan`) are filtered. An SSID on a VLAN bridge is skipped with one warning.
  - If `/tmp/resolv.conf.d/resolv.conf.auto` has no `nameserver` (a static IP with no DNS server set), nothing is redirected and the SET reports an error, so client DNS keeps working.
  - DNS over HTTPS, a resolver on another port, and cached answers are not filtered.
  - If an instance does not start, its SSIDs are not redirected, so their DNS keeps working, and the SET reports an error.
  - Stopping the agent leaves the filter running until the next start or reboot.
- When the rules change, the new DNS filter starts first, then the redirects change, then the old one stops. If the redirects cannot be changed, the old filter keeps running and the agent tries again after 30 s. After an agent restart, the filter of the earlier run also stays until the new redirects are in. Before it is stopped, its command line and start time are checked again, because its process number may belong to another program by then. Tested with unit tests.
- With a feature switched off (`OMADA_CAP_ACL`, `OMADA_CAP_URL_FILTER`, the rate limits, the multicast filter, Guest Network or Prohibit Wi-Fi Sharing), the agent removes the table an earlier run left when it starts. If that fails, it tries again after 30 s, then less often, up to every 10 minutes. The DNS filter stops only after its table is gone.

### Reboot

Status: ✅

- On by default on OpenWrt. Set `OMADA_CAP_REBOOT=false` to refuse it.
- The device list's Reboot sends SET key `system` with `{"action": 0}`. A Reboot Schedule sends `{"action": 2, "param": {"rebootDelay": 60000}}` 60 seconds before its time (Observed: lab, 6.3.0.112). The controller runs the schedule itself. It never sends the `rebootSchedule` key to an AP (Inferred from controller code).
- The agent answers the SET first, then runs `reboot` after 3 seconds (action 0) or after `rebootDelay` (action 2). A second request while a reboot is waiting is ignored.
- Refused: other `action` values (Unknown, and may include a reset), and a delay over one hour.
- Before this, the agent refused `system` with "unsupported keys", while it already reported the `system` component.
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-09): Reboot in the device list. The agent answered the SET, the Jio rebooted 3 seconds later and was adopted again about 90 seconds later. 0 controller errors.
- Validated (same lab): a daily Reboot Schedule at 23:04 for the Jio. The SET came at 23:03:00 with `rebootDelay` 60000, the agent answered it, and the Jio rebooted at 23:04 and was adopted again. 0 controller errors.
- Not tested: a reboot while an IP Settings or Management VLAN rollback is waiting.

### Network Check

Status: ✅

- Components `ping`/`traceroute`/`dnslookup`/`arptable` (`1.0`) show Tools → Network Check.
- SET keys carry `cmdId`, `dest`, `additional{cnt, pktSize}`.
- Output goes back as plain `NOTIFY_REQUEST` (type 80; `NOTIFY_REQUEST_V2` from an AP is rejected with "Not supported device type: ap") with `sub=5` (TROUBLESHOOTING), `nre=1`, `ctnt={cmdId, troubleshooting{msg, bof, seq, finish}}`.
- `msg` must be base64 because the UI decodes it with `atob` (Validated: lab, 6.3.0.111).

### Packet Capture

Status: ✅

- Network Tools → Packet Capture, wireless only. `OMADA_CAP_PACKET_CAPTURE` (on when `tcpdump` is installed) reports components `packageCapture` and `transferChannel` (`1.0`, as an EAP683 UR template lists).
- The installer installs `tcpdump` (since 2026-12-14). Before, a fresh install had none, so the controller's tools menu for the Jio showed only Network Check, while the EAP225's showed Network Check, Packet Capture and Terminal (Observed: lab, 6.3.0.112, 2026-12-14). Terminal is not offered for the Jio; see [Remote terminal](#remote-terminal). Validated (lab Jio, same day): after a deploy that installed `tcpdump`, the Jio's menu showed Network Check and Packet Capture.
- SET `packageCapture` {`nid`, `captureInfo` {`duration`, `totalSize`, `packageSize`, `interface`, `channel`}, `operation` "start" or "stop"}. For a wireless capture `interface` is the SSID name and `channel` is the radio (0 = 2.4 GHz, 1 = 5 GHz) (Observed: lab Jio, Controller 6.3.0.112). A wired capture sends `captureMode` and "LAN Port" instead (Observed: EAP225).
- The agent runs `tcpdump -i <interface> -s <packageSize> -U -w ...` on each interface with that SSID on that radio, for `duration` seconds or until `totalSize` bytes, then trims the pcap to `totalSize` at a packet boundary.
- GET `pktCapStatus` {`getStatus`: 1} is answered `{"status": 1}` while capturing and 0 after (Observed: EAP225).
- When done, the agent sends NOTIFY (type 80) `sub` 6 `ctnt` {`cmdId` (the `nid`), `type` 1, `errCode`, `fileInfos` {`fileName` "<MAC>_<yyyy-mm-dd-hh-mm>.tgz", `filePath`, `fileSize`, `md5`}}. The `.tgz` holds one pcap per interface. It is kept in memory for 10 minutes.
- Download, seen on the EAP225 first (Observed, 2026-12-12):
  1. SET `transferChannel` {`port` 29815, `token`}. A paired EAP also gets `aesKey` and `iv`; the agent refuses that form.
  2. The AP opens a second ECSP TLS connection to that port and sends PRE_CONNECT_INFO {`token`}. The controller answers `{"errCode": 0}`. Only then does the AP answer the SET.
  3. The controller asks for 512 KiB parts with type 0x160000 {`fileTransfer` {`fileName`, `filePath`, `startIndex`, `endIndex` (the last byte), `partition`}}.
  4. The AP answers each with type 0x170000 {`errcode` 0, `fileTransfer` {`fileName`, `fileType` "tgz", `compression` "tar", `partition`, `errCode`, `data` (base64)}}.
- The agent serves only the file it made, by name, and closes the connection after 60 s with no request.
- Validated (lab Jio, Controller 6.3.0.112, 2026-12-12): a 10 s capture on grad1e-test 5 GHz ran on `phy1-ap0` only. Download saved a 661-byte `.tgz` whose MD5 matched the NOTIFY. A capture with random UDP traffic (1.17 MB file, before the trim was added) came down in three parts (0–524287, 524288–1048575, 1048576–end) with a matching MD5. The controller logged no errors from it.
- Validated (same day): with the trim, a capture with random traffic stopped at the 1 MiB limit (1003425-byte `.tgz`). Stop after 12 s of a 30 s capture sent `{"operation": "stop"}`; the agent ended `tcpdump` within 1 s and sent the NOTIFY.
- Not tested: a capture of both bands of one SSID at once (the UI asks for one band).
- Known limits: wired capture is refused (the controller lists no LAN port for the Jio). Stream mode and capture filters are not supported.

### SNMP

Status: ✅

- Component `snmp` (`1.0`, advertised when `snmpd` is installed) shows Config → Services → SNMP.
- SET key `snmp` carries `location`, `contact`, `v1v2cEnable`, `community`, `v3Enable`, `v3Username`, `v3SecurityLevel` (0 noAuthNoPriv, 1 authNoPriv, 2 authPriv), `v3AuthMode` (1 MD5, 2 SHA), `v3Password`, `v3PrivacyMode` (1 DES, 2 AES), `v3PrivacyPassword`.
- The v3 level/mode fields and privacy password are sent only when the AP lists component `service` >= `1.1` (`ApImage.supportSnmpV3Plus`).
- Otherwise only `v3Username`/`v3Password` arrive, so the agent advertises `service` `1.1` with `snmp`.
- Applied to `/etc/config/snmpd` (read-only access).
- snmpd is stopped when both versions are off (Validated: lab, 6.3.0.111, `snmpget` v2c and v3 authPriv SHA/AES).

### LLDP

Status: 🟡

- `devCap.supportLldp=1` with components `lldp` and `lldpInform` (`1.0`, advertised when `lldpd` and `lldpcli` are installed) shows the per-AP LLDP switch (Observed: 6.3.0.111 model templates list all three for EAPs).
- SET key `lldp` is `{"enable": 1|0}`.
- The controller resolves the per-AP and site settings itself.
- On: `lldpd.config` gets `enable_lldp=1`, CDP/FDP/SONMP/EDP off, `interface` = the LAN bridge's wired ports, and the package's placeholder LLDP-MED `lldp_location` is removed.
- lldpd is enabled and restarted.
- `cid_interface` is set to the same LAN ports, so the chassis ID is a LAN port's MAC (subtype MAC). Without it lldpd took the Jio's `eth0`, which has a random MAC. On devices whose LAN ports have random MACs it is still not the device MAC.
- `lldp_syscapabilities` is `bridge,wlan`, as an EAP reports. lldpd's default also set Router, since IP forwarding is on.
- Validated (home, SG2428P switch, Controller 6.3.0.112, 2026-12-12): before the change the switch saw each Jio with a random chassis ID (for example `A2-EC-…` for a Jio whose LAN MAC is `AC-10-…`) and capabilities `00010100` (Router, Bridge). With the options set by hand on one Jio, the switch saw the Jio's LAN MAC as chassis ID and `00001100` (WLAN, Bridge), the same as the two EAP650s.
- System name: an EAP sends the name it has in the controller (Observed: an SG2428P listed the EAP650s and the EAP225 by their controller names on 2026-12-12, and the Jios as `OpenWrt`).
- The name comes in SET key `common`, `{"name": "<device name>", "country": <code>}` (Inferred: controller 6.3.0.112 message classes). The name is base64 of the UTF-8 name (Observed: home controller, 6.3.0.112, 2026-12-12). The agent decodes it, and keeps a value that does not decode to printable text as it is. The controller sends it only to a device that reports component `common`. The EAP650 and EAP225 report `common` 1.0.
- The agent reports `common` 1.0 when LLDP is supported and writes the name to `lldpd.config.lldp_hostname`. Quotes, backslashes and control characters are dropped, and the name is cut to 255 bytes. A running lldpd is restarted when the name changes. The option stays when LLDP is off.
- `country` sets the Wi-Fi country (see [Site country](#site-country)). A full sync sent `common` with the name only (Observed: home, 2026-12-12).
- Validated (home, SG2428P, Controller 6.3.0.112, 2026-12-12): after Force Provision the three Jios set `lldp_hostname` to their controller names, and the switch listed them by those names, like the EAPs.

### Site country

- The controller adds `country` to SET key `common` only for an AP that reports component `common` at version 1.1 or later. At 1.0 it sends only `name` (Observed: Controller 6.3.0.112 bytecode, 2026-12-12). The value is the site country. The EAP683 UR (US and EU) and EAP225 templates report `common` 1.0, so none of them gets a country. This explains the tests below, which ran while the agent also reported 1.0. The agent now reports 1.1 while `OMADA_CAP_WIFI_COUNTRY` is on. The full AP config also carries it: a Force Provision on Jio .8 sent the site country in the rebuild reply's `common` (Validated: home, 2026-12-12 19:47; the agent rewrote its saved country file, which held a marker, to IN). A new adoption is likely to get it the same way (Inferred).
- Observed (home controller 6.3.0.112, 2026-12-12): changing the site country from India to Panama and back sent no `country` to any AP. Each AP got only `controllerSetting` and `wirelessAdv_2G`/`wirelessAdv_5G`. All APs on that site are US models: EAP650(US), EAP225-Outdoor(US), and the Jios, which report EAP683 UR(US). So the Jios kept country IN.
- Observed (same controller, 2026-12-12 19:07-19:10): with home Jio .8 reporting `customizeRegion` 276, the controller listed it as EAP683 UR(EU). The controller's model templates give 276 for the EU model and 841 for the US one. Changing the site country from India to Germany still sent .8 only `controllerSetting` and `wirelessAdv_*`, no `country`. So the region the AP reports is not what decides it. The `common` component version does (see the first bullet).
- Validated (home Jio .8 reporting `common` 1.1, Controller 6.3.0.112, 2026-12-12 19:36-19:41): changing the site country from India to Panama sent .8 `common` with `country` 591. Only .8 got it, as the other APs report 1.0. The agent set PA on both radios, and the kernel switched to PA (DFS-FCC). After an agent restart it negotiated, and the controller showed the DFS channel bands and offered 160 MHz for .8. Changing back to India sent 356, and .8 went back to IN. No controller errors.
- The controller builds an AP's channel and width choices from the channel list the AP reports. With the site set to Panama, the EAP650 (US channel list, DFS channels included) offered 160 MHz on 5 GHz. The Jio, which reports its IN list with no DFS channels, offered only 20, 40 and 80 MHz (Observed). So 160 MHz on a Jio needs a country whose regulatory rules give it DFS channels, set on the Jio itself with `OMADA_WIFI_COUNTRY`.
- `country` is the ISO 3166-1 numeric code, except the United States (841) and one South Korea entry (412) (Inferred: the controller's country list).
- The agent maps it to a two-letter code and runs the same steps as `OMADA_WIFI_COUNTRY`: `wireless.<radio>.country` on every radio, `wifi reload`, and `iw reg set` if the kernel has not switched. An unknown code is logged and changes nothing.
- The code is saved in `.omada-wifi-country-<mac>.json`. At startup it wins over `OMADA_WIFI_COUNTRY`.
- `OMADA_CAP_WIFI_COUNTRY` (default on with Wi-Fi radios) turns it off. The agent reports component `common` 1.1 while it is on, and 1.0 when only LLDP is on (the controller then sends just the name).
- Known limits: the channel lists the agent reports are read at startup, so they follow the new country only after the agent restarts.
- Unknown: whether a real EAP reports a different `customizeRegion` after the change. The agent keeps reporting `OMADA_CUSTOMIZE_REGION`.
- The channel list goes only in DEVICE_NEGOTIATION. When it changed, the next reconnect negotiates instead of a rebuild (see [Session rebuild](#session-rebuild)).
- Off: lldpd is stopped and disabled.
- While lldpd runs, inform key `lldp` carries `{"lldps": [{"port": <OMADA_LAN_PORT>, "neighbors": [{"chassisId", "portId", "name", "description", "capabilities"}]}]}` from `lldpcli -f json0 show neighbors` (cached 30 s).
- `capabilities` is 8 characters of `0`/`1` for station, DOCSIS, telephone, router, WLAN, bridge, repeater, other.
- A MAC chassis ID is sent as `AA-BB-CC-DD-EE-FF` (Inferred: matches how the controller writes device MACs).

### Site time zone

Status: ✅

- SYSTEM_NEGOTIATION carries `timeSetting` (`timeZone`, `date`, `time`, `ntpEnable`) and `dst` (`enable`, `start`, `end`, `offset`) at every connect.
- On a managed reconnect SYSTEM_NEGOTIATION had no `configVersion` and no `sequenceId`. Its keys were `abnormalDetect`, `components_v2`, `controllerSetting`, `dst`, `informInterval`, `sideParams` and `timeSetting` (Observed: lab, 6.3.0.112). Unknown: whether a first adoption carries them.
- `timeZone` is the site's standard UTC offset in minutes plus 720 (Observed: 1050 for UTC+05:30; the zone name is not sent).
- The agent writes the offset as a POSIX TZ string to `system.@system[0].timezone` (e.g. `<+0530>-5:30`), removes `zonename`, and reloads `/etc/init.d/system`.
- Nothing is written when it already matches.
- `dst` carries `enable`, `offset` (seconds) and the next `start`/`end` as Unix times (Observed: London site → last Sundays of March and October 2027, 01:00 UTC).
- They become POSIX `Mm.w.d/time` rules, e.g. `<+00>0<+01>-1,M3.5.0/1,M10.5.0`.
- A transition on one of the last 7 days of a month is taken as "last" (Inferred: the UI offers First to Fourth and Last).
- Rules that are not "Nth weekday of the month" (some years in Chile or Israel) are approximated until the controller sends the next period.
- Out-of-range `dst` values are ignored (standard offset only).
- A SET without `dst` keeps the daylight-saving rules already on the AP.
- Saving the site's time settings sends a live SET with `timeSetting` and `dst`.
- NTP and the clock are left alone.
- `OMADA_CAP_TIMEZONE=false` turns it off (Validated: lab, 6.3.0.111, India → `<+0530>-5:30`, London with Auto DST → rules above; London/Sydney/New York rules match tzdata for 2026–2029).

### IP Settings

Status: ✅

- Device Config → IP Settings sends SET key `lanSetting` (`connType` 0 static / 1 DHCP, `ipAddr`, `netMask`, `gateway`, `preferredDNS`, `alternateDNS`, `useFallBack`, `fallBackIp`, `fallBackMask`, `fallbackGateway`).
- It is applied to `network.<lan>` 2 s after SET_RESPONSE, as on an EAP. `OMADA_CAP_IP_SETTINGS=false` turns this off (on by default since the agent has `uci`).
- The controller's default is DHCP, so an AP with a static address on OpenWrt moves to DHCP after adoption (Inferred: from the default `lanSetting`).
- A detached watchdog restores the whole previous `/etc/config/network` (so other network edits made in that window are reverted too) after 180 s unless the agent confirms the change. It starts before the change is committed, so it also works when the agent stops right after the commit.
- The agent confirms when the reload worked, netifd runs the interface with the new protocol, device, static address and netmask, and a TCP connection to the controller opens. A reload that failed is run again until the time is up. When netifd gives no status, the change is not kept. The TCP connection is not tied to one interface, so an AP with a second way to the controller could keep a change that does not work (Inferred).
- A different IP or VLAN change that arrives while one is being checked fails the SET. The same one sent again is answered as applied.
- The ECSP session is restarted so it binds to the new address.
- After a rollback the controller still holds the bad setting and resends it on a full sync, so the agent skips a change it rolled back (until reboot).
- The rollback survives a reboot. The new config is committed to flash at once, so the copy of the old config and a `pending.<id>` note go to flash too, in `/etc/open-omada/ip-rollback/`, before the commit. The note holds the change's fingerprint and the boot id.
  - If the AP reboots before the change is confirmed, the watchdog is gone. At start the agent finds the note from an earlier boot and guards the change again: a new watchdog and a new 180 s window. If the controller answers, the change is kept. If not, the old config goes back and the change is skipped until the next reboot.
  - The agent looks for the watchdog in the process list. When it still runs (only the agent restarted), the agent goes on checking the change and takes no other one until it is kept or undone. After a rollback starts, the agent waits until the watchdog process has ended, which takes a few minutes at most: it stops a reload that hangs after 90 s. A change left without a watchdog is guarded again, in the same boot too.
  - The watchdog writes each old file next to its copy and then moves it into place. It keeps the copies and the note when the reload after that failed. Only the watchdog puts files back. When a commit fails and a part of the change may be saved, or something is still staged, the agent renames the note to `rolling.<id>` and the watchdog puts the old config back at once (it checks for that file every second). A Wi-Fi change from the controller while it waited would be lost. The agent takes no other IP change until then. Validated (lab Jio, 2026-12-17): a change that `uci` saved but whose check was made to fail went back, also with the controller reachable, and the same setting was taken again later. Validated (lab Jio, 2026-12-17, with a 120 s timer): the old config was back 3 s after the save failed, and the four configs were the same as before.
  - The agent keeps a change by renaming its note to `confirmed.<id>`. The watchdog undoes one by renaming it to `rolling.<id>`. Only one rename can work, so the two never both decide. When a watchdog is stopped before it is done, the agent starts a new one. When only the reload after the rollback failed, the agent runs it again every 30 s, and takes a new change meanwhile. The network and the Wi-Fi reload are each due until that one works.
  - Once a rollback began, only the rollback goes on, also after a reboot and when the controller answers: one of the two files may be back already. The same goes for a change that was not saved completely. `committed.<id>` says that it was.
  - `uci` reads the change from the file `commit.<id>`. Before the watchdog puts the old config back, it removes that file and stops a `uci` that still reads it, so nothing is saved after the rollback. A missing file makes `uci` fail and save nothing (Observed: OpenWrt 25.12.6).
  - The copies are readable by root only: the wireless one holds Wi-Fi keys.
  - A note whose copy is missing is removed and the config is kept, with an error in the log.
  - The record of a rolled-back change stays in `/tmp`, so a reboot forgets it.
  - Validated (lab AP, OpenWrt 25.12.6): a static address on an unreachable subnet was applied, then the AP was rebooted 60 s later. After the boot the agent guarded the change again and the old address came back 180 s later. A leftover note whose controller was reachable was confirmed and cleaned up.
  - Validated (lab Jio, OpenWrt 25.12.6, 2026-12-16, adapter run by a test script):
    - The process was killed right after it committed a static address on an unreachable subnet. The watchdog put the old config back.
    - The same, with the watchdog killed too and the agent service restarted. The agent found the change, guarded it again, and the old config went back 3 minutes later.
    - A good static address was live after 4 s and confirmed after about 90 s, when the lab controller could be reached again.
    - The agent service was restarted while the rollback timer ran (2026-12-17). A bad address went back when the time was up. A good one was confirmed by the new agent and kept.
  - Validated (lab Jio, OpenWrt 25.12.6, 2026-12-17):
    - A rollback that had put back only the wireless config was finished at the next agent start, with the controller reachable.
    - A `uci` that hung with the new address read but not saved was stopped when the time was up. Nothing was saved after it.
    - A reload that hangs was stopped, and the next run finished the rollback. This ran the real script on test files, with a short time limit and a fake reload command.
  - Not tested: a power cut in the moment between the copy and the uci commit, and a failed restore (unit tests only).
  - Known limits, left as they are on purpose (Inferred: code review, 2026-12-09): a power cut before the note is written leaves an unused copy behind. A change that was never applied is still marked as rejected. A restore that fails is tried again on every boot.
  - A Management VLAN change also puts the wireless copy back after a reboot.
    - Validated (lab Jio, OpenWrt 25.12.6, 6.3.0.112, 2026-12-09): Management VLAN 30 was turned on where the uplink does not carry it, and the AP was rebooted 75 s later. After the boot the agent guarded the change again, and 180 s later `/etc/config/network` and `/etc/config/wireless` were back, byte for byte the same as before (same md5). The SSIDs were on `lan` again. The controller's later "off" changed nothing.
- DEVICE_NEGOTIATION reports the running `lanSetting`.
- The agent lists component `lan` 1.0 (as the EAP225 does) when IP settings are on. Without it, Controller 6.3.0.112 built no `lanSetting` when IP Settings were saved for a Jio: the log said `failed to genConfigBodyAndAddVersion with keys:[LAN_SETTING]` and nothing was sent (Observed: home controller, 2026-12-12, for both DHCP and Static). The same save for an EAP225 sent `lanSetting` at once. Earlier lab tests got `lanSetting` without `lan`; how is Unknown (maybe only in a full sync).
  - Validated (home Jio, Controller 6.3.0.112, 2026-12-12): with `lan` listed, a full sync carried `lanSetting`, and saving the Jio's IP Settings (Secondary DNS added, then removed) sent `lanSetting` at once. The agent applied each in 2 s and kept it once the controller answered (7 s). No controller errors.
- Use Fixed IP Address (DHCP mode): the controller sends the gateway a DHCP reservation (`clientIpBinding`) for the AP's MAC, and the AP only `lanSetting` with `connType` 1 and the fallback (Observed: EAP225, home controller, 2026-12-12). The EAP225 then got a pool address (`.110`), not the reserved one, so the reservation did not apply to that first lease. Why is Unknown.
  - Validated (home Jio, same day): a Jio moved from static `.8` to DHCP with the fixed IP `.8` got `.8` on its first lease. That address is outside the DHCP pool (`.100` to `.254`), so it came from the reservation.
- DHCP fallback: the fallback address is stored as `network.<lan>.openomada_fallback` (+ `_gateway`) and reported back.
- While DHCP has no lease for 30 s the agent adds it to the LAN device with `ip` (plus a default route through the fallback gateway if none exists) and removes it once a lease arrives.
- The 30 s delay is the agent's choice (Inferred: real EAP timing unknown).
- If `ip addr add` fails, nothing is recorded and the agent tries again after another 30 s (Inferred: unit tests only; it cannot be made to fail safely on an AP).
- Changing only the fallback address swaps it at once.
  - Validated (lab Jio, 2026-12-09): with DHCP replies blocked, the fallback address came up 30 s after the lease was lost, with a default route through the fallback gateway, and the agent reconnected to the controller. Changing only the fallback address in the controller swapped it 3 s after the SET, and the old address was removed. When DHCP answered again, the fallback address was removed 2 s after the lease arrived.
- Writing the fallback options does not restart the LAN interface (Validated: lab AP, OpenWrt 25.12, interface uptime kept counting).

### Guest Network SSIDs

Status: ✅

- The SSID's Guest Network switch arrives as `ssidIsolation: true` in the SSID item. Turning it on changed only `ssidIsolation` (and `operation`, `multiCast.arpCastEn`) in the SET (Observed: lab, 6.3.0.112, 2026-12-09).
- On a real EAP it keeps guests off the LAN. A laptop on the EAP225's SSID kept internet access but could not reach the AP, the gateway or the controller host (Observed: lab, 2026-12-09). TP-Link documents it as blocking 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16 ([FAQ 1060](https://www.tp-link.com/us/support/faq/1060/)).
- OpenWrt's `isolate` only stops clients of one AP from reaching each other. So for a guest SSID without a portal the agent also:
  - names the interface `omguest<band><n>` (for example `omguest5g1`) in UCI;
  - loads the nftables netdev table `openomada_guest`. On ingress of those interfaces it drops IPv4 to the three private ranges and to link-local 169.254.0.0/16, IPv6 to fc00::/7, and TCP and UDP to IPv6 link-local fe80::/10. ICMPv6 to fe80::/10 passes, so neighbour discovery and router advertisements still work.
  - DNS (UDP and TCP 53), DHCP (UDP 67) and DHCPv6 (UDP 547) are allowed first, so guests still get an address and resolve names through LAN servers. Whether an EAP allows DNS to a LAN server is Unknown.
  - A netdev chain can only name interfaces that exist, and a Wi-Fi reload recreates them. A background check reads `/sys/class/net` every second and rebuilds the table when the guest interfaces (name and ifindex) change.
- Clients of an `omguest` interface are sent with `guest: 1`, others with `guest: 0`. The controller marks a client as a guest when it is 1 (Observed: controller 6.3.0.112 code).
- A portal SSID gets no `omguest` name: it is on its own routed network, and its clients must reach the AP for the portal.
- `OMADA_CAP_GUEST_NETWORK=false` turns it off; then only `isolate` is set. It is on by default when `uci` and `nft` are there.
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-09): an open test SSID with Guest Network on came up as `omguest2g3`/`omguest5g3` with `isolate 1`. The table named both within 2 s, and again after `wifi` recreated them with new ifindexes. hostapd, `ssidStats` and the controller worked with the new names. No new controller errors.
- Validated with a phone (lab Jio, 2026-12-09): on the open guest SSID it loaded websites, but could not open the lab router or the Jio's own web page, both on private addresses. The controller listed it as a guest.
- Not tested: guest DNS through a LAN DNS server (the phone may have used the router for DNS, which is allowed), IPv6 to a unique local address, and the link-local rules (added after the lab test, unit tests only; check them with `nft -c` and a phone that tries the AP's `fe80::` address).
- Not blocked: a LAN host's global IPv6 address. An EAP's guest rules cover only private ranges (TP-Link FAQ 1060), so this may match an EAP (Unknown).
- Known limits:
  - The OWE open twin of a guest SSID keeps OpenWrt's own name, so it is not filtered.
  - Guests can still send DNS and DHCP to any private address.
  - The netdev family is used because a bridge table with `forward` and `input` chains matching the port did not load on the Jio, where `kmod-nft-bridge` is not installed.

### IPv6 (`lanv6Setting` and `ipv6List`)

Status: ✅

- Device Config → IP Settings → IPv6 sends SET key `lanv6Setting` once the AP reports the component `lanv6` 1.0, as an EAP225 does (Observed: lab controller log, 2026-12-09).
- Wire format (Observed: lab, 6.3.0.112):
  - Off: `{"ipv6DialEnable": false, "connType": 1, "dnsMode": 0}`.
  - Dynamic: `{"ipv6DialEnable": true, "connType": 1, "dnsMode": 0}`. `dnsMode` 1 adds `preferredDNS`/`alternateDNS`.
  - Static: `{"ipv6DialEnable": true, "connType": 0, "ipv6Addr": ..., "prefixLen": 64, "gateway": ..., "preferredDNS": ...}`, with no `dnsMode`.
- The agent owns the interface `network.omada_lan6` on the LAN bridge. Dynamic is `proto dhcpv6` with `reqaddress try` and `reqprefix no` (an address for the AP, no delegated prefix). Static is `proto static` with `ip6addr` and `ip6gw`. DNS servers go to `dns`, and Dynamic with servers given also sets `peerdns 0`. Off deletes the interface. `ubus call network reload` applies it.
- The IPv4 LAN interface is not touched, so a wrong IPv6 setting cannot cut the AP off the controller. There is no rollback for this reason.
- Addresses and the prefix length are checked before anything is written. A bad value fails the SET section and changes nothing.
- `deviceInfo.ipv6List` reports the bridge's IPv6 addresses while `omada_lan6` exists, link-local first, and `[]` otherwise. That is what an EAP225 sends. Tentative and DAD-failed addresses are left out.
- `OMADA_CAP_IPV6=false` turns it off (on by default when `uci` and `odhcp6c` are there).
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-09):
  - Dynamic: the Jio got a global address from the lab router within seconds. The controller API listed the link-local and global addresses, and marked `ap_lanv6Setting` as synced (1).
  - Static with documentation addresses: the options were written as sent and the address came up. IPv4 kept working.
  - Off: the interface was removed and only the link-local address was left. The controller stopped listing addresses.
  - No new controller `ERROR`/`Exception` lines.
- Not tested: Dynamic with DNS servers given, and a network that offers only DHCPv6 or only SLAAC.
- Known limits:
  - `omada_lan6` is in no firewall zone by name. Its device is the LAN bridge, which the `lan` zone already covers, so traffic is treated as LAN.
  - DEVICE_NEGOTIATION does not report the current IPv6 setting. The controller still sends it on a full sync.
  - The link-local address stays on the bridge while IPv6 is off. An EAP may have none then (Unknown).
- (Validated: lab, 6.3.0.111, static .2→.3→.2, unreachable subnet rollback, resend after rollback skipped).
- LAN DHCP server check: at startup the agent logs a warning if the AP still serves DHCP, DHCPv6 or IPv6 RA on its LAN (`dhcp.<lan>` without `ignore` set to true, and `dnsmasq` or `odhcpd` enabled).
  - DHCP counts only if `dhcpv4` is not `disabled` for dnsmasq, or is `server` for odhcpd.
  - The check also runs when the startup bootstrap is off.
  - The warning gives the commands to turn it off, for the services that are enabled. The agent never changes the DHCP settings itself, because on a device still used as a router that would cut off its clients.
  - Validated (lab AP, OpenWrt 25.12.6): no warning with `ignore='1'`. The warning appeared with `ignore='0'` and `ra='server'` staged in uci (not committed, so nothing was served).
  - Not tested: other DHCP servers (for example `odhcpd` serving DHCPv4 with `dnsmasq` removed) beyond unit tests.
- An address with a `%zone` suffix (`fe80::1%br-lan`) is refused. `ipaddress` accepts any text after `%`, so a zone could have added lines to the `uci batch`. The batch also quotes every value. The same check covers RADIUS server hosts and the portal URL host.

### SSH

Status: ⏸️ Not applied by design

- Site Network Config → SSH sends SET key `ssh` (`sshenable`, `sshserverPort`, `layer3Access`).
- The agent accepts it without changing dropbear: the controller default is SSH off, which would lock users out of OpenWrt's main admin path on the first config push.
- Open an issue if you need the controller to manage SSH.

### Rogue AP / interference scan

Status: ✅

- `rogueApScan` runs `iw dev <ap> scan ap-force` per band in the background.
- The next inform carries `rogueApList` (`mac`, `ssid`, `rid`, `ch`, `sec`, `bcn`, `signal`, `pm`, using the controller's security and phy-mode codes; own BSSIDs left out).
- Sent once: a repeated list makes the controller log `monitorScanStatusImageEnum is null`.
  - Validated: lab, Statistics → Interference Detection lists both bands.
- `rogueApGlobal`/`rogueApSetting` are passive.
- No periodic background scan, no `bandWidth`.

### Channel Scanning (RF scan)

Status: ✅

- On by default on OpenWrt when `iw` lists the radios. Set `OMADA_CAP_RF_SCAN=false` to turn it off.
- The agent reports component `rfScan` 1.1. With it, the device's Statistics tab shows Channel Scanning with a Scan button, and the scan dialog lets you pick the bands (Observed: lab, 6.3.0.112).
- Scan sends SET `rfScan` `{"cmdId": 1, "startScan": 1, "radioIdList": [0, 1]}` (Observed: lab Jio). The EAP225 reports `rfScan` 1.0 and gets no `radioIdList` (Observed).
- The AP answers the SET, then sends a NOTIFY with `sub` 2 (SET_NOTIFY) and content `{"cmdId", "rfScan": {"chanInfo": [{"rid", "chw"}], "scanResult": [{"rid", "ch", "chw", "cu", "inter": [{"interf", "interft", "interfd"}]}]}}`. The EAP225 sent this about 2 minutes after the SET (Observed). Field meanings, from the EAP225's answer:
  - `chanInfo`: each radio's current width as an Omada width code (2 = 20 MHz, 5 = 80) (Observed).
  - `scanResult`: one entry per 20 MHz channel, then one per 40 MHz and 80 MHz block. `ch` is the block's center channel and `chw` its width in MHz (Observed).
  - `cu`: busy share of the channel in percent (Inferred).
  - `interfd`: 32 counts. Count `i` holds the networks heard at about `-29 - 2*i` dBm (Inferred from controller code and the EAP225's numbers).
  - `interf`: the average signal of those networks in dBm, -95 when there are none. `interft` was 3 with networks and 0 without (Observed; meaning Unknown).
  - The EAP225 left out `rid`. The controller reads it when it is there, so the agent sends it: 6 GHz channel numbers overlap 2.4 GHz.
- The agent runs one `iw dev <ap> scan ap-force` per radio, with `iw survey dump` before and after for `cu`. A block's `cu` is the average of its 20 MHz channels, and its counts include the networks whose primary channel is in the block (Inferred). Blocks are listed only when all their 20 MHz channels are available, 160 MHz only when the radio supports it.
- After the result the controller sends the radio settings again (its "RF Scan rollback"), as it did for the EAP225 (Observed).
- Validated (lab Jio, OpenWrt 25.12, 6.3.0.112, 2026-12-10): the result went back 4 seconds after the SET with 70 entries for 2 radios. The controller took it with no `ERROR` or `Exception`.
- The chart shows the result about a minute after the AP sends it: the controller keeps the band at "Scanning" until then (Observed: lab Jio, three scans).
- Channels 169 and 173 are left out. With them the controller drew every 5 GHz bar at one spot. Without them the chart was right (Observed: lab Jio under country IN). The EAP225 lists nothing above 165.
- Validated (same Jio): the 2.4 GHz chart (channels 1 to 13, 40 MHz blocks) and the 5 GHz chart (36 to 144 and 149 to 165, with 40, 80 and 160 MHz blocks) both show. A scan of one band (`radioIdList` [1]) works too.

Not tested:

- 6 GHz and a second 5 GHz radio.
- Whether clients notice the off-channel scan. Each channel takes about 100 ms, as in WLAN Optimization.

### WLAN Optimization

Status: 🟡

- The AP lists the components `channelDeploy` 1.2 and `powerControl` 1.0 (the EAP683 UR template's versions).
  - Validated: lab, Controller 6.3.0.112. Without them WLAN Optimization lists the AP under Excluded Devices with "WLAN Optimization is not available for the device with this firmware". With them the list is empty. The reported firmware version is not the gate.
  - The controller checks `powerControl` only while power adjustment is on (Inferred: controller code). No `powerControl` SET was seen.
- Optimize Now sends SET `channelDeploy` one step at a time (Observed: lab):
  - `{"setChannel": {"radioId": 1, "channel": 40}}`, then about 10 s later
  - `{"scanChannel": {"cmdId": 8, "radioId": 1, "channel": 40, "type": 0}}`,
  - and after a radio's last channel a scan of channel 0.
  - The controller picks the channels. In the lab it asked for 6 on 2.4 GHz and 40 and 149 on 5 GHz. The steps come 40 to 50 s apart.
- The agent does not move the radio on `setChannel`. It scans the asked channel off channel with `iw dev <ap> scan freq <f> ap-force`, about 0.5 s on the lab Jio, so clients stay on the AP's channel. Channel 0 gets no reply (Inferred: it ends the radio's scan).
- If `iw` cannot scan (for example "Device or resource busy" while Non-Stick's neighbour scan runs), the agent tries once more after 2 s. If that fails too it sends no result: an empty BSS list would tell the controller the channel is free.
- The result goes back as a NOTIFY with `sub` 2 (SET_NOTIFY) and content `{"cmdId", "channelDeploy": {"scanResult": [{"radioId", "chWidth", "channels": [{"ch", "cu", "nf", "bss": [{"m", "r", "b"}]}]}]}}`:
  - `cu`: busy share of the channel in percent from `iw survey dump`, measured across the scan.
  - `nf`: noise floor in dBm. `r`: signal in dBm.
  - `chWidth` and `b`: Omada width code (2 = 20 MHz, 3 = 40, 5 = 80, 7 = 160).
  - Validated: lab. The controller stored the Jio's results in `globalrfscanresult` (`load_util`, `ns_floor`, `bandwidth`, as for the EAP225) and matched the EAP225's BSSID to that AP.
- The plan comes back as ordinary `wirelessBasic_2G` and `wirelessBasic_5G` SETs, which the UCI adapter applies.
  - Validated: lab, Global optimization. The Jio's 2.4 GHz radio moved from channel 9 (20/40 Auto) to channel 1 at 20 MHz. No `ERROR` or `Exception` in `server.log`.
- Background scan: the agent reports `supportBackground: 1` in the adoption `devCap` (an `ApDevCapV2` field), so Optimize Now sends one `{"scanChannel": {"cmdId": 1, "type": 1}}` with no channel list (Observed: lab, Controller 6.3.0.112). The controller sent the same body to the EAP225.
  - The agent runs one `iw dev <ap> scan ap-force` per radio and sends one SET_NOTIFY with every channel the radio reports in `iw survey dump`, as the EAP225 does.
  - The EAP225 answered after about 100 s with all channels of both radios, `cu` and `nf` 0 and BSSes as `{"m", "r"}` (Observed). The agent fills `cu` and `nf` from the survey and adds `b`.
  - Validated: lab Jio and EAP225, Global mode. The Jio sent 2 radios (13 and 27 channels) within seconds. The run finished as Success in Optimization History, and `server.log` had no `ERROR` or `Exception`.
  - A full scan takes the radio off its channel for a few seconds in short steps. Clients may notice a short delay.
- `OMADA_CAP_WLAN_OPTIMIZATION=false` stops listing the components and `supportBackground`, so the controller excludes the AP again.

Not tested:

- 6 GHz and a second 5 GHz radio. The Jio has neither.
- Adaptive WLAN Optimization (RRM).
- An AP whose `iw` cannot scan one frequency.

Known limits:

- `cu` for a channel other than the AP's own covers only the 0.5 s dwell, so it is rough.

### Mesh

Status: 🚧

- Not implemented.

### Switch profile

Status: 🚧

- Not implemented.

### Gateway profile

Status: 🚧

- Not implemented.

### OLT profile

Status: 🚧

- Not implemented.

## Parked work

Known gaps that are not being worked on now, and why.

### Pick-up list (2026-12-12)

Every open item below, sorted by where it can be done. Each links to its own section, which has the steps. Take one per PR.

Lab, no extra gear (lab controller, lab Jio, lab EAP225): nothing left.

Lab with a phone:

1. [SSID multicast phone test](#ssid-multicast-phone-test): needs a Chromecast or network printer and two phones (est. 45 min).
2. [Other `connRec` records](#other-connrec-records) (a phone that leaves, walks away mid-join, or is on the MAC filter list) and `radiusUsername` in [Other client keys](#other-client-keys) (a phone on the 802.1X SSID). Est. 30 min each in the lab, then 1 to 2 h to build.

Home only (Omada gateway, VLAN 20 uplink, several APs to walk between):

1. [Controller in another subnet](#controller-in-another-subnet): the gateway sends DHCP option 138 (est. 30 min).
2. [Client steering (`usteer`) for Load Balance](#client-steering-usteer-for-load-balance): the roaming walk test first.
3. [DHCP Option 82](#dhcp-option-82) on an EAP650 (est. 20 min).

Needs the owner's decision first:

1. [Remote terminal](#remote-terminal): build it or not.
2. Non-Stick: try the client's own pick first (est. 1.5 h). The back-off is done (2026-12-14).
3. [Ping-Pong Suppression](#ping-pong-suppression) and [AI Roaming](#ai-roaming): what to build is Unknown.
4. [Switch and other device profiles](#switch-and-other-device-profiles) (est. 1 day, needs a switch).

Needs other gear, or waits on someone else:

1. [802.11 Rate Control on the air](#80211-rate-control-on-the-air): a Wi-Fi sniffer.
2. [Radio mapping on other boards](#radio-mapping-on-other-boards) and [Portal radio id with an 802.11s mesh](#portal-radio-id-with-an-80211s-mesh): other OpenWrt boards.
3. [RadSec](#radsec).
4. [160 MHz and DFS under country IN](#160-mhz-and-dfs-under-country-in) (upstream wireless-regdb), [Periodic rogue AP scan](#periodic-rogue-ap-scan) (cloud controllers only), [WLAN Optimization Adaptive mode](#wlan-optimization-adaptive-mode) (2 to 3 days of research), [Mesh](#mesh) and the speed test.
5. Driver counters the Jio's mt76 driver does not give: `ps` in [Other client keys](#other-client-keys), and the PHY error counts in [Other INFORM keys](#other-inform-keys-radio-phy-errors-txmulptxmulb-chanrec-wsettings-extras). `txMulP`/`txMulB` wait on their unit, and `chanRec` on a non-empty one from an EAP.

Parity order: all five items that needed only the lab controller and the lab EAP225 are done (2026-12-11 to 2026-12-12): [INFORM differences from the EAP225](#inform-differences-from-the-eap225), [GET and NOTIFY from the controller](#get-and-notify-from-the-controller), the WLAN schedule while the controller is down, EAP ACL IPv6 rules and port groups, and the [SET keys not seen yet](#set-keys-not-seen-yet). The Pick-up list above links every open item.

### Controller in another subnet

Built: DHCP option 138 (see Discovery). Left:

- Test with a real DHCP server that sends option 138 and a controller in another subnet (30 min, at home: the Omada gateway can send it).
- A cloud controller: an EAP learns it from its own settings or the Discovery Utility. The agent has neither (Unknown how much is needed).

### Other `connRec` records

Why it is parked:

- The agent sends a `connRec` record for a finished join and for a wrong password. An EAP also sends:
  - DHCP (`step` 2): Observed `0xF0000001` with `dur` 160 ms after a join. The AP must see the DHCP exchange to time it; on a dumb AP the server is upstream.
  - The client leaving (`step` 3): Observed `0x60020003`, `dur` 0, when a phone forgot the network. The meaning of `0x2` and `3` is Inferred (802.11 reason 3, "leaving").
  - Other failures, for example `CLIENT_REPLY_TIMEOUT`, `AP_REFUSE` and MAC filter rejects. Their numbers are not known.
- Some EAP records also carry `wpaMode` and `8021XMethod` (Observed: lab controller log, 2026-12-11). Of the EAP225's 86 records that day, 14 had them, on join and leave records. All were on WPA2-Personal SSIDs, and the values look random: `wpaMode` 44, 105, 162 or 234, and `8021XMethod` 23616 to 51842 (Inferred: unset memory on a PSK join). The agent sends neither field, and the controller shows the join the same way. How the controller shows them is Unknown.
- WPA3 and 802.1X joins send neither field either (Observed: lab, EAP225-Outdoor v3, 2026-12-11). A phone joined a WPA2/WPA3 SSID (23:04, 5 GHz) and the 802.1X SSID RadiusTest with PEAP (23:14). Both join records had the usual steps (and DHCP) and no `wpaMode` or `8021XMethod`. Only one leave record had them, with the same random-looking values. So the agent matches the EAP225 here, and nothing is built.
- For later: hostapd logs the EAP method of an 802.1X join (`IEEE 802.1X: authenticated - EAP type: 25 (PEAP)`, Observed on the lab Jio), if a newer EAP is ever seen sending real values.

What would unblock it (est. 30 min in the lab per case, then 1 to 2 hours to build each):

1. Turn on the lab controller's ECSP message log (see the local notes on reading EAP messages).
2. Cause the case on the EAP225: a client that walks away mid-join, a client on the MAC filter list, a phone that leaves.
3. Read the EAP's `connRec` and find the matching hostapd events.
4. For DHCP, check whether the agent's DHCP snooping already sees the exchange.

### Other client keys

Why it is parked:

- The EAP225 sends these client keys and the agent does not (Observed, 140 samples, 2026-12-09):
  - `txFP` and `txRP`, failed and retried frames. The controller stores `txFP` as the client's failed download packets, and its anomaly checks read both. The EAP225 always sent 0 for both (Observed: 5,732 client records, 2026-12-08 to 2026-12-12, up to 291,195 packets sent to one client).
    - The lab Jio's driver (mt7915e) mostly gives the same number for `tx failed` and `tx retries` in `iw station dump`. The reason is in the mt76 source (commit 39c960c3, the one on the Jio): it adds the retries to `tx failed`. So the frames really lost are `tx failed` minus `tx retries` (Inferred from the source; one client had 227 and 224, so 3 lost). mt7996 counts the same way. mt7921 and mt7925 count only lost frames in `tx failed`. With WED offload on, mt7915e uses other counters.
  - `ps`, power save, 0 or 1 on the EAP. hostapd and `iw` do not report it. The kernel's `PS_STA` flag (debugfs `stations/<mac>/flags`) does not help on the Jio: mt7915e handles sleeping clients in firmware and never sets it (mt76 source; Observed 0 for two clients over 24 s). Only mt7603 and mt76x02 set it.
  - `ccq` (the EAP sent 0), `type` (always `unknown`), `radiusUsername` (empty on a PSK SSID) and `ap` (the EAP's own MAC; the controller does not read it).

What would unblock it (est. 1 to 2 hours each):

1. `txFP` and `txRP`: nothing to do. Decided 2026-12-15: leave them out. The EAP225 always sends 0, and real counts could raise anomalies in the controller that an EAP225 would not. If a newer EAP is seen sending real values, send `tx retries`, and `tx failed` minus `tx retries` on mt7915e and mt7996 (est. 1 to 2 hours).
2. `radiusUsername`: on an 802.1X SSID, find whether hostapd reports the identity, then send it.

### Other INFORM keys (radio PHY errors, `txMulP`/`txMulB`, `chanRec`, `wSettings` extras)

Why it is parked:

- The EAP225 sends these and the agent does not (Observed, lab controller log, 2026-12-09):
  - `cckphyerror` and `ofdmphyerror` in `radioTraffic_*`: counts per INFORM, real values on 2.4 GHz. The lab Jio's driver (mt76) has no PHY error counter in debugfs or `ethtool -S`. It does count frames with a bad checksum (`dot11FCSErrorCount` in debugfs), which is not the same thing.
  - `txMulP` and `txMulB` in `radioTraffic_*`: multicast sent per radio. The controller names them multicast packets and multicast traffic. The EAP225's values do not fit packets and bytes (fewer than 4 per packet), and its 2.4 GHz values fell to 0 mid-run, so the unit is Unknown. Checked again 2026-12-12 (Observed: EAP225, 30 minutes): on 2.4 GHz both rose by the same 210 to 300 every 150 s, with `txMulB` about 1,600 above `txMulP`. On 5 GHz both stayed 0 while `txP` rose. So `txMulB` is not bytes either; it may count multicast plus broadcast frames (Inferred, unconfirmed).
  - `chanRec`: the EAP sends it empty, and only the controller's anomaly checks read it.
  - In `wSettings_*`: `chanNf`, `interRxUti`, `region` and `aiRoamingOffset`. Over 420 EAP225 INFORMs (lab logs, 2026-11-25 to 2026-12-09): `chanNf` was -100 or -101 on 5 GHz (the same as that radio's `nf`) and always 0 on 2.4 GHz; `interRxUti` was 0 to 3, mostly on 5 GHz; `aiRoamingOffset` was always 0; `region` was always 841. The controller's INFORM classes have no field for `chanNf` or `interRxUti`, so it drops them (Observed: controller 6.3.0.112 code). It stores `region` and `aiRoamingOffset` with the device. `aiRoamingOffset` belongs to AI roaming, which the agent does not support. Done (2026-12-12): the controller keeps `region` in the same device field as `customizeRegion` from adoption (`customize_region`, 841 for both the EAP225 and the Jio), so the agent now sends `OMADA_CUSTOMIZE_REGION` (841 by default) as `region` in each `wSettings_*`. What 841 means is still Unknown.

What would unblock it:

1. PHY errors: a driver that reports them, then compare with an EAP's values.
2. `txMulP`/`txMulB` (est. 1 to 2 hours after the unit is known): find the unit from a controller view that shows them, or from an EAP with steady traffic. Count with an nftables egress counter on each Wi-Fi interface.
3. `chanRec`: see a real EAP send a non-empty `chanRec` first.
4. Done: `wSettings` `region` (see above). `chanNf` and `interRxUti` need nothing while the controller drops them.

### INFORM timing and shape (match the EAP225)

Why it is parked:

- It is a behaviour change on every adopted AP, so it needs a lab check before it merges. Nothing is broken today, but the agent sends far more than an EAP does.
- The findings below come from the EAP225's INFORMs on the lab controller (Observed: lab, 6.3.0.112, captures from 2026-12-08 and 2026-12-09) unless marked.

What the EAP225 does that the agent does not, ranked by value:

1. Done: the agent now sends at `informInterval.base` (30 s), plus one INFORM right after each SET. See [Inform](#inform).
2. Done: per-key cadence, read from the controller's `informInterval` map (10 s per step). See [Inform](#inform). The EAP225 does not send every key in every INFORM:
   - about every 30 s: `deviceInfo`, `clients`, `portalAuthClients`, `radioAccess`, `lanMCastStat`, `mesh`
   - about every 60 s: `chanRec`
   - about every 150 s: `wSettings_*`, `ssidStats_*`, `radioTraffic_*`, `lanTraffic`, `connRec`, `roamRec`
   - about every 300 s: `bSteerRec`
   - once per session: `lanInfo` (without `port`) and `lldp`

   The agent now does the same, except `chanRec`, `mesh` and `bSteerRec`, which it does not send.
3. Cost on the AP. One INFORM on a two-radio AP runs about 25 commands. Two collectors each run `ubus call network.wireless status`, hostapd `get_clients`, `iw station dump` and `iw survey dump`. One shared snapshot per INFORM would about halve that (Inferred from the code).
4. Done: `needReply` 1 on every INFORM, with a reconnect after 6 unanswered INFORMs. See [Inform](#inform).
5. Done (2026-12-12): INFORM after a SET. Right after each SET_RESPONSE the EAP225 sends a small INFORM with `cfgResults` and `deviceInfo`. The agent now does the same, about 1 s after the SET reply.
6. Done: `clients: []` and `portalAuthClients: []` when there is no client. See [Inform](#inform).
7. Small differences. Only the agent sends `deviceInfo.p2p`, `supportBridge`, `mainMac`, and `wSettings` `staNum` and `busyUti`. Done: `cpuUti` and `memUti` are now whole numbers, as the EAP225 sends them. The EAP225's INFORM header `seq` keeps counting across reconnects. The agent now does too: each session starts one past the last `seq` it used, so the EAP650's pattern (last INFORM 468, reconnect messages 468, next INFORM 469; Observed: home, 2026-12-12) is matched apart from the reconnect messages, which the agent counts up. An agent restart starts again at 1, like an EAP reboot (Inferred). Validated (home Jio .8, 2026-12-12 19:45): after a Force Provision closed the session, the reconnect went on at seq 17.
8. Other things seen once (Unknown how much they matter):
   - an EAP SET_RESPONSE without `configVersion`
   - `notSupportComponents: {"ssid": "11,13"}` in DEVICE_NEGOTIATION, which may let a device report a newer `ssid` version and still refuse single features
   - an INFORM `log: {logs: [{t, k, c}]}`, which needs the `logInform` component

Doc corrections from the same captures (Observed): `connRec` goes out about every 150 s and is often empty. `bSteerRec` goes out about every 300 s and `roamRec` about every 150 s. The EAP225's `badfcs` count covers a window of about 150 s.

What would unblock it (each step is its own PR, with a lab check: deploy, then 10 minutes with no new controller errors and the AP still online):

1. Dropped (2026-12-10): one telemetry snapshot shared by both collectors. The radio read now runs about every 150 s, so the saving is small.
2. Check the controller UI after each step: client list, AP traffic graphs, SSID client counts and how quickly a new client appears (est. 15 min each).
3. Done (2026-12-11): every INFORM key, type and value range compared, see [INFORM differences from the EAP225](#inform-differences-from-the-eap225). Fix them one per PR.

### INFORM differences from the EAP225

Compared on 2026-12-11 (Observed: lab controller `server.log`, Controller 6.3.0.112, about 1,200 INFORMs from each AP over the day, and 72 and 74 from 21:04 to 21:40 with the current agent). Key paths, types and value ranges only. Differences already listed elsewhere are left out: `chanRec`, `mesh`, `log`, `roamRec` (PR 125), the PHY error and multicast counters and the `wSettings` extras (see [Other INFORM keys](#other-inform-keys-radio-phy-errors-txmulptxmulb-chanrec-wsettings-extras)), and the client fields `ccq`, `type`, `radiusUsername`, `ap`, `txFP` and `txRP`.

New differences, most useful first:

1. Done: `wSettings_*.txR`. The EAP sends the radio's top PHY rate for its current width as text: `"144.4Mbps"` on 2.4 GHz at 20 MHz, `"400.0Mbps"` on 5 GHz at 40 MHz and `"866.7Mbps"` at 80 MHz (two streams). The controller reads it as a string. The agent now works it out from the radio's mode (uci `htmode`), the width it runs on and its stream count (`iw list`): HT MCS 7 and VHT MCS 9 with the short guard interval, which give the EAP225's three values. For HE and EHT it uses MCS 11 and 13 with the 0.8 µs guard interval. The HE values match the EAP650 (Validated: home, Controller 6.3.0.112, 2026-12-12): it sends `"1201.0Mbps"` on 5 GHz at 80 MHz and `"573.5Mbps"` on 2.4 GHz at 40 MHz, two streams each, the same formula the agent uses (the Jio's four-stream 5 GHz radio sends `"2402.0Mbps"`). The EAP650 sends `txR` even on a radio that is turned off; the agent leaves it out there. EHT is still Inferred.
2. `radioTraffic_*` drop, error and retry counters. Like the byte counters, they are running totals that grow between INFORMs (Observed: EAP225 series, 2026-12-11; an earlier note here misread them as counts per 150 s). On the EAP225's 5 GHz radio over 30 minutes, `txRP` rose to 1,180 and `txEP` to 59, so `txRP` is probably retried frames and `txEP` failed ones (Inferred). On 2.4 GHz its `rxDP` and `rxEP` were always equal.
   - Done: the agent now sends `txRP` as the sum of `tx retries` and adds `rx drop misc` to `rxDP`, from `iw station dump`, kept as running totals per radio that do not drop when a client leaves. Before, both were always 0, because the kernel interface counters have no retries and their drops stay 0 on mt76.
   - Not sent: `txEP` from `tx failed`. On the lab Jio (mt76) `tx failed` is almost the same as `tx retries` (991 against 984), so it is not a count of failed frames (Inferred). `rxEP` and `rxRP` have no source on mt76. These stay 0.
   - EAP650 (Observed: home, 2026-12-12, one reading per radio): `txEP` 0 and `rxDP` 0 on both radios; `txRP` small next to `txP` (0.1 to 2 %); `rxRP` not 0 (47 to 1,389), where the agent sends 0. The Jios' `txRP` is higher, 2 to 12 % of `txP` (from `iw` tx retries). So the agent's `txRP` may count more than the EAP's does (Inferred). The EAP650 sends no `txMulP`/`txMulB` and no PHY error counters at all.
3. A `roaming` key in the INFORM, about 1 in 7. Researched 2026-12-11: it is AI Roaming's report side, see [AI Roaming](#ai-roaming). Parked with it: sending it alone would claim AI Roaming (Rule 3).
4. Done (nothing to change): `connRec` `8021XMethod` and `wpaMode`. The EAP225 sends them only on a few records with random-looking values, and not on WPA3 or 802.1X joins. See [Other `connRec` records](#other-connrec-records).
5. Done: `lanTraffic` `rxRP` and `txRP`, always 0 from the EAP. The agent now sends them as 0 too.
6. `portalAuthClients`: the EAP sends it, empty, in every INFORM. The agent sends it only when a guest is logged in, or as `[]` when there is no client at all. This is on purpose: a failed openNDS read must not log every guest out on the controller.

No other type or unit difference was found in the current build. `cpuUti` and `memUti` are whole numbers now, as on the EAP.

### GET and NOTIFY from the controller

Checked 2026-12-11 (Observed: lab controller `server.log`, 2026-12-08 to 2026-12-11, every ECSP message to and from the EAP225 and the Jio):

- GET: the controller sent one `GET_REQUEST` in four days, to the EAP225: `{"pktCapStatus": {"getStatus": 1}}`, when the Packet Capture tool was opened. The EAP answered `{"errcode": 0, "pktCapStatus": {"status": 0}}`. The agent now answers it too (see [Packet Capture](#packet-capture)).
- NOTIFY: the controller sent none to either AP. Both APs send their own `NOTIFY_REQUEST` (subject 2, `rfScan`) for WLAN Optimization. The agent's scan results carry an extra `rid`, which the EAP's do not. The controller took both.
- Observed (lab, 6.3.0.112): the controller once logged a NullPointerException after a channel scan. It came from the web API layer (a UI request), not from the AP's messages. Whether it repeats is Unknown.
- So nothing changes for GET and NOTIFY. The same check found three messages the EAP225 sends and the agent does not. [Portal query on join](#portal-query-on-join) is now built (below). The config request is now built, and the link-state REPORT needs nothing (checked 2026-12-12, lab controller 6.3.0.112 and EAP225):
  - Config request (type 36864, `{"configVersion": <n>}`, answered by type 40960). The EAP225 sends it only after a quick reconnect that skips DEVICE_NEGOTIATION, right after an `INFORM_TMO` (Observed: 4 times in 4 days). Now built: the agent sends it on a managed reconnect too, because a full negotiation made the open device panel show Mode "802.11undefined" (see [Session rebuild](#session-rebuild)).
  - Link-state REPORT (type 0x150000). The EAP225 sends its connection-state history (`reportData`: a `state` list of `{timestamp, prevState, curState, eventCauseStr}`) every few hours. The controller does not store it or show it anywhere: no device log entry, no API, no reply. It only passes it on to TP-Link's analytics service, and only when the User Experience Improvement Program is on (Inferred from the controller's handling, and the lab device log showed nothing after both APs lost the controller for 4 minutes: Observed). Sending it would only send the agent's data to TP-Link, so the agent does not. The EAP's firmware upgrade messages are left out on purpose: the agent never upgrades (Rule 1).

### Portal query on join

Status: done.

- An EAP sends message type 64 with `{"queryInfos": [{"mac", "ssid", "rid"}]}` when a client joins a portal SSID. The controller answers with type 128, `{"authedUsers": [{"mac", "rid", "ssid", "rst", ...}]}`. `rst` 1 means the guest already logged in and comes with the session's `start` and `end`. `rst` 0 means it has not. The EAP then replies with an empty type 352.
- The agent asks about each waiting guest once per controller session, so an answer lost with the old session is asked for again. Tested with unit tests.
- openNDS gets the time that is left until `end`, not the full length. The controller's messages seen so far carry no time, so the AP's clock is used (Observed: lab, 6.3.0.112). When that clock is not between `start` and `end`, the full length is used. If a message does carry a time and the login is over by it, the guest is not let in. Tested with unit tests. Without a time in the message, a login that is over still gets the full length, because the agent cannot tell it from a wrong clock. Whether the controller ever sends a login that late is Unknown.
  - Observed: lab EAP225, 2026-12-11 (9 times). Home EAP650s, Controller 6.3.0.112, 2026-12-12: at 14:40:19 one EAP650 asked about a phone and got `rst` 0, and the phone then logged in there. At 14:40:35 the phone moved to the other EAP650, which asked and got `rst` 1, so the phone got no portal.
  - The controller's message class has `mac`, `rid` and `ssid` as plain values and an optional `vid` (Inferred from the field types; the controller log hashes the values).
- Before this change the agent never asked, so a guest who moved from an EAP to a Jio saw the portal again.
  - Observed (home, 2026-12-12): the phone logged in on a Jio at 14:49:56. Its openNDS session was then cleared by hand, which the controller does not see. At 14:51:56 it moved to an EAP650 and got no portal (that EAP650 still had its own login from 14:40). At 14:53:05 it moved back to the Jio, and the Jio showed the portal again.
- What the agent does now:
  - Every 2 s it reads the clients openNDS holds at the portal (`ndsctl json`). For each new one it finds the SSID and radio from `iw`, and sends type 64 with the MAC as `AA-BB-CC-DD-EE-FF`.
  - It asks once per visit to the portal. A guest that logs in or leaves and comes back is asked again.
  - A `rst` 1 answer logs the guest in on openNDS, as a login on the AP does. A `rst` 0 answer leaves a guest at the portal alone. Before, it logged the guest out, which would restart its portal visit.
  - Only when openNDS is there and the portal is supported.
- Not done: the agent does not send the empty type 352 after a type 128 that has no `seq`, as the EAP does. The controller has not been seen to need it.
- Validated (home Jio, Controller 6.3.0.112, 2026-12-12, one phone already logged in at the controller): the phone's openNDS session on the Jio was cleared by hand, then the phone turned Wi-Fi off and on. It joined at 15:07:34 and openNDS held it at the portal at 15:07:35. The agent sent type 64 at 15:07:36.087 and the controller answered `rst` 1 15 ms later. openNDS let the phone through at 15:07:36, with no login.
- Observed: after `ndsctl deauth` by hand, a phone that stays connected is not picked up by openNDS again until it rejoins. That only happens with a manual logout.

### Guest logout (portal logout domain)

Status: ✅ for a guest on the Jio's own guest network (Validated: home Jio, 2026-12-12).

What the agent does (`portal_logout.py`, `OMADA_CAP_PORTAL_LOGOUT`, on by default with openNDS and a guest network):

- It keeps the `token` and `ssid` of each guest from the controller's login message (type 128 `authedUsers`, `rst` 1). It forgets them when the guest is logged out (`rst` 0 or `clientOperation` 3). They are kept in memory only.
- dnsmasq answers the logout domain with the guest gateway address (uci `dhcp.openomada_logout`, a `domain` section). The domain comes from `controllerSetting.logoutDomain` in a SET, and is `portal.tplink.net` until one arrives. After a restart the agent uses the domain in that record.
- A firewall redirect (`firewall.openomada_guest_logout_dnat`) sends guest TCP port 80 for the gateway address to port 2080. A rule (`openomada_guest_logout`) lets guests reach port 2080. openNDS gets `allow tcp port 2080` in `users_to_router`, next to UDP 53 and 67 (see "What guests can reach on the AP" below). openNDS restarts once, when the list changes. That logs guests out (Inferred). When a reload of the firewall or dnsmasq or this restart fails, the agent notes it in `/tmp/open-omada-reload/logout.json` and tries again, also after an agent restart. Validated (lab Jio, 2026-12-17): a dnsmasq reload that was made to fail ran again after a restart, and not once more after it worked.
- A small HTTP listener on the gateway address, port 2080, answers `/portal/logout`. It finds the guest's MAC in the ARP table and redirects to `http://<controller>:<portal port>/portal/logout` with `clientMac`, `apMac`, `ssid` and `cliToken`.
- It does not send `vid`. The controller compares `vid` with the guest's login record, which has none for an AP guest, so even `vid=0` failed with "Failed to verify logout info and client info" (Observed: home Jio, 6.3.0.112). A guest it has no token for gets a 503 page that says to log in again.
- The query names are the ones the controller's logout page reads (Inferred: controller 6.3.0.112 web code). The page posts them to `/portal/doLogout`, where `cliToken` is checked.
- When the guest presses Log Out, the controller sends `clientOperation` 3, and about 1 s later 2, before it answers the guest's page. On 3 the agent only logs the guest out of openNDS and keeps it on Wi-Fi. On 2 it drops the guest and its connections. Dropping it on 3 lost the page's answer, and the phone showed "TypeError: Failed to fetch" (Observed: home Jio).

Known limits:

- A guest who logged in before an agent restart cannot use Log Out until it logs in again (no token).
- HTTPS to the logout domain is refused with a TCP reset. Before, it was dropped, and a phone's browser that tried HTTPS first waited about 7 s before it used HTTP (Observed: lab Jio, 6.3.0.112, 2026-12-16, packet capture on the guest bridge).
- Turning `OMADA_CAP_PORTAL_LOGOUT` off later does not remove the DNS record, the firewall sections or the openNDS rule.
- With Android Private DNS on, the phone does not ask the AP for the logout domain (Observed with a real EAP too).

What guests can reach on the AP:

- openNDS adds an accept for all guest traffic at the top of fw4's guest input chain, so the zone's REJECT no longer applies. While it runs, its `users_to_router` list decides what guests reach on the AP. openNDS 10.3.1's default list allows SSH (TCP 22) and HTTPS (TCP 443). When openNDS stops, its accept stays, so guests could reach every service on the AP (Observed: lab Jio, 2026-12-13).
- The agent now keeps `users_to_router` to UDP 53 (DNS), UDP 67 (DHCP) and the logout port. It removes TCP 22 and 443 from a list it wrote before.
- It also loads its own nftables table, `inet openomada_guest_guard`. The table drops guest traffic to the AP except ICMP, DNS, DHCP, DHCPv6 and the openNDS and logout ports. TCP 443 gets a reset instead of a drop. A drop in any nftables chain is final, so this holds even when openNDS stops. The file is `/usr/share/nftables.d/ruleset-post/openomada-guest-guard.nft`, so fw4 loads it again on each reload and at boot.
- Before the agent uses openNDS for a portal SSID, it checks that this table is loaded, and loads it if not. If that fails, the SET is refused before the SSID is written, and openNDS is not started. Tested with unit tests.
- The agent does not start openNDS when this table did not load, because guests could then reach the AP once openNDS stops. It tries to load the table again before each start. When the file cannot be written, it loads the table without it. An openNDS the user set up without the agent's guard is not affected. Tested with unit tests.
- The Log Out page takes at most 4 open connections per guest and 32 in all, and ends each after 10 s. Nothing is set up while the uplink is not known, when openNDS works on another bridge, or when the guest rules do not load. The agent then tries again after 30 s, later every 10 minutes. Tested with unit tests.
- A portal SSID is refused when the bridge of the network it would join is not the one openNDS works on. The agent looks at the same network the SSID is written with, also when a management VLAN moved the untagged SSIDs. The guest rules count only when they are for that bridge. Tested with unit tests.
- Tested (lab Jio, 2026-12-13): the table loads, fw4 reports "Automatically including" the file on reload, and the agent kept reporting.
- Validated (lab Jio, 6.3.0.112, 2026-12-15): a phone joined an open SSID with a No Authentication portal. The login page opened. Before and after login, HTTPS to the Jio's guest and LAN addresses did not load, and the guard table counted 60 dropped packets. After login the phone reached the internet. SSH was not tried (no SSH app); port 22 is covered by the same drop rule.
- Observed (same test): adding and removing the portal SSID each cut the Jio off its LAN. OpenWrt logged `Interface 'lan' has lost the connection` during the Wi-Fi reload, and the agent got `Host is unreachable` to the controller for about 40 s after adding and 1 min 45 s after removing. It then reconnected by itself. Seen only in the lab: the home portal test (2026-12-12, three Jios) had no such drop (owner's report). In the lab the controller runs on a Mac on Wi-Fi, where broadcast ARP was lost before (2026-12-11), so the lab network is the likely cause (Inferred). Not chased further.

Background:

- The controller sends `controllerSetting.logoutDomain`. The agent applies it to the DNS record. The other `controllerSetting` fields stay passive.
- Portal Logout is a checkbox ("Allow clients to log out of the portal by accessing a URL", on by default). It is on a RADIUS Server or External RADIUS portal, and on each voucher group (Observed: controller 6.3.0.112). A No Authentication portal has no logout box (Observed). The URL is `<logout domain>/portal/logout`, by default `portal.tplink.net/portal/logout`.
- The controller stores the choice in each guest's auth record. With No Authentication it is false, and the status page has no Log Out button (Observed: home test, 2026-12-12, 6.3.0.112).
- How a real EAP handles it (Observed: home test, lab controller 6.3.0.112, EAP225-Outdoor v3 fw 5.x, open SSID, RADIUS Server portal, phone with Android Private DNS off):
  1. The guest opened `http://portal.tplink.net/portal/logout`. The EAP redirected it to the controller's `http://<controller>:8088/portal/logout` with query fields for the client MAC, AP MAC, SSID and a token. `server.log` showed them encrypted. The controller's page reads them as `clientMac`, `apMac`, `ssid`, `vid` and `cliToken` (Inferred: web code).
  2. The controller showed a status page ("Authentication Success", user name, IP address, uptime) with a Log Out button.
  3. Log Out showed "Logout Successful". The guest's internet stopped, and the phone stayed on the Wi-Fi. The controller sent a RADIUS Accounting-Stop.
  - The lab log did not show what the controller then sent the EAP. The home test below did.
  - An earlier test opened only the bare domain on a No Authentication portal and got the EAP's own "403 Forbidden" page. That test could not log anyone out.
- What the controller sends the AP on Log Out (Observed: home test, 2026-12-12, controller 6.3.0.112, EAP650 v1, open SSID, Hotspot portal with Voucher, Portal Logout on):
  1. At login it answered the AP's auth query (type 128 `authedUsers`) with `rst` 1 and the session start and end.
  2. When the guest pressed Log Out, it sent a SET with `clientOperation` operation 3 for each SSID and radio (4 entries), and no operation 2.
  3. The AP's next auth query got `rst` 0.
  4. About 1 s later it sent a second SET with `clientOperation` operation 2 (reconnect).
  - An admin Unauthorize in the same test sent `[3,3,3,3,2]` in one SET, as in the lab.
- With Android Private DNS on, `portal.tplink.net` did not resolve, so the AP must answer the name itself over plain DNS (Observed).
- Layer-3 Accessibility goes with it (Observed: lab, 6.3.0.112, 2026-12-10):
  - It sits under the AP's Config → Services → Web Server, as an Enable box. It is off on a new AP.
  - Its tooltip says that, when it is off, clients cannot reach the Portal Logout page. Inferred: on means clients in other subnets (for example an SSID on another VLAN) can reach the AP's web server for the logout page.
  - The controller sends it only to an AP that lists component `l3Access`. Ticking or unticking the box sends `{"l3Access": {"enable": true}}` or `{"enable": false}` on its own. A full sync to the Jio, which listed the component, did not include it. A full sync to the EAP225, which had it on, did.
  - A trial that blocked LuCI from other subnets when it was off was dropped: that is not what the setting does, and with the box off by default it would shut out LuCI on most APs.

How it was tested (Validated: home Jio .7, 2026-12-12, controller 6.3.0.112, open SSID on that AP only, Hotspot portal with Voucher, Portal Logout on, phone with Private DNS off):

1. The phone logged in with a voucher and opened `http://portal.tplink.net/portal/logout`.
2. It reached the controller's status page with the Log Out button.
3. Log Out showed "Logout Successful". The agent got `clientOperation` `[3,3,3,3]`, then `[2]` 2 s later. openNDS then had no logged-in guests. `server.log` had no errors.

Validated again (lab Jio, 2026-12-16, Hotspot portal, Android phone): Log Out worked after a voucher login and after a RADIUS login. After a local user login the controller's Log Out page opened, but Log Out was not pressed before an agent restart, so that guest was logged out with Unauthorize. With HTTPS refused, the browser went on to HTTP after 1.0 s instead of about 7 s.

Not tested: a guest who reaches the AP from another subnet.

What is left: nothing. `l3Access` is not needed, see [Speed test and L3 accessibility](#speed-test-and-l3-accessibility).

### Client steering (`usteer`) for Load Balance

Why it is parked:

- Load Balance only advertises 802.11k/v. usteer now backs site Band Steering (see [Site roaming settings](#site-roaming-settings-wireless-features)), but the per-SSID Load Balance is not mapped to it.
- usteer only knows APs that run it, so a real EAP is not in its lists.
- Whether it is needed at all is Unknown until the home roaming test.

What would unblock it:

- The home roaming test (below) shows clients staying on a far AP with 802.11r on.
- Then map Load Balance to usteer (est. 2 h).

### Switch and other device profiles

Why it is parked:

- The agent reports itself as an AP in several places (`device: "ap"`). A device-neutral refactor is the groundwork for switch profiles, but it changes nothing visible for an AP.

What would unblock it:

- A concrete switch target to test against (est. one day for the refactor).

### 160 MHz and DFS under country IN

- `supportDfs` is sent as 7 when the AP has DFS channels, copied from the EAP650. What each bit means is Unknown.

Why it is parked:

- wireless-regdb gives India `DFS-UNSET`, so hostapd cannot do radar detection and disables the radio.
- DFS channels and 160 MHz stay hidden (Validated: lab AP, OpenWrt 25.12).
- Patching the local regulatory database was declined.

What would unblock it:

- A DFS region for IN in upstream wireless-regdb.

### Periodic rogue AP scan

Why it is parked:

- Controller 6.3.0.111 stores an unsolicited `rogueApList` as rogue APs only on cloud-based controllers. Software and hardware controllers ignore it (Observed).
- Scanning also costs off-channel time.

What would unblock it:

- A local controller that shows the results.

### WLAN Optimization Adaptive mode

Adaptive WLAN Optimization (RRM) uses its own settings and messages. The background scan is done (see WLAN Optimization).

Why it is parked:

- RRM reports go through a separate monitor path, not seen on the wire yet.

What would unblock it (est. 2 to 3 days of research first):

1. Turn Adaptive on in the lab and watch what the AP receives.

### SSID multicast phone test

[SSID multicast options](#ssid-multicast-options) were checked on the lab Jio, and with one iPhone for mDNS. An iPhone can find a Mac without the AP, so step 1 needs a device that only uses the network, such as a Chromecast or a network printer. Unblock: such a device, two phones on the lab SSID and the lab controller (est. 45 min).

1. On PpskTest, set filtering to mDNS only. Expect discovery of the Chromecast or printer to fail from a phone on PpskTest and work again with filtering off.
2. Add one phone's MAC to the exception group. Expect that phone's mDNS to reach the other phone.
3. With ARP-to-Unicast on (`ap_isolate`), ping one phone from the other: expect replies.
4. Filter ND: expect the phone to lose its IPv6 address, as the UI warns. Then turn ND off.
5. Put PpskTest back: IPv6 on, 100 %, ARP off, filtering off, no group.

### Speed test and L3 accessibility

Why it is parked:

- Speed test (SET `speedTest`): it runs between a mesh AP and its uplink AP, with `targetIp` and results `txRate`, `rxRate`, `ping` (Inferred from controller code; units Unknown). The agent has no mesh.
- L3 accessibility (SET `l3Access`, `{"enable": bool}`): it belongs to the portal, not to management. See [Guest logout](#guest-logout-portal-logout-domain).

What would unblock it:

- Speed test: mesh support first.
- L3 accessibility: not needed (decided 2026-12-13). Off means the logout page answers only clients on the AP's own subnet. The agent already works that way: the listener is on the guest gateway, and only the guest zone may reach it. On only matters for portal guests on another subnet. Portal SSIDs always join the AP's own guest network, so that does not happen. Listing `l3Access` with an "on" that changes nothing would break Rule 3, so the agent does not list it.

### SET keys not seen yet

Why it is parked:

- Keys the agent does not know are refused with a local error, after the known keys in the same SET are applied.
- Settings not used in the lab yet (for example mesh) may send such keys.

What would unblock it:

- Turn each setting on in the lab controller, capture the SET, then implement it, accept it as passive, or keep refusing it (est. 10–15 min per key to capture).

Where it stands (2026-12-11): of the keys an AP config can carry, the agent handles 70. About 34 need hardware an OpenWrt AP does not have, or are controller housekeeping. 5 are blocked (below). About 25 that could reach an OpenWrt AP have never been captured: LAN port settings, on-demand tools, Wi-Fi extras such as Wi-Fi Calling and EoGRE, and VLAN and 802.1X options. The key names come from controller code, so the list is kept outside the repository (Rule 1). A key gets its name here once it is seen on the wire.

Narrowed on 2026-12-12 (Controller 6.3.0.112). The controller sends most of these keys only to an AP that reports a named component (Inferred: controller code). The controller's model template for the EAP683 UR, the model the Jio reports, lists the component for only 6 of the about 25 keys (Observed: lab controller data):

- `lanPortSettings` (`lanPort` 1.1), `bindVlans` (`binVlan` 1.0): LAN port settings and LAN port VLANs.
- `packageCapture` (1.0) and `terminalSetting` (1.0): on-demand tools, with no config version change.
- `ldap` (1.0) and `mesh` (1.1).

A real EAP683 UR is never sent the others (Wi-Fi Calling, EoGRE, WIDS/WIPS, RRM, power and energy saving, OUI-based VLAN, wired 802.1X, speed test, remote reset, loopback, uplink port, port bandwidth control, full channel detect, spectral scan), so they are not parity work for the Jio.

Captured on 2026-12-12 with a test build that reported the six components (lab Jio, Controller 6.3.0.112). The agent does not report them, so a normal Jio still gets none of these keys:

- `lanPortSettings`, `bindVlans`: never sent, to the EAP225 or the test build, in four days of controller logs (Observed). An AP with one LAN port and an empty `lanVlanPorts` gets nothing to set. Nothing to build.
- `ldap`: never sent. An LDAP profile alone sends nothing. A portal with External LDAP Server sends only an SSID change with `portal` true and `authType` 15 (Observed), and the controller checks the user with the LDAP server itself (Inferred). The agent applied that SSID with no error. Nothing to build. See [Captive portal](#captive-portal).
- `packageCapture`: sent when a capture starts. Built, see [Packet Capture](#packet-capture).
- `terminalSetting`: sent when a terminal session opens. Parked, see [Remote terminal](#remote-terminal).
- `mesh`: sent in the full sync. Parked, see [Mesh](#mesh).

Keys looked at on 2026-12-10 (Controller 6.3.0.112). The controller sends each one only to an AP that reports the named component at version 1.0 or later (Inferred: controller code). The agent reports none of them, so none reaches it.

- `multicastRateLimit` (component `multicastRateLimit`): packets-per-second limits per frame type. With a test build that reported the component, a full sync sent the site's default (Observed): `{"enable": false, "arp": false, "arpPps": 256, "nd", "ndPps", "igmp", "igmpPps", "dhcp", "dhcpPps", "dhcpv6", "dhcpv6Pps", "mdns", "mdnsPps", "otherbcast", "otherbcastPps": 64, "othermcast", "othermcastPps": 64}`. No page in the lab controller sets it (searched the SSID, LAN, device and feature search pages), so a change cannot be captured or tested. Unblock: find where a controller sets it (another version, or the API), then build it with an nft `limit rate N/second` per frame type on the SSID interfaces (est. 2 h).
- `loadBalance` (component `loadBalance`): `{"loadBalanceConfig": {"apLBThres": 10, "apLBTolerance": 5}}`. The controller code sets these two numbers itself, with no setting behind them (Inferred). What an EAP does with them is Unknown. Not to be confused with the per-radio `loadBalance_2G`/`loadBalance_5G` (Maximum Associated Clients), which the agent applies. Unblock: learn what they mean on a real EAP. Until then reporting the component would claim a feature the agent does not have (Rule 3).
- `mdns` (component `mdns`): the site's mDNS reflector rules: `{"rule": [{"operation", "ruleId", "status", "client": {"vlan": [...]}, "service": {"vlan": [...]}, "buildInServices", "customServices", "defaultVlan"}], "customService": [{"operation", "ruleId", "serviceId"}]}` (Inferred: controller classes). Component `mdns` also makes the controller show PMF as supported and offer the SSID multicast options on APs without the model flag for them (Inferred), so it can only be reported once an mDNS reflector works. Unblock: an mDNS reflector that forwards chosen services between VLANs (umdns or avahi), est. one day.

### Remote terminal

Network Tools → Terminal. The agent does not report the component, so the session fails on the Jio.

What was seen (Observed: lab EAP225, Controller 6.3.0.112, 2026-12-12):

- SET `terminalSetting` {`enable` true, `token`, `port` 29816, `heartbeatFrequency` 10, `SSL` {`enable` true}}. A paired EAP also gets the key and IV for its encrypted session.
- The EAP answers `errCode` 0, then opens a TLS connection to the controller on port 29816 and logs in with the token. The controller log names the protocol RTTY.

What an EAP gives (Observed: lab EAP225, 5.3.2, 2026-12-12): not a Linux shell. The session opens a vendor CLI ("EAP CLI SYSTEM", prompt `EAP>`). Shell commands such as `whoami` are refused. User mode has only help, history, ping, DNS lookup and packet capture. `enable` (no password) adds `show ...` commands for status, logs, network, Wi-Fi, processes and memory, plus reboot, reset and a TFTP export of files in `/tmp`.

Why it is parked:

- A root shell on the Jio would give the controller more than an EAP gives. Matching the EAP means a small menu of read-only commands instead, which is new work.
- Decided 2026-12-12 (Daryl): parked until there is free time. If built, it is the small menu, not a shell. The EAP's SSH login opens the same CLI, and the Jio already has OpenWrt SSH, so the gain is small.
- The session protocol is only partly seen.

What would unblock it:

- Daryl decides to offer it, with an `OMADA_CAP_*` switch.
- Then compare the session with the OpenWrt `rtty` package, and run a small EAP-like command menu (status, logs, ping, DNS lookup) behind it instead of a shell (est. 1 to 2 days, Unknown if the protocol matches).

### Mesh

A test build that reported `mesh` 1.1, `meshInform` 2.1 and `supportMesh` 1 got this in the full sync (Observed: lab Jio, Controller 6.3.0.112, 2026-12-12):

- `mesh` {`isNewConfig` 1, `configMesh` {`enable` 1}, `configTargetIP` {`enable` 0}, `scanParent` 0, `fullSector` true}.

Why it is parked:

- Mesh needs a second AP and an unplugged uplink to test, and Daryl's hands.
- The mesh INFORM and uplink fields are not seen yet.

What would unblock it:

- Two OpenWrt APs with an 802.11s backhaul (mesh11sd), and an EAP mesh pair to compare INFORMs (est. 2 days).

### RadSec

Why it is parked:

- RadSec (RADIUS over TLS) on an authentication or accounting server of the RADIUS profile is refused (see [WPA-Enterprise and RADIUS](#wpa-enterprise-and-radius)).
- OpenWrt has no `wifi-iface` option for RADIUS over TLS. hostapd would need a TLS RADIUS client, or a local RadSec proxy (for example `radsecproxy`, which OpenWrt packages) that the agent runs and points hostapd at.
- The controller does not send RadSec to the Jio AP at all (Observed: lab, Controller 6.3.0.112, 2026-12-11):
  - A test CA and client certificate were added as Certificate Profiles, and RadSec was turned on for the LabRadius server. On save the controller warned that some devices do not support RadSec. No SET reached the AP.
  - What marks an AP as RadSec capable: it reports the `radiusProfile` component at 1.1 or later in DEVICE_NEGOTIATION, over ECSP V2 (Inferred: controller code, 2026-12-11). Without it the controller logs that the AP does not support RadSec and leaves the servers out. The EAP225 and the agent do not report `radiusProfile`.
  - With RADIUS Proxy also on, the profile did not save. With Proxy off it saved.
  - After RadSec was turned on once, the profile stayed marked as RadSec in the controller's database, also with RadSec off on every server. From then on the controller sent SSIDs using that profile to the Jio AP with no RADIUS servers at all, so the agent refused them. A new profile without RadSec fixed it (Observed: lab, 2026-12-11).
- What the controller sends once an AP reports the components (test build on the lab Jio, 2026-12-11; nothing merged):
  - Observed: with component `cert` 1.0 reported, a full sync sent a `cert` key: `{"profiles": [{"profileId", "name", "type", "content", "privateKey", "format", "operation"}]}`. `type` 0 is the CA and 1 is the client certificate. `content` is the certificate as PEM, and the client entry also carries its private key. The agent refused the key, as it does any key it does not know.
  - Observed: with `radiusProfile` 1.1 also reported and RadiusTest (WPA-Enterprise, profile without RadSec) on, no `radiusProfile` key came. The SSID items carried the servers as before, with no `radSecEnable` field.
  - Inferred (controller classes): the `radiusProfile` key has `profiles[]` with `profileId`, `name`, `vlanAssignment`, `requireMessageAuthenticator`, `acctEnable`, `interimUpdate`, `interimUpdateInterval`, `proxyId`, `proxyPort`, `coa`, `operation`, and `authServers[]`/`acctServers[]` with `ip`, `port`, `pwd`, `domain`, `radSecEnable`, `caCert` and `clientCert`. `caCert` and `clientCert` hold a `cert` `profileId`, not the PEM. SSID server entries carry only `radSecEnable`.

- Observed (lab Jio with a test build reporting `radiusProfile` 1.1 and `cert` 1.0, Controller 6.3.0.112, 2026-12-11 20:55): saving a new RADIUS profile with RadSec on sent a SET with only a `radiusProfile` key, before any SSID used the profile:
  - `{"radiusProfile": {"profiles": [{"profileId", "vlanAssignment": 0, "requireMessageAuthenticator": 1, "authServers": [{"ip", "port": 2083, "pwd", "radSecEnable": true, "caCert", "clientCert"}], "acctEnable": 0, "interimUpdate": 0, "interimUpdateInterval": 600, "coa": {"enable": 0}, "operation": 1}]}}`. No `name`, and no `acctServers` with accounting off.
  - `caCert` and `clientCert` are the `profileId`s of the certificates in the `cert` key, which the full sync had sent before.
  - The port moved to 2083 when RadSec was ticked.
  - A WPA-Enterprise SSID put on that profile then carried only `wpaRadiusProfileId` (the profile's `profileId`) and the NAS-ID, with no `radiusAuth` servers. The agent refused it ("without a RADIUS authentication server").
- So only a RadSec profile moves its servers out of the SSID item. With a profile without RadSec, the SSID items kept the servers (see above). To use RadSec the agent would keep the `radiusProfile` entries and look the servers up by `wpaRadiusProfileId`.

What would unblock it:

1. Store `radiusProfile` entries and look up the servers of an SSID by profile ID, behind a switch, before reporting 1.1 (est. 3 h with tests).
2. Then decide between `radsecproxy` on the AP and keeping the refusal (est. 1 day to build and test with FreeRADIUS on port 2083).
3. Lab profile LabRadSec (RadSec on) now exists for this. Keep LabRadius2 for normal RADIUS tests.

### DHCP Option 82

Why it is parked:

- It works with a phone and is on by default (see [DHCP Option 82 config](#dhcp-option-82-config)). What a real EAP writes is not known.

What would unblock it:

- Check how a real EAP writes MACs and VLAN 1 in the fields, and whether it removes Option 82 from the replies (est. 20 min with an EAP and a capture on its uplink). The lab EAP225-Outdoor v3 accepts the setting but adds no Option 82 (Observed), so this needs a newer model, such as an EAP650.

### Band steering records (`bSteerRec`)

Closed (2026-12-13): nothing to build.

- An EAP225 sends `bSteerRec` about every 5 minutes, always as `[]` (Observed: lab, 2026-12-09). The DTO holds `[{mac, ssid, count}]`.
- With site Band Steering on ("Prefer 5 GHz", `bandSteering.mode` 1), the home EAP650s and EAP225 sent `bSteerRec` 266 times from 2026-12-12 13:38 to 2026-12-13 11:54, and every one was `[]` (Observed: home controller log, 6.3.0.112).
- The agent does not send the key. Sending `[]` would change nothing the controller shows (Inferred). If an EAP is ever seen sending a non-empty list, map usteer's steering events to it.

### Ping-Pong Suppression

Why it is parked:

- The controller sends `nonPingpangRoaming` 1 and `pingpangParameter`, a set of 15 thresholds (for example `unstableConnectCntTh` 4 for the UI's "events within 5 minutes"). The agent logs it and changes nothing (see [Site roaming settings](#site-roaming-settings-wireless-features)).
- What an EAP does when a client bounces between APs is Unknown. TP-Link says it is for clients that keep moving between two neighbouring APs, and that it steadies them where the signals overlap weakly ([Omada roaming guide](https://support.omadanetworks.com/en/document/13229/)). A TP-Link forum post adds that it may stop a client from joining some APs, and may change an AP's transmit power on its own ([forum topic 811506](https://community.tp-link.com/en/business/forum/topic/811506)). It needs Fast Roaming on, and controller 5.15.24 or later.
- OpenWrt has nothing built in for it, so the agent would have to do it itself. That is a guess at EAP behaviour (Inferred) until a real EAP is watched.
- Observed (home, three Jios on OpenWrt 25.12, gateway controller 6.3.14.2, 2026-12-08 20:11 to 2026-12-09 12:36 IST, agent logs sent to a syslog server): one client joined and left the three Jios again and again. On one Jio it joined at 21:52:54, 21:53:05, 21:53:46 and 21:54:17, and it joined a second Jio at 21:54:10. That is the pattern this setting targets. The same client also ignored every Non-Stick request.
- The real EAPs on the same site sent only traffic flow lines to the syslog server, with no roam or join events, so their logs do not show what an EAP does here.
- The SET (Observed: lab, 6.3.0.112, 2026-12-09, sent the same way to the EAP225 and the Jio): `nonPingpangRoaming` 1, and `pingpangParameter` with 15 values. The UI has one field, "Trigger when Ping-Pong roaming events within 5 minutes ≥" (2 to 10, default 4). It sets `unstableConnectCntTh`. Changing it from 4 to 6 changed only that value. The other 14 are fixed. The units are Inferred from the names and the UI text.

  | Key | Value | Likely meaning (Inferred) |
  |-----|-------|---------------------------|
  | `unstableConnectTimeTh` | 300 | window in seconds ("within 5 minutes") |
  | `unstableConnectCntTh` | 4 | roams in the window that mark a client as ping-ponging (the UI field) |
  | `unstableConnectFilterRssiTh` | 30 | signal filter for counting a roam |
  | `unstableConnectFilterRssiStdTh` | 4 | signal spread (dB) filter for counting a roam |
  | `unstableConnectFilterBtmTimeTh` | 0 | time after an 802.11v request in which a roam does not count |
  | `rssiStdSampleNum` | 6 | signal samples for the spread |
  | `assocTransTimeTh` | 10 | seconds between leaving one AP and joining the next that count as a roam |
  | `pingpangAgingTime` | 3600 | seconds a client stays marked |
  | `clearPpProbeAuthCntTh` | 6 | probe or auth requests before the mark is cleared |
  | `clearPpProbeAuthDeltaRssiTh` | 10 | dB better signal that clears the mark |
  | `clearPpProbeAuthTimeTh` | 1800 | seconds for the probe or auth count |
  | `clearPpKeepDisassocTimeTh` | 600 | seconds away that clear the mark |
  | `clearPpKeepAssocDeltaRssiTh` | 10 | dB change while joined that clears the mark |
  | `clearPpKeepAssocRssiCntTh` | 6 | samples for that change |
  | `accessForbidDeltaRssiTh` | 10 | dB: refuse a marked client at an AP that is not this much better |

- The controller database keeps only the UI value (`ping_pong_assoc_threshold` in the site's AP settings). The 15 values are built when the SET is sent.

What would unblock it:

1. Done (lab, 2026-12-09): the 15 thresholds and the UI mapping, above.
2. Done (lab, 2026-12-09 20:36 to 20:58 IST, controller 6.3.0.112, Ping-Pong on with the threshold at 4): a walk test with two phones (one Android, one iPhone) between the lab Jio and the EAP225, in different rooms. In a first, slow round each phone moved 4 times in 8.5 minutes, below the threshold. In a second round the iPhone moved 6 times in about 2 minutes, and was back on the Jio 2 to 11 s after each time it left. The Android phone moved fewer times. The EAP225 logged two joins for each phone within 30 s. Observed:
   - The EAP225 accepted every join. Each `connRec` join had auth, association and 4-way handshake all ending in success (`0x10000001`, `0x20000001`, `0x50000001`). Each leave was `0x60010007` (step 3), the same code in the slow and the fast round. So it did not refuse or hold a bouncing client.
   - It sent no new record. Its only `roamRec` was one in the slow round: `succCnt` 0, `failCnt` 1 for the Android phone. Its channel and transmit power did not change. The controller logged no Ping-Pong event.
   - Not seen: whether the EAP225 marked the phones at all. A mark may only change something this test did not look at, such as steering. This EAP225's firmware may also ignore the setting (Unknown).
   - The test was not clean: the Jio's own Non-Stick asked the phones to roam at -76 to -86 dBm, and some moves followed those requests.
3. Build: only if a real EAP is seen doing something. The EAP225 did nothing visible, so copying an EAP is not possible yet. An agent-only option (Inferred, not EAP behaviour): count each client's joins per AP from hostapd events, and stop Non-Stick and band steering from moving a client that passes the thresholds, so the agent does not add to the bouncing. About half a day, with unit tests using a fake hostapd. Next real data: the same walk with the EAP650 at home.
4. Lab check (30 min): the bouncing phone settles on one AP, and the agent logs why.
5. Before building, a home walk with the EAP650 (decided 2026-12-09), on a lab controller:
   - APs in different rooms, Ping-Pong on with the threshold at 4, 20 to 30 s per room, 5 or more round trips in 5 minutes, phone screen on. Turn Non-Stick off for a clean run.
   - Jio side: `logread` AP-STA-CONNECTED and AP-STA-DISCONNECTED lines and the Non-Stick lines.
   - EAP650 side: the controller's debug log (`READ: ecsp message`). Client MACs are hashed in `clients` and `connRec`, so read the `connRec` stage codes (`0x1`, `0x2`, `0x5` ending in `01` is a join that worked, `0x60010007` is a leave) and `roamRec`, which has the plain MAC.

### AI Roaming

Why it is parked:

- The controller sends `aiRoaming` 0 or 1. The agent logs it and changes nothing.
- The EAP225 sends `aiRoamingOffset` in `wSettings_5G` and `wSettings_2G`. It was 0 in all 420 INFORMs logged in the lab from 2026-11-25 to 2026-12-09, while AI Roaming was off. With AI Roaming on, it changes (Observed, see the capture below). What the EAP does with it is Unknown.
- The EAP225 reports `supportAIRoaming: 1` in `devCap` (Observed). The agent does not report it.
- With AI Roaming on, the controller also sends the EAP225 a SET with a larger `roaming` object (Observed, lab, 2026-12-09 and 2026-12-10). Besides the flags it has:
  - `neighborList`: one entry per own BSSID, each with an `apList` of neighbour radios (`bssid`, `mac`, `channel`, `freq`, `rid`, `hop`).
  - `topo`: one entry per AP, with channel utilisation and rates per band (`chUti2g`, `chUti5g`, `rxR5g`, ...), `ethUti`, `ethR`, `staNum2g` and the other client counts (-1 here), and `offset`, a list of 4 numbers.
  - `pat`: per AP, a list of 192 numbers with `bandNum` 4, `bwNum` 6 and `mcslevelNum` 4 (4 × 6 × 4 = 96, so 2 numbers per entry). Inferred: a rate table. Meaning Unknown.
  - `spec`: per AP and radio, `mimo`, `bw` and `mcs`.
  - `fullNeighborIntv`: 23 every time. Unit Unknown.
- The controller sent this SET 10 times between 19:16 and 00:35. In `topo`, `offset` carries the EAP's own reported values back, in the order 2.4 GHz, 5 GHz, then two zeros (Inferred: 5 GHz-2 and 6 GHz). In the lab, `topo` only listed the EAP225 itself, because the Jio does not report AI Roaming support.
- The agent reads only the flags from `roaming` and ignores the rest.
- The EAP225 also sends a `roaming` key in its INFORM (Observed: lab controller log, 2026-12-11, AI Roaming and Ping-Pong on). In 173 of about 1,200 INFORMs that day:
  - 147 times it was only `{"errCode": 1}`. What the code means is Unknown.
  - About every 5 minutes it had `neighborListV2`: one entry per own BSSID (`bssid`, `ch`, `freq`) with an `apList` of the radios it hears (`bssid`, `ch`, `freq`). The list had its own other BSSIDs and 8 radios that are not the Jio's (channels 1, 11, 36 and 149). None of the Jio's BSSIDs were in it.
  - A few times it had `patNew` (`bandNum` 4, `bwNum` 6, `mcslevelNum` 4, and `param`, 192 numbers, or `paramUp`, a list of lists). After that the controller sent the EAP a `roaming` SET with only `pat` and `paramUp`.
- The controller's `informInterval` map asks for `roaming` every 3 steps (30 s), `roaming.probeClients` every 3 and `roaming.neighborListV2` every 30 (300 s) (Observed). The EAP225 never sent `probeClients`.
- What the agent could send: a neighbour list from its own scan is possible (the rogue AP scan already sees nearby radios). But the controller only uses the list for APs that report AI Roaming support, and the threshold (`offset`) and `pat` are still Unknown. Sending only the list would claim a feature the agent does not run (Rule 3), so nothing is built yet.
- TP-Link describes it as its own algorithm on top of 802.11k/v Fast Roaming. With it on, each EAP sends its load to the controller, and the controller sends the neighbour topology and load back to neighbouring EAPs. Each EAP then learns a roaming threshold per client from that ([forum topic 263600](https://community.tp-link.com/en/business/forum/topic/263600), TP-Link staff). It needs firmware support on the EAP, and not every model has it ([forum topic 643734](https://community.tp-link.com/en/home/forum/topic/643734)). Nobody outside TP-Link seems to have published how the threshold is worked out.
- Inferred: `aiRoamingOffset` is that learned threshold, and the controller shares it and each AP's load with the neighbours through `topo`. Not confirmed.
- Rule 3: the agent should not claim it until it does something an EAP does.

What would unblock it:

1. Capture (1 h, lab): turn AI Roaming on with the EAP225, leave clients on it for a day, and check whether `aiRoamingOffset` ever leaves 0, and whether the controller sends new SET keys. Started 2026-12-09 19:15 IST: AI Roaming and Ping-Pong are on in the lab. The SET carried `aiRoaming` 1 and no new keys (Observed). First value (Observed, lab, 2026-12-09): the EAP225's 5 GHz `aiRoamingOffset` went from 0 to 84 at 20:44, in the first INFORM after two phones joined it, and was 82 from 20:51. Its 2.4 GHz offset stayed 0, and no client was on 2.4 GHz. Overnight result (Observed, lab, 2026-12-09 20:44 to 2026-12-10 08:12):
   - The offset is 0 until a client joins that band. Then it is 80 to 89, and once 125 on 2.4 GHz (22:12 to 22:47).
   - It changes only in small steps (84, 82, 81 on 5 GHz) and holds for hours. 5 GHz stayed 80 from 00:27 to 08:12, mostly with no 5 GHz client, so it does not follow the clients' live signal.
   - It went back to 0 at 00:00 and in 3 single INFORMs (21:39, 22:07, 22:32), then returned within minutes. Each time, the controller sent a new `roaming` SET within 3 minutes after the reset.
   - Inferred: a learned signal threshold in dBm without the sign (80 would be -80 dBm). The 125 does not fit this. Unknown.
2. Next (est. 1 h, at home on the EAP650, needs a phone): walk a phone away from the AP and back, and see whether it roams or is kicked near the reported threshold, and whether the offset moves.
3. If the offset is a threshold: apply it to Non-Stick's threshold on the agent, and decide whether the agent should report `supportAIRoaming` and send its own offset and `neighborListV2` from its scan (est. 3 h). Rule 3 still applies.

### SSID options the controller does not send

Why it is parked:

- These SSID options were saved in the lab controller, but no SET reached the agent (Observed: lab, 6.3.0.111, 2026-11-27): Wi-Fi Calling and EoGRE tunnels. MLO needs Wi-Fi 7 hardware.
- The controller likely decides from what the agent reports it supports (Inferred). The Client and SSID Rate Limit profiles were in this list until the agent reported `ssidRateLimit` (see [SSID rate limits](#ssid-rate-limits)).

What would unblock it (est. 2 h research per option, then 1 to 3 h to build):

1. Find what makes the controller send each option, then capture the SET.
2. Build on OpenWrt: rate limits with nftables (the client rate limiter exists), EoGRE with `gretap`, Wi-Fi Calling with DSCP marking.

### Full sync reloads Wi-Fi with no change

Done (2026-12-13). A full sync (Force Provision, or a reconnect) writes every SSID and radio setting again. The agent now stages that batch without its `commit` lines and compares `uci show` of each config before and after. When nothing differs, it runs `uci revert` and skips the commit, the netifd reload and `wifi reload`.

- A config that already had staged changes, or that cannot be read, takes the old path (commit and reload).
- If a `wifi reload` failed, the next SET reloads even when it changes nothing.
- Everything the reload reads is in uci, including PPSK keys (`wifi-station` sections).

Tested (Validated: lab Jio, 2026-12-13, controller 6.3.0.112): Force Provision left `/etc/config/wireless` with its old time stamp, hostapd logged no "Reload all interfaces", and the controller logged only the usual `CONNECTED_ERROR` at reconnect. Unit tests cover a change, no change, a failed reload, and changes staged before the batch.

Not tested in the lab: a Force Provision that does change a setting. The unit tests cover it.

### Missing lan info for a wired AP

✅ Validated (home controller, 6.3.0.112, 2026-12-13). After the three home Jios were restarted at 12:09 to 12:11, the controller logged the warning 7 times at 12:11. After the first resend (about 10 minutes later), drawing the topology at 12:22 logged none, across 44 topology log lines.

What was seen:

- The home controller logs `Missing lan info for wired ap <MAC>` for each Jio each time it draws the topology, and not for the EAPs (Observed: 6.3.0.112, 2026-12-13, 6 times for each of 3 Jios in one log file). Nothing visible fails.
- The lab controller had no warning for the lab Jio after a Force Provision on 2026-12-13 (Observed).

What the controller does (Observed: controller 6.3.0.112 code, notes kept outside the repository):

- It reads `lanInfo` from the INFORM. It keeps the last value and does not clear it when an INFORM leaves it out. When it has none, it logs the warning while it builds the topology.
- From `lanInfo` it uses `rate` (Mbps: 0, 10, 100, 1000, 2500 or 10000), `duplex` and `port` for the wired uplink's speed and duplex in the topology.
- The agent and the EAP225 both send `lanInfo` only in the first INFORM of a session. Inferred: after a session rebuild (for example after the controller restarts) the controller loses that first value, so a Jio that never reconnects with a full adopt is never filled again. Why the EAPs are not affected is Unknown.

- The warning still came in the minutes after the home Jios re-adopted, although the first INFORM carried `lanInfo`, and stopped once the agent sent it again (Observed: home controller, 2026-12-13 16:22 to 16:25, then none for 15 hours). Inferred: the controller drops the value it gets while the session is still being set up.
- With the Omada switch upstream, the controller also logged `wire info of ap <MAC> is null, but inEdge is OswApEdge` in the same minutes, for each Jio (Observed: home controller, 2026-12-13).

What the agent does now: it sends `lanInfo` in the first three INFORMs of a session (30 s apart) and again every 10 minutes. The EAP225 does not resend it, so this is a small difference from an EAP, and harmless because the controller only keeps the last value.

The first three INFORMs: ✅ Validated (home controller, 6.3.0.112, 2026-12-14). The home Jios ran this from 08:02. The controller restarted at 08:35 and the Jios re-adopted by 08:38. It drew the topology at 11:08, 11:16, 12:40 and 12:44 and logged no `Missing lan info` warning that day. After the restart on 2026-12-13, without this change, it logged the warning for about 3 minutes.


The second warning, `wire info of ap <MAC> is null`, needs an Omada switch upstream of the AP (Observed: code). It first showed on 2026-12-13, after the home switch learned the Jios through LLDP, and only in the same minutes as the first warning.

### Disable Hardware Reset

Status: ✅ Validated (lab Jio, controller 6.3.0.112, 2026-12-13).

What the controller does (Observed: controller code, notes kept outside the repository):

- It shows Disable Hardware Reset in the device's Config → General only for an AP that reports component `gpiod` at 1.0 or higher. The lab EAP225 reports `gpiod` 1.0.
- When the box is saved it sends SET `gpiod` on its own, with `common`: `{"gpiod": {"disableResetButton": 1}}`, or `0` to turn the button on again (Observed: lab Jio log).

What the agent does (`reset_button.py`, `OMADA_CAP_DISABLE_HARDWARE_RESET`, on by default when `/etc/rc.button/reset` exists):

- It reports `gpiod` 1.0 only with the switch on.
- On `1`, it copies OpenWrt's reset handler to `/etc/rc.button/reset.openomada-orig` and writes a handler that does nothing. A short press no longer reboots, and a long press no longer resets.
- On `0`, it moves the original back. If the copy is gone, it takes `/rom/etc/rc.button/reset`.
- Recovery mode at boot (failsafe) does not use this handler, so a locked-out AP can still be recovered.

How it was tested (lab Jio): ticking the box sent `{"disableResetButton": 1}`. The handler was swapped, and running it as a 6 s press did nothing. Unticking sent `0`, and the handler matched `/rom` again. The controller logged no errors.

Not tested: pressing the real button. A sysupgrade puts the original handler back until the next full sync.

## Waiting for a real EAP or switch

Most of these need a real Omada EAP or switch, a second AP, or an uplink that
carries VLANs. Run them on a lab controller, never a production one.

- [Management VLAN](#management-vlan)
- [SSID VLAN with a client](#ssid-vlan-with-a-client)
- [Non-Stick Roaming with two APs](#non-stick-roaming-with-two-aps)
- [Fixed-IP reservation](#fixed-ip-reservation)
- [802.11r roaming](#80211r-roaming)
- [LLDP neighbours](#lldp-neighbours)
- [Site country change](#site-country-change)
- [802.11 Rate Control on the air](#80211-rate-control-on-the-air)
- [Conditional SSID Broadcast Control](#conditional-ssid-broadcast-control)
- [Enhanced IoT Connectivity on a real EAP](#enhanced-iot-connectivity-on-a-real-eap)
- [Radio mapping on other boards](#radio-mapping-on-other-boards)
- [Portal radio id with an 802.11s mesh](#portal-radio-id-with-an-80211s-mesh)
- [Inferred INFORM and sync details: check on an EAP650](#inferred-inform-and-sync-details-check-on-an-eap650)

### Management VLAN

- Done (home test, 2026-12-12): on an uplink that carries VLAN 20, the AP stayed reachable with Management VLAN 20 and went back to Default cleanly. A full sync left the config the same. See [Management VLAN config](#management-vlan-config).
- Left: check that the controller gets `lanTraffic` with the uplink port's counters while the VLAN is on. The agent log said `uplink lan4` during the test, but the counters were not compared (est. 10 min with a VLAN network and SSID set up again).
- Left: find out what the first full sync after the change rewrote (copy `/etc/config/network` and `wireless` before it, est. 10 min).

### SSID VLAN with a client

- Done (home test, 2026-12-12): a phone on a WPA2 SSID on VLAN 20 got a VLAN 20 address from the ER605 and reached the internet. Its frames left the Jio's uplink tagged VLAN 20, to and from the router's MAC (tcpdump on the uplink port).
- Left: with the same uplink, test a VLAN from RADIUS ([Dynamic VLAN config](#dynamic-vlan-config)) and a PPSK key's VLAN ([PPSK config](#ppsk-config)): the client gets an address on that VLAN and reaches the internet (est. 15 min each).

### Non-Stick Roaming with two APs

- Done once (home test, no usteer, Load Balance not checked): the phone ignored a request without a candidate list. See [Site roaming settings](#site-roaming-settings-wireless-features).
- Done: with candidates, a phone on the Jio accepted a request (status 0) and moved to the EAP. See [Site roaming settings](#site-roaming-settings-wireless-features). Only one phone was tested, at a test level of -60 dBm, not the default -72 dBm.
- The Force Disassociation path has never run. The controller UI has no control for it, so it needs a SET with `forceDisassoc` 1 from the API.
- Done (lab, 2026-12-15): removal after an accepted roam, and the controller showing the phone on its new AP at most 40 s later. See [Site roaming settings](#site-roaming-settings-wireless-features).
- Done: a real EAP as the old AP. Observed (lab, 6.3.0.112, 2026-12-06): with the phone on the EAP225, walking to the Jio made the phone join the Jio at 13:52:21. The controller had it on the Jio by 13:52:30 (its `server.log` names the Jio for the phone at that second). The other way round (Jio to EAP) took about 10 minutes. The controller sent the old AP no message during the roam. So an EAP stops listing a client that left by itself within seconds (how is Unknown), and the agent should too. See "Known limit" in [Site roaming settings](#site-roaming-settings-wireless-features).
- Done: Wi-Fi-off baseline. The controller keeps a client about 5 minutes after the AP drops it, for the EAP225 and the Jio alike.
- Clients at home seldom accept a request (Observed: 3 Jios, Dec 8 to 11, Non-Stick on, AI Roaming off). One Jio got 7 accepts for 57 requests, one 1 for 18, and one none for 46. All 46 on the one Jio went to the same phone, which also bounces between the Jios. It answered status 6 (it has its own candidate list), 7 (no suitable candidate) or 1, at -73 to -84 dBm. It still left by itself within 1 to 5 minutes each time, so it was not stuck. hostapd's log line does not show the phone's own list.
  - Left: read the phone's own candidate list, which the agent now logs, and compare it with the candidates sent (est. 15 min once the logs have a few refusals). If the phone prefers APs the scan from the AP ranks lower, change the candidate order.

### Fixed-IP reservation

- Done: a Jio on DHCP with a fixed IP got the reserved address on its first lease (home test, 2026-12-12). The controller sent nothing to a Jio until the agent listed the `lan` component (see [IP settings](#ip-settings)).
- Left: why a real EAP225 got a pool address, not the reserved one, on its first lease, and whether a lease renewal gives it the reserved address (est. 15 min). This is about the EAP or the router, not the agent.

### 802.11r roaming

- Done: FT from an EAP225-Outdoor v3 to the Jio on WPA2-PSK (Validated). On WPA2-PSK/WPA3-SAE that EAP offers no SAE, so the phone did a full SAE join (see [802.11r](#80211r)).
- Left: FT from the Jio to an EAP (needs the EAP's side, for example a capture), and FT-SAE between the Jio and a Wi-Fi 6 EAP. A full handshake between the EAP and the agent means the EAP's key holders differ from ours.
- Also check plain WPA-PSK and PMF Mandatory.
- hostapd logs `nl80211: kernel reports: key addition failed` just before most FT joins (Observed: 3 home Jios, Dec 8 to 11, 160 of 169 such lines came right before an `auth_alg=ft` join). The clients still joined. Whether this is harmless on mt76 is Inferred only.
- Then, with Load Balance on, walk away from one AP and stand next to the other: does the phone move by itself, or stay on the far AP until the signal drops out? Staying means a steering daemon (`usteer`, see Parked work) is needed (est. 40 min).

### LLDP neighbours

- Done: which chassis ID and capabilities an Omada switch sees for the AP (see [LLDP](#lldp)).
- Left: with the AP cabled to an Omada switch, do the switch's chassis ID, port and capabilities show for the AP in the controller UI, and do they clear after LLDP Off? (est. 10 min).
- Done: the switch lists the home Jios by their controller names (see [LLDP](#lldp)).
- Left: rename a Jio in the controller and check that the switch shows the new name (est. 10 min).

### Site country change

- Done (home, 2026-12-12): the controller sent no country to the US-model APs, and none to a Jio reporting the EU model either. See [Site country](#site-country).
- Found: the controller sends `country` only when the AP reports component `common` 1.1 or later. The agent now reports 1.1 while `OMADA_CAP_WIFI_COUNTRY` is on.
- Done (home, 2026-12-12): validated on Jio .8. See [Site country](#site-country).

### 802.11 Rate Control on the air

- The agent's mapping of "require clients" and the management rate to basic rates is Inferred.
- With a Wi-Fi sniffer (monitor mode), check that beacons and data stay at or above the minimum rate, that "Send Beacons at 1 Mbps" (2.4 GHz) and "Send Beacons at 6 Mbps" (5 GHz) send beacons at that rate, and compare the basic rates with a real EAP using the same settings (est. 30 min).

### Conditional SSID Broadcast Control

- Correction, 2026-12-16: the EAP225 tests below do not show how this option works. The EAP225 does not support it, and it turns every SSID off when it has neither its gateway nor its controller, with the option or without it (Observed: lab EAP225-Outdoor v3 on 5.3.2, mesh on in the site, checked every 5 s from the lab Jio by BSSID).
  - With a dead gateway and the controller's device ports blocked, all three SSIDs went off after 49 s. Only one had the option. They came back within a minute of the ports being opened.
  - The same with the option off on every SSID: all off after 40 s, back after 41 s.
  - With only the controller blocked, all stayed on (3 minutes checked).
  - Inferred: this is how a mesh EAP acts when it has no uplink. The agent does not do it.
- This needs an EAP whose firmware has the option: for example an EAP653 UR V2 on 1.10.1 or later, an EAP650 V2 or V3 on the 1.10.0 pre-release, or an EAP723, EAP770 or EAP775-Wall that reports `ssid` 2.22.
- The agent's version is built from the UI text (see [Conditional SSID Broadcast](#conditional-ssid-broadcast)). On such an EAP, try "Uplink" and "Internet": cut the gateway, then only the internet, and time when the SSID goes off and back on against the delays.
- Capture what the EAP sends to check connectivity, and change the agent's checks to match.
- Captured 2026-12-13 (Observed: lab EAP225-Outdoor v3, controller 6.3.0.112, Tools → Packet Capture on its wired port, 300 s, PpskTest with Conditional SSID Broadcast on, Internet, Up Delay 41 s, Down Delay 50 s, lab internet up): the EAP225 sent only its controller traffic (TCP 29814), LLDP, IPv6 multicast reports and one ARP reply. It sent no ping, DNS or HTTP, and nothing to its gateway.
- So with the link up, an EAP's check does not send a probe at least every 300 s. It may watch its controller connection or its link state, or probe less often (Inferred). The agent's 5 s pings are more active than the EAP's, which is harmless.
- Outage test 2026-12-13 (Observed: lab EAP225-Outdoor v3, same SSID settings, which the controller sent as `ssidCondCtrl` `{"ssidCtrlEnable": true, "uplinkTrackType": 1, "upDelayTime": 41, "downDelayTime": 50}`): the EAP225 was given a static IP with a gateway and DNS that do not exist (.254), so it had no internet but still reached the controller on the same subnet. Over 6.5 minutes it only asked ARP for the missing gateway, about every 34 s, and sent nothing else beside its controller traffic. Its SSID stayed on air the whole time (checked every 25 s from the lab Jio by its BSSID).
- So this EAP225 does not turn the SSID off while it still reaches its controller, at least for 6.5 minutes (Observed). It may treat the controller link as its uplink check (Inferred). The agent pings 1.1.1.1 and 8.8.8.8 every 5 s, so in the same case it turns the SSID off after the Down Delay. This differs from the EAP.
- Controller-loss test 2026-12-13, same setup with the internet still cut (Observed: lab EAP225, SSID checked by its BSSID every 12 to 15 s from the lab Jio): the lab controller was stopped at 19:11 to 19:12, and at the first check after the stop (19:12:16) the SSID was already off. The controller was started at 19:17:15, and the SSID was back at 19:18:04, about 30 s after the controller answered again, with the internet still cut. The capture was lost: a controller restart drops a capture that was not downloaded yet.
- So the EAP225's "Internet" tracking follows its controller connection, not the internet itself (Observed for this model and firmware). It turned the SSID off within about a minute of losing the controller (Down Delay 50 s), and back on soon after the controller returned. The up delay could not be timed well with checks 12 to 15 s apart.
- Third test, 2026-12-13 (Observed: lab EAP225 back on DHCP with working internet): the lab controller was stopped at 19:34, and the SSID stayed on for the 4 minutes checked (every 17 s, by BSSID).
- Together, the three tests show the EAP225 keeps an Internet-tracked SSID on while it has its controller or the internet, and turns it off only when it has neither (Observed):

  | Internet | Controller | SSID |
  | --- | --- | --- |
  | up | up | on |
  | down | up | on (6.5 min) |
  | up | down | on (4 min) |
  | down | down | off within about a minute |

- Done 2026-12-13: the agent now counts the controller session as up for Internet tracking (see the Conditional SSID section above).
- Uplink test, 2026-12-13 (Observed: lab EAP225, same SSID switched to Uplink, Up Delay 41 s, Down Delay 50 s, SSID checked by BSSID every 13 to 17 s): the EAP225 was given a static address with a gateway that does not exist. With the controller reachable, the SSID stayed on for 6 minutes. The lab controller was stopped at 20:19:44 to 20:20:44, and the SSID was off at the first check after (20:20:47). The controller was started at 20:23:57, and the SSID was back at 20:24:28 with the gateway still dead.
- So with Uplink too, a dead gateway alone does not turn the SSID off on the EAP225 while it reaches its controller. Gateway up with the controller stopped was not tested for Uplink (Inferred: SSID stays on, as with Internet). Done 2026-12-13: the agent now counts the controller session as up for Uplink too.

### Enhanced IoT Connectivity on a real EAP

- Needs the same EAPs as [Conditional SSID Broadcast Control](#conditional-ssid-broadcast-control). Make a 2.4 GHz WPA2 SSID with Band Steering, Load Balance and ARP-to-Unicast off.
- From a second AP on the same channel, capture beacons, probe responses and association responses with the option off and on, and compare them (est. 30 min).

### Radio mapping on other boards

- On an OpenWrt board whose radio0 is 5 GHz, and on one with two 5 GHz radios: do the controller's band settings and SSIDs land on the right radio, does telemetry report each radio under its band, and does startup keep each 5 GHz radio's own Auto channels?
- The lab AP has radio0 = 2.4 GHz, so this is tested by unit tests only (est. 15 min).

### Portal radio id with an 802.11s mesh

- The portal redirect sends `radioId` (0 = 2.4 GHz, 1 = 5 GHz, 3 = 6 GHz), which the splash script reads from `iw dev <clientif> info`. If that gives nothing, the script sends 0.
  - Observed: lab Jio (openNDS 10.3.1, no mesh), `clientif` was `phy1-ap1` and the script's radio id function returned 1 for that 5 GHz interface.
- With mesh11sd, openNDS may pass `clientif` as the local interface, the mesh node MAC and the mesh interface (Inferred: openNDS `libopennds.sh`). Then `iw` fails and every portal client on a mesh node is reported as 2.4 GHz.
- Test: set up two OpenWrt APs with mesh11sd and openNDS on the gateway node. Connect a phone to the far node, open the portal and log `$clientif` in the splash script. If it has more than one word, the script should use the first word.
- Today this is Unknown (est. 2 h for the setup, 20 min for the fix).

### Inferred INFORM and sync details: check on an EAP650

These are built from the lab EAP225 and the controller code. The home controller log (6.3.0.112, 2026-12-12 and 2026-12-13, about 33,000 INFORMs from two EAP650s, an EAP225-Outdoor and three Jios) settled some of them. Read the INFORMs as in [lab testing](lab-testing.md).

- Open: `deviceInfo.temp` order (CPU, 2.4 GHz, 5 GHz). The EAP650 sends no `temp` key at all, and the EAP225-Outdoor fills only the third entry (Observed: home). So the order needs a model that fills all three. Wait for one.
- Done: SET reply on a failed SET. The lab EAP225 refused 4 SETs on 2026-12-11 that changed SSIDs it did not have (Observed: lab controller log, EAP225-Outdoor v3). Its reply:
  - Top level: `"errcode": 100`, and `configVersion` still goes up by one.
  - Each failed section and each failed item: `{"errCode": 24597, "errmsg": "Failed to find corresponding SSID."}`, with the item's `id`.
  - The agent sends `errcode` 1 and `errCode` 1, with no `errmsg`. The controller logs both as "send set request ... fail or receive fail response" and sends the SET again (Observed: lab). So the different numbers do not change what the controller does.
  - Unknown: whether an EAP mixes failed and good sections in one reply. All 4 refusals held only the failed sections. The agent does mix them, and the controller accepts that.
- Done: `deviceInfo.txRate`/`rxRate` are bytes per second. Over 1,320 pairs of EAP650 INFORMs, the average `txRate` was 0.77 times the byte rate from the change in its `radioTraffic` counters, and `rxRate` 0.34 times. On the EAP225-Outdoor the ratios were 1.68 and 1.01. Bits per second would give about 8 (Observed: home). `txRate` follows the Wi-Fi send direction (to clients). The rates are a short snapshot, so single INFORMs vary a lot.
- Done: `cfgResults`. The EAP650s sent it only at the start of a session: 5 times, each right after a reconnect, never after a plain SET (Observed: home). It holds the last 3 SET results (`sequenceId`, the sections, `configVersion`, `errcode`), even ones the controller had already answered. After a rebuild one of the 3 entries held every section, which confirms the rebuild result. The EAP225-Outdoor and the switch do the same. The agent sends only the results the controller has not answered (see `set_results.py`). Whether the controller needs the answered ones is Unknown.
- Done: `lanMCastStat`. Over 8 hours with no restarts, the three Jios matched the EAPs within 1% for ARP and IGMP, and were in the EAPs' range for IPv4 DHCP, NS/NA and RS/RA, which are small counts (Observed: home). No device counted MLD or SSDP in that time. Two differences:
  1. `other_mcast`: each Jio counted about 14,400, the EAPs 8 to 178. A capture on one Jio's uplink showed the switch sends an STP frame (to `01:80:c2:00:00:00`) every 2 seconds, which is 14,400 in 8 hours, and LLDP about every 30 seconds. So an EAP does not count these link-local frames (Observed). Fixed 2026-12-13: the agent's counter table now lets frames to `01:80:c2:00:00:00` to `01:80:c2:00:00:0f` through uncounted. ✅ Validated (home, 2026-12-13): over the same 12.5 minutes after the deploy, the three Jios' `other_mcast` grew by 0 to 6 and the EAPs' by 0 to 6, while ARP grew by 452 to 470 on all of them. Before the fix a Jio would have counted about 380 STP frames in that time.
  2. `other_bcast`: the EAPs counted about 87,000, each Jio about 58,000. The gap is usteerd's peer broadcasts (UDP 16720, one per second from each Jio). An EAP hears all three Jios, and a Jio hears only the other two, because the agent counts frames coming in. Not a bug.
  - mDNS counts differ between the EAPs too, so they cannot be compared.
- Done: `wSettings.region`. The EAP650 also sends 841 (Observed: home, 2026-12-12), so it is not tied to the EAP225's US model.
- Done: `radioTraffic` on Wi-Fi 6, see [INFORM differences from the EAP225](#inform-differences-from-the-eap225) item 2.
- Done: `wSettings.txR` on Wi-Fi 6 at 80 MHz (5 GHz) matches the agent. Other widths not seen yet.
- Dropped: `txMulP`/`txMulB`. The EAP650 does not send them, only the EAP225 does.

## Capability policy

Knowing a component's name and version is not enough to add it to the
advertised component map. Advertise it only once the agent can safely handle
what the controller does after the component is enabled.

## MAC serialization policy

Internally the agent keeps MAC addresses in normalized lower-case colon form
for comparison and merging. Any MAC sent to Omada is converted at the boundary
to `AA-BB-CC-DD-EE-FF`. This covers ECSP headers, `mainMac`, client stats, SSID
BSSID values, RADIUS Calling/Called-Station-Id values, and openNDS External
Portal redirect parameters.

# Configuration Reference

The agent reads its settings from `OMADA_*` environment variables. It also
loads a local `.env` file with `python-dotenv`.

Every setting is optional. The defaults suit an OpenWrt AP on the same network
(LAN) as the controller: the agent picks the Omada model and the radio bands
from the AP itself, and finds its status LED. To change a setting, copy the
template, where every line is commented out, and uncomment only what you need:

```bash
cp .env.example .env
```

## Controller transport

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_DISCOVERY_PORT` | `29810` | UDP discovery port |
| `OMADA_MANAGE_PORT` | `29814` | Default ECSP V2 management port |
| `OMADA_LOCAL_DISCOVERY_PORT` | `0` | Local UDP source port; `0` lets the OS choose |
| `OMADA_DISCOVERY_INTERVAL` | `5` | Discovery interval in seconds |
| `OMADA_TCP_TIMEOUT` | `15` | Management socket timeout |
| `OMADA_INFORM_INTERVAL` | unset | Seconds between INFORMs once adopted. Unset: the controller's `informInterval` (30 s on 6.3), as an EAP does |
| `OMADA_RECONNECT_DELAY` | `3` | Delay between direct reconnect attempts |
| `OMADA_MANAGED_RECONNECT_ATTEMPTS` | `3` | Failures before managed rediscovery |
| `OMADA_ECSP_REBUILD` | `true` | Reconnect to the controller with a session rebuild, as an EAP does, instead of a new negotiation. If the rebuild fails, the agent negotiates for the next hour. Set `false` to always negotiate |
| `OMADA_ECSP_VERSION` | `2.3.0` | ECSP version sent in discovery. Change it only to test another controller |
| `OMADA_ECSP_VER_CAP` | `2` | ECSP capability number sent in discovery. Change it only to test another controller |
| `OMADA_LAB_ACK_CONTROL_PLANE_CONFIG` | `false` | Lab only. Answers SET keys on the ack-only list as applied. The list is empty, so this does nothing today |

## Controller and site routing

| Variable | Description |
| --- | --- |
| `OMADA_CONTROLLER_ID` | Empty. The controller ID used in every adoption message. Leave it empty: the agent takes it from the controller's adopt request, or from `https://<controller>/api/info` (ports 443, then 8043) when the request has none, as on Controller 6.3.14.2. Set it to `result.omadacId` from that page only if the lookup fails (for example, the web UI is on another port). An ID in the adopt request wins over this setting |
| `OMADA_SITE_ID` | Site-scoped discovery target and preferred External Portal `site` parameter |
| `OMADA_DEST_OMADAC_ID` | Low-level discovery destination override when no Site ID is used |

For the tested Controller 6.2 and 6.3 families, Controller IDs are typically 32
characters and Site IDs 24 characters.

## Device identity

| Variable | Default |
| --- | --- |
| `OMADA_DEVICE_MAC` | MAC of `OMADA_OPENWRT_LAN_BRIDGE` (`br-lan`) at first start, then the value saved in `OMADA_DEVICE_MAC_FILE`; `02:00:00:00:00:01` when that interface is missing. A set value may use `:`, `-` or no separator; an invalid one stops the agent |
| `OMADA_DEVICE_MAC_FILE` | `.omada-device-mac` (in the agent directory). Delete it to pick up a new bridge MAC |
| `OMADA_DEVICE_NAME` | `OpenOmada-AP`. Optional. It is sent to the controller in discovery, adoption and informs. Controller 6.3.0.111 and 6.3.0.112 list the AP by its MAC address until you rename it there (Observed). It is also the openNDS gateway name unless `OMADA_OPENNDS_GATEWAY_NAME` is set. Portal clients get the controller's login page, not an openNDS page, so they don't see it (Observed: lab, 6.3.0.112, built-in portal with No Authentication). Whether other controller versions or pages show it is Unknown |
| `OMADA_DEVICE_MODEL` | `auto`: the closest Omada AP model from the radios (see below). EAP110 when no radio is found |
| `OMADA_DEVICE_MODEL_VERSION` | `4.0` |
| `OMADA_DEVICE_HARDWARE_VERSION` | `4.0` |
| `OMADA_DEVICE_FIRMWARE_VERSION` | `5.0.4` |
| `OMADA_CUSTOMIZE_REGION` | `841` |
| `OMADA_DEVICE_IP` | `local` |

There is no setting for the controller's address. The agent finds the
controller the way a real EAP does: it broadcasts its discovery to
`255.255.255.255` on UDP 29810. Every controller on the same network (LAN)
sees the AP and lists it as Pending. The agent adopts with the controller
whose `PRE_ADOPT_REQUEST` it gets first, and saves that address. After a
restart it reconnects to the saved controller, without a broadcast. If that
controller stops answering, the agent broadcasts again (still as an adopted
AP), so a controller whose address changed can find it. After a Forget it
broadcasts again as a new AP.

A broadcast does not cross a router. For a controller in another subnet,
set DHCP option 138 on the AP's DHCP server to the controller's address, as
for an EAP. The agent then also sends each discovery to that address. On
OpenWrt, `deploy-openwrt.sh` sets this up: it asks the LAN's DHCP client for
option 138 and installs a hook that hands the value to the agent. The
change takes effect at the next network reload, which the agent's start
does, so the LAN restarts once for a few seconds on that first deploy. A
cloud controller still cannot find the AP. `OMADA_CONTROLLER_HOST` from
older versions is ignored, and the agent logs a warning when it is set.

`OMADA_DEVICE_IP=local` (the default) advertises the address this host uses to
reach the controller (before adoption: the address a broadcast leaves from).
The agent finds it with a UDP route lookup that sends no packet. It checks
again for every inform, so it picks up a DHCP change. If there is no route,
it advertises `0.0.0.0`.

Set a concrete address to override it. `OMADA_DEVICE_IP=auto` does a
best-effort public-IP lookup through `OMADA_PUBLIC_IP_LOOKUP_URL`, a
third-party service. `OMADA_PUBLIC_IP_LOOKUP_TIMEOUT` (default `2` seconds)
limits how long that lookup waits.

Controller 6.2.14.11 and 6.3.0.111 display the advertised value as-is in the
device list (Observed).

### Choosing the model automatically

`OMADA_DEVICE_MODEL=auto` reads the radios from `iw list` at start and picks
the Omada AP model that is closest to them, with the model and hardware
versions a real one sends at adoption (`OMADA_DEVICE_MODEL_VERSION` and
`OMADA_DEVICE_HARDWARE_VERSION` are then ignored). A model must have the same
bands. Among those the agent prefers one that claims nothing the hardware
cannot do (a newer Wi-Fi generation, more spatial streams, wider channels),
then the one that falls short of it least, then a plain model over an
`-Outdoor`/`-Wall`/... variant, then the closest transmit power. The log names
the choice: `OMADA_DEVICE_MODEL=auto: using EAP683 UR (model version 1.0, hardware version 1.0; exact match)`.
With a fixed model the agent logs the closest model instead, as a hint.

The models come from a table of a few facts per model, generated from
Controller 6.3.0.111's model templates (see NOTICE). Validated: the lab AP
(dual-band Wi-Fi 6, 4×4, 160 MHz) gets EAP683 UR, the model chosen by hand
before. Changing the model of an adopted AP needs a Forget and a new adoption
in the controller.

Wi-Fi 7 radios (an `EHT Iftypes: AP` block in `iw list`) and 320 MHz on
6 GHz (`320MHz in 6GHz Supported`) are recognised (Inferred: checked against
published `iw list` captures of Wi-Fi 7 cards, not yet on a Wi-Fi 7 OpenWrt
AP). A 2.4 GHz radio always counts as at most 40 MHz wide.

## Device Account authentication

| Variable | Description |
| --- | --- |
| `OMADA_DEVICE_USERNAME` | Device Account username. Used only when the AP is adopted and no account was saved |
| `OMADA_DEVICE_PASSWORD` | Device Account password. Used only when the AP is adopted and no account was saved |
| `OMADA_DEVICE_ACCOUNT_FILE` | Where the saved site Device Account is kept. Default `.omada-device-account-<mac>.json` in the work directory |
| `OMADA_DEVICE_CIPHER_TYPE` | Current implementation expects `5` |

You usually set nothing here. The agent picks the account like this:

1. No managed state (a new or reset AP): it uses the factory account
   `admin` / `admin`. While the AP reports `isFactory=true`, the controller
   checks that account, not the site one (Observed on Controller 6.2.14.11 and
   6.3.0.111).
2. Adopted, with a saved account from the same controller: it uses the site
   Device Account that controller sent at adoption.
3. Adopted, nothing saved for this controller (an AP adopted with an older
   agent, or moved from another controller): it uses
   `OMADA_DEVICE_USERNAME` and `OMADA_DEVICE_PASSWORD`. If the username is
   empty, it uses the one the controller gives at pre-connect.

The controller sends the site account as `userAccount` in SYSTEM_NEGOTIATION,
and again in a SET when you change it under Site Settings → Device Account.
The password comes as its MD5 hash. The agent saves the user name, that hash
and the controller ID, readable by root only, and never sees the plain
password. It does not save an account whose `newCipher` is not 5 or that has a
`newSalt`, because it can't log in with those.

If reconnects are rejected because the saved account is wrong, delete
`.omada-device-account-<mac>.json` in the work directory and restart the
agent. It then uses `OMADA_DEVICE_USERNAME` and `OMADA_DEVICE_PASSWORD` until
the controller sends the account again.

An AP adopted with an older agent has no saved account. Either set
`OMADA_DEVICE_PASSWORD` to the site password, or forget the AP in the
controller, clear its state and adopt it again.

A mismatch shows in the controller as "username or password incorrect" and in
its log as `device auth is error, adopt info is wrong`.

Never commit `.env`.

## TLS

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_TLS_VERIFY` | `false` | Verify the controller's TLS certificate |
| `OMADA_TLS_CA_FILE` | empty | Optional custom CA file |

For a trusted deployment:

```dotenv
OMADA_TLS_VERIFY=true
OMADA_TLS_CA_FILE=/etc/open-omada/controller-ca.pem
```

## Uplink telemetry

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_LAN_RATE` | `100` | Reported wired link rate |
| `OMADA_LAN_DUPLEX` | `1` | Duplex value used by the reference profile |
| `OMADA_LAN_PORT` | `LAN` | Uplink port label |

## AP platform features

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_PLATFORM` | `auto` | `auto`, `openwrt`, or `generic` capability detection |
| `OMADA_RADIO_BANDS` | from uci | Comma-separated supported AP bands: `2g,5g,5g2,6g`. Unset: the `band` of each radio in `/etc/config/wireless`, in order, with a second 5 GHz radio as `5g2`; `2g` if there is none |
| `OMADA_MAX_SSIDS` | `4` | Manual upper bound for SSIDs the platform adapter will accept on each radio. On OpenWrt, `iw list` can reduce this automatically when the radio does not support multiple AP interfaces. |
| `OMADA_CAP_WLAN` | auto on OpenWrt with `uci` | Enable WLAN/radio UCI reconciliation |
| `OMADA_CAP_WPA2_PSK` | auto on OpenWrt with `uci` | Accept WPA-Personal WLANs: WPA-PSK, WPA2-PSK and WPA/WPA2-PSK, with Auto (TKIP+AES) or AES |
| `OMADA_CAP_WPA3_PSK` | auto when `hostapd -vsae` succeeds | Accept WPA2-PSK/WPA3-SAE WLANs (`sae-mixed`) |
| `OMADA_CAP_OWE` | auto when `hostapd -vowe` succeeds and `/usr/share/ucode/wifi/ap.uc` has `owe-transition` (OpenWrt 25.12) | Report OWE support to the controller (`devCap.supportOwe`) and accept OWE (Enhanced Open) SSIDs. They are written as `encryption owe` with `owe_transition 1`: an open SSID plus a hidden OWE SSID named `<name>OWE`, so each one uses two of `OMADA_MAX_SSIDS` (one on 6 GHz, which gets OWE only). When off, OWE SSIDs are refused |
| `OMADA_CAP_WPA_ENTERPRISE` | auto when `hostapd -veap` succeeds (full `wpad`, not `wpad-basic`) and the running wpad is not an old build replaced on disk | Accept WPA-Enterprise SSIDs. When off, they are refused |
| `OMADA_CAP_WPA3_ENTERPRISE_192` | auto when WPA-Enterprise is on and `hostapd -vsuiteb192` succeeds | Accept WPA3-Enterprise 192-bit SSIDs (`wpa3-192`) |
| `OMADA_CAP_RADIUS_COA` | same as `OMADA_CAP_RADIUS` | Apply the RADIUS profile's CoA (Disconnect). Each SSID gets a hostapd listener on a local port from 3800 up, and the agent relays UDP 3799 to them. When off, an SSID whose profile has CoA on is refused |
| `OMADA_CAP_RADIUS_MAC_AUTH` | same as `OMADA_CAP_RADIUS` | Apply RADIUS MAC authentication on open and WPA-Personal SSIDs: OpenWrt then sets hostapd's `macaddr_acl 2`. Another MAC format than `aabbccddeeff`, or Empty Password, goes through the agent's own RADIUS server on loopback (UDP 18120 and up). When off, those SSIDs are refused |
| `OMADA_CAP_RADIUS_PROXY` | same as `OMADA_CAP_RADIUS` | Apply a RADIUS profile's RADIUS Proxy: the AP sends RADIUS to the controller's RADIUS Proxy Server with a TP-Link attribute naming the real server. When off, those SSIDs are refused |
| `OMADA_CAP_RADIUS` | same as `OMADA_CAP_WPA_ENTERPRISE` | Write the SSID's RADIUS authentication and accounting servers. When off, WPA-Enterprise SSIDs are refused |
| `OMADA_CAP_80211R` | auto when `hostapd -v11r` succeeds | Accept 802.11r fast roaming (FT-PSK and FT-SAE) |
| `OMADA_CAP_80211K` | auto on OpenWrt with `uci` and hostapd installed | Accept the SSID's Load Balance setting and write `ieee80211k` |
| `OMADA_CAP_80211V` | auto on OpenWrt with `uci` when the hostapd binary has WNM (`wnm_sleep_mode`; full `wpad` builds, not `wpad-basic`) | Also write `bss_transition` for Load Balance. Forcing it on with `wpad-basic` leaves the radio down |
| `OMADA_CAP_SSID_VLAN` | on with `uci` | Put an SSID with a VLAN on a bridge with `br-lan.<id>`, so its traffic leaves the LAN ports tagged |
| `OMADA_CAP_REBOOT` | on with OpenWrt | Reboot from the controller (device list Reboot, Reboot Schedule) |
| `OMADA_CAP_FACTORY_RESET` | on with OpenWrt | After Forget in the controller, reset to factory state as an EAP does: open `Omada_2.4GHz_...` and `Omada_5GHz_...` SSIDs, LAN on DHCP with fallback 192.168.0.254, no DHCP server, radios on defaults, controller settings removed, then a reboot. `deploy-openwrt.sh --factory-reset` uses it for a new AP. Off: Forget only clears the agent's adoption state |
| `OMADA_CAP_ACL` | on with `uci` and `nft` | EAP ACL rules, applied with an nftables netdev table on the SSID interfaces |
| `OMADA_CAP_MCAST_MGMT` | off | SSID Multicast/Broadcast Management: multicast-to-unicast limit, ARP-to-unicast (`proxy_arp`, which also turns on `ap_isolate`) and multicast filtering with an nftables netdev table. Needs `uci`, `nft` and Linux 5.16 or later (OpenWrt 24.10 and later). mDNS filtering, the exception group and ARP-to-unicast passed a phone test (2026-12-20). Off until IGMP and ND filtering are tested too |
| `OMADA_CAP_SSID_CONDITION` | off | Conditional SSID Broadcast Control. The agent reports `ssid` 2.22 and pauses an SSID while its uplink gateway or the internet is unreachable. Needs `uci` and `ping`. The controller then also counts Enhanced IoT Connectivity as supported. When off, the agent ignores the option and the SSID stays on. Off because most EAPs offer neither, and neither was compared with an EAP that does |
| `OMADA_CAP_URL_FILTER` | on with `uci`, `nft` and `dnsmasq` | EAP URL filtering. Client DNS queries on filtered SSIDs go to a dnsmasq instance on the AP that answers 0.0.0.0 for blocked domains. DNS over TLS from them is dropped. DNS over HTTPS is not filtered |
| `OMADA_CAP_PPSK` | on with `uci` | PPSK without RADIUS: one OpenWrt `wifi-station` per key |
| `OMADA_CAP_PPSK_V3` | on with PPSK, `nft` and Linux 5.16 or newer | PPSK v3: keys from PPSK profiles, with the profile's rate limit per client and key expiry |
| `OMADA_CAP_SSID_RATE_LIMITS` | on with `nft` and Linux 5.16 or newer | The SSID's Client Rate Limit (each client) and SSID Rate Limit (all its clients together) |
| `OMADA_CAP_DYNAMIC_VLAN` | on with `uci` and a hostapd with EAP | RADIUS VLAN Assignment on WPA-Enterprise SSIDs and SSIDs with RADIUS MAC authentication |
| `OMADA_CAP_VLAN_POOL` | on with `uci` and a hostapd with EAP | SSID VLAN pools: the agent runs a small RADIUS server on loopback (UDP 18120 and up) that names each client's VLAN. New clients cannot join such an SSID while the agent is stopped. Off: SSIDs with a pool are refused |
| `OMADA_CAP_MANAGEMENT_VLAN` | on with `uci` | Move the AP's LAN address to the controller's management VLAN, with a 3-minute rollback if the controller is unreachable afterwards (also after a reboot). `network.lan` must be on br-lan |
| `OMADA_CAP_PORTAL` | auto with OpenWrt + openNDS | Enable portal WLAN acceptance; explicit `false` disables portal acceptance |
| `OMADA_CAP_PORTAL_LOGOUT` | auto with OpenWrt + openNDS + uci | Guest Log Out: guests who open the controller's logout domain (default `portal.tplink.net/portal/logout`) are sent to the controller's Log Out page. Needs a guest network. Adds a DNS record, a firewall rule and redirect, and port 2080 to openNDS `users_to_router`. `false` turns it off |
| `OMADA_CAP_DHCP_TRACKING` | auto on OpenWrt with `ubus` | Include observed DHCP lease clients |
| `OMADA_CAP_OPTION82` | auto | Adds DHCP Option 82 to client DHCP requests on SSIDs that ask for it. On when the AP has `uci` and `nft`. Off: such SSIDs are refused |
| `OMADA_CAP_PROHIBIT_WIFI_SHARE` | auto | Prohibit Wi-Fi Sharing: sets the TTL of IPv4 packets sent to the SSID's clients to 1, as an EAP does, so a client cannot share the Wi-Fi as a hotspot. On when the AP has `uci`, `nft` and `ubus`. Off: such SSIDs are refused |
| `OMADA_CAP_LED` | path-based | Enable sysfs LED brightness/trigger writes |
| `OMADA_CAP_CLIENT_OPERATIONS` | auto on OpenWrt with `ubus` | Enable supported client control commands |
| `OMADA_CAP_CLIENT_RATE_LIMITS` | on when `nft -c` accepts the table | Per-client rate limits from the controller, in an nftables bridge table |
| `OMADA_CAP_IP_SETTINGS` | on with `uci` | Apply Device Config → IP Settings to the LAN interface, with a 3-minute rollback if the controller is unreachable afterwards (also after a reboot). In DHCP mode the fallback address is used after 30 s without a lease |
| `OMADA_CAP_IPV6` | on with `uci` and `odhcp6c` | Apply Device Config → IP Settings → IPv6: add the interface `omada_lan6` on the LAN bridge (DHCPv6 or static) and report its addresses in `ipv6List`. Off removes the interface. The IPv4 address is not touched |
| `OMADA_CAP_GUEST_NETWORK` | on with `uci` and `nft` | For a Guest Network SSID (no portal), name its interface `omguest<band><n>` and drop its clients' traffic to 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 and fc00::/7, except DNS and DHCP, as an EAP does. Off: only client-to-client isolation |
| `OMADA_CAP_SNMP` | `true` on OpenWrt when `snmpd` is installed | Apply Services → SNMP to `/etc/config/snmpd` |
| `OMADA_CAP_DISABLE_HARDWARE_RESET` | `true` on OpenWrt when `/etc/rc.button/reset` exists | Apply Config → General → Disable Hardware Reset: the reset button does nothing. Recovery mode at boot still works |
| `OMADA_CAP_ROAMING` | `true` on OpenWrt with full `wpad` (802.11v) or `usteer` | Apply site Non-Stick Roaming (needs 802.11v) and Band Steering (needs `usteer`, 802.11v and both bands). `false` leaves usteer alone |
| `OMADA_CAP_TIMEZONE` | `true` on OpenWrt with `uci` | Set OpenWrt's system time zone from the site time zone the controller sends at every connect |
| `OMADA_CAP_NETWORK_CHECK` | `true` on OpenWrt | Run Tools → Network Check (ping, traceroute, DNS lookup, ARP table) with BusyBox. `false` hides it in the controller |
| `OMADA_CAP_PACKET_CAPTURE` | `true` on OpenWrt with radios and `tcpdump` | Run Tools → Packet Capture on an SSID with `tcpdump`, and send the file when you click Download. `false` hides the AP from wireless capture |
| `OMADA_CAP_LLDP` | `true` on OpenWrt when `lldpd` and `lldpcli` are installed | Run LLDP with `lldpd` on the LAN bridge's wired ports when the controller turns it on, and report neighbours |
| `OMADA_CAP_WIFI_COUNTRY` | `true` on OpenWrt with Wi-Fi radios | Set the Wi-Fi country of every radio to the site country the controller sends |
| `OMADA_CAP_WLAN_OPTIMIZATION` | `true` on OpenWrt when `iw` lists the radios | Take part in WLAN Optimization: answer its channel scans with `iw` (off channel, clients stay connected). `false` makes the controller exclude the AP |
| `OMADA_CAP_RF_SCAN` | `true` on OpenWrt when `iw` lists the radios | Statistics → Channel Scanning: scan every channel with `iw` and report channel use and nearby networks |
| `OMADA_CAP_ROGUE_AP_SCAN` | `true` on OpenWrt when `iw` lists the radios | Answer the controller's Interference Detection scan with `iw dev <ap> scan ap-force` |

## OpenWrt startup bootstrap

When the platform is OpenWrt and `OMADA_OPENWRT_BOOTSTRAP=true`, the agent
runs a bootstrap before ECSP discovery. It is safe to repeat. Setup that a lab
would otherwise need by hand belongs here.

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_OPENWRT_BOOTSTRAP` | `true` | Enable startup self-healing for OpenWrt prerequisites |
| `OMADA_OPENWRT_BOOTSTRAP_LAN` | `true` | Ensure the LAN bridge can exist even with only Wi-Fi ports |
| `OMADA_OPENWRT_LAN_INTERFACE` | `lan` | UCI network interface used by Omada WLANs |
| `OMADA_OPENWRT_LAN_BRIDGE` | `br-lan` | UCI bridge device used by OpenWrt AP interfaces and openNDS |
| `OMADA_OPENWRT_LAN_IPADDR` | `192.168.1.1/24` | LAN address for a static LAN interface that has none, for example one the bootstrap just created. Never written to a DHCP LAN |
| `OMADA_OPENWRT_BOOTSTRAP_OPENNDS` | `true` | Enable and start openNDS when installed |
| `OMADA_OPENNDS_GATEWAY_PORT` | `2050` | openNDS local gateway port |
| `OMADA_OPENNDS_GATEWAY_NAME` | device name | openNDS gateway name. Empty uses `OMADA_DEVICE_NAME`. It shows in `ndsctl status`, not to portal clients (Observed: lab, 6.3.0.112) |
| `OMADA_OPENNDS_INTERFACE` | `OMADA_OPENWRT_LAN_BRIDGE` | Bridge openNDS guards. The agent refuses to start openNDS on the bridge that carries the default route or the route to the controller |
| `OMADA_PORTAL_NETWORK` | empty | UCI network that portal SSIDs join, for example `guest`; empty keeps them on `lan` |
| `OMADA_OPENWRT_BOOTSTRAP_GUEST` | `false` | Build a routed guest network for portal SSIDs at start (see "Captive portal on OpenWrt"). It changes the firewall, so it is off unless you or the setup wizard turn it on. Once the network exists, portal SSIDs and openNDS use `guest` and `br-guest` unless `OMADA_PORTAL_NETWORK` and `OMADA_OPENNDS_INTERFACE` say otherwise |
| `OMADA_OPENWRT_GUEST_IPADDR` | `10.77.0.1/24` | AP address and subnet of that guest network, /24 or shorter. Used only when the agent creates the network |
| `OMADA_SITE_NAME` | empty | Human-readable fallback for External Portal redirects when no site ID is available |
| `OMADA_OPENWRT_ENABLE_WAN_MANAGEMENT` | `false` | Lab-only opt-in to open SSH, LuCI HTTP, and LuCI HTTPS from the WAN zone |
| `OMADA_OPENWRT_WAN_ZONE` | `wan` | Firewall zone used by the WAN management opt-in rules |
| `OMADA_WIFI_COUNTRY` | empty | ISO 3166 two-letter code set as `wireless.radioX.country` on every radio at startup. The controller sends the site country only when you change it; after that the agent uses the saved site country instead of this one. Without a country OpenWrt uses the restrictive world domain and controller-selected channels can be refused. Empty keeps the current UCI value and logs a warning if a radio has none |

The LAN bootstrap sets `bridge_empty=1` on the bridge device. Wi-Fi-only
OpenWrt devices need it. Without it, `br-lan` does not exist until a radio
interface is attached, and hostapd and openNDS can't start cleanly.

## OpenWrt targets

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_HOSTAPD_UBUS_IFACE` | empty | Leave empty. Reconnect and portal logout then find the client on any SSID and band. If set to a hostapd ubus object suffix, for example `phy1-ap0`, only that interface is used |
| `OMADA_PORTAL_INTERFACE` | empty | Fallback nftables-only portal interface; unused when openNDS is installed |
| `OMADA_PORTAL_REDIRECT_PORT` | `8080` | Fallback nftables-only local HTTP redirect port; unused when openNDS is installed |

When a SET holds controller keys the agent doesn't support, it applies the
keys it does support and answers the SET with `SET_RESPONSE.errcode=1`, never
a fake success.

## Captive portal on OpenWrt

Use `openNDS` for the captive portal on OpenWrt. The built-in nftables
adapter stays only as a fallback for lab setups without openNDS.

On OpenWrt 25.12, which uses `apk`:

```bash
apk update
apk add opennds dnsmasq-full conntrack
```

On older releases, which use `opkg`:

```bash
opkg update
opkg install opennds dnsmasq-full conntrack
```

`scripts/deploy-openwrt.sh` runs these installs unless given `--no-packages`,
and also installs Python, `snmpd-ssl` (`snmpd` with opkg) and `lldpd`. It
leaves openNDS switched off (`enabled '0'`). The agent turns it on when the
controller configures a portal.

openNDS treats every device on the bridge it guards as a portal client,
including the upstream router. On an AP that is not the router (a "dumb AP",
uplink on `br-lan`), guarding `br-lan` cuts the AP off from its gateway and the
controller, so the agent refuses to do that. Portal SSIDs need a routed guest
network instead: its own bridge and subnet, DHCP on the AP, a firewall zone
that forwards to `lan`, and NAT for the guest subnet.

### Let the agent build the guest network

Set `OMADA_OPENWRT_BOOTSTRAP_GUEST=true` (the setup wizard does this). At
start, the agent then:

1. Creates bridge `br-guest` and network `guest` at `10.77.0.1/24`
   (`OMADA_OPENWRT_GUEST_IPADDR` changes it; use /24 or shorter).
2. Adds DHCP for `guest` (addresses .100 to .199).
3. Adds a firewall zone `guest`. It lets clients reach only DHCP, DNS and the
   openNDS port on the AP. It forwards to the zone that holds the `lan`
   network, with a NAT rule for the guest subnet. The `lan` zone is not
   changed.
4. Puts portal SSIDs on `guest` and runs openNDS on `br-guest`, as if
   `OMADA_PORTAL_NETWORK=guest` and `OMADA_OPENNDS_INTERFACE=br-guest` were
   set. Values you set yourself win.

If a network `guest` on `br-guest`, its DHCP section or a zone holding it
already exist, the agent uses them as they are and only adds what is missing.
It does not change their address, network list or policies.

It creates nothing, and logs why, when:

- the uplink is not known yet (no default route and no route to the
  controller). It tries again at the next start.
- `OMADA_OPENWRT_GUEST_IPADDR` is not an IPv4 address with a /24 or shorter
  prefix.
- the guest network would be the LAN or the uplink (for example
  `OMADA_OPENNDS_INTERFACE=br-lan`).
- the subnet overlaps an address already on the AP, or holds the
  controller's address.
- a network called `guest` already exists on another device, or a zone
  called `guest` exists without the `guest` network.
- no firewall zone holds the `lan` network.

Until the guest network exists, portal SSIDs stay where they would be
without this setting, and openNDS stays off on the uplink.

If a step fails, or the uplink or the route to the controller changes after
the change, the agent removes what it created.
The guest network stays in place when portal SSIDs are removed. An empty
bridge does nothing. Clients that pass the portal can reach the LAN and the
internet, the same as with the hand-made setup below.

### Build it by hand

Leave `OMADA_OPENWRT_BOOTSTRAP_GUEST` off, run these commands, then set
`OMADA_PORTAL_NETWORK=guest` and `OMADA_OPENNDS_INTERFACE=br-guest`.

```bash
uci set network.br_guest=device
uci set network.br_guest.type='bridge'
uci set network.br_guest.name='br-guest'
uci set network.br_guest.bridge_empty='1'
uci set network.guest=interface
uci set network.guest.proto='static'
uci set network.guest.device='br-guest'
uci set network.guest.ipaddr='10.77.0.1/24'
uci set dhcp.guest=dhcp
uci set dhcp.guest.interface='guest'
uci set dhcp.guest.start='100'
uci set dhcp.guest.limit='100'
uci set firewall.guest=zone
uci set firewall.guest.name='guest'
uci set firewall.guest.network='guest'
uci set firewall.guest.input='REJECT'
uci set firewall.guest.output='ACCEPT'
uci set firewall.guest.forward='REJECT'
uci set firewall.guest_lan=forwarding
uci set firewall.guest_lan.src='guest'
uci set firewall.guest_lan.dest='lan'
uci set firewall.guest_nat=nat
uci set firewall.guest_nat.src='lan'
uci set firewall.guest_nat.src_ip='10.77.0.0/24'
uci set firewall.guest_nat.target='MASQUERADE'
uci set firewall.guest_dhcp=rule
uci set firewall.guest_dhcp.src='guest'
uci set firewall.guest_dhcp.proto='udp'
uci set firewall.guest_dhcp.dest_port='67-68'
uci set firewall.guest_dhcp.target='ACCEPT'
uci set firewall.guest_dns=rule
uci set firewall.guest_dns.src='guest'
uci set firewall.guest_dns.proto='tcp udp'
uci set firewall.guest_dns.dest_port='53'
uci set firewall.guest_dns.target='ACCEPT'
uci set firewall.guest_nds=rule
uci set firewall.guest_nds.src='guest'
uci set firewall.guest_nds.proto='tcp'
uci set firewall.guest_nds.dest_port='2050'
uci set firewall.guest_nds.target='ACCEPT'
uci commit
/etc/init.d/network reload; /etc/init.d/dnsmasq reload; /etc/init.d/firewall reload
```

Minimal UCI example:

```bash
uci set opennds.@opennds[0].enabled='1'
uci set opennds.@opennds[0].gatewayinterface='br-guest'
uci set opennds.@opennds[0].gatewayport='2050'
uci set opennds.@opennds[0].gatewayfqdn='disable'
uci commit opennds
/etc/init.d/opennds restart
```

Use the guest bridge (`br-guest`) here. Never use the uplink bridge
(`br-lan`) on a dumb AP, because that cuts the AP off from its gateway.

With openNDS installed, the agent:

- reports portal client state from `ndsctl json`
- applies `portalFreePolicyConfig` URL rules as openNDS walled-garden FQDNs
- applies `portalFreePolicyConfig` IP rules as openNDS preauthenticated user
  rules
- writes `/usr/lib/opennds/theme_openomada_redirect.sh` and sets
  `login_option_enabled=3` when Omada provides a portal URL through
  `portalConfigList` or a `/portal/...` free-policy URL
- redirects EAP clients to an external portal server with the TP-Link
  External Portal query contract: `clientMac`, `clientIp`, `t`, `site`,
  `redirectUrl`, `apMac`, `ssidName` and `radioId`
- redirects clients to the controller's built-in portal (`/portal/entry`)
  with the names that page reads: `cid`, `ap`, `ssid`, `rid`, `t`, `u` and
  `clientIp` (Validated: Controller 6.3.0.111 answers 400 with the external
  names and serves the login page with these)
- lets clients reach the login page host before login (walled-garden FQDN,
  or a preauthenticated rule for an IP address)
- sets `allow_preemptive_authentication=0`, so clients use the classic HTTP
  redirect instead of stopping at the openNDS RFC8910 status page
- sets `gatewayfqdn=disable`, so the openNDS preauth redirect uses the gateway
  IP instead of the local-only `status.client` hostname. This keeps the portal
  working on clients that ignore DHCP DNS and use their own resolver.
- applies `clientConfig.unauth=false` and controller portal logins
  (`EVENT_PORTAL_AUTH`) with `ndsctl auth`. The session length is the
  login's `end - start`, so it follows the portal's Authentication Timeout.
  Without those fields, openNDS uses its own `sessiontimeout`.
- applies `clientConfig.unauth=true` with `ndsctl deauth`
- clears conntrack entries for the client IP after a deauth, when `conntrack`
  is installed
- does not install its own `inet openomada_portal` table

The generated ThemeSpec takes `clientMac`, `clientIp` and `originurl` from
openNDS FAS variables and uses `OMADA_DEVICE_MAC` for `apMac`. For the SSID and
radio it falls back to `iw dev <clientif> info`. It uses `OMADA_SITE_ID` as the
`site` parameter when there is one, and `OMADA_SITE_NAME` only as a fallback.
MAC addresses are in Omada portal form (`AA-BB-CC-DD-EE-FF`), timestamps are
in seconds, and query values use form encoding (`+` for spaces).

## DHCP/client tracking

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_DHCP_LEASE_FILE` | `/tmp/dhcp.leases` | dnsmasq lease file used to report real IP/hostname client data |
| `OMADA_CLIENT_SNOOP_INTERFACES` | `auto` | Bridges to listen on for client IPs and names (`auto` = every bridge, `off` disables, or a comma-separated list) |

A bridge-only AP has no leases of its own, so the agent also listens (receive
only) on its bridges. A kernel filter passes just DHCP, ARP, IPv6 neighbour
discovery and mDNS packets; from those it learns each client's IPv4 and IPv6
addresses and its DHCP host name. Names come from DHCP only: mDNS `.local`
names are often random, so the agent does not use them. Addresses age out
after an hour without traffic, names after a day. A client that was already
connected shows its name after its next DHCP renewal or reconnect.

If the lease file is missing, the agent skips the DHCP details. DHCP leases
and openNDS sessions only add details to a client. An inform reports a client
only when its MAC is in the latest hostapd association list, so disconnected
clients don't linger as active clients in Omada.

## LED control

| Variable | Default | Description |
| --- | --- | --- |
| `OMADA_LED_BRIGHTNESS_PATH` | found | sysfs brightness file for `led.enable` |
| `OMADA_LED_ON_VALUE` | the LED's `max_brightness` | Value written when Controller enables the LED (1 if it cannot be read) |
| `OMADA_LED_OFF_VALUE` | `0` | Value written when Controller disables the LED |
| `OMADA_LED_TRIGGER_PATH` | found | sysfs trigger file for `led.locate` |
| `OMADA_LED_LOCATE_TRIGGER` | `timer` | Trigger value while locate is active |
| `OMADA_LED_DEFAULT_TRIGGER` | `none` | Trigger value restored when locate stops |

Leave both paths unset on OpenWrt. The agent then uses the LED the image
marks as its running status light. It follows the device-tree alias
`led-running` (or `led-boot`) to a node such as `/leds/led-0`, and finds the
LED in `/sys/class/leds/` by the node's `label`, or by its color and function.
On a JioRouter AX6000 that is `red:status` (Observed). The agent logs
`Status LED: <name>` at start. Set the paths only to use another LED:

```sh
OMADA_LED_BRIGHTNESS_PATH=/sys/class/leds/green:status/brightness
OMADA_LED_TRIGGER_PATH=/sys/class/leds/green:status/trigger
```

If neither is set and the board names no status LED, LED control is off.

When Locate stops, the trigger is restored first and then the last On/Off
setting, because Linux turns an LED off when its trigger is set to `none`.

The agent parses `wifiControlLed` but rejects it, because it is about the
hardware button, not the LED brightness or Locate state.

## State file

The default state file is derived from the device MAC:

```text
.omada-agent-state-<mac without colons>.json   # e.g. ...-020000000001.json
```

Override it with `OMADA_STATE_FILE`. The file is Git-ignored by default.

On OpenWrt the agent keeps a few more files, each with its own override:

- `.omada-wireless-state-<mac>.json` (`OMADA_WIRELESS_STATE_FILE`): the MAC
  filter groups, WLAN schedules and their SSID links as last applied. The
  controller sends these changes one rule at a time, so the agent needs them
  after a restart.
- `.omada-client-blocks-<mac>.json` (`OMADA_CLIENT_BLOCK_STATE_FILE`): the
  clients blocked from the controller. hostapd forgets its block list on
  `wifi reload`, and each block ends after about 33 minutes. So the agent puts
  the list back on each SSID and band as soon as hostapd starts it (it watches
  `ubus listen ubus.object.add`). It also checks every 30 seconds in case it
  missed one, for example when a reload changes a running interface instead
  of restarting it. This also runs while the controller is away.
- `.omada-client-rates-<mac>.json` (`OMADA_CLIENT_RATE_STATE_FILE`): the
  per-client rate limits. The controller sends only the client that changed,
  and a reconnect sends none, so the agent loads the list again at start.
- `.omada-acl-<mac>.json` (`OMADA_ACL_STATE_FILE`): the EAP ACL rules and
  the address groups they use. A reconnect does not send them again and a
  reboot empties the table, so the agent loads them again at start.
- `.omada-url-filter-<mac>.json` (`OMADA_URL_FILTER_STATE_FILE`): the EAP URL filtering rules, so the filter works again after a restart before the controller is back.
- `.omada-ppsk-<mac>.json` (`OMADA_PPSK_STATE_FILE`): the PPSK v3
  profiles, with their keys (mode 0600). An SSID edit sends only the
  profile id, so the agent needs the saved keys.
- `.omada-ssid-rates-<mac>.json` (`OMADA_SSID_RATE_STATE_FILE`): the SSID
  rate limits. An SSID edit sends only that SSID's limits, so the agent
  keeps the others.
- `.omada-roaming-<mac>.json` (`OMADA_ROAMING_STATE_FILE`): whether site
  Non-Stick Roaming is on. A reconnect does not send it again, so the agent
  needs it after a restart.
- `.omada-wifi-country-<mac>.json` (`OMADA_WIFI_COUNTRY_STATE_FILE`): the
  site country the controller sent. The controller sends it only when it
  changes, so the agent needs it after a restart. Delete the file to go back
  to `OMADA_WIFI_COUNTRY`.

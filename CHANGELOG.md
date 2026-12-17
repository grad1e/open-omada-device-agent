# Changelog

All notable changes to this project are documented in this file.

## Unreleased

### Added

- The agent restarts openNDS when it has not answered for 2 minutes, so new
  guests can log in again. It does this at most every 10 minutes.
- Enhanced IoT Connectivity on an SSID is accepted instead of refused. It comes
  with `OMADA_CAP_SSID_CONDITION=true`, so it is off by default. The agent
  applies the options the controller turns off for it and changes nothing else.
- RADIUS MAC authentication takes all six MAC Address Formats, Empty Password, and VLAN Assignment from the RADIUS profile. Before, the agent refused an SSID with any of them.
- SSID VLAN pools (VLAN → Custom → By VLAN ID, for example `20,21-22`). Each client gets a VLAN from its MAC address, by the same rule as an EAP225. Works on open, WPA-Personal, PPSK and WPA-Enterprise SSIDs, and needs the full `wpad` package. New clients cannot join such an SSID while the agent is stopped. `OMADA_CAP_VLAN_POOL=false` turns it off.
- The controller now gets each client's VLAN: the SSID's VLAN, or the client's own from a PPSK key or RADIUS, and 0 without one, as an EAP sends it. Clients on their own VLAN also report their connected time again.
- The installer also installs `ethtool`. Prohibit Wi-Fi Sharing uses it to turn `rx-gro-list` off on the AP's wired ports while the option is on. In a lab test with it on, some QUIC packets still reached the client with their own TTL.
- Prohibit Wi-Fi Sharing (SSID → Advanced). IPv4 packets sent to the SSID's clients get TTL 1, as an EAP does, so a phone that shares the Wi-Fi as a hotspot cannot pass them on. IPv6 is not changed, as on the EAP. Before, the agent refused an SSID with the option on. `OMADA_CAP_PROHIBIT_WIFI_SHARE=false` turns it off.
- The installer now also installs `tcpdump`, so Tools → Packet Capture shows for the AP, as it does for an EAP. Before, a fresh install had no `tcpdump` and the controller offered only Network Check.
- New AP setup is shorter. The setup wizard (or `deploy-openwrt.sh --factory-reset`) installs the agent and puts the AP in factory state as a new EAP: open `Omada_` SSIDs, LAN on DHCP with fallback 192.168.0.254, no DHCP server. Plug it into your network and adopt it. The wizard no longer asks for an address.
- If the AP has no internet during the install, your computer downloads its packages and copies them over (OpenWrt 25.12 and later).
- Factory state (after Forget, or a new install) also puts the radios back to defaults (Auto channel, default width, full power) and turns off the LAN's DHCP server.
- Forget in the controller now resets the AP to factory state, as an EAP does: open `Omada_2.4GHz_...` and `Omada_5GHz_...` SSIDs, LAN on DHCP with the fallback 192.168.0.254, controller settings removed, then a reboot. The root password, SSH and the agent stay. `OMADA_CAP_FACTORY_RESET=false` turns it off.
- Disable Hardware Reset (Config → General). The agent reports component `gpiod`, and the controller then shows the option. When it is on, the reset button does nothing. The original handler is kept and put back when the option is turned off. `OMADA_CAP_DISABLE_HARDWARE_RESET=false` turns this off.
- Guest Log Out. A guest on the portal network who opens the controller's
  logout domain (default `http://portal.tplink.net/portal/logout`) is sent
  to the controller's Log Out page, as on an EAP. The agent answers the
  domain in DNS, redirects port 80 for it to a small listener, and lets
  guests reach that port in the firewall and openNDS.
  `OMADA_CAP_PORTAL_LOGOUT=false` turns it off.
- The agent reconnects to the controller with a session rebuild, as an
  EAP does, instead of a new negotiation. After a Force Provision the open
  device panel no longer shows Mode "802.11undefined". The agent saves
  the controller's INFORM schedule, so a rebuild after a restart keeps
  it. When the rebuild brings a config, the agent reports its result in
  the next INFORM, so the controller does not mark every feature as
  "Device response timed out". When the channel list changed (for
  example a new `OMADA_WIFI_COUNTRY`), or the region or model changed, the
  agent negotiates once instead, so the controller gets them. Turn it off with
  `OMADA_ECSP_REBUILD=false`.

- The site country from the controller sets the Wi-Fi country of every
  radio. The controller sends it when the site country changes, and the
  agent keeps it across restarts. Turn it off with `OMADA_CAP_WIFI_COUNTRY=false`.

- LLDP sends the AP's name from the controller as its system name, as an
  EAP does, instead of `OpenWrt`. The agent reports component `common`,
  so the controller sends the name in SET key `common`. The name comes
  base64-encoded, and the agent decodes it.
- A guest who already logged in to the portal, for example on an EAP, is
  not asked to log in again on the agent's AP. The agent asks the
  controller about each new guest at the portal (message type 64), as an
  EAP does, and lets it through when the controller says it logged in.
- INFORM `wSettings_*` now carry `region`, the same code the agent reports
  as `customizeRegion` (`OMADA_CUSTOMIZE_REGION`, 841 by default), as an EAP
  sends it.
- Tools → Packet Capture on an SSID: the agent runs `tcpdump` and sends the
  file when you click Download. Needs `tcpdump`; `OMADA_CAP_PACKET_CAPTURE=false`
  turns it off. Wired capture is not supported.
- INFORM `lanTraffic` carries `rxRP` and `txRP` (0), as an EAP225 sends them.
- INFORM `radioTraffic_*` `txRP` (retried frames) and the clients' dropped
  frames in `rxDP`, as running totals per radio. Both were always 0.
- INFORM `wSettings_*.txR`: each radio's top PHY rate at the width it runs
  on, as an EAP sends it (for example `866.7Mbps`).
- DHCP Option 82 on SSIDs, on by default (`OMADA_CAP_OPTION82=false` turns
  it off). The agent adds Option 82 to client DHCP requests with the chosen
  fields (ASCII). If the agent stops, DHCP works again without Option 82
  within 30 s. Tested with a phone.
- WLAN Optimization background scan. Optimize Now now sends one scan
  request, and the AP scans all channels of each radio at once and answers
  in one message, as recent EAPs do. Before, the controller scanned one
  channel at a time.
- RADIUS Proxy: with Proxy on in the RADIUS profile, the AP sends RADIUS
  to the controller's RADIUS Proxy Server, which forwards it. Works for
  WPA-Enterprise and RADIUS MAC authentication. Turn it off with
  `OMADA_CAP_RADIUS_PROXY=false`.
- RADIUS MAC authentication on open and WPA-Personal SSIDs. hostapd asks
  the RADIUS server about each client's MAC address. LDAP is refused. Turn
  it off with
  `OMADA_CAP_RADIUS_MAC_AUTH=false`.
- SSID rate limits: the SSID's Client Rate Limit (each client) and SSID
  Rate Limit (all its clients together). On by default with `nft` and Linux
  5.16 or newer. Turn it off with `OMADA_CAP_SSID_RATE_LIMITS=false`.
- EAP URL filtering, off by default. Turn it on with
  `OMADA_CAP_URL_FILTER=true`. Client DNS queries on a filtered SSID go to a
  dnsmasq instance on the AP that answers 0.0.0.0 for blocked domains. DNS
  over TLS is dropped on those SSIDs so phones fall back to plain DNS.
- Conditional SSID Broadcast Control, off by default. Turn it on with
  `OMADA_CAP_SSID_CONDITION=true`. The agent then pauses an SSID while its
  uplink gateway or the internet does not answer, and brings it back after
  the SSID's delays.
- SSID Multicast/Broadcast Management, off by default. Turn it on with
  `OMADA_CAP_MCAST_MGMT=true`. The agent then applies the SSID's
  Multicast-to-Unicast channel limit, ARP-to-Unicast and Multicast
  Filtering (IGMP, mDNS, ND, Others, with an exception MAC group). Not yet
  tested with a client.
- The agent now notices a controller that stopped answering. Every INFORM
  asks for a reply, as an EAP does, and after 6 unanswered INFORMs in a row
  (about 3 minutes) the agent reconnects. With no client connected, the
  INFORM now says so with empty client lists, as an EAP does.
- PPSK v3: PPSK profiles now apply their rate limit to each client of the
  SSID and their key expiry (Permanent, Valid Dates, Validity Length,
  Daily). Keys outside their time are removed, and that SSID's clients are
  disconnected so only valid keys join again. Turn it off with
  `OMADA_CAP_PPSK_V3=false`.
- Channel Scanning: the device's Statistics → Channel Scanning now scans
  every channel with `iw` and reports channel use and nearby networks to
  the controller. Turn it off with `OMADA_CAP_RF_SCAN=false`. Channels
  169 and 173 are left out, because the controller's chart cannot draw them.
- EAP ACL: Deny and Permit rules from Network Config → ACL → EAP ACL are
  applied on the AP with nftables, for SSID, network and IP group sources
  and network and IP group destinations. Turn it off with
  `OMADA_CAP_ACL=false`.
- Reboot from the controller: the device list's Reboot and a Reboot
  Schedule now reboot the AP. Before, the agent refused the request.
  Turn it off with `OMADA_CAP_REBOOT=false`.
- PPSK without RADIUS: an SSID can now have many Wi-Fi keys from a PPSK
  profile, each optionally tied to a client MAC or a VLAN. The agent writes
  one OpenWrt `wifi-station` per key. PPSK with RADIUS, WPA3, 802.11r, rate
  limits and expiry are not supported. Turn it off with
  `OMADA_CAP_PPSK=false`.
- Dynamic VLAN: with VLAN Assignment on in the RADIUS profile, a
  WPA-Enterprise SSID now puts each client on the VLAN its RADIUS server
  names, through the same VLAN bridges as SSID VLAN. Turn it off with
  `OMADA_CAP_DYNAMIC_VLAN=false`.
- A controller in another subnet can now find the AP through DHCP option
  138, as with an EAP. The agent also sends each discovery to the addresses
  in option 138. `deploy-openwrt.sh` asks the LAN's DHCP client for it and
  installs a hook. The first deploy restarts the LAN for a few seconds.
- A Guest Network SSID now keeps its clients off the LAN, as on an EAP:
  traffic to private addresses is dropped, except DNS and DHCP. Its
  clients are reported as guests. `OMADA_CAP_GUEST_NETWORK=false` turns
  it off.
- The controller's IPv6 setting for the AP (Dynamic, Static or off) is
  now applied on an interface of its own, `omada_lan6`, and the AP
  reports its IPv6 addresses. `OMADA_CAP_IPV6=false` turns it off.
- The AP now reports each client join to the controller, step by step
  (authentication, association, 4-way handshake), as an EAP does. The
  controller uses it for a client's association and authentication times.
- A join that fails with a wrong Wi-Fi password is now reported to the
  controller too, with the same code an EAP sends.
- The AP now reports, per radio, how many probe requests and authentication
  requests it heard and how many devices nearby are not connected, as an EAP
  does (`radioAccess`). The controller uses these in its anomaly analysis.
- The AP now reports the traffic of its wired uplink (bytes, packets,
  drops and errors), as an EAP does (`lanTraffic`). The uplink is the port
  the default gateway is seen on.
- The AP now reports broadcast and multicast packets on its uplink per
  kind (ARP, mDNS, DHCP and others), as an EAP does (`lanMCastStat`). This
  adds a counting-only nftables table on the uplink port.
- Each radio now reports frames received with a bad checksum (`badfcs`).
- The AP now reports the noise floor of each radio (`nf`), as an EAP does.
  The controller keeps it in its AP statistics.
- The AP now reports its CPU and radio temperatures, CPU use per core, and
  its Wi-Fi send and receive rates, as an EAP does.
- The controller now shows the config sync result of each section, as for
  an EAP: the SET reply lists every section, and a reply lost to a dropped
  connection is sent again after the AP reconnects (`cfgResults`).
- Each client now has a Wi-Fi mode (for example 11ac or 11ax) and an
  activity rate in the controller, as with an EAP.
- The AP now reports how clients answered its Non-Stick roam requests
  (accepted or rejected, and the AP they were sent to), as an EAP does
  (`roamRec`), on the controller's schedule for it (about every 150 s).
- Clients now get an association time score. The agent times each join from
  the first authentication request to the end of the WPA handshake, using
  hostapd's events, and sends it as `aTime` in ms. Before, the controller
  left the score unset. Clients that joined before the agent started have no
  time until they join again.
- The AP now takes part in WLAN Optimization. Before, the controller listed
  it as "not available for the device with this firmware". Optimize Now asks
  the AP to scan one channel at a time. The agent scans each channel with
  `iw` without leaving its own channel, so clients stay connected, and
  reports load, noise and nearby APs. The new channel, width and power plan
  is applied like any radio setting. Set `OMADA_CAP_WLAN_OPTIMIZATION=false`
  to keep the AP out.
- Non-Stick Roaming now lists up to 4 other APs with the same SSID as
  candidates in its roam request, strongest first. A phone ignored the
  request without them. The AP scans for them in the background when a
  client's signal turns weak, at most once every 10 minutes. In a lab test a
  phone accepted such a request and moved to the EAP.
- The agent now finds the controller like an EAP: it broadcasts its
  discovery on the LAN and adopts with the controller that answers. It saves
  that controller's address and reconnects to it after a restart. If that
  controller stops answering, the agent broadcasts again, so a controller
  whose address changed can find it. Every controller on the LAN lists a new
  AP as Pending.
- The deploy script (and so the setup wizard) now replaces `wpad-basic` with
  the full `wpad` and adds `usteer`, so the controller can turn on Non-Stick
  Roaming, Band Steering and WPA-Enterprise SSIDs, as on an EAP. Wi-Fi is down
  for a few seconds during the swap. If the swap fails, `wpad-basic` stays. Pass `--keep-wpad-basic` to skip it.
- The agent now saves the site Device Account that the controller sends at
  adoption and uses it to reconnect. You no longer have to put the site
  password in `.env` after adopting an AP. A new AP (no saved state) is
  always checked with `admin` / `admin`. The agent stores only the password's
  MD5 hash, which the controller sends, in a file only root can read.

### Fixed

- Guest Log Out works after a firewall, dnsmasq or openNDS reload that failed.
  Before, the agent took it as done the next time and Log Out stayed broken.
- With a management VLAN and no guest network, the check of a portal SSID looks
  at the network the SSID really joins.
- When the agent cannot tell if a Wi-Fi change was saved, it waits with the
  PPSK profiles until it can. Before, it could use profiles that were not saved
  or lose ones that were. It takes one profile change at a time, and no SSID
  that uses a profile until the change is settled.
- A PPSK key the controller replaces or deletes stops working at once, also
  when the SSID is not in the same change.
- Clients of a new SSID are not disconnected for an expired key of the SSID
  that was there before.
- A rollback of IP Settings or the Management VLAN that was cut off, for
  example by a reboot, is always finished. Before, the agent could keep a mix
  of the old and the new config when the controller answered.
- A slow `uci` can no longer save the new address after the rollback.
- A network reload that hangs after a rollback no longer blocks new IP
  settings from the controller. A Wi-Fi reload that is due stays due until it
  works.
- When saving an IP or VLAN change fails, the old config goes back at once,
  not when the rollback timer is up. A Wi-Fi change from the controller in that
  time is no longer lost. A failed save that left something staged is not kept.
- A custom Guest Log Out domain stays after an agent restart.
- The agent does not use a fallback address record that another user made.
- PPSK profiles also stay in step after a stop when no key is active or only
  the rate limits changed.
- When saving is stopped halfway or cannot be checked, the setting counts as
  failed, and the agent leaves no half-made change behind.
- A failed save that stored the network settings but not the Wi-Fi settings
  still runs the network reload, also after an agent restart. An IPv6 reload
  that is due no longer waits for the controller.
- PPSK profiles stay in step with the Wi-Fi settings when the agent is stopped
  in the middle of a change or the profile file cannot be written. New
  profiles are refused when the AP's SSIDs cannot be read to check them.
- A client whose PPSK key expired is tried again when hostapd does not drop it.
- Stopping an old DNS filter can no longer hit another program that got its
  process number.
- A message from the controller that ends after its time limit is not used.
- The agent does not use a directory in `/tmp` that another user made.
- A portal SSID is refused when its clients would join another bridge than
  openNDS works on, or when the rules that keep guests off the AP are for
  another bridge.
- An open portal SSID that works is no longer removed when a VLAN for it is
  refused.
- Guest Log Out writes nothing until the AP's uplink is known and the guest
  rules are loaded. It then tries again by itself.
- A guest whose login is already over by the controller's clock is not let in.
  Before, the guest got one minute.
- After an IP or VLAN change is rolled back, the agent takes the next change
  only when the rollback is really done. A change can no longer be reported as
  kept while it is being undone.
- A Wi-Fi, network or IPv6 reload that is still due is run after an agent
  restart. Before, the saved setting stayed off until the next change or
  reboot.
- Clients whose PPSK key expired are disconnected later when hostapd does not
  answer at first.
- PPSK profiles are saved and their rate limits used only after the setting
  they came with is checked. A key on a VLAN is refused for an existing portal
  SSID.
- The DNS filter of an earlier agent run keeps running until clients are no
  longer sent to it. Rules of features that are off are removed later when the
  first try fails.
- A SET the agent could not answer, because of a bad message header, is no
  longer applied. A controller that sends only other messages no longer holds
  up a new session for ever.
- A portal SSID on a VLAN that an older agent set up is now removed also when
  it has a password. Before, only open ones were, and guests of the others got
  online with no login page.
- The portal is refused when the rules that keep guests off the AP are not
  loaded, also when their file could not be saved or openNDS already runs.
- Guest Log Out checks for the uplink before it changes the firewall. On an
  uplink bridge it could take the AP's own web page away from the LAN.
- A guest login that is over by the controller's own clock no longer gets a
  full session.
- An IP Settings or management VLAN change made before an agent restart is
  still checked after it, and a second change waits until the first is kept or
  undone. Before, the second one could bring the bad address back.
- The old network config is kept until it is really put back, also when the
  first try fails or the live file is missing.
- An IP change is no longer kept when the netmask is wrong or OpenWrt does not
  say which settings are live.
- Copies of the network and Wi-Fi config made by an older version are made
  readable by root only when the agent starts.
- A guest who logged in earlier and reconnects gets the time that is left, not
  the full session length again.
- The agent asks the controller again about guests waiting at the portal when
  its session starts again. Before, a lost answer meant the guest had to log in
  again.
- Rules of a feature that is switched off (EAP ACL, URL filtering, rate limits,
  multicast filter, Guest Network, Prohibit Wi-Fi Sharing) are removed when the
  agent starts. Before, they stayed until the AP was rebooted.
- URL filtering keeps its DNS filter running until clients are no longer sent
  to it, so a failed change does not leave them without DNS.
- Disable Hardware Reset is applied also when it is the only setting sent.
- An IP Settings or management VLAN change is now rolled back even when the
  agent stops right after saving it. Before, the AP could stay cut off until it
  was rebooted.
- Such a change is kept only when the network reload worked and the AP really
  runs the new settings, not just when the controller still answers.
- A second, different IP or VLAN change sent while one is being checked now
  fails in the controller. Before, it was dropped and shown as applied.
- The saved copies of the network and Wi-Fi config are readable by root only.
- The guest Log Out page takes at most 4 connections per guest and 32 in all,
  and closes each one after 10 seconds. Before, one guest could open any number
  and slow the agent down.
- Guest Log Out no longer starts openNDS on the bridge that reaches the
  controller.
- openNDS is not started when the rules that keep guests off the AP did not
  load. The agent tries to load them again before each start, and loads them
  without the file when flash is full.
- EAP ACL rules, rate limits, the multicast filter and Prohibit Wi-Fi Sharing
  are loaded again after a failure: after 30 seconds, then less often, up to
  every 10 minutes. Before, one passing failure could leave them off until a
  setting or a Wi-Fi interface changed.
- A failed network reload now fails the change in the controller, for an SSID
  with a VLAN and for IPv6. The agent runs a failed network or Wi-Fi reload
  again about once a minute. This also covers WLAN schedules and expired PPSK
  keys, whose clients are disconnected once the reload works.
- PPSK profiles from a refused configuration are no longer kept.
- A malformed message from another device on the network no longer stops the
  agent while it looks for a controller or is being adopted. Before, after a
  few such messages the agent stayed off until the next reboot.
- A configuration with no usable sequence number or version is refused before
  anything changes on the AP. Before, it was applied first, and an empty
  version could remove SSIDs.
- A controller connection that sends one message very slowly is closed after
  2 minutes, so the agent reconnects instead of waiting.
- An SSID with a portal and a VLAN is now refused, and the controller shows the
  error. Before, its clients went on the VLAN and got online with no login
  page. This covers a fixed VLAN, a VLAN from RADIUS and a VLAN on a PPSK key.
  An open SSID that an older agent set up this way is removed.
- The AP keeps reporting to the controller when openNDS stops answering. Before, each report waited 2 minutes for it. The agent now waits at most 10 seconds.
- The guest Log Out page opens without a delay of about 7 seconds. Browsers try HTTPS first, and the AP dropped that try silently. It now refuses it at once, so the browser goes on to HTTP.
- An SSID with Conditional SSID Broadcast on no longer makes the agent refuse
  the whole config when `OMADA_CAP_SSID_CONDITION` is off (the default). The
  agent ignores the option, as an EAP without it does, and applies the rest.
- A MAC Deny List on an SSID with RADIUS MAC authentication no longer turns the RADIUS check off. Before, every client that was not on the list could join.
- An SSID with a fixed VLAN (or the management VLAN) no longer loses its network when the last client with the same VLAN from RADIUS or a PPSK key leaves. An SSID already set up changes with its next configuration; use Force Provision to do it now.
- EAP ACL, SSID Multicast Filtering, Prohibit Wi-Fi Sharing and DHCP Option 82 now also cover clients on their own VLAN (a PPSK key with a VLAN, or RADIUS VLAN Assignment). Before, these clients were not filtered.
- Non-Stick no longer starts asking a client again when it leaves and re-joins the same AP within 10 minutes. One phone at home refused every request and re-joined within seconds, so it was asked 46 times in a day. Real EAPs on the same site asked almost never.
- A controller that has just restarted can answer a reconnect with only `errCode` and `resetConfig`. The agent no longer logs this as a failed config. A non-zero `errCode` now counts as a refused rebuild, so the next reconnect does a full sync.
- `lanInfo` now goes in the first three INFORMs of a session, not only the first. The home controller still logged "Missing lan info for wired ap" for a few minutes after the Jios re-adopted.
- An AP on its fallback address (no DHCP answer) now still sends discovery, to the LAN's subnet broadcast. Before, every discovery failed with `Network unreachable`.
- Conditional SSID Broadcast with Uplink tracking now also keeps the SSID on while the controller is connected, even if the gateway does not answer pings, as an EAP does.
- Conditional SSID Broadcast with Internet tracking now keeps the SSID on while the controller is connected, even if the agent's pings fail, as an EAP does. It turns the SSID off only when both the controller and the internet are gone.
- INFORM `lanMCastStat` no longer counts STP, LLDP and other IEEE 802.1 link-local frames as `other_mcast`, as an EAP does not.
- A full sync (Force Provision or a reconnect) that changes nothing no longer rewrites the wireless config or reloads Wi-Fi.
- The controller no longer logs "Missing lan info for wired ap" for an AP after a session rebuild. The agent now sends `lanInfo` again every 10 minutes, not only in the first INFORM.
- Portal guests can no longer reach the AP's SSH or HTTPS. openNDS's default router list allowed them, and when openNDS stopped, guests could reach every service on the AP. The agent now keeps that list to DNS and DHCP, and loads a small nftables table that drops other guest traffic to the AP.
- Portal Unauthorize and guest Log Out keep the client on Wi-Fi until the
  controller's reconnect (operation 2), which follows about 1 s later. Before,
  the client was dropped at once, and a guest's Log Out page showed
  "Failed to fetch".
- The site country now reaches the agent. The agent reports component
  `common` 1.1 while `OMADA_CAP_WIFI_COUNTRY` is on. The controller sends the
  site country only at 1.1 or later, so before this the Wi-Fi country never
  followed the site. A change in reported components now also makes the next
  reconnect negotiate.
- The ECSP message counter keeps counting across reconnects, as an EAP
  does, instead of starting again at 1.
- A SET reply now lists the result of each SSID rate limit entry, as an
  EAP does. It left them out, so the controller could mark Rate Limit as
  not applied.

- The Radios panel no longer shows Mode "802.11undefined" and Channel Width
  "-" right after a Wi-Fi reload. The agent keeps the last mode and width.

- Device IP Settings saved in the controller now reach the AP. The agent
  lists the `lan` component, as an EAP does. Without it, Controller
  6.3.0.112 sent nothing when the page was saved.
- LLDP: the switch now sees the AP's own MAC as its chassis ID, and
  Bridge and WLAN AP as its capabilities, as with an EAP. Before, a Jio sent
  a random MAC and claimed to be a router.
- Portal clients are sent to the controller's own portal port. The
  controller sends it when the AP connects (`portalHttpPort`,
  `portalHttpsPort`). Before, the agent always used 8088 and 8843, so a
  controller on other ports (a Docker controller on 18088, for example)
  refused the portal page.
- After an AP moves to a new controller, a new portal SSID now sends
  clients to the new controller's portal page. Before, openNDS kept the
  redirect to the old controller, because the SET that adds a portal SSID
  carries no portal policy.
- An EAP ACL port group with a `portType` other than 0 (a range) is
  refused, as port masks already were.
- WLAN schedules and PPSK key expiry keep working while the controller is
  away, as an EAP's do. Before, the agent checked them only while
  connected.
- An SSID with Prohibit Wi-Fi Sharing on is refused, so the controller shows
  it as failed. Before, the agent ignored the option and reported success.
- INFORM `deviceInfo.cpuUti` and `memUti` are whole percent, as an EAP225
  sends them, not decimals.
- RADIUS CoA (Disconnect) works on SSIDs on more than one radio and is now
  on by default. hostapd crashed when two radios listened on port 3799, and
  one listener only finds its own clients. Each SSID now has its own local
  listener, and the agent passes requests from port 3799 to them. Turn it
  off with `OMADA_CAP_RADIUS_COA=false`.

- SSID multicast options are no longer reported on kernels older than
  5.16, where the multicast filter table cannot load.
- A failed client read, or one during a Wi-Fi reload, no longer sends
  empty client lists, which made every client drop off the controller for
  one INFORM. `portalAuthClients` is left out again when no client is
  logged in to the portal.
- Conditional SSID Broadcast: a SET that rebuilds a paused SSID no longer
  turns it back on for a few seconds. The link checks no longer hold the
  wireless lock, so a SET does not wait up to about 3 s for the pings.
- URL filtering: with the switch off, a failed table cleanup (for example
  no `nft`) no longer fails every full sync. With no upstream DNS server,
  client DNS is no longer redirected to an instance that cannot answer. It
  uses `OMADA_OPENWRT_LAN_BRIDGE` instead of always `br-lan`, waits for a
  stopped instance to free its port, and warns once per skipped SSID.
- A `macFilterAssoc` rule of type 1 (an SSID's multicast filter group) no
  longer fails the whole SET. The agent drops it, since it is not a client
  filter and the agent does not apply multicast filtering.
- `radioTraffic_*` now uses the radio's interface counters. Before, it was
  the sum over the clients connected now, so it dropped each time a client
  left.
- `deploy-openwrt.sh` on opkg: if installing `dnsmasq-full` fails after
  `dnsmasq` was removed, it now puts `dnsmasq` back. Before, the script
  stopped and left the AP with no local DNS or guest DHCP.
- A SET that fails only because of keys the agent does not support no
  longer marks the sections it did apply as failed. Those sections now get
  `errCode` 0, and only the unsupported keys get the error.
- A bad value in `.env`, such as a MAC or a number that does not parse, now
  stops the agent with `configuration error: ...` instead of a traceback.
- `docs/configuration.md` now lists `OMADA_ECSP_VERSION`,
  `OMADA_ECSP_VER_CAP`, `OMADA_LAB_ACK_CONTROL_PLANE_CONFIG` and
  `OMADA_PUBLIC_IP_LOOKUP_TIMEOUT`. A test now fails when the code reads a
  variable the docs leave out.
- INFORM `ssidStats` now always carries the SSID's `bssid`, read from the
  interface when netifd has none, as an EAP sends. Its client count also
  leaves out stations hostapd still lists after they left, so it matches
  the client list.
- Guest Network clients can no longer reach the AP or LAN hosts at their
  IPv6 link-local (`fe80::`) or IPv4 link-local (`169.254.0.0/16`)
  addresses. ICMPv6 still passes, so the guest's own IPv6 works. Not tested
  on the AP yet.
- A command that hangs on the AP no longer blocks the agent: each one now
  stops after 120 s. The hostapd calls made for every INFORM stop after
  5 s, so a `wifi reload` no longer delays INFORMs by 30 s per interface.
- A scoped IPv6 address (`fe80::1%zone`) from the controller is now refused
  in the IPv6 setting, RADIUS server hosts and the portal URL. Text after
  `%` passed the address check, so it could add a second `uci batch` line
  (for example one that rewrote `network.lan`). The IPv6 batch also quotes
  every value now.
- On a first adoption the agent no longer saves the controller's config
  version before any config is applied. If the session dropped before the
  first full sync applied, the controller could skip sending it again.
- The managed-state file and the saved device MAC are now flushed to
  flash before they replace the old file. A power cut right after a save
  could leave an empty state file, and the AP then had to be adopted again.
- A controller message with a field that is not a number (for example a
  `configVersion` or notify id) no longer stops the agent. The SET is
  answered as failed, and a GET or NOTIFY that cannot be answered is
  skipped.
- A change to only the portal settings (for example the external portal
  URL) is now applied. Before, the agent reported it as applied without
  changing openNDS.
- A config change that OpenWrt could not save (for example a read-only
  config file) was reported as applied. `uci batch` exits 0 when its commit
  fails, so the agent now checks for unsaved changes after every batch,
  reverts them and reports the change as failed.
- Changing `OMADA_PORTAL_NETWORK`, `OMADA_OPENNDS_INTERFACE` or
  `OMADA_OPENWRT_GUEST_IPADDR` after the agent built a guest network no
  longer rewrites that network's sections. The agent now refuses and logs
  why.
- Non-Stick Roaming requests now mark other APs as not preferred
  (`abridged`). Clients that accepted a request often moved to the same AP's
  other band instead of the listed AP, and Band Steering moved them back, so
  they switched bands every few minutes.
- Client names now come from DHCP only, as on OpenWrt. An Android phone
  announces a new random mDNS name (`Android_` and 8 characters) on each join
  and every few minutes. After an agent restart or a roam the controller
  showed these random names until the phone renewed its DHCP lease. Now the
  agent sends no name until it sees the DHCP name, and the controller keeps
  the name it has.
- A phone that roams to the AP no longer gets a generated name such as
  `JMDNS-<ip>` in the controller. The agent skips mDNS names built from the
  phone's IP address or MAC, and a DHCP name is no longer replaced by an
  mDNS name after five minutes. When the agent has no good name it sends
  none, and the controller keeps the name it has.
- A new AP no longer shows IP 0.0.0.0 in the controller's Pending list for up
  to a minute. When the agent cannot find its own address yet, for example
  right after boot, it now tries again after 5 s instead of 60 s.
- An adopted AP now takes the controller ID from a new controller that adopts
  it. Before, it kept the old controller's ID, for example after a new
  controller was installed on the same address. The new controller then
  closed every session and the AP stayed in "Configuring".
- An AP that is already stuck this way now fixes itself. When the controller
  closes a session right after the sync without answering, the agent reads
  the controller's ID from `/api/info` and reconnects with it. Before, its
  state files had to be fixed by hand.

- Client link rates (`rxR`, `txR`) are now sent in kbit/s. They were sent in
  hostapd's units of 10 bit/s, so the controller showed rates 100 times too
  high (a phone at 720.6 Mbps showed 72060 Mbps).
- Each client in the INFORM now carries `snr`, the signal minus the
  channel's noise floor. hostapd reports no SNR, so the controller's client
  health had no SNR score for clients on the agent AP.
- The agent no longer sends hostapd's connected time as `aTime`. The
  controller reads `aTime` as how long the association took, in ms.

- Each client in the INFORM now carries `time`, how long it has been
  connected, read from `iw dev <iface> station dump`. Without it the
  controller treats every agent client as just connected. This may be why a
  phone that roamed from the agent AP to an EAP stayed on the agent AP in the
  controller for about 5 minutes. In two lab runs the controller then moved
  the phone to the EAP within about 30 s, before the agent AP dropped it.
- A client that leaves an agent SSID without saying goodbye (for example
  when it roams to another AP) is now dropped after about 30 s of silence,
  not 5 minutes. hostapd first checks with a null frame, so a client still in
  range stays. The controller then moves the client to its new AP sooner. It
  reaches the AP with the next SSID apply.
- A client that accepts a Non-Stick roam request and then stops sending is
  now removed from the AP, after one or two 5 s reads. Before, the AP kept it
  for up to 5 minutes, reported it to the controller and asked it to roam
  again. A client that keeps sending is not removed. Not yet tested on
  hardware. A client that roams away by itself is still kept for up to
  5 minutes. The controller then keeps any client, also on a real EAP,
  for about 5 more minutes.
- The AP no longer reports a station that hostapd lists as not associated.
- The deploy script could fail to start the agent on an AP without
  `setsid`: its fallback `start-stop-daemon` call had no pid file, so BusyBox
  refused to start it while any shell ran.
- After a full config sync fails (for example an SSID the AP cannot run), the
  AP now asks the controller for a new full sync once you fix the cause in the
  controller. Before, the next small change told the controller the AP was up
  to date, and the missed settings only arrived after Force Provision. The
  retry is a short reconnect, at most once every 10 minutes.
- On a freshly installed AP, the controller now shows all 5 GHz channels the
  Wi-Fi country allows, such as 149-165 in India. Before, it showed only
  36-48 until the agent restarted. A fresh OpenWrt image has its radios off,
  so the new country did not take effect before the agent read the channels.
- The setup wizard no longer stops with "the AP doesn't answer" after a reset
  when your computer still has the AP's old SSH host key. It offers to remove
  the old key. If the AP is slow to come up at its new address, the wizard
  asks whether to keep waiting. It also offers to copy your SSH key to the AP,
  so later updates don't ask for the root password. It finds keys in `~/.ssh`
  and in your SSH agent. When you have more than one, it lists them and you
  pick which one to copy.
- A new AP now adopts on Controller 6.3.14.2 without `OMADA_CONTROLLER_ID`.
  That controller leaves the controller ID out of its adopt request, so the
  AP stayed in Adopting. The agent now reads the ID from the controller's
  `/api/info` page when the request has none.
- Changing the bands of an SSID that has no MAC filter now works. The
  controller sends MAC filter rules without a list ID for this. The agent
  refused the whole change, so the new bands only came at the next full sync.

- The IP Settings and Management VLAN rollback now survives a reboot. Before,
  an AP that rebooted inside the 3-minute window kept a bad address and
  stayed cut off. The copy of the old config is now kept on flash, and at
  start the agent gives the change a new 3-minute window, then rolls it back
  if the controller is still unreachable.

- The agent's debug text for a SET no longer includes Wi-Fi keys or RADIUS
  secrets.

- An SSID with a VLAN pool of more than one VLAN (for example `20,21-22`)
  is now refused, and the SET fails with a message naming the SSID. Before,
  the agent put the SSID on the first VLAN only and told the controller it
  worked. An SSID with one VLAN works as before.

- Block and Unblock no longer fail when `OMADA_CLIENT_BLOCK_INTERFACE` is
  set. The option added an nftables rule that never loaded on OpenWrt. It
  is removed: the hostapd ban already keeps a blocked client off every SSID
  and band. Remove the line from your `.env` if you set it.

- Client rate limits from the controller (Clients → Config → Rate Limit)
  now work. The old rules never loaded on OpenWrt, so the SET failed. The
  agent also kept only the last client: the controller sends only the
  client that changed, so setting a second client dropped the first one's
  limit. The agent now keeps every client's limit, saves them, and loads
  them again after a restart or reboot. Clients on a routed guest network
  are limited too. `OMADA_CLIENT_RATE_LIMIT_INTERFACE` is no longer used.

### Changed

- EAP URL filtering is on by default. Client DNS queries on an SSID with a rule are answered by the AP, and blocked domains do not open. Turn it off with `OMADA_CAP_URL_FILTER=false`.
- The INFORM sent right after a SET reply is now small, as on an EAP: only
  `deviceInfo` and the SET's `cfgResults`. The regular INFORMs keep their
  times, so the AP reads its clients and radios less often during a config push.
- Non-Stick Roaming logs each refused roam request with the
  client's own candidate APs, and names the candidates it sent.
- CONTRIBUTING.md says how `OMADA_CAP_*` switches work: with none set the
  agent acts as an EAP would, new features start off until Validated with a
  real client, and then turn on by default with the switch kept as an
  opt-out.
- URL filtering reads ubus and UCI only when a Wi-Fi interface changed or a
  DNS filter instance stopped, and every 30 s, instead of every 5 s.
- After the controller rejects the Device Account, the agent now waits
  longer before each retry: 3 s, then double, up to 60 s. Before, it
  retried every 3 s forever. A session that gets past the check resets it.
- Non-Stick Roaming now backs off from a client that ignores its roam
  requests: after 3 requests it waits 10 minutes, then longer, up to an
  hour. An accepted roam resets it.
- The agent now finds the AP's status LED itself, from the device tree, so
  LED On/Off and Locate work without `OMADA_LED_*_PATH`. The setup script
  no longer writes those lines.
- Every setting is now optional on OpenWrt. `OMADA_DEVICE_MODEL` defaults to
  `auto`, and `OMADA_RADIO_BANDS` defaults to the bands in
  `/etc/config/wireless`. Before, they were `EAP110` and `2g`. In
  `.env.example` every line is now commented out.
- The AP now sends its telemetry (INFORM) as often as the controller asks,
  as an EAP does: about every 30 seconds on controller 6.3, instead of every
  3 seconds. It also sends one right after each config change, with the
  change's results. Set `OMADA_INFORM_INTERVAL` to use your own interval.
- Each INFORM now carries only the keys that are due, as on an EAP. Radio,
  SSID and uplink statistics go about every 150 seconds, the uplink port
  once per connection, LLDP when it changes, and the device and its
  clients every time.
- `OMADA_CONTROLLER_HOST` is gone, and the setup wizard no longer asks for the
  controller's address. The controller must be on the same network (LAN) as
  the AP. A controller behind a router or in the cloud cannot find the AP yet.
  An AP that is already adopted keeps working: it reconnects to the
  controller saved in its state file. A leftover `OMADA_CONTROLLER_HOST` is
  ignored with a warning.
- The Management VLAN (the AP's Config → General → Management VLAN) is now
  applied by default, as on an EAP. The AP's LAN address moves to the VLAN,
  and SSIDs without a VLAN stay untagged. If the AP cannot reach the
  controller after 3 minutes, the old network and wireless config come
  back. `OMADA_MANAGEMENT_VLAN_INTERFACE` and `OMADA_MANAGEMENT_VLAN_DEVICE`
  are no longer used: `network.lan` must be on br-lan. Set
  `OMADA_CAP_MANAGEMENT_VLAN=false` to refuse it.

- SSID VLAN is on by default, as on an EAP. An SSID with a VLAN now joins
  bridge `br-ovlan<id>`, whose port `br-lan.<id>` tags its traffic on the
  LAN ports. Before, the SSID was put on `br-lan.<id>` directly, which
  Wi-Fi cannot join. VLAN bridges no SSID uses any more are removed. Set
  `OMADA_CAP_SSID_VLAN=false` to refuse SSIDs with a VLAN.

- Client rate limits are on by default when the kernel accepts an nftables
  bridge table (stock OpenWrt 25.12 does). Set
  `OMADA_CAP_CLIENT_RATE_LIMITS=false` to turn them off.

- Device Config → IP Settings is now applied by default, as on an EAP.
  After adoption the controller sets the AP's LAN address. Its default is
  DHCP, so an AP with a static address set on OpenWrt moves to DHCP on the
  next config sync. Set the address in the controller, or reserve one for
  the AP on your DHCP server. Set `OMADA_CAP_IP_SETTINGS=false` to keep the
  address set on OpenWrt. A wrong address still rolls back after 3 minutes.
  The first start after this update asks the controller for a full config
  sync, so the IP setting it already holds reaches the AP without a new Save.

### Added

- WPA-Enterprise SSIDs with RADIUS now work. The agent writes the RADIUS
  servers from the site's RADIUS profile, accounting, the NAS-ID, the group
  key rekey period, PMF and accounting interim updates. RADIUS CoA
  (Disconnect) is off unless you set `OMADA_CAP_RADIUS_COA=true`: in the lab
  it crashed hostapd. RadSec and RADIUS Proxy are refused. It needs the full `wpad` package; with
  `wpad-basic` these SSIDs are still refused. WPA2-Enterprise was tested
  with a phone (PEAP/MSCHAPv2) and RADIUS accounting. RADIUS MAC
  authentication is still refused. If the old wpad is still running after
  you install the full one, the agent refuses these SSIDs and logs that you
  should run `/etc/init.d/wpad restart`.

- At startup the agent logs a warning if the AP still runs its own DHCP
  server (or DHCPv6 or IPv6 RA) on the LAN. A fresh OpenWrt device does,
  and as an AP it would hand out addresses next to your router. The warning
  gives the commands to turn it off. The agent does not change the setting
  itself.

- Non-Stick Roaming from the site settings now works. The agent asks a client to roam
  with an 802.11v request when its signal stays below -72 dBm for about
  10 seconds. The client picks the AP, which can be a real EAP. It is never
  disconnected unless Force Disassociation is on, which the 6.3 web UI does
  not show. Clients without 802.11v are left alone. This needs the full
  `wpad` package, not usteer, and keeps working while the controller is away.
  If the AP already reported these settings before this update, save Site
  Settings > Wireless Features once so the setting reaches it.
- Band Steering from the site settings now works through `usteer`, when it
  is installed. It asks 2.4 GHz clients to move to 5 GHz with 802.11v requests.
  It needs the full `wpad` package and both bands. Balance works like Prefer
  5 GHz. usteer is stopped while Band Steering is off, including right after
  it is installed. If you already run usteer with your own settings, the
  agent takes it over and stops it until the controller turns Band Steering
  on.
- Ping-Pong Suppression and AI Roaming are logged, not applied. Set
  `OMADA_CAP_ROAMING=false` to turn off all site roaming settings.
- After its list of advertised features changes (for example when usteer is
  installed), the agent asks the controller for a full config sync once, so
  settings the controller held back reach the AP without a new Save. The
  first start after this update does this too; the lab sync restarted no
  radio.
- A Custom Probe Response Threshold, set under Management Frame Control in
  the site settings, now reaches the radio as `rssi_ignore_probe_request`. The
  AP then ignores probe requests weaker than it. Off and Auto remove it. The
  radio restarts briefly when it changes. The maximum probe response
  retransmission is still not applied: OpenWrt has no matching option.
- Airtime Fairness, under Management Frame Control in the site settings,
  now reaches the radio as `airtime_mode` 1. Off removes it. The
  radio restarts briefly when it changes.
- A Custom Beacon Interval, set under Management Frame Control in the site
  settings, now reaches the radio as `beacon_int`. Auto removes it. The
  radio restarts briefly when the value changes. RTS Threshold and
  fragmentation are still not applied: the lab AP's driver refuses RTS.
- The DTIM Period set under Management Frame Control in the site settings
  now reaches the AP as `dtim_period` on the managed SSIDs of each radio. Before, it was accepted and ignored. OpenWrt's own default is 2, and
  the controller's is 1, so managed SSIDs change to 1 at the next SET that
  carries the setting.
- Lock to AP now works. When a client is locked to other APs, the controller sends
  LOCK_TO_AP_BLOCK to this AP, and the agent bans the client on every SSID
  and band, the same way as Block. LOCK_TO_AP_UNBLOCK lifts it. Block and
  Lock to AP are kept apart, so unlocking a blocked client keeps it blocked.
  Before, both were refused as not implemented, although the agent already
  told the controller it could do them. A lock that ends while the AP is
  offline is dropped when the AP reconnects: the controller then sends a
  full sync, which lists every current lock. LOCK_ALLOW is now accepted and
  lifts any Lock to AP ban on this AP.
- The agent can build the routed guest network that portal SSIDs need on an
  AP that is not the router. Set `OMADA_OPENWRT_BOOTSTRAP_GUEST=true` (the
  setup wizard now does): at start it creates `br-guest`, network `guest`
  (`OMADA_OPENWRT_GUEST_IPADDR`, default `10.77.0.1/24`), DHCP and a firewall
  zone with NAT to the `lan` zone, and points portal SSIDs and openNDS at it.
  No more SSH steps for the portal. Off by default because it changes the
  firewall.
- OWE (Enhanced Open) SSIDs now work. When the AP's hostapd has OWE and OpenWrt has
  the `owe_transition` option (OpenWrt 25.12), a None SSID with OWE on is
  written as an open SSID plus a hidden OWE SSID named `<name>OWE`. Phones
  that support OWE join the encrypted one, others the open one. It uses two
  SSID slots, the name must be 29 bytes or less, and Hide SSID is refused.
  On 6 GHz it is OWE only. The agent reports `supportOwe` at adoption, since
  the controller sends OWE only to APs that do (as `securityMode` 9).
  `OMADA_CAP_OWE=false` turns it off, and OWE SSIDs are then refused as
  before. Clients on the open SSID are listed and counted too.
- There is now a setup wizard, `scripts/setup-openwrt.sh`. It asks a few questions,
  detects the access point (and the JIDU6101 settings), sets a root password
  if there is none, sets the AP's address, writes `.env.ap`, runs the deploy
  script, then walks through adoption and the Device Account password. It
  checks the agent log until the controller accepts the account, and asks
  again if it is rejected. `--device-account` runs only that last part. It
  doesn't ask for a device name, since Controller 6.3.0.111 and 6.3.0.112
  list the AP by its MAC address (Observed); rename it in the controller.
  The README's AI prompt now has the agent help you run it.
- `scripts/deploy-openwrt.sh` no longer prints procd's harmless
  "Command failed: ubus call service delete ... (Not found)" on a first
  install.
- The agent reports the `scheduler` component when it manages Wi-Fi, so
  the controller no longer lists WLAN Schedule as not supported on
  Configuration Result. PMF is still listed, most likely because the
  controller ties it to mDNS support, which the agent lacks. PMF settings
  are still applied.
- 802.11 Rate Control from the SSID editor: the minimum rate, management
  rate, "require clients" and low-rate beacons (1 Mbps on 2.4 GHz, 6 Mbps
  on 5 GHz) are applied as the radio's
  `supported_rates`, `basic_rate` and `beacon_rate`. OpenWrt sets rates per
  radio, so SSIDs on one radio that disagree leave it on its defaults.
- WLAN schedules (Profiles > Time Range on an SSID): the agent turns the
  SSID off, or keeps it on only, during the time range, in the site's local
  time. It checks once a minute while connected to the controller.
- MAC filtering from the SSID editor: the controller's MAC groups and
  allow/deny lists are applied as `macfilter` and `maclist` on each SSID.
  Group edits update every SSID that uses the group. OUI profiles are
  refused (hostapd matches exact MAC addresses only). The filter state is
  saved in `.omada-wireless-state-<mac>.json` (`OMADA_WIRELESS_STATE_FILE`)
  so it survives an agent restart.
- SSID "Load Balance" turns on 802.11k (`ieee80211k`), and 802.11v
  (`bss_transition`) when the AP's hostapd has it. `wpad-basic` has no
  802.11v, so only 802.11k is written there. Clients are not moved yet:
  that needs a steering daemon such as `usteer`. `OMADA_CAP_80211K` and
  `OMADA_CAP_80211V` override the detection.
- SSID security from the controller's "WPA Mode", PMF and 802.11r settings:
  WPA-PSK, WPA2-PSK and WPA/WPA2-PSK with Auto (TKIP+AES) or AES cipher,
  PMF Mandatory/Capable/Disable (`ieee80211w`), and 802.11r fast roaming
  (`ieee80211r` with the controller's mobility domain; WPA2 SSIDs derive
  the FT keys locally, WPA2/WPA3 SSIDs get FT key holders from the
  controller's key). WPA3 and 802.11r are now enabled when the AP's
  hostapd supports them (`hostapd -vsae`, `-v11r`); `OMADA_CAP_WPA3_PSK=false`
  or `OMADA_CAP_80211R=false` turns them off. Unknown version, cipher
  (including TKIP only) or PMF codes are refused. Each SET logs the SSID
  security settings (no keys).
- `docs/protocol-status.md` has a "Parked work" section. It lists the known
  gaps that are on hold on purpose, why, and what would unblock them, and the
  tests that still need a real EAP or switch.
- `OMADA_DEVICE_MODEL=auto` picks the Omada AP model closest to the AP's
  radios (bands, spatial streams, widest channel, Wi-Fi generation, transmit
  power) from a table generated from the controller's model templates. With a
  fixed model the closest one is logged as a hint. The table holds only those
  facts; `scripts/export-omada-models.sh` and `scripts/gen_omada_models.py`
  regenerate it, and NOTICE and AGENTS.md rule 1 describe what it may hold.
- The README has a step-by-step guide, "Install on an OpenWrt access point",
  that goes from a freshly reset OpenWrt device to an adopted AP.
- `scripts/deploy-openwrt.sh --env FILE` copies a local settings file to the AP
  as `.env`. The script now installs `python3`, `python3-dotenv` and
  `python3-psutil`, writes the `/usr/bin/open-omada-agent` launcher, and
  installs and enables the boot service when it is missing, so a fresh
  OpenWrt device needs no manual setup.
- Device Config → IP Settings (opt-in with `OMADA_CAP_IP_SETTINGS=true`):
  DHCP or a static address, netmask, gateway and DNS from SET key
  `lanSetting` are written to the OpenWrt LAN interface. The change runs after
  the SET is answered. A detached watchdog restores the previous
  `/etc/config/network` after 3 minutes unless the agent reaches the
  controller from the new address. The agent reconnects from the new address,
  and does not retry a change that was rolled back until the next reboot. The
  current address is reported to the controller at adoption. In DHCP mode
  the controller's fallback address is added after 30 seconds without a
  DHCP lease, with a default route through the fallback gateway when there is
  none, and removed when a lease arrives.
- Site Network Config → SSH is documented as not applied by design: the agent
  leaves dropbear alone.
- Site time zone: the agent sets OpenWrt's system time zone from the site
  time zone the controller sends at every connect and when the site's time
  settings are saved, as a UTC offset with the site's daylight-saving rules
  (for example `<+0530>-5:30`, or `<+00>0<+01>-1,M3.5.0/1,M10.5.0` for London).
  `OMADA_CAP_TIMEZONE=false` turns it off.
- Device Config → Services → LLDP: when `lldpd` is installed the agent
  advertises LLDP support, runs LLDP (only LLDP, not CDP/FDP/SONMP/EDP) on the
  LAN bridge's wired ports while the controller has it on (without the
  package's placeholder LLDP-MED location), stops lldpd when it is off,
  and reports the LLDP neighbours it hears in the inform.
  `scripts/deploy-openwrt.sh` installs `lldpd` and leaves it stopped until
  LLDP is enabled. `OMADA_CAP_LLDP=false` turns it off.
- Device Config → Services → SNMP and the site SNMP settings: the agent
  advertises the `snmp` component when net-snmp's `snmpd` is installed and
  writes `/etc/config/snmpd` from SET key `snmp`: Location, Contact, the
  read-only v1/v2c community, and a read-only SNMPv3 user (MD5/SHA auth,
  DES/AES privacy; the agent also lists component `service` 1.1 so the
  controller sends the v3 security level and modes). snmpd runs only while
  v1/v2c or v3 is on. `OMADA_CAP_SNMP=false` turns it off.
- `scripts/deploy-openwrt.sh` installs the OpenWrt packages the agent uses
  (`snmpd`, `opennds`, `dnsmasq-full`, `conntrack`) with `apk` or `opkg`,
  swapping `dnsmasq` for `dnsmasq-full` safely and leaving snmpd stopped until
  SNMP is enabled. `--no-packages` skips this.
- Tools → Network Check: Ping, Traceroute, DNS Lookup and ARP Table. The agent
  advertises the `ping`/`traceroute`/`dnslookup`/`arptable` components, runs
  BusyBox `ping`/`traceroute`/`nslookup` (or reads `/proc/net/arp`) in the
  background, and streams the output line by line as TROUBLESHOOTING notifies
  (plain `NOTIFY_REQUEST`, base64 `msg`). `OMADA_CAP_NETWORK_CHECK=false`
  turns it off.
- Client IP addresses and names on a bridge-only AP: the agent listens
  (receive only) on its bridges and learns each Wi-Fi client's IPv4, IPv6 and
  host name from DHCP requests, ARP, IPv6 neighbour discovery and mDNS. A
  kernel BPF filter passes only those packets. Learned details only enrich
  clients hostapd reports as associated. `OMADA_CLIENT_SNOOP_INTERFACES`
  (default `auto`, every bridge) picks the bridges or turns it `off`.
- Interference Detection scan: the controller's "Scan" button (SET key
  `rogueApScan`) runs `iw dev <ap> scan ap-force` on each band in the
  background, and the next inform reports the neighbour APs in `rogueApList`
  (BSSID, SSID, channel, security, beacon interval, signal, Wi-Fi mode). The
  agent advertises the `rogueAp`/`rogueApInform` components when `iw` can
  scan; `OMADA_CAP_ROGUE_AP_SCAN=false` turns it off. `rogueApGlobal` and
  `rogueApSetting` are accepted without local changes.
- Wireless Mode per radio: `wirelessBasic_*.wirelessMode` picks the htmode
  family (b/g → `NOHT`, b/g/n and a/n → `HT`, a/n/ac → `VHT`, b/g/n/ax and
  a/n/ac/ax → `HE`), capped at what the radio supports; 802.11n modes stop at
  40 MHz. Auto (sent as no `wirelessMode`) uses the radio's newest standard
  again. Each radio SET is logged with its mode, width, channel and Tx power.
- Wireless → Advanced per radio: Maximum Associated Clients (`loadBalance_*`)
  sets UCI `maxassoc`, RSSI Threshold (`rssi_*`) sets `rssi_reject_assoc_rssi`,
  and U-APSD (`qosConfig_*`) sets `uapsd` on the agent's SSIDs (kept on the
  radio as `openomada_uapsd` so rebuilt SSIDs keep it). Turning a limit off
  removes the option. The agent advertises `lb`, `rssiFilter`, `qos` and
  `wlanAdv` with WLAN support. OFDMA (`wirelessAdv_*`) is accepted but not
  applied: OpenWrt has no switch for it.
- `OMADA_PORTAL_NETWORK` puts portal SSIDs on their own UCI network and
  `OMADA_OPENNDS_INTERFACE` points openNDS at its bridge, so the captive portal
  works on an AP that is not the router.
- Adoption sends `devCap` with antenna count (`mimo2G`/`mimo5G`), supported
  wireless modes and OFDMA bands, using the bitmask values of real EAPs of the
  same Wi-Fi generation.
- DFS channels and 160 MHz widths are advertised to the controller when
  `iw reg get` reports a DFS region (FCC, ETSI or JP). Under `DFS-UNSET`
  (for example country IN in wireless-regdb) they stay hidden, because
  hostapd cannot run radar detection and would disable the radio.
- A procd service (`scripts/openwrt/open-omada-agent.init`) starts the agent
  at boot and restarts it after a crash. Output goes to the system
  log (`logread -e open_omada`, tagged `open-omada-agent`), not a file in
  `/tmp` (RAM on OpenWrt). `scripts/deploy-openwrt.sh` restarts that service
  when it is enabled.
- `--workdir DIR` changes to DIR before the agent loads `.env` and its managed
  state file; the procd service uses it to start the agent directly.
- The agent reads the radio, SSID, VLAN, portal policy, LED and Wi-Fi
  control LED keys of an AP `SET_REQUEST`.
- Supported radio, SSID and PSK settings, and opt-in SSID VLANs, are written
  to OpenWrt UCI.
- The agent detects what the platform can do, so it does not report
  unsupported AP features as applied.
- Clients from the DHCP lease file are reported in the inform.
- Captive portal sessions, nftables portal rules, and minimal RADIUS PAP
  authentication helpers.
- The inform carries OpenWrt wireless telemetry in the `wSettings_*` and
  `ssidStats_*` keys.
- The agent handles `FORGET_REQUEST` and `FORGET_REQUEST_NO_RESET`.
- `led.enable` can switch the LED through an optional sysfs brightness
  adapter.
- Block and Unblock from the controller now work like on an EAP, with no
  setting needed. A blocked client cannot join any SSID on any band until it
  is unblocked. The agent bans the MAC in hostapd on every interface
  (`ubus` `del_client` with `ban_time`). It saves the list to
  `.omada-client-blocks-<mac>.json` and puts it back on each interface as
  soon as hostapd starts it (Validated: lab, `wifi down`/`wifi up` and an
  SSID edit), with a check every 30 seconds as a fallback. So it survives
  an agent restart and a `wifi reload`. Before, Block needed
  `OMADA_CLIENT_BLOCK_INTERFACE`, and a blocked client could still join and
  only lost traffic. That setting still adds the nftables rule if you set it.

### Changed

- Removed the top-level re-export modules (`openwrt`, `ecsp`, `domain`,
  `ap_config`, `telemetry` and others). Import each name from the module
  that defines it. `docs/architecture.md` lists where each one moved. No
  behavior change.
- `scripts/deploy-openwrt.sh` needs `--host`; the default install path is
  `/root/open-omada-device-agent`. It checks host keys against your
  `known_hosts` (saving a new AP's key) instead of a throwaway file that
  skipped the check, and reuses one SSH connection, so a password is asked
  for once.
- The device MAC now defaults to the LAN bridge MAC (`br-lan`, or
  `OMADA_OPENWRT_LAN_BRIDGE`) instead of `02:00:00:00:00:01`. A controller
  "Use Fixed IP Address" reservation then matches the AP's DHCP requests, and
  two unconfigured APs no longer share one MAC. The first MAC is saved to
  `.omada-device-mac`, so an AP whose hardware picks a random MAC at every
  boot keeps one identity; the agent warns that such an AP needs a fixed
  `macaddr` for DHCP reservations. An AP that ran without `OMADA_DEVICE_MAC`
  shows up as a new device after the upgrade; set
  `OMADA_DEVICE_MAC=02:00:00:00:00:01` to keep the old identity.
- `OMADA_DEVICE_IP` defaults to `local`: the agent advertises the address it
  uses to reach the controller (a UDP route lookup that sends no packet,
  IPv4 or IPv6), re-checked every 60 s. Previously `0.0.0.0` was shown
  unless the address was set by hand. Fixed addresses and `auto` (public lookup) still work.
- Unsupported AP `SET_REQUEST` keys now return a local config error instead of
  being silently acknowledged.

### Fixed

- An incremental SSID change is now refused when `uci show wireless` fails.
  Before, the agent counted 0 used slots and could write an SSID onto a full
  radio. An SSID that is left out because an earlier one did not fit is now
  reported as left out, not as "does not fit". The "applied N" log line no
  longer appears for an incremental SET that is refused.
- A small SET that arrives before the agent knows the config version no
  longer ends the agent. This can happen after an adoption whose first full
  sync failed, for example when a site has more SSIDs than fit. The agent now
  answers the SET as failed with `configVersion` 0, so the controller sends a
  full sync.
- An SSID that does not fit the per-radio SSID limit now fails the SET. The
  controller lets you add more SSIDs than the AP can hold (an OWE SSID takes
  two slots). Before, the agent left the extra SSID out with a warning and
  answered success, so the controller listed an SSID the AP did not
  broadcast. Now the SET gets a failed response that names the SSID, the
  band, the limit and the slots used. An incremental add or edit that does
  not fit changes nothing on the AP. The count includes the SSIDs the SET
  does not carry. A full sync with too many SSIDs still applies everything
  that fits (radios, the other SSIDs and the rest of the settings) and then
  fails the SET, so one extra SSID in the controller no longer stops every
  full sync. A refused portal SSID no longer sets up openNDS.
- A controller message that arrives in pieces is now read whole. The managed
  session reads with a 0.5 second timeout, and a timeout in the middle of a
  frame threw away the bytes already read, so the next read took message
  bytes for a length and the agent exited. This needs a large message (a full
  sync) on a slow link. The agent now waits for the rest of the frame, for up
  to 30 seconds, and a frame it cannot decode ends the session with a
  reconnect, not the agent.
- A SET_REQUEST or portal auth event that the agent cannot handle no longer
  stops the agent. A value of the wrong JSON type (a list where a number is
  expected) or an unexpected fault while applying raised an error that only
  the top level caught, so the agent exited and met the same SET again after
  the restart. The SET is now answered as failed and the session stays up. A
  fault while building an inform skips that one inform.
- A line in the DHCP lease file that is not an IPv4 lease no longer stops the
  agent. dnsmasq also writes a `duid` line and DHCPv6 leases there, and the
  agent read them on every inform and exited on the first one it could not
  parse. Such lines are now skipped, and a lease file that cannot be read
  counts as empty.
- The agent no longer exits when a UDP datagram on the discovery port has the
  wrong JSON types (for example a `type` that is not a number), or when the
  controller sends PRE_ADOPT_REQUEST but the TCP connection or TLS handshake
  to it then fails. Any host could send such a datagram. Both are now logged
  and discovery carries on. An `adoptPort` outside 1-65535 is ignored.
- On a host without OpenWrt tools (`OMADA_PLATFORM=generic`, for example a
  test agent on a laptop), the agent no longer drops its controller session
  every few seconds. A missing tool such as `uci` or `ubus` raised an error
  that the session took for a lost connection, so it reconnected after every
  SET. Now the command just fails, and the SET reports why.
- Unauthorize in the controller's portal client list now logs the client out
  of openNDS. Before, the agent only dropped it off Wi-Fi, and it came straight
  back still logged in.
- 802.11 Rate Control read rate bits 3–5 in the wrong order (11, 6, 9 Mbps
  instead of 6, 9, 11 Mbps). "Disable CCK Rates" left 11 Mbps on and dropped
  9 Mbps, and the default 5 GHz management rate (6 Mbps) was refused as
  11 Mbps. The bits now follow the controller's speed order. A radio set
  by an older agent keeps its old rates until the next config change, so
  run Devices > AP > Force Provision once after upgrading.
- "Send Beacons at 6 Mbps" on 5 GHz now sets `beacon_rate` to 6 Mbps. Before,
  it was ignored.
- After the incremental SSID fix, adding, editing or deleting one WLAN set
  802.11 Rate Control from that SSID alone. Deleting one SSID could remove
  rates another SSID on the radio still wanted. Each agent SSID now stores
  its Rate Control in UCI (`openomada_rate_ctl`), and an incremental SET
  works out the radio's rates from all of them. An SSID built by an older
  agent version has no stored value, so its radio keeps its rates until the
  next full sync (Force Provision sends one).
- An incremental add could go over the per-radio SSID limit, since only
  the SSIDs in the SET were counted. The agent now counts the other agent
  SSIDs too and leaves out an SSID that does not fit, with a warning. An
  edit to an existing SSID that no longer fits (for example turning on OWE,
  which takes two slots) keeps the SSID as it was instead of deleting it.

- Adding a WLAN to the AP's WLAN group removed every other SSID from the AP.
  An incremental SET (`configVersionInc`) carries only the SSIDs that
  changed, each with an `operation` (1 add, 2 delete, 3 edit), but the agent
  read each `ssid_*` list as the band's full SSID set (Observed: lab,
  Controller 6.3.0.112). The agent now removes SSIDs that a SET leaves out
  only on a full sync (`configVersion`). On an incremental SET it removes
  only SSIDs sent with `operation` 2. To get back SSIDs an older version
  removed, use Force Provision on the AP in the controller: a reconnect does
  not bring them back. The agent also logs each SSID item's index, name,
  `operation` and field names (never the values).

- Reconnect and portal logout for a wireless client now work on any SSID and
  band. The agent finds the hostapd interface that has the client
  (`ubus list hostapd.*`, then `get_clients`). Before, they needed
  `OMADA_HOSTAPD_UBUS_IFACE` and then worked only for clients on that one
  interface. A client that has already left is treated as done. The setting
  still works as an override.
  The agent now also reports the `clientAct` component, without which the
  controller sent no client actions at all.
  The controller then also sends Block, Unblock and Lock to AP. Lock to AP
  fails as not implemented.
- Reconnect no longer sends `ban_time` 0 to hostapd. hostapd treats it as
  "lift the ban", so Reconnect could have unblocked a blocked client.
- `OMADA_MAX_SSIDS` now counts SSIDs per radio, as it is reported to the
  controller (`supportSsidNum`) and as `iw` limits them. It used to count
  all bands together, so 2 SSIDs on each of two bands already filled the
  default of 4.
- A Wi-Fi key OpenWrt would reject (not 8 to 63 bytes, a 64-character key
  that is not hex, or one with a line break or NUL character) was written
  anyway, so the SSID failed to start. The SET is now refused with an error
  that names the problem but not the key.
- An SSID switched off for one AP (Devices > AP > Config > Wireless >
  WLANs > Enable) stayed on: the controller marks it with `operation` 2,
  which the agent ignored, and a full sync then leaves the band out. The
  agent now removes that SSID, and builds it again when it is switched
  back on.
- An SSID set to WPA-Enterprise, PPSK or OWE, or a WPA-Personal SSID sent
  with no key at all, was created as an open network: the agent chose
  encryption only by whether a key was present. The SSID's Security mode
  now decides. None stays open (even with a leftover key), WPA-Personal
  needs a non-empty key, and the other modes are refused with an error
  instead of being opened. As with other refused settings, the whole SET
  is then not applied until the SSID is changed in the controller.
- An SSID an earlier agent version had already created as an open network
  for one of those modes stayed open, since a refused SET writes nothing.
  The agent now removes such an SSID when it refuses it (even one switched
  off, which the WLAN schedule could turn back on); it comes back once the
  controller sends a Security mode the agent can apply.
- On boards with two 5 GHz radios, startup checked the second radio's Auto
  channel list against the first radio's channels, so a high-band radio's
  list could be replaced with low-band channels it cannot use. Each 5 GHz
  radio is now checked against its own phy (the second `5g` radio by name
  is 5 GHz-2, as for its settings); without a second 5 GHz phy in
  `iw list` it is left alone. Inferred: unit tests only, no tri-band board
  tested.
- The nftables portal fallback (without openNDS) and client rate limits
  deleted their table before loading the new one, so clients were briefly
  unfiltered and a failed load left no rules. Both now swap the table in
  one `nft -f -` transaction.
- Radio settings, SSIDs and telemetry used the radio number (radio0 =
  2.4 GHz), so on boards whose radio0 is 5 GHz the 2.4 GHz settings went to
  the 5 GHz radio. Radios are now matched by their UCI `band` (`ubus`
  `config.band` for telemetry); a second 5 GHz radio is 5 GHz-2. Once any
  radio has a band, telemetry leaves out a radio without one instead of
  guessing from its name, matching the settings side.
- A backslash in an SSID name, Wi-Fi key, 802.11r key, SNMP community or
  other UCI value was stored doubled (`pa\ss` became `pa\\ss`): libuci
  reads single-quoted values literally, so only `'` is escaped now.
- WPA/WPA2-PSK SSIDs (`pskVer` 3) were written as WPA2/WPA3 (`sae-mixed`)
  and refused without the WPA3 capability, and WPA2-PSK/WPA3-SAE
  (`pskVer` 4) was written as plain WPA2. Both now map correctly.
- The raw controller data inside SSID objects (which holds the Wi-Fi key)
  no longer appears in their `repr`.
- A portal SSID is refused before anything is written when openNDS would run
  on the AP's uplink. The SSID used to be written first and the SET refused
  afterwards, leaving the SSID broadcasting with no portal in front of it.
  An unset openNDS `gatewayinterface` now counts as `br-lan`, openNDS's
  default, instead of skipping the uplink check.
- A SET with an unsupported key no longer drops the supported changes in the
  same SET. Example: removing a MAC filter also sends `macFilterAssoc`, so
  the SSID change in that SET (such as turning client isolation off) was
  skipped until the next full sync. The agent now applies the supported
  keys and still reports the SET as failed, naming the unsupported keys.
- A full config sync no longer fails on an AP without a portal SSID. Every
  full sync carries `portalFreePolicyConfig`; when openNDS's gateway is the
  AP's uplink, the agent now skips openNDS (and logs why) instead of
  reporting the whole SET as failed. A portal SSID on that AP is still
  refused.
- A failed `ip addr add` for the DHCP fallback address is logged and tried
  again after 30 s, instead of being recorded as in use. When the fallback
  address is changed while in use, the swap happens at once (also after an
  agent restart) and the controller is told if the old address is gone.
- An AP without a default route (a network with no internet) can run openNDS
  on a routed guest bridge: the route to the controller then identifies the
  uplink. This needs `OMADA_CONTROLLER_HOST` as an IPv4 address; while the
  uplink is unknown, openNDS is no longer started when a portal SSID arrives
  (it used to start without a default route).
- `--once` exits with an error when the discovery cannot be sent (no route)
  instead of retrying forever.
- Client snooping no longer logs an error with a traceback when the LAN
  bridge goes down for a moment during a network reload.
- After an IP Settings change or a DHCP fallback switch, the controller is
  shown the AP's new address at once instead of the old one for up to a
  minute.
- openNDS is no longer enabled on the LAN bridge when the AP has no default
  route (DHCP still waiting, link down). The uplink is unknown then, and
  openNDS on the uplink bridge cuts the AP off from its gateway and the
  controller. It stays off until a default route shows the interface is safe.
- Discovery no longer crashes the agent when the AP briefly has no route to
  the controller (for example right after an address change); it logs and
  retries.
- `OMADA_DEVICE_MAC` accepts the label form (`02-AA-BB-CC-DD-EE` or
  `02AABBCCDDEE`) and is lower-cased; an invalid value now stops the agent
  with a clear error instead of being sent to the controller as is.
- At boot on OpenWrt the agent waits up to 10 seconds for the LAN bridge
  before picking the device MAC, and warns when it has to use the shared
  placeholder MAC.
- IP Settings: when the watchdog cannot restore `/etc/config/network`, it
  keeps the backup and logs "IP Settings rollback FAILED" instead of marking
  the change as rolled back and deleting the backup.
- The random-MAC startup warning recommends pinning the MAC on the device's
  label instead of the random MAC from the first boot, and says how to
  re-adopt when the MAC changes.
- Re-running `scripts/deploy-openwrt.sh` now updates
  `/etc/init.d/open-omada-agent` when the repository's version changed, so
  fixes to the boot service reach installed APs. A local `AGENT_ARGS` line
  is kept.
- An access point without a portal no longer logs "openNDS gateway interface
  br-lan carries the default route" at every start. openNDS stays off on such
  an AP as before; the warning now appears only if the controller sends a
  portal SSID.
- `scripts/deploy-openwrt.sh` on a fresh OpenWrt device: openNDS started on
  `br-lan` as soon as it was installed and cut the AP off from its network,
  so the remaining package downloads failed. It is now installed last and
  left switched off.
- An SSID deleted in the controller kept broadcasting. Each `ssid_*` list in a
  SET is the band's complete SSID set, so the agent now deletes the SSIDs it
  created on that band that the list no longer has. SSIDs made by hand in
  OpenWrt are left alone.
- OFDMA: the controller's OFDMA checkbox is hidden (`radioCap.ofdma=0`), since
  OpenWrt has no switch to turn OFDMA off on Wi-Fi 6 radios, and
  `radioCap.ofdmaEnable` now reports it on for 802.11ax radios instead of off.
- Tx Power reaches what the radio can do: `radioCap.maxPow` and each
  channel's `mPow` now come from the per-channel limit `iw phy` reports
  (30 dBm on the Jio under IN). It was fixed at 20 dBm, so Custom stopped at
  20 and High/Auto sent 20. The old 20/23 dBm values remain the fallback.
- A `SET_REQUEST` without `configVersion`/`configVersionInc` (one-off commands
  such as `rogueApScan`) keeps the current version. It used to drop the
  managed session, which then re-adopted.
- A repeated portal login for a client openNDS already authenticated is no
  longer reported as an error (the controller can send the login twice).
- Portal logout clears the client's conntrack entries again: `ndsctl json
  <mac>` prints the client at the top level, which the agent did not read.
- Portal logins now last as long as the portal's Authentication Timeout
  (for example 8 hours). The agent passes the login's `end - start` to
  `ndsctl auth` instead of leaving openNDS at its 24-hour default.
- Redirects to the controller's built-in portal page use the query names it
  reads (`cid`, `ap`, `ssid`, `rid`, `t`, `u`). The External Portal names made
  Controller 6.3.0.111 answer HTTP 400 ("Redirect device is not valid").
- `portalAuthClients` lists only clients that have logged in. Clients still
  waiting at the portal were listed too, and Controller 6.3.0.111 logged
  "is PENDING but informed as portalAuthed" on every inform.
- Portal clients can reach the login page before they log in: its host is
  added to the openNDS walled garden (hostname) or preauthenticated rules (IP
  and port). On a routed guest network openNDS refused the controller's
  `/portal/entry` page.
- openNDS is started when a portal SSID is configured and it is not running.
  On a guest bridge it exits until the first portal SSID brings the bridge
  up, and a "No Authentication" portal SET carries no portal policy that
  would restart it.
- The agent no longer starts openNDS on the bridge that carries the default
  route. On an AP whose uplink router is on `br-lan`, openNDS treated the
  router as an unauthenticated client and the AP lost its controller
  connection; startup now warns and portal SETs return an error instead.
- `--once` exits after one discovery/adoption cycle again; the Forget
  recovery loop kept restarting discovery.
- After an agent restart, stopping Locate no longer turns the LED off: the
  On/Off state is read back from sysfs when no SET has set it yet.
- Channel lists carry the band bits every real EAP sends: 2.4 GHz `0xe0`
  (CCK, OFDM, 2 GHz), 5 GHz `0x140` (OFDM, 5 GHz), 6 GHz `0x300`. They match
  the Qualcomm/net80211 channel flags and are identical across all EAP model
  templates in Controller 6.3.0.111, Wi-Fi 4 to Wi-Fi 7.
- The LED stays on after Locate stops. Restoring the `none` trigger turned
  the LED off (Linux resets brightness), so the last On/Off setting is now
  written after the trigger, and before it when Locate starts.
- `wSettings_*` report the channel and width the radio runs on (from
  `iw dev <if> info`, e.g. `"6"`/`"20MHz"`) instead of `"0"` for Auto and the
  configured htmode, plus `rdMode` such as `"a/n/ac/ax mixed"`. The controller
  showed Channel 0 and Mode "802.11undefined".
- Clients without a signal reading are left out of the inform until hostapd
  reports one (a moment after they re-associate). Controller 6.3.0.111 client
  insights threw `NullPointerException` on a client without `rssi`.
- Inform stats carry the fields Controller 6.3.0.111 unboxes: `ssidStats_*.id`
  (the controller's SSID id, stored as uci `openomada_ssid_id`; `-1` for SSIDs
  it does not manage) and `wSettings_*` `busyUti`/`txUti`/`rxUti`/`interUti`
  from `iw survey dump`. Missing values threw `NullPointerException` in the
  controller's SSID statistics and AP health checks on every inform.
- `deviceInfo.upTime` is sent as `"<days> days HH:MM:SS"`. Bare seconds made
  Controller 6.3.0.111 throw `NoSuchElementException` in its stats parser on
  every inform.
- `controllerSetting` (portal logout domain, sent after every Site Settings
  save) is accepted as passive config instead of failing the `SET_REQUEST`.
- Auto channel lists keep only channels the radio can use now. A controller
  `channelRange`, or a `wireless.radioX.channels` list left over from another
  country or DFS state, could make ACS pick a radar channel that hostapd
  refuses, disabling the radio. Startup now prunes stale lists as well.
- After changing the Wi-Fi country at startup, the agent waits for the
  kernel to apply it before reading radio capabilities; it used to advertise
  the previous country's channels until the next restart.
- `--no-adopt` now exits after the first `PRE_ADOPT_REQUEST`, as its help text
  says, instead of continuing discovery forever.
- `wSettings_*.txPower` is reported as `"<n>dBm"`; a bare number made
  Controller 6.2/6.3 drop every inform and show the AP as "Heartbeat Missed".
- Omada `chanWidth` enum codes (2=20, 3=40, 5=80, 7=160 MHz; Auto 4=20/40
  and 6=20/40/80) are mapped to OpenWrt `htmode`, keeping the radio's
  HE/VHT/HT family instead of forcing HT20.
- `lanInfo.rate` is reported as an integer string (`"100"`, not `"100.0"`);
  the controller topology service crashed parsing it, showing
  "Something went wrong" when saving device settings.
- Radio capabilities (Wi-Fi 5/6 support, spatial streams, 40/80 MHz channel
  flags) are read from `iw list` instead of being hardcoded as 802.11n 1x1, so
  the controller offers 80 MHz on capable radios. Falls back to the previous
  static profile when `iw` is unavailable. DFS channels are not advertised yet.
- Channel "Auto" is written as UCI `channel='auto'` with `channels` limited to
  the controller's `channelRange`, instead of `channel='0'` with no limit, which
  let OpenWrt ACS pick a DFS channel the regulatory domain could not run and
  silently disabled the radio.
- `OMADA_WIFI_COUNTRY` sets the regulatory country on every radio at startup
  (the controller never sends one), and a warning is logged when radios have no
  country. Channels the regulatory domain marks "no IR" are no longer
  advertised to the controller.
- One Adopt click no longer starts several adoption attempts: PRE_ADOPT_REQUEST
  retransmissions within 5 s of a finished attempt are ignored. The extra
  attempts were also what produced the misleading "controller did not return a
  username" error after a rejected password.
- A controller Forget no longer needs an agent restart: discovery restarts as
  a factory device (`isFactory=true`) instead of managed rediscovery, which the
  controller listed as "managed by others". A Forget right after a fresh
  adoption no longer makes the agent process exit.
- Channel capability flags include the base 20 MHz bit, so the controller
  offers channels for a 20 MHz width.
- `led.enable` no longer fails the whole SET_REQUEST when LED control is not
  configured; it is treated as passive.
- IP Settings: a DNS server with an IPv6 zone id (`fe80::1%...`) is refused.
  The text after `%` was not checked and went into the uci batch without
  quoting, so it could add its own uci commands. Every IP Settings value is
  now quoted. This only matters with `OMADA_CAP_IP_SETTINGS=true`.
- An SSID name with a line break or other control character is refused, as
  the Wi-Fi key already was. An 802.11r mobility domain or key that ends in a
  line break is refused too; the check let a trailing line break through.
- SNMP: Location, Contact, the community, the SNMPv3 user name and the
  passwords are refused when they hold a line break or control character, and
  the community and user name when they hold a space. snmpd's config has one
  directive per line, so these could add or break a directive. Only the
  strings of a part that is on are checked.
- A portal URL the agent cannot read (a port that is not a number, an
  unclosed `[`) is now ignored. Before, it raised after the portal SSID was
  already written, so openNDS was not set up and every later full sync failed
  the same way. Walled-garden entries that are not plain host names (letters,
  digits, `.`, `-`, `_`, `*`) are skipped and logged.
- Client address snooping no longer stops for 5 seconds on a DHCP frame whose
  message-type option is empty. Any Wi-Fi client could send one.
- A `default_<radio>` wireless section that is the AP's own uplink (mode
  `sta`, `mesh` or anything but `ap`) is no longer disabled when the
  controller sends an SSID for that radio. Before, a repeater or mesh node
  with its uplink in that section lost its network on the first SSID. The
  stock OpenWrt AP SSID in that section is still turned off.
- openNDS is no longer started on the interface the controller is reached
  through when the default route is on another interface (internet on `wan`,
  controller on `br-lan`). The guard only looked at the route to the
  controller when there was no default route. It now refuses both.
- The LAN bootstrap no longer writes `OMADA_OPENWRT_LAN_IPADDR` onto a LAN
  interface that uses DHCP (or any protocol but `static`). Before, an AP with
  a DHCP LAN got `192.168.1.1/24` written to it and a network and Wi-Fi
  reload at every agent start that found no `ipaddr`.
- The client count of a radio (`wSettings_*.staNum`) is now the sum over its
  SSIDs. With more than one SSID in use it was the count of the busiest SSID.
- openNDS is no longer restarted when the controller sends the same portal
  policy again. Every full sync carries the policy, and each one rewrote the
  openNDS lists and restarted it. Now the agent restarts openNDS only when
  the policy changed or openNDS is not running. The first policy after an
  agent restart is always applied.
- An SSID that asks for RADIUS, dynamic VLAN or DHCP Option 82 is now refused
  even with `OMADA_CAP_RADIUS`, `OMADA_CAP_DYNAMIC_VLAN` or
  `OMADA_CAP_OPTION82` set to `true`. The switches only removed the refusal,
  and nothing applied the setting, so the controller was told it worked. With
  `OMADA_CAP_RADIUS=true`, an SSID without a `securityMode` was written as an
  open network. The switches have no effect until the features are built.

### Documentation

- The minimal openNDS UCI example in `docs/configuration.md` now guards
  `br-guest`, not `br-lan`, and warns not to use the uplink bridge.
- `.env.example` can now be copied as is. `OMADA_CONTROLLER_ID`,
  `OMADA_SITE_ID` and `OMADA_CAP_WPA3_PSK` are commented out, because a
  fake id or a forced `false` changed how the agent behaved.
- `docs/protocol-status.md` now says that the IP Settings rollback does not
  survive a reboot inside the 3-minute window.
- `docs/protocol-status.md` is split into one section per feature, with one
  fact per bullet, so each fact can be edited on its own line. The tables now
  link to the sections. No facts were changed.
- The README status table now lists the agent-built portal guest network,
  Unauthorize, client actions (Reconnect, Block, Unblock) and single-SSID
  edits.
- `docs/configuration.md`: `OMADA_DEVICE_NAME` is optional. Controller 6.3 lists
  the AP by its MAC, and portal clients see the controller's login page, not
  the openNDS gateway name (Observed: lab portal test, 6.3.0.112).
- `docs/install-openwrt.md`: name `snmpd-ssl` (apk) and `snmpd` (opkg), and
  correct the JIDU6101 random-MAC note: `OMADA_DEVICE_MAC` keeps the AP's
  identity, the `br-lan` pin is for DHCP reservations, and neither fixes the
  Wi-Fi MACs.
- Shorter README aimed at new users: what the project does, that it is built
  and tested on the JioRouter AX6000 (JIDU6101) with OpenWrt 25.12.6 and
  welcomes pull requests for other devices, what works, a four-step
  install summary, and a prompt for setting it up with an AI coding agent.
  The full install guide moved to
  `docs/install-openwrt.md` (with JIDU6101 notes: label MAC pinning, LED
  paths), the captive portal details to `docs/captive-portal.md`, the
  feature table to `docs/protocol-status.md`, and running from source to
  `docs/development.md`.
- The project now lives at
  [grad1e/open-omada-device-agent](https://github.com/grad1e/open-omada-device-agent),
  a fork of the upstream repository with `develop` as its main branch.
  CONTRIBUTING.md covers AI-assisted changes and hardware testing,
  SECURITY.md covers sensitive logs and features that change the AP's
  network, and AGENTS.md (read by `CLAUDE.md`) is an English guide for
  coding agents.
- First adoption verifies against factory `admin` / `admin`; the site Device
  Account applies after adoption. `OMADA_DEVICE_IP` is displayed as-is.
- The ECSP protocol and lifecycle docs now use Mermaid sequence diagrams
  for transport, ordering, authentication, configuration, reconnect and
  managed-rediscovery flows.
- `docs/lab-testing.md`: how to check a change on a lab AP and controller.
  It covers the deploy, the agent log lines to watch, counting controller
  errors, the commands that show the effect on the AP, Force Provision, and
  the ECSP codes the agent handles. AGENTS.md and `docs/development.md`
  link to it.
- AGENTS.md: each parallel agent session works in its own git worktree and
  never switches the branch of another checkout.
- `scripts/check.sh` runs `ruff`, `pytest` and `bash -n` on the scripts in
  one go, and exits non-zero on any failure. CI, AGENTS.md and
  CONTRIBUTING.md use it. A Claude Code Stop hook runs it when `src/` or
  `tests/` has uncommitted changes.
- `docs/protocol-status.md` records which keys SYSTEM_NEGOTIATION carried on
  a managed reconnect (no `configVersion`, no `sequenceId`).
- The architecture, lifecycle, protocol overview, wire format and research
  docs and the ADRs are reworded in plainer English. The lifecycle and
  protocol overview pages now cover the GET, NOTIFY, Forget and portal auth
  messages the agent handles, and the architecture page lists every
  configuration port.

## 0.1.0-alpha.1 - 2026-08-22

Initial Open Omada public-alpha preparation.

### Included

- ECSP V2 length-prefixed JSON framing.
- Site-scoped UDP discovery.
- TLS management channel.
- Legacy Device Account mutual verification.
- Device/system negotiation and initial sync.
- Conservative AP component advertisement.
- Periodic managed informs.
- Absolute and incremental `SET_REQUEST` acknowledgements.
- Persistent non-secret reconnect state.
- Direct managed reconnect and stale-context managed rediscovery.
- Python package/CLI layout, tests, CI, and protocol documentation.

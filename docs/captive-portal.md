# Captive portal on OpenWrt

Use `openNDS` for the captive portal on OpenWrt. The agent's older
nftables-only fallback is only for setups without it.
`scripts/deploy-openwrt.sh` installs the packages below for you, plus Python,
`lldpd` for LLDP and `snmpd` (`snmpd-ssl` with apk) for Services → SNMP.
lldpd and snmpd stay stopped until the controller turns them on.

To install the portal packages by hand on OpenWrt 25.12, which uses `apk`:

```bash
apk update
apk add opennds dnsmasq-full conntrack
```

Older OpenWrt releases may still use `opkg`:

```bash
opkg update
opkg install opennds dnsmasq-full conntrack
```

The agent turns on portal support by itself when `opennds` and `ndsctl` are
available. Set `OMADA_CAP_PORTAL=false` in `.env` to turn it off.

Each time the agent starts on OpenWrt, it runs a bootstrap that is safe to
repeat:

- It sets `bridge_empty=1` on the configured LAN bridge, so a device with only
  Wi-Fi ports can still create `br-lan`. It reloads network and Wi-Fi when
  that setting changed.
- When openNDS is installed, it turns it on for `OMADA_OPENNDS_INTERFACE`, or
  for the guest bridge once that exists. It never turns it on for the bridge
  that carries the uplink.
- It turns off openNDS preemptive authentication, so clients follow the Omada
  ThemeSpec redirect.
- It sets `gatewayfqdn=disable`, so the first openNDS preauth redirect uses the
  gateway IP instead of the default `status.client` name. This keeps macOS and
  iOS captive checks working when a client uses its own DNS server, such as
  `8.8.8.8`.

For a lab, you can open SSH and LuCI from the WAN, but only with
`OMADA_OPENWRT_ENABLE_WAN_MANAGEMENT=true`.

## Portal on an AP that is not the router

openNDS treats every device on its interface as a portal client, including
the upstream router. On an AP whose uplink is on the LAN bridge, openNDS on
that bridge cuts the AP off from the gateway and the controller, so the agent
refuses to start openNDS on the interface that holds the default route. On a
network without internet (no default route), the interface of the route to
the controller counts as the uplink (Inferred: unit tests only). This needs
the controller's IPv4 address, which the agent saves when the AP is adopted.
Until one of the two is known, openNDS stays off.

Put portal SSIDs on a routed guest network instead: a UCI network with its own
subnet, DHCP and NAT. Set `OMADA_OPENWRT_BOOTSTRAP_GUEST=true` and the agent
builds this network itself (the setup wizard turns this on). If you build it
by hand, set `OMADA_PORTAL_NETWORK` to that network and
`OMADA_OPENNDS_INTERFACE` to its bridge. The agent attaches portal SSIDs to the
guest network and starts openNDS when the first portal SSID arrives. For a
worked example, see
[Captive portal on OpenWrt](configuration.md#captive-portal-on-openwrt).

Validated behavior today:

- openNDS captures unauthenticated WLAN clients on OpenWrt.
- The agent turns Omada `portalFreePolicyConfig` into openNDS walled-garden
  FQDN and preauthenticated IP rules.
- When Omada sends a portal URL through `portalConfigList` or a `/portal/...`
  URL in `portalFreePolicyConfig`, the agent writes an openNDS ThemeSpec. It
  sends the captive browser to that Omada-configured URL instead of the stock
  openNDS splash page. For the controller's own login page (`/portal/entry`),
  the redirect adds the query names that page reads: `cid`, `ap`, `ssid`,
  `rid`, `t`, `u` and `clientIp`. For an External Portal server it adds
  `clientMac`, `clientIp`, `apMac`, `ssidName`, `t`, `radioId`, `site` and
  `redirectUrl`, as the TP-Link External Portal contract expects.
- Clients can reach the login page host (or its IP and port) before login, so
  the captive browser can load it.
- End to end with Controller 6.3.0.111's built-in portal: a phone on the
  portal SSID gets the login page, taps Log In, and openNDS authenticates it.
- The openNDS adapter turns off `allow_preemptive_authentication` and uses the
  classic HTTP redirect, so Android CPD/RFC8910 does not open a generic status
  page instead of the Omada-configured portal URL.
- The openNDS adapter turns off `gatewayfqdn`, so captive clients go to the
  gateway IP and don't need to resolve the local-only `status.client`
  hostname.
- The agent turns Omada `clientConfig.unauth` and controller logins
  (`EVENT_PORTAL_AUTH`) into `ndsctl auth/deauth`. A login lasts as long as the
  portal's Authentication Timeout.
- When `conntrack` is installed, a deauth also clears the flows for the
  client's IP, so a session that was logged in stops at once.
- The agent merges `ndsctl json` into its client telemetry as portal state.
  Only logged-in clients are reported in `portalAuthClients`.
- Client MACs, AP MACs, ECSP header MACs, `deviceInfo.mainMac`, SSID BSSIDs
  and the MACs in portal redirects use the controller's format:
  `AA-BB-CC-DD-EE-FF`.
- When openNDS is present, the agent skips the old `inet openomada_portal`
  nftables fallback.

Current limits:

- The agent does not host the External Portal page and does not call
  `/hotspot/extPortal/auth` itself. The External Portal set up in Omada must
  keep the redirect query parameters and authorize the client with the
  controller.
- Guest logout (the controller's logout domain) is not implemented yet.

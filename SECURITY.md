# Security Policy

## Project status

Open Omada Device Agent is experimental interoperability software. It
connects to an Omada controller and implements only part of a
device-management protocol, on purpose. Treat it as lab software unless you
have reviewed the code and how you deploy it.

## Sensitive material

Don't commit or publish:

- Device Account passwords
- controller or cloud authentication tokens and cookies
- private keys or client certificates
- `.env` and `.env.*` files (except `.env.example`)
- packet captures from networks you are not authorized to inspect
- managed-state files (`.omada-agent-state-*.json`, `.omada-device-mac`),
  which hold details of your deployment
- `.omada-device-account-*.json`, which holds the site Device Account user
  name and password hash
- logs made with `--dump-tx` or `--debug` (see below)

The managed-state file is designed not to store the Device Account password,
but it still holds controller identifiers and routing details. Keep it as
private as your other operational data.

## Logs

`--dump-tx` prints every ECSP message in full. Config messages from the
controller include Wi-Fi passwords and SNMP communities (and RADIUS secrets
when a portal or SSID uses RADIUS). Remove them before you share such a log.
`--debug` output can also include parts of these messages.

## Features that change the network

Some controller settings rewrite the access point's own network. If they are
wrong, they can cut the AP off from the controller:

- IP Settings (`OMADA_CAP_IP_SETTINGS`, on by default) rewrites the LAN
  address, as on an EAP. Set it to `false` to keep the address set on
  OpenWrt. The agent rolls a changed address back after 3 minutes unless it
  reaches the controller from it. The rollback restores the whole
  `/etc/config/network` file, so it also undoes other network changes made on
  the AP in those 3 minutes.
- Management VLAN (`OMADA_CAP_MANAGEMENT_VLAN`, on by default) moves the LAN
  address to the VLAN the controller sends. The agent rolls it back after 3
  minutes if it cannot reach the controller.
- The captive portal (openNDS) intercepts traffic on its bridge. The agent
  refuses to run it on the bridge that carries the uplink. Use a routed guest
  network (see [docs/captive-portal.md](docs/captive-portal.md)).
- SNMP writes communities and SNMPv3 credentials from the controller to
  `/etc/config/snmpd` on the AP.

The agent runs as root on the AP. Limit who can log in to the AP (set a root
password or SSH keys) and who can manage the controller, since either can
reconfigure the device.

## TLS

Certificate verification is off by default, because Omada management
endpoints often use private or self-signed certificates. This keeps those
controllers working, but the agent does not authenticate the controller's
certificate.

If your controller's certificate chains to a CA you trust, set:

```dotenv
OMADA_TLS_VERIFY=true
OMADA_TLS_CA_FILE=/path/to/ca.pem
```

## Reporting vulnerabilities

Report vulnerabilities privately through the repository's
[Security tab](https://github.com/grad1e/open-omada-device-agent/security/advisories/new)
("Report a vulnerability"). Don't open a public issue that contains
credentials, exploit material against third-party systems or private packet
captures.

# Omada ECSP Protocol Overview

## Purpose

ECSP is the protocol an Omada controller uses to manage its devices. It
carries discovery, adoption, authentication, configuration sync, periodic
telemetry, commands and device notifications.

Open Omada Device Agent implements the device side of the part described
here.

## Transport model

Discovery runs over UDP, and management over a TCP session inside TLS. The
diagram below shows only the switch from one transport to the other, not the
full adoption handshake.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device
    participant UDP as ECSP UDP Discovery :29810
    participant MGR as Omada Controller
    participant TCP as ECSP TLS/TCP Management :29814

    D->>UDP: DISCOVERY
    UDP->>MGR: Discovery message
    MGR-->>D: PRE_ADOPT_REQUEST(adoptPort)
    D->>TCP: TLS handshake to adoptPort
    Note over D,TCP: ECSP JSON is carried inside the TLS session
    D->>TCP: 4-byte length + JSON payload
    TCP->>MGR: Decoded ECSP message
    MGR-->>D: Length-prefixed ECSP response
```

The controller can change these port numbers. Treat them as defaults, not
fixed parts of the protocol.

## ECSP message envelope

Each message has a `header` object, and a `body` object when there is
something to carry. A typical message from the device looks like this:

```json
{
  "header": {
    "seq": 1,
    "version": "2.3.0",
    "verCap": 2,
    "device": "ap",
    "mac": "02:00:00:00:00:01",
    "type": 1,
    "error": 0,
    "dest": "0123456789abcdef01234567",
    "timestamp": 1780000000000
  },
  "body": {}
}
```

Header fields:

| Field | Meaning |
| --- | --- |
| `seq` | Message sequence number. Several request and response pairs use it to match a reply to its request |
| `version` | ECSP protocol version string |
| `verCap` | Bit field of the ECSP protocol versions the sender supports |
| `device` | Device family, for example `ap` |
| `mac` | Device MAC address |
| `type` | Numeric ECSP message type |
| `error` | Result or error code for the whole message |
| `dest` | Destination identifier, either the controller or a site |
| `timestamp` | Time in milliseconds, when the sender includes it |

## Message types

| Message | Decimal | Hex | Direction in current flow |
| --- | ---: | ---: | --- |
| `DISCOVERY` | 1 | `0x000001` | Device → Controller |
| `PRE_ADOPT_REQUEST` | 2 | `0x000002` | Controller → Device |
| `PRE_CONNECT_INFO` | 3 | `0x000003` | Device → Controller |
| `NOTIFY_REQUEST` | 80 | `0x000050` | Both directions |
| `EVENT_PORTAL_AUTH` | 128 | `0x000080` | Controller → Device |
| `NOTIFY_REPLY` | 144 | `0x000090` | Device → Controller |
| `INFORM_REQUEST` | 256 | `0x000100` | Device → Controller |
| `EVENT_PORTAL_AUTH_RESPONSE` | 352 | `0x000160` | Device → Controller |
| `INFORM_RESPONSE` | 512 | `0x000200` | Controller → Device |
| `SET_REQUEST` | 4096 | `0x001000` | Controller → Device |
| `SET_RESPONSE` | 8192 | `0x002000` | Device → Controller |
| `FORGET_REQUEST` | 16384 | `0x004000` | Controller → Device |
| `FORGET_RESPONSE` | 20480 | `0x005000` | Device → Controller |
| `GET_REQUEST` | 24576 | `0x006000` | Controller → Device |
| `GET_RESPONSE` | 28672 | `0x007000` | Device → Controller |
| `FORGET_REQUEST_NO_RESET` | 131072 | `0x020000` | Controller → Device |
| `FORGET_RESPONSE_NO_RESET` | 196608 | `0x030000` | Device → Controller |
| `PRE_CONNECT_INFO_RESPONSE` | 1048576 | `0x100000` | Controller → Device |
| `DEVICE_VERIFY_INFO` | 1048577 | `0x100001` | Device → Controller |
| `DEVICE_VERIFY_RESPONSE` | 1048578 | `0x100002` | Controller → Device |
| `SYSTEM_VERIFY_RESULT` | 1048579 | `0x100003` | Device → Controller |
| `DEVICE_NEGOTIATION` | 1048580 | `0x100004` | Device → Controller |
| `SYSTEM_NEGOTIATION` | 1048581 | `0x100005` | Controller → Device |
| `INIT_SYNC_RESULT` | 1048582 | `0x100006` | Device → Controller |
| `NOTIFY_REQUEST_V2` | 1048583 | `0x100007` | Controller → Device |
| `NOTIFY_REPLY_V2` | 1048584 | `0x100008` | Device → Controller |
| `VERIFY_RESULT_ACK` | 1048585 | `0x100009` | Controller → Device |
| `INIT_SYNC_RESULT_ACK` | 1048586 | `0x10000A` | Controller → Device |
| `REPORT` | 1376256 | `0x150000` | Device → Controller |

The enum in `adapters/inbound/ecsp/protocol.py` lists a few more known
identifiers. What each one does in the agent today is tracked in
[protocol-status.md](protocol-status.md).

## Site-scoped discovery

The tested Controller 6.2 and 6.3 releases tell apart a logical controller
identifier and a site-scoped destination identifier. The agent keeps the two
apart too:

```mermaid
flowchart TD
    CID[Controller ID\nlogical controller identity]
    SID[Site ID\nsite-scoped ECSP destination]
    CS[controllerSetting.controllerId]
    DEST[header.dest during discovery]

    CID --> CS
    SID --> DEST
```

This matters because a device discovered without the right site-scoped
destination can get stuck in a pending scope, where it does not show up like
a normal site device.

The discovery exchange then looks like this:

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant UDP as ECSP UDP Discovery
    participant MGR as Omada Manager
    participant SITE as Site-scoped Device Context

    D->>UDP: DISCOVERY(header.dest = Site ID)
    Note over D: controllerSetting.controllerId = Controller ID
    UDP->>MGR: Parse discovery
    MGR->>SITE: Resolve target site from header.dest
    SITE-->>MGR: Site context
    MGR->>MGR: Register pending/known device in site scope
```

## Authentication

The agent supports the legacy V2 `cipherType=5` branch, which has been
validated. It takes the uppercase MD5 hex of the password, then uses SHA-256
for the proofs in the request and the response.

In outline:

```text
password_hash = UPPERHEX(MD5(password))
first_hash    = UPPERHEX(SHA256(username + password_hash))
auth          = UPPERHEX(SHA256(first_hash + random_key))
```

Both sides prove themselves. The device shows it knows the Device Account
password, and it checks the controller's proof before it reports that system
verification passed.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant MGR as Omada Controller

    D->>MGR: PRE_CONNECT_INFO(needUsername=true)
    MGR-->>D: PRE_CONNECT_INFO_RESPONSE(username, randomKey, cipherCap)
    D->>D: Derive passwordHash, firstHash and device proof
    D->>MGR: DEVICE_VERIFY_INFO(auth, randomKeyForSystemVerify)
    MGR-->>D: DEVICE_VERIFY_RESPONSE(error=0, auth)
    D->>D: Verify controller proof
    D->>MGR: SYSTEM_VERIFY_RESULT(error=0)
    MGR-->>D: VERIFY_RESULT_ACK(error=0)
```

The agent uses this legacy branch only to work with the controller. Don't
take it as advice to use MD5 in a new authentication protocol.

## Capability negotiation

After verification, the device lists its component versions in
`DEVICE_NEGOTIATION`. The controller answers with its configuration and its
view of the components in `SYSTEM_NEGOTIATION`.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant MGR as Omada Controller

    D->>MGR: DEVICE_NEGOTIATION(configVersion, deviceInfo, components_v2)
    MGR->>MGR: Compare device capabilities and configuration state
    MGR-->>D: SYSTEM_NEGOTIATION(configVersion, sequenceId, settings)
    D->>D: Initialize local managed configuration state
    D->>MGR: INIT_SYNC_RESULT(error=0)
    MGR-->>D: INIT_SYNC_RESULT_ACK(error=0)
```

Open Omada advertises a component only when the agent applies it. If the
agent claimed a component it does not implement, the controller could send
settings the agent cannot apply correctly.

## Lifecycle documentation

The first adoption, managed reconnect, rediscovery, configuration and
runtime sequences are in [Device lifecycle](device-lifecycle.md).

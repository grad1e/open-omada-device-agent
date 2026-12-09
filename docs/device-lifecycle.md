# Device Lifecycle

This page covers the lifecycle the reference AP agent implements. Protocol
exchanges are mostly drawn as Mermaid sequence diagrams, so message direction,
transport, ordering, and controller state transitions are visible at a glance.

## Diagram conventions

The docs use three diagram types:

- `sequenceDiagram` for ECSP exchanges and device lifecycle flows;
- `stateDiagram-v2` for local state transitions;
- `flowchart` for software architecture and static relationships.

Unless a diagram says otherwise, `UDP` refers to ECSP discovery traffic and
`TLS/TCP` refers to the ECSP management channel.

## First adoption

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant UDP as ECSP UDP Discovery
    participant CTX as Controller Context
    participant MGR as Omada Manager
    participant TCP as ECSP TLS/TCP Management

    rect rgb(240, 248, 255)
        Note over D,MGR: Discovery and pre-adoption
        D->>UDP: DISCOVERY
        UDP->>MGR: Parse identity and discovery metadata
        MGR->>CTX: Create pending device context
        CTX-->>D: PRE_ADOPT_REQUEST(adoptPort)
    end

    rect rgb(245, 255, 245)
        Note over D,MGR: Secure pre-connect and mutual verification
        D->>TCP: Open TLS connection to adoptPort
        D->>TCP: PRE_CONNECT_INFO(rebuild=0)
        TCP->>MGR: Resolve pending adoption context
        MGR-->>D: PRE_CONNECT_INFO_RESPONSE
        D->>TCP: DEVICE_VERIFY_INFO
        MGR-->>D: DEVICE_VERIFY_RESPONSE
        D->>TCP: SYSTEM_VERIFY_RESULT
        MGR-->>D: VERIFY_RESULT_ACK
    end

    rect rgb(255, 250, 240)
        Note over D,MGR: Capability negotiation and initial synchronization
        D->>TCP: DEVICE_NEGOTIATION
        MGR-->>D: SYSTEM_NEGOTIATION
        D->>TCP: INIT_SYNC_RESULT
        MGR-->>D: INIT_SYNC_RESULT_ACK
    end

    rect rgb(250, 245, 255)
        Note over D,MGR: Managed operation begins
        D->>TCP: INFORM_REQUEST
        MGR-->>D: INFORM_RESPONSE (when requested)
    end
```

### Discovery

The device sends `DISCOVERY` over UDP. For site-scoped operation,
`header.dest` is set to the Site ID while `controllerSetting.controllerId`
retains the logical Controller ID.

### Pre-adoption

The controller returns `PRE_ADOPT_REQUEST` with the TCP management/adoption
port. The agent uses that port when present instead of a hard-coded value.

### Pre-connect

The first-adoption request uses `rebuild=0`. The managed reconnect path uses
`rebuild=1`.

### Mutual verification

The agent requests the Device Account username when needed. It uses the site
Device Account it saved at adoption. If none is saved, it uses
`OMADA_DEVICE_USERNAME` and `OMADA_DEVICE_PASSWORD`.
Credential rejection is recoverable and does not terminate the supervisor.

For a factory-state device (`isFactory=true`) the controller verifies against
the factory default `admin` / `admin`; the site Device Account applies only after
adoption has provisioned it (Observed on Controller 6.2.14.11 and 6.3.0.111).
See [Device Account authentication](configuration.md#device-account-authentication).

### Negotiation and sync

`DEVICE_NEGOTIATION` advertises the reference profile and a conservative
component map. `SYSTEM_NEGOTIATION` returns controller-side configuration,
versioning, timing, and component information. The agent acknowledges the
initial synchronization with `INIT_SYNC_RESULT`.

## Managed operation

After `INIT_SYNC_RESULT_ACK`, the device enters its long-lived managed session.
It sends periodic informs and acknowledges the configuration requests it
understands.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant MGR as Omada Controller

    loop Inform interval
        D->>MGR: INFORM_REQUEST
        opt needReply = 1
            MGR-->>D: INFORM_RESPONSE
        end
    end

    opt Controller applies configuration
        MGR->>D: SET_REQUEST
        D->>D: Validate envelope and update config state
        D-->>MGR: SET_RESPONSE(errcode=0)
    end

    opt Unsupported or research-stage message
        MGR->>D: GET / NOTIFY / REPORT-related message
        D->>D: Log without claiming unsupported behavior
    end
```

The managed loop also persists non-secret reconnect and configuration metadata,
so a restart does not need a fresh manual adoption.

## Configuration versions

Two configuration versioning forms have been validated: absolute
`configVersion` and incremental `configVersionInc`.

```mermaid
sequenceDiagram
    autonumber

    participant MGR as Omada Controller
    participant D as Device Agent
    participant STATE as Local Managed State

    alt Absolute version
        MGR->>D: SET_REQUEST(configVersion=V, sequenceId=N)
        D->>D: Accept resulting configVersion = V
        D->>STATE: Persist configVersion = V
        D-->>MGR: SET_RESPONSE(configVersion=V, sequenceId=N)
    else Incremental version
        MGR->>D: SET_REQUEST(configVersionInc=1, sequenceId=N)
        D->>STATE: Read current configVersion = V
        D->>D: Derive resulting configVersion = V + 1
        D->>STATE: Persist configVersion = V + 1
        D-->>MGR: SET_RESPONSE(configVersion=V+1, sequenceId=N)
    end
```

## Restart and reconnect

A successful managed session writes a local state file containing only:

- device MAC;
- controller host and logical identifier;
- management port;
- site identifier;
- Device Account username;
- last configuration version;
- last configuration sequence identifier;
- state schema version and update timestamp.

The state file holds no password. The site Device Account is kept in a
separate file, `.omada-device-account-<mac>.json`, readable by root only. It
holds the password as an MD5 hash.

### Direct managed reconnect

When persisted state is available, the agent first tries to resume the
management session directly, without sending a factory-style discovery.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant STATE as Local Managed State
    participant TCP as ECSP TLS/TCP Management
    participant MGR as Omada Manager

    D->>STATE: Load controller, port, site and configVersion
    STATE-->>D: Managed state
    D->>TCP: Open TLS connection
    D->>TCP: PRE_CONNECT_INFO(rebuild=1, isFactory=false)
    TCP->>MGR: Resolve managed device context
    MGR-->>D: PRE_CONNECT_INFO_RESPONSE
    D->>TCP: DEVICE_VERIFY_INFO
    MGR-->>D: DEVICE_VERIFY_RESPONSE
    D->>TCP: SYSTEM_VERIFY_RESULT
    MGR-->>D: VERIFY_RESULT_ACK
    D->>TCP: DEVICE_NEGOTIATION(configVersion=current)
    MGR-->>D: SYSTEM_NEGOTIATION
    D->>TCP: INIT_SYNC_RESULT
    MGR-->>D: INIT_SYNC_RESULT_ACK
    D->>TCP: INFORM_REQUEST
```

### Managed rediscovery

A controller can retain the visible device record while expiring transient ECSP
context. In that case direct pre-connect attempts can be rejected before
`PRE_CONNECT_INFO_RESPONSE` is emitted.

The supervisor therefore limits direct reconnect attempts and falls back to a
managed rediscovery using the same MAC with `isFactory=false`.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant STATE as Local Managed State
    participant UDP as ECSP UDP Discovery
    participant CTX as Controller Context
    participant TCP as ECSP TLS/TCP Management
    participant MGR as Omada Manager

    D->>STATE: Load managed state

    loop Limited direct reconnect attempts
        D->>TCP: PRE_CONNECT_INFO(rebuild=1)
        TCP->>MGR: Resolve managed context
        MGR--xD: Close before PRE_CONNECT_INFO_RESPONSE
    end

    Note over D,MGR: Direct reconnect exhausted; switch to managed rediscovery
    D->>UDP: DISCOVERY(same MAC, isFactory=false, site-scoped dest)
    UDP->>MGR: Refresh known-device discovery image
    MGR->>CTX: Rebuild or refresh transient ECSP context

    alt Controller emits PRE_ADOPT_REQUEST
        CTX-->>D: PRE_ADOPT_REQUEST(adoptPort)
        D->>TCP: Open recovery management session
        D->>TCP: PRE_CONNECT_INFO
        TCP->>MGR: Continue recovery handshake
        MGR-->>D: PRE_CONNECT_INFO_RESPONSE
    else Context becomes available without PRE_ADOPT
        D->>TCP: Periodic managed reconnect probe
        TCP->>MGR: Resolve refreshed context
        MGR-->>D: PRE_CONNECT_INFO_RESPONSE
    end

    D->>MGR: Verification, negotiation and initial sync
    MGR-->>D: Managed session restored
```

This recovery path keeps the already-managed identity, so nobody has to click
**Adopt** again after a normal process restart.

## Lifecycle summary

```mermaid
stateDiagram-v2
    [*] --> Discovering: no managed state
    Discovering --> Adopting: PRE_ADOPT_REQUEST
    Adopting --> Managed: initial sync succeeds

    [*] --> Reconnecting: managed state exists
    Reconnecting --> Managed: direct reconnect succeeds
    Reconnecting --> Rediscovering: context unavailable
    Rediscovering --> Managed: context recovered

    Managed --> Reconnecting: transport/session lost
    Managed --> [*]: agent stopped
```

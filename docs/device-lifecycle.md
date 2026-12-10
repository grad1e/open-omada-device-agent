# Device Lifecycle

This page walks through the lifecycle the AP agent implements, from first
adoption to reconnects. Most exchanges are drawn as Mermaid sequence diagrams,
so you can see who sends what, over which transport and in what order.

## Diagram conventions

The docs use three kinds of diagram:

- `sequenceDiagram` for ECSP exchanges and lifecycle flows.
- `stateDiagram-v2` for local state changes.
- `flowchart` for software architecture and static relationships.

Unless a diagram says otherwise, `UDP` means ECSP discovery traffic and
`TLS/TCP` means the ECSP management channel.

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

The agent broadcasts `DISCOVERY` over UDP on the LAN, as an EAP does, and
adopts with the controller that answers. During managed rediscovery it also
sends each `DISCOVERY` straight to the saved controller. For site-scoped
operation, `header.dest` is the Site ID and `controllerSetting.controllerId`
keeps the logical Controller ID.

### Pre-adoption

The controller answers with `PRE_ADOPT_REQUEST`, which carries the TCP
management and adoption port. The agent uses that port when it is there,
not a fixed one. If the agent knows no controller ID and the request has
no `header.dest`, it reads the ID from the controller's `/api/info` page. It
also asks `/api/info` during managed rediscovery when the request carries no
ID.

### Pre-connect

The first adoption sends `rebuild=0`. A managed reconnect sends `rebuild=1`.

### Mutual verification

The agent asks for the Device Account username when it needs it. It uses
the site Device Account it saved at adoption. If none is saved, it uses
`OMADA_DEVICE_USERNAME` and `OMADA_DEVICE_PASSWORD`. A rejected password is
not fatal: the supervisor keeps running and tries again.

For a factory-state device (`isFactory=true`), the controller checks the
factory default `admin` / `admin`. The site Device Account applies only after
adoption has set it up (Observed on Controller 6.2.14.11 and 6.3.0.111).
See [Device Account authentication](configuration.md#device-account-authentication).

### Negotiation and sync

`DEVICE_NEGOTIATION` advertises the device profile and a conservative
component map. `SYSTEM_NEGOTIATION` returns the controller's configuration,
versions, timing and component information. The agent confirms the initial
sync with `INIT_SYNC_RESULT`.

## Managed operation

After `INIT_SYNC_RESULT_ACK`, the device stays in its managed session. It
sends informs on a timer and answers each `SET_REQUEST`. The reply carries a
non-zero `errcode` when the SET has an unsupported key or a setting fails to
apply. The supported settings in the same SET are still applied.

```mermaid
sequenceDiagram
    autonumber

    participant D as Device Agent
    participant MGR as Omada Controller

    loop Inform interval
        D->>MGR: INFORM_REQUEST (needReply = 1)
        MGR-->>D: INFORM_RESPONSE
        Note over D: 6 unanswered in a row: reconnect
    end

    opt Controller applies configuration
        MGR->>D: SET_REQUEST
        D->>D: Validate envelope and apply supported settings
        D-->>MGR: SET_RESPONSE(errcode)
    end

    opt GET or NOTIFY the agent does not support
        MGR->>D: GET_REQUEST / NOTIFY_REQUEST
        D-->>MGR: GET_RESPONSE / NOTIFY_REPLY with an error code
    end

    opt Controller forgets the device
        MGR->>D: FORGET_REQUEST
        D-->>MGR: FORGET_RESPONSE
        D->>D: Clear managed state and end the session
    end
```

The agent does not reply to a `NOTIFY_REQUEST` with `nre=1`. The managed
loop also handles `EVENT_PORTAL_AUTH` for the captive portal.

The loop saves non-secret reconnect and configuration data as it goes, so a
restart does not need a new manual adoption.

## Configuration versions

Two forms of configuration version have been validated: the absolute
`configVersion` and the incremental `configVersionInc`.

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

A successful managed session writes a local state file. It holds only:

- the device MAC
- the controller host and logical identifier
- the management port
- the site identifier
- the Device Account username
- the last configuration version
- the last configuration sequence identifier
- the ECSP V2 components advertised in that session
- the state schema version and the time of the last update

The state file holds no password. The site Device Account is kept in a
separate file, `.omada-device-account-<mac>.json`, that only root can read.
It holds the password as an MD5 hash.

### Direct managed reconnect

When it has saved state, the agent first tries to resume the management
session directly, without a factory-style discovery.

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

A controller can keep the device record you see in its UI while it drops
the short-lived ECSP context behind it. Direct pre-connect attempts can then
be rejected before any `PRE_CONNECT_INFO_RESPONSE`.

So the supervisor allows only a few direct reconnect attempts. After that it
falls back to a managed rediscovery with the same MAC and `isFactory=false`.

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

This path keeps the identity the controller already manages, so nobody has
to click **Adopt** again after a normal restart.

A Forget is different. It clears the managed state, and discovery starts
again as a factory device (`isFactory=true`).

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
    Managed --> Discovering: FORGET clears managed state
    Managed --> [*]: agent stopped
```

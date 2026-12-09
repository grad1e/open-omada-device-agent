# Architecture

The agent is split into bounded contexts, with ports and adapters between
them. Each class has one import path, the module that defines it. There are
no re-export modules.

## Bounded contexts

```mermaid
flowchart LR
  Device[Device profile] --> Lifecycle[Controller lifecycle]
  Wireless[Wireless] --> Apply[Apply device configuration]
  Networking[Networking] --> Apply
  Clients[Clients] --> Inform[Inform projection]
  Portal[Portal] --> Apply
  Device --> Inform
  Lifecycle --> Apply
  Lifecycle --> Inform
```

| Context | What it holds | Public API |
|---|---|---|
| Device | identity, the profile contract, advertised capabilities | `contexts.device.domain` |
| Lifecycle | controller session states, and the state saved for reconnects | `contexts.lifecycle` |
| Wireless | what the controller wants for radios, SSIDs, security and SSID networks | `contexts.wireless` |
| Networking | what the controller wants for management VLAN, SSID VLAN and DHCP Option 82 | `contexts.networking` |
| Clients | one client state merged from DHCP and hostapd observations | `contexts.clients` |
| Portal | captive portal policy and authentication state | `contexts.portal` |

Telemetry is not a bounded context. Collectors produce observations, and
`projections.inform.InformAssembler` turns them into what the controller
reads.

## Dependency direction

```mermaid
flowchart TD
  Controller[Omada Controller] --> ECSP[Inbound ECSP ACL]
  CLI[CLI] --> Bootstrap[Composition root]
  ECSP --> Application[Application use cases / ports]
  Bootstrap --> ECSP
  Bootstrap --> Application
  Application --> Domain[Bounded-context domain]
  OpenWrt[OpenWrt outbound adapters] --> Application
  Persistence[JSON state adapter] --> Application
  Application -. port .-> OpenWrt
  Application -. repository port .-> Persistence
```

Domain modules use only the standard library and the small shared kernel.
Application modules state what they need as structural `Protocol` ports. The
code that talks to UCI, nftables, sysfs, ubus, dnsmasq and JSON files is
picked in one place, `bootstrap.runtime`.

The CLI reads the environment once into an immutable `AgentSettings` and
passes it to `build_runtime(settings)`. Lifecycle, profiles, repositories and
the OpenWrt adapters get that snapshot passed in. They do not read the
environment themselves while they run.

## Controller-to-platform path

```mermaid
flowchart LR
  C[Controller JSON] --> Codec[ECSP framing / DTO boundary]
  Codec --> Mapper[Configuration mapper]
  Mapper --> Command[Typed AccessPointConfigUpdate]
  Command --> UC[ApplyDeviceConfiguration]
  UC --> WP[Configuration ports]
  WP --> UCI[OpenWrt UCI]
  WP --> NDS[openNDS portal / ThemeSpec]
  WP --> NFT[nftables portal fallback]
  WP --> SYS[sysfs / ubus commands]
```

`OpenWrtPortalRuntime` uses openNDS when it is installed. It turns Omada
free-policy rules into openNDS policy. When the controller sends a portal URL,
it also writes a small ThemeSpec redirect. The ThemeSpec maps openNDS FAS
variables to the query parameters of the TP-Link EAP External Portal. The
external portal server must keep those parameters until it authorizes the
client through the controller. With openNDS in use, the older nftables-only
fallback is skipped, so two captive portals never run at once.

`adapters.inbound.ecsp` is an anti-corruption layer: it keeps the
controller's raw JSON out of the rest of the code. Raw mappings are accepted
only in framing and in the mappers. The mapper emits typed radio, WLAN,
networking, portal and client intents. Unknown raw properties are kept only
for compatibility and debugging, and never go into a shell command.

The ECSP session runs in four modules. `adoption.py` and
`adoption_handlers.py` log as `open_omada.adoption`.
`adoption_messages.py` and `set_results.py` do not log.

| Module | Holds |
| --- | --- |
| `adoption.py` | `run_v2_adoption`: the adoption handshake and the managed message loop |
| `adoption_handlers.py` | receiving and logging messages, applying a SET, and sending each reply |
| `adoption_messages.py` | the message bodies: PRE_CONNECT, negotiation, inform, SET/GET/NOTIFY replies |
| `set_results.py` | `SetResultLedger`: keeps each SET reply until an answered INFORM proves it arrived, and sends unconfirmed ones in `cfgResults` |

## Managed configuration flow

```mermaid
sequenceDiagram
  participant Controller
  participant ECSP as ECSP managed session
  participant Mapper as ECSP config mapper
  participant UseCase as ApplyDeviceConfiguration
  participant Port as ConfigurationPort
  participant OpenWrt as OpenWrt adapters
  Controller->>ECSP: SET_REQUEST
  ECSP->>Mapper: validated body
  Mapper-->>ECSP: typed configuration command
  ECSP->>UseCase: execute(command)
  UseCase->>Port: reconcile(command, host capabilities)
  Port->>OpenWrt: argv/UCI/nftables operations
  OpenWrt-->>UseCase: applied/changed/error
  UseCase-->>ECSP: structured result
  ECSP-->>Controller: correlated SET_RESPONSE
```

The protocol session does not build any UCI, portal, LED or client control
adapter itself. `ApplyDeviceConfiguration` picks the ports a SET needs. It
first runs each port's preflight check, if it has one. A failed preflight
stops the SET before any port changes the AP. Then it reconciles each port in
turn and stops at the first one that fails, which may already have changed
the AP. Unsupported keys fail the SET only after the supported ones are
applied.

## Telemetry and inform flow

```mermaid
flowchart LR
  DNS[dnsmasq leases] --> Obs[Client observations]
  UBUS[ubus / hostapd] --> Obs
  NDS[ndsctl json] --> Obs
  Obs --> Merge[Unified client state]
  UBUS --> Wireless[Wireless observation]
  Profile[Device profile/read model] --> Assemble[InformAssembler]
  Merge --> Assemble
  Wireless --> Assemble
  Assemble --> DTO[ECSP inform DTO]
  DTO --> Wire[ECSP serializer / TLS]
```

Collecting, merging and projecting are separate steps. A future Linux or
firmware adapter can swap the collectors in the composition root without
touching the inform assembler or the managed session.

## Ports and adapters

`ConfigurationPort` and `CapabilityDetector` are in
`application.configuration`. `InformProvider` and `SessionStateRepository` are
in `contexts.lifecycle.application`.

`ApplyDeviceConfiguration` works across contexts and uses the configuration
ports. They come in two groups, both built in `bootstrap.runtime`:

- Platform ports: `OpenWrtUciAdapter` and `OpenWrtPortalRuntime`.
- Command ports: `SysfsLedAdapter`, `OpenWrtClientControlAdapter`, and the
  OpenWrt adapters for the rogue AP scan, Network Check, WLAN Optimization,
  SNMP, usteer, Non-Stick Roaming, LLDP, time zone, IP Settings and IPv6.

`InformAssembler` gets its observations through callables. Managed state
lives in the lifecycle domain. `JsonSessionStateRepository`, under
`contexts.lifecycle.infrastructure`, saves it and is passed in at startup.

### OpenWrt wireless modules

`OpenWrtUciAdapter` and `build_uci_batch` live in
`adapters/outbound/openwrt/uci.py`. They build one `uci batch` for a SET from
these modules:

| Module | Holds |
| --- | --- |
| `uci_batch.py` | `run_uci_batch`: runs `uci batch` and fails if a commit did not happen |
| `command_runner.py` | `CommandRunner`, `CommandResult`, `SubprocessRunner`, `ReconciliationResult`. Every OpenWrt adapter uses them. |
| `uci_syntax.py` | `uci_quote`, `set` lines, `parse_uci_show` |
| `uci_radio.py` | band to `wifi-device` mapping, channels, htmode, radio advanced settings |
| `uci_security.py` | security mode, PSK, OWE, PMF and 802.11r options |
| `uci_rates.py` | 802.11 Rate Control |
| `uci_mac_filter.py` | MAC filter lists |
| `uci_schedule.py` | WLAN schedule |

`uci.py`, `uci_radio.py` and `uci_rates.py` log as `open_omada.openwrt.uci`.

### OpenWrt portal modules

`OpenNdsPortalAdapter` in `adapters/outbound/openwrt/opennds.py` turns the
controller's portal settings into an openNDS policy and applies it.
`opennds_themespec.py` holds `build_openomada_redirect_themespec`, which writes
the shell ThemeSpec that sends each new client to the portal URL with the query
names that portal expects.

## Extension points

### Add a platform

Implement the application ports with the platform's own tools, add
observation collectors, then pick them in `bootstrap.runtime`. Don't change
ECSP framing, configuration mapping or domain models to fit a platform's
command syntax.

### Add a device profile

Implement `DeviceProfile` with an identity, static information and a
conservative components map, and pass it in at startup. Lifecycle and ECSP
code must not branch on a model name. The runtime uses
`GenericOpenWrtAccessPointProfile` today. Replacing it needs no change to
discovery or adoption.

### Add an ECSP family

Add its wire identifier and DTO under `adapters.inbound.ecsp`, map it to a
typed application command, and add a handler that calls a use case. Advertise
the component only once the agent really does what it promises.

## Import paths

Import a name from the module that defines it. The old top-level re-export
modules (`domain.py`, `ecsp.py`, `crypto.py`, `ap_config.py`, `openwrt.py`,
`telemetry.py`, `device_commands.py`, `platform_capabilities.py`,
`client_tracking.py`, `portal_enforcement.py`, `portal_runtime.py`) are gone,
and `tests/test_architecture.py` stops them from coming back. The package
`__init__.py` files of `adapters.inbound.ecsp` and `adapters.outbound.openwrt`
re-export nothing.

| Old path | Module now |
| --- | --- |
| `ecsp` | `adapters.inbound.ecsp.protocol` |
| `crypto` | `adapters.inbound.ecsp.crypto` |
| `ap_config` | `adapters.inbound.ecsp.mappers.configuration` |
| `openwrt` | `adapters.outbound.openwrt.uci` |
| `telemetry`, `device_commands`, `portal_enforcement`, `portal_runtime` | same name under `adapters.outbound.openwrt` |
| `client_tracking` | `adapters.outbound.openwrt.client_observations` |
| `platform_capabilities` | `adapters.outbound.openwrt.capabilities`; `PlatformCapabilities` is in `application.contracts` |
| `domain` | the `domain.py` of each context under `contexts/`, and `shared.domain` |

`session_state.py` (state helpers that took the state file and MAC from
`config`, used only by tests) is gone too. Use
`contexts.lifecycle.infrastructure.session_state.JsonSessionStateRepository`.

## Incremental projection debt

Two parts of the inform still skip the projection:

- OpenWrt wireless telemetry turns some host observations straight into
  legacy Omada inform keys.
- The client payload is still built next to the client observation adapter.

A later change, with no change in behavior, should add typed wireless
observations and move both into `projections.inform`. New platform adapters
should not copy this pattern.

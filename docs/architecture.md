# Architecture

The agent uses bounded contexts with ports and adapters. Each class has one
import path: the module that defines it. There are no re-export modules.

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

| Context | Responsibility | Public API |
|---|---|---|
| Device | identity, profile contract, advertised capabilities | `contexts.device.domain` |
| Lifecycle | explicit controller-session states and reconnect persistence model | `contexts.lifecycle` |
| Wireless | radio, SSID, security and SSID network intent | `contexts.wireless` |
| Networking | management/SSID VLAN and DHCP Option 82 intent | `contexts.networking` |
| Clients | unified state merged from DHCP and hostapd observations | `contexts.clients` |
| Portal | captive policy and authentication state | `contexts.portal` |

Telemetry is a projection, not a bounded context: collectors produce
observations and `projections.inform.InformAssembler` creates the controller
read model.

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

Domain modules use the standard library and the minimal shared kernel only.
Application modules define needs as structural `Protocol` ports. Concrete UCI,
nftables, sysfs, ubus, dnsmasq and JSON-file code is selected only by
`bootstrap.runtime`.

The CLI snapshots environment variables into an immutable `AgentSettings` and
passes it to `build_runtime(settings)`. Lifecycle, profiles, repositories, and
configured OpenWrt adapters receive that snapshot explicitly; they do not read
the global environment configuration during orchestration.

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

`OpenWrtPortalRuntime` prefers openNDS when it is installed. It translates
Omada free-policy rules into openNDS policy and, when the Controller supplies a
portal URL, writes a small ThemeSpec redirect. The ThemeSpec maps openNDS FAS
variables to the TP-Link EAP External Portal query parameters. The external
portal server must preserve those parameters before it authorizes the client
through the Controller. The older nftables-only fallback is skipped so that two
captive enforcement engines don't overlap.

`adapters.inbound.ecsp` is an anti-corruption layer. Raw mappings are accepted
only at framing and mapper boundaries. The mapper emits typed radio, WLAN,
networking, portal and client intents. Unknown raw properties are retained only
for compatibility/debugging and never drive shell interpolation.

The ECSP session runs in three modules. All of them log as
`open_omada.adoption`.

| Module | Holds |
| --- | --- |
| `adoption.py` | `run_v2_adoption`: the adoption handshake and the managed message loop |
| `adoption_handlers.py` | receiving and logging messages, applying a SET, and sending each reply |
| `adoption_messages.py` | the message bodies: PRE_CONNECT, negotiation, inform, SET/GET/NOTIFY replies |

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

The protocol session no longer constructs concrete UCI, portal, LED or client
control adapters. `ApplyDeviceConfiguration` selects the required ports and
stops on the first failed reconciliation. The existing ECSP error mapping at
the boundary is unchanged.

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

Collection, merged state, and projection are separate. A future Linux or
firmware adapter can replace collectors in the composition root without
changing the inform assembler or managed-session protocol.

## Ports and adapters

The application ports are `ConfigurationPort`, `CapabilityDetector`,
`InformProvider`, and `SessionStateRepository`. The cross-context
`ApplyDeviceConfiguration` orchestrator consumes the configuration ports, which
`OpenWrtUciAdapter`, `OpenWrtPortalRuntime`, `SysfsLedAdapter`, and
`OpenWrtClientControlAdapter` implement. `InformAssembler` receives callable
observation ports. Managed state lives in the lifecycle domain; the injected
`JsonSessionStateRepository` adapter under `contexts.lifecycle.infrastructure`
persists it.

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

They all log as `open_omada.openwrt.uci`.

### OpenWrt portal modules

`OpenNdsPortalAdapter` in `adapters/outbound/openwrt/opennds.py` turns the
controller's portal settings into an openNDS policy and applies it.
`opennds_themespec.py` holds `build_openomada_redirect_themespec`, which writes
the shell ThemeSpec that sends each new client to the portal URL with the query
names that portal expects.

## Extension points

### Add a platform

Implement the application ports with platform-native APIs, add observation
collectors, then select them in `bootstrap.runtime`. Do not change ECSP framing,
configuration mapping, or domain models for platform command syntax.

### Add a device profile

Implement `DeviceProfile` and provide identity, static information and a
conservative components map. Inject it at composition. Lifecycle and ECSP must
not branch on a model name. The current runtime uses
`GenericOpenWrtAccessPointProfile`; replacing it does not require changing
discovery or adoption.

### Add an ECSP family

Add its wire identifier/DTO under `adapters.inbound.ecsp`, map it to a typed
application command, add a handler invoking a use case, and advertise the
component only after its behavior is implemented.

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

`session_state.py` stays. It is not a re-export: it fills in the state file,
MAC and controller host from `config`. Only its tests use it today.

## Incremental projection debt

OpenWrt wireless telemetry still translates some host observations directly to
legacy Omada inform keys, and client payload serialization remains colocated
with the client observation adapter. A later behavior-preserving migration
should introduce typed wireless observations and move those two serializers
fully into `projections.inform`. This is an explicit migration seam, not a
contract for new platform adapters.

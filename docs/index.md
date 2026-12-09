# Open Omada Device Agent Documentation

## Guides

| Document | Purpose |
| --- | --- |
| [Install on OpenWrt](install-openwrt.md) | Step-by-step setup on an OpenWrt access point |
| [Captive portal](captive-portal.md) | Portal SSIDs with openNDS on OpenWrt |
| [Protocol overview](protocol-overview.md) | High-level ECSP model and message families |
| [Wire format](ecsp-wire-format.md) | JSON envelope and 4-byte length framing |
| [Device lifecycle](device-lifecycle.md) | Discovery, adoption, authentication, sync, and reconnect |
| [Architecture](architecture.md) | Internal module boundaries and runtime data flow |
| [Configuration](configuration.md) | Environment variables and deployment guidance |
| [Protocol status](protocol-status.md) | Implemented and planned message families |
| [Research methodology](research-methodology.md) | Evidence model and clean-room documentation rules |
| [Development](development.md) | Tests, style, and contributor workflow |
| [Lab testing](lab-testing.md) | Checking a change on a lab AP and controller |

## Scope

The agent targets one reference access-point profile and the ECSP V2 family,
as observed with Omada Network Application 6.3.0.112 (the software
controller) and 6.3.14.2 (built into an Omada gateway). Older 6.2 and 6.3
releases worked in earlier tests. It does not claim to work with every Omada controller release or
device family.

The agent advertises a message family as supported only when the device side
is understood well enough that it won't acknowledge config it cannot model.

## Diagram language

Protocol and lifecycle docs use Mermaid `sequenceDiagram` blocks, so you can
see transport, direction and message order at a glance. Static relationships
between parts of the code use `flowchart`, and internal lifecycle states use
`stateDiagram-v2`.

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

The current implementation focuses on a reference access-point profile and the
ECSP V2 family observed with Omada Network Application 6.2.14 and 6.3.0 (6.3.0.111 and 6.3.0.112). It is not a claim
of complete compatibility with every Omada controller release or device family.

The project is conservative: a message family is advertised as supported only
when the device-side behavior is understood well enough to avoid
acknowledging configuration the agent cannot model.

## Diagram language

Protocol and lifecycle docs use Mermaid `sequenceDiagram` blocks so transport,
direction, and message ordering are visible at a glance. Static software
relationships use `flowchart`, and internal lifecycle states use
`stateDiagram-v2`.

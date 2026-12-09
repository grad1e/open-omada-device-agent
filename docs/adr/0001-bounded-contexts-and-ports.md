# ADR 0001: Bounded contexts and explicit ports

- Status: accepted
- Date: 2026-08-24

## Context

In the flat package, adoption did everything: protocol, configuration,
platform commands, clients, portal, persistence and informs. Each new device
family would have added more conditionals to that one central session.

## Decision

Group the domain into device, lifecycle, wireless, networking, clients and
portal contexts. Application use cases define structural ports. Platform code
is wired up in one small composition root. For a while, keep compatibility
façades (re-export modules at the old import paths), so protocol code can
move over step by step.

Update: the re-export façades were removed. See architecture.md, "Import
paths".

## Consequences

Domain behavior can be tested without OpenWrt, and the managed session no
longer builds configuration adapters. At the time of this decision, some flat
façades and collectors stayed until their callers moved. Architecture tests
stop dependencies from pointing outward again.

The configuration workflow that spans contexts lives in the top-level
`application` package, not in the Device context. That is on purpose: it
coordinates Wireless, Networking, Clients, Portal and device-command intents.
Lifecycle gets its configuration, Inform and persistence dependencies through
ports. It does not import the composition root or the platform collectors.

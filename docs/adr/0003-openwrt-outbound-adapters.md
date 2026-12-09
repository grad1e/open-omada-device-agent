# ADR 0003: Isolate OpenWrt behind outbound ports

- Status: accepted
- Date: 2026-08-24

OpenWrt is one platform the agent can run on, not part of the application
model. UCI reconciliation implements a configuration port under
`adapters.outbound`, and the composition root picks it. Commands are run as
argv lists rather than shell strings built from controller data. Another
platform can replace OpenWrt without changes to application or domain code.

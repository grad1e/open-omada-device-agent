# ADR 0002: Treat ECSP as an anti-corruption layer

- Status: accepted
- Date: 2026-08-24

ECSP framing, legacy authentication, message identifiers and the mapping of
controller JSON live under `adapters.inbound.ecsp`. Controller dictionaries
are turned into typed context intents before the application code sees them.
Domain code must not import ECSP. At the time of this decision, the old wire
compatibility façades were kept for a while.

Update: the re-export façades were removed. See architecture.md, "Import
paths".

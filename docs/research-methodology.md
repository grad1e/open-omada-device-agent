# Research Methodology

Open Omada exists so that other devices can work with an Omada controller.
Anyone should be able to reproduce what the protocol docs say without the
project shipping proprietary vendor code.

## Evidence levels

Use these labels in issues and protocol notes:

| Label | Meaning |
| --- | --- |
| Observed | Seen directly in a packet capture, controller log or device output |
| Validated | Reproduced by an independent implementation in a controlled lab |
| Inferred | Strongly suggested by behavior, but not yet proven independently |
| Unknown | The field or state exists, but what it means is not known yet |

## Preferred workflow

```mermaid
flowchart LR
    O[Observe behavior] --> C[Capture minimal evidence]
    C --> H[Form hypothesis]
    H --> I[Implement smallest test]
    I --> V{Controller accepts?}
    V -->|yes| D[Document as validated]
    V -->|no| H
```

Good evidence, with private details removed, includes:

- ECSP message envelopes
- packet timing and transport direction
- controller state changes
- error codes and message types
- small test scripts that reproduce the behavior

## Clean-room boundary

Do not commit:

- decompiled vendor source files
- firmware images
- vendor certificates or private keys
- proprietary web assets
- code copied from non-public vendor code

The docs may describe wire behavior you found yourself, the field names
needed to work with the controller, numeric message IDs, and what you saw
the controller or device do.

## Sanitization

Before you attach captures or logs to an issue, remove or replace:

- public or private IP addresses that identify a network
- controller and site identifiers
- usernames
- passwords and anything derived from them
- cookies, bearer tokens, session IDs and API tokens
- device serial numbers, when they are sensitive
- MAC addresses of unrelated clients, and user traffic

Use made-up examples such as:

```text
controller.example.net
02:00:00:00:00:01
0123456789abcdef0123456789abcdef
0123456789abcdef01234567
```

# ECSP Wire Format

## Frame layout

In this agent, an ECSP frame is a 4-byte unsigned big-endian payload length
followed by UTF-8 JSON.

```mermaid
packet-beta
  0-31: "JSON payload length (uint32, big-endian)"
  32-95: "UTF-8 JSON payload ..."
```

In pseudocode:

```text
payload = utf8(json(message))
frame   = uint32_be(len(payload)) || payload
```

The declared length counts only the JSON payload, not the 4-byte length
field itself.

## UDP discovery

Each discovery datagram holds one whole ECSP frame. The agent keeps the
discovery JSON payload to 2000 bytes or less. That is the controller's limit
for this path, and it has been validated.

```text
UDP datagram
┌──────────────┬───────────────────────────────┐
│ 4-byte len   │ JSON payload                  │
└──────────────┴───────────────────────────────┘
```

## TCP management channel

The same length-prefixed frames travel inside the management TLS stream once
it is open.

```mermaid
flowchart LR
    J[ECSP JSON] --> L[4-byte length prefix]
    L --> T[TLS record stream]
    T --> N[TCP management connection]
```

TLS is unwrapped before the ECSP frame decoder, so the codec sees the plain
length prefix and JSON payload.

## Decoder rules

The codec rejects:

- frames shorter than the 4-byte prefix
- a declared length that does not match the actual payload
- invalid UTF-8 or JSON
- a JSON root that is not an object
- a TCP payload length of 0, or over the fixed limit of 8 MiB
  (`MAX_TCP_PAYLOAD`)

## Correlation

Some replies copy the request's `header.seq`. Configuration messages also
carry a `sequenceId` in the body. These are two different fields, so don't
mix them up.

For example, a `SET_RESPONSE` looks like this:

```json
{
  "header": {
    "seq": 77,
    "type": 8192
  },
  "body": {
    "sequenceId": 14,
    "errcode": 0,
    "configVersion": 3
  }
}
```

The reply also has one entry per config section the SET sent, each with its
own `errCode`, for example
`"ssid_2G": {"ssid": [{"id": 5, "errCode": 0}], "errCode": 0}`.

The header `seq` matches a reply to its request on the wire. The body
`sequenceId` belongs to the controller's configuration sync.

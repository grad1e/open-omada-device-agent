# ECSP Wire Format

## Frame layout

An ECSP frame, as implemented here, is a 4-byte unsigned big-endian payload
length followed by UTF-8 JSON.

```mermaid
packet-beta
  0-31: "JSON payload length (uint32, big-endian)"
  32-95: "UTF-8 JSON payload ..."
```

Equivalent pseudocode:

```text
payload = utf8(json(message))
frame   = uint32_be(len(payload)) || payload
```

The four-byte length field is not included in the declared JSON payload
length.

## UDP discovery

Each discovery datagram holds one complete ECSP frame. The implementation
limits the discovery JSON payload to 2000 bytes, the validated controller-side
boundary for this path.

```text
UDP datagram
┌──────────────┬───────────────────────────────┐
│ 4-byte len   │ JSON payload                  │
└──────────────┴───────────────────────────────┘
```

## TCP management channel

The same length-prefixed frames are carried inside the established management
TLS stream.

```mermaid
flowchart LR
    J[ECSP JSON] --> L[4-byte length prefix]
    L --> T[TLS record stream]
    T --> N[TCP management connection]
```

TLS is terminated before the ECSP frame decoder, so the codec works on the
plaintext length prefix and JSON payload.

## Decoder rules

The current codec rejects:

- frames shorter than the four-byte prefix;
- declared lengths that do not match the actual payload;
- invalid UTF-8/JSON;
- JSON roots that are not objects;
- TCP payload lengths outside the configured safety boundary.

## Correlation

Some response families mirror the request `header.seq`. Configuration
messages also carry a body-level `sequenceId`. These are separate fields; don't
conflate them.

For example, a `SET_RESPONSE` currently uses:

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

The header sequence correlates the transport-level exchange. The body sequence
belongs to the controller's configuration synchronization model.

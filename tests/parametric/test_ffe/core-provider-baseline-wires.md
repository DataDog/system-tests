# Independent rules-provider fixtures

`core-provider-baseline-wires.json` contains two version-1 ConfigurationWire
envelopes with base64-encoded protobuf rules. They are not raw UFC JSON.

Both were generated using the core codec at
[`d50b38c2`](https://github.com/DataDog/openfeature-js-client/commit/d50b38c2e4040946af79ec3d19f6483589a7ce13),
from the `prerequisite` flag in [the existing provider fixture](core-provider-rules-wire.md).
Keep that flag as `test-flag`, retain only its country condition, and remove the
unused dependent-flag conditions and string. No dependent flag remains.

| Snapshot | Context | Value | Variant | Reason | Allocation |
|---|---|---|---|---|---|
| initial | country=US | true | on | TARGETING_MATCH | allocation |
| initial | country=FR | false | off | SPLIT | fallback |
| replacement | country=US | false | off | TARGETING_MATCH | allocation |
| replacement | country=FR | true | on | SPLIT | fallback |

The replacement swaps the two splits' variation indexes. Both snapshots preserve
serial ID 7, exposure eligibility, the full 100-shard range and the original
interned attribute references. Retrieval metadata is `fetchedAt=1793318400000`
and ETag `baseline-initial` / `baseline-replacement`.

Tests assert the authored values above through OpenFeature. Adapters do not
decode protobuf, evaluate rules themselves, or reconstruct metadata from these
fixtures. Serialization is checked semantically rather than byte-for-byte.

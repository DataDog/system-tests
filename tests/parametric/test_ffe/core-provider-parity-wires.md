# Rules-provider parity fixtures

`core-provider-parity-wires.json` extends the independent
[baseline fixtures](core-provider-baseline-wires.md). It uses the protobuf schema
and codec in `@datadog/flagging-core` 3.4.0, not a test-local wire decoder or evaluator.
All wires retain the country allocation and serial ID 7 from that baseline.

The `typed` snapshot adds these authored assignments:

| Flag | Type | US | FR |
|---|---|---|---|
| test-flag | boolean | true | false |
| string-flag | string | checkout | legacy |
| integer-flag | integer | 42 | -7 |
| number-flag | number | 1.25 | -2.5 |
| object-flag | JSON | `{"nested":{"enabled":true},"list":[0,false,""]}` | `{"nested":{"enabled":false},"list":[1]}` |
| quiet-flag | boolean, doLog=false | true | false |
| zero-serial-flag | boolean, serial ID 0 | true | false |

The other snapshots each contain only `test-flag`. `nested` changes the country
attribute path to `profile.country`; `prefix` changes membership to starts-with
`US`; `hashed` replaces membership with SHA-256 of UTF-8 `US` and an empty salt.
Matching contexts return true/on/TARGETING_MATCH; nonmatches return false/off/SPLIT.
These cases make decoder gaps visible through narrow manifest entries, rather
than weakening the expected result or duplicating language-specific fixtures.

Generation uses the SDK's generated `FlagsConfigurationSchema`, `fromBinary`,
`create`, and `toBinary` from `@bufbuild/protobuf`. Clone the baseline flag,
replace its variation type/values or condition/path, then encode the complete
message. No codec package is needed during ordinary system-test execution.

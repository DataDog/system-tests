# Checklist: agent_client_stats

Reference: `tests/stats/test_stats.py`, `Test_Client_Stats` methods `test_client_stats`, `test_is_trace_root`,
`test_top_level_service`, `test_disable` (and their setups), at `d05b1665bb775089be7f08f87f82eabf53de5968`.
The other methods and classes of the file are out of scope.

## Required

- [ ] Class decorated with `@scenarios.trace_stats_computation` and `@features.client_side_stats_supported`.
- [ ] Traffic in setup methods only: 5 × `GET /stats-unique`, 3 × `GET /stats-unique?code=204`; 1 × `GET /`.
- [ ] Test 1 reads the stats **the agent forwarded to the backend** (`interfaces.mocked_backend.get_stats` today,
      `agent.record.get_stats` in the new interface), filtered on the three resource names, not the library's
      `/v0.6/stats` payloads.
- [ ] Test 1 sums `Hits` and `TopLevelHits` per status code across entries: 200 → 5 and 5, 204 → 3 and 3; fails on
      any other status code; checks `Service == "weblog"` and `Type == "web"`; allows up to 4 entries.
- [ ] Test 2 has no setup method of its own (relies on test 1's traffic) and asserts some entry with
      `SpanKind == "server"` has `IsTraceRoot == 1`, on the same filtered stats.
- [ ] Test 3's setup waits (bounded) for the library to send a stats payload, after its request
      (`interfaces.library.wait_for_client_side_stats_payload()` today, `weblog.live.*` in the new interface, or a
      `wait_for` on `/v0.6/stats`).
- [ ] Test 3 reads the library's payloads on `/v0.6/stats` (what the library sent to the agent), asserts at least
      one, and `content["Service"] == "weblog"` on each.
- [ ] Test 4 is a method of the same class decorated with `@scenarios.default`, without a setup, asserting no
      library payload on `/v0.6/stats`.

## Optional / idiom

- The resource names as a class constant.
- `logger.debug` of the checked entries; failure messages.
- A comment on why up to 4 entries are accepted.

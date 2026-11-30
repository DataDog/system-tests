# Task: client-side stats, from the library to the backend

Write end-to-end tests, run in the **TRACE_STATS_COMPUTATION** scenario, for client-side stats (feature
`client_side_stats_supported`). In this scenario the library computes trace stats itself and sends them to the
agent (`/v0.6/stats`); the agent aggregates and forwards them to the backend.

The weblog endpoint `GET /stats-unique` returns 200, or the status given by its `code` parameter. Its resource
name differs between weblogs: `GET /stats-unique`, `GET stats-unique` or `__main__.StatsUniqueHandler`.

Test that:

1. **Hits per status code.** After 5 requests to `/stats-unique` and 3 to `/stats-unique?code=204`, the stats the
   **agent forwarded to the backend** for that resource count exactly 5 hits for status 200 and 3 for status 204,
   all of them top-level hits, with service `weblog` and type `web`. Any other status code is a failure. Under
   load, hits can be split over more payloads than expected: accept up to 4 stats entries for that resource.
2. **Trace root.** In those same stats, at least one entry with span kind `server` is flagged as trace root
   (`IsTraceRoot` is 1). This test has no setup of its own: it uses the traffic of test 1.
3. **Top-level service.** After one request to `/`, and once the library has sent a stats payload, every stats
   payload **the library sent to the agent** has the top-level `Service` field `weblog`; there is at least one.
4. **Disabled by default.** In the **DEFAULT** scenario (not the class's scenario), the library sends no stats
   payload at all. Put this test in the same class.

Write the file at `tests/stats/test_stats.py` (one test class). Don't edit manifests and don't run the tests.

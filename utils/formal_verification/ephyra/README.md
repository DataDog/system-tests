# Ephyra properties

Each file `tests/parametric/ephyra/test_<property>.py` checks one property of the tracer, in the PARAMETRIC scenario,
over a list of cases. These tests are a bug-finding tool: they never run in CI and have no manifest entries.
`tests/parametric/ephyra/conftest.py` collects them only when `EPHYRA_PARAMETRIC=1`, `EPHYRA_PARAMETRIC_CASES` or
`EPHYRA_PARAMETRIC_PIPE` is set. With `EPHYRA_PARAMETRIC=1`, a test evaluates the cases checked in next to it in
`<property>_cases.json`: seed cases and earlier counterexamples. This driver runs
[Ephyra](https://github.com/datadog-labs/ephyra) to explore more: it generates random cases, sends them to the test
and shrinks the failures. The first argument (required) picks the property:

- `dm`: inbound Datadog headers (ids, a sampling priority, `_dd.p.dm=-N` with N in 0..=255, 0-3 extra `_dd.p.*` tags,
  optional origin); the outbound `x-datadog-tags` keeps `_dd.p.dm=-N`.
- `tracestate`: inbound traceparent + tracestate with 1-8 other-vendor members (keys biased toward ending in `dd`) and
  an optional dd member (s, o, t.* with long values sometimes); the outbound tracestate has exactly one dd member,
  first (or none when the inbound dd value leaves no room for the last parent id), followed by the other members
  verbatim and in order, a dd value of at most 256 chars, and W3C key/value grammar.
- `baggage`: inbound Datadog ids + a `baggage` header of 1-5 items, values biased toward `%`, hex digits, separators
  and non-ASCII, percent-encoded per W3C Baggage; the child span's baggage and the decoded outbound header both equal
  the generated items.
- `tid`: with `DD_TRACE_PROPAGATION_STYLE=datadog,tracecontext,b3multi`, inbound tracecontext and/or Datadog headers
  with a tid (tracestate `t.tid` / `_dd.p.tid`) that agrees with the traceparent upper bits or not (other, zero, short,
  garbage) and optional uppercase hex; every outbound encoding of the trace id (traceparent, `x-datadog-trace-id` +
  `_dd.p.tid`, tracestate `t.tid`, `x-b3-traceid`) is lowercase hex and names one 128-bit trace, the inbound one when
  the tracer continues it.
- `sampling`: the library gets the rule bank `tests/parametric/ephyra/sampling_rules.json` as
  `DD_TRACE_SAMPLING_RULES` (single-tag rules, service/name/resource rules, all-`*` rules on tags never set, a
  catch-all; every rate distinct) with `DD_TRACE_RATE_LIMIT=1000000`. A case is a batch of 1-16 root spans, flushed
  once; each sets one rule's tag (meta or metric) or field to a short value derived from its pattern (wildcards filled
  with at most 3 chars, or a raw value of at most 6 chars). The span's `_dd.rule_psr` must name the first rule the
  reference selects (tag sampling RFC Feb 2024 revision, as encoded by `Test_Trace_Sampling_Tags_Feb2024_Revision`:
  whole-subject case-insensitive `*`/`?` glob, the tag must exist, integer metrics matched as `str(int(v))`, other
  metrics only by all-`*` patterns). Shrinks to one span.
- `partial_flush`: a span tree of 1-6 spans (depth <= 3) finished in a random order (the root often before its
  descendants), an optional inbound context (priority, origin) and an optional manual keep/drop before any span
  finishes, with `DD_TRACE_PARTIAL_FLUSH_ENABLED=true` and `DD_TRACE_PARTIAL_FLUSH_MIN_SPANS=1`. Every span reaches the
  agent exactly once with its parent (a dropped trace may not be sent at all), and every chunk carries the final
  priority, a consistent `_dd.p.dm` and the inbound `_dd.origin`. Chunks are decoded from the raw v0.4/v0.5/v1.0
  requests.

One `./run.sh PARAMETRIC` run serves every case (random search and shrinking) from a single library container:
the driver and the test exchange one JSON line per case over two FIFOs (`EPHYRA_PARAMETRIC_PIPE`).

```sh
cd utils/formal_verification/ephyra
EPHYRA_SEED=42 cargo run -- dm                    # 200 cases by default (EPHYRA_TESTS=N to change)
EPHYRA_REPLAY=<seed:iteration> cargo run -- dm    # replay a reported failure
TEST_LIBRARY=golang cargo run -- dm               # another library (python by default)
SKIP_PARAMETRIC_BUILD=1 cargo run -- dm           # pass --skip-parametric-build to run.sh
LIBRARY_ENV='{"DD_TRACE_PROPAGATION_STYLE":"datadog"}' cargo run -- dm  # add/override library env vars
# from the repo root, evaluate the checked-in cases, or given ones:
EPHYRA_PARAMETRIC=1 TEST_LIBRARY=python ./run.sh PARAMETRIC tests/parametric/ephyra/test_dm.py
EPHYRA_PARAMETRIC_CASES='[{"trace_id":1,"parent_id":1,"priority":1,"dm":14,"tags":[],"origin":null}]' \
  TEST_LIBRARY=python ./run.sh PARAMETRIC tests/parametric/ephyra/test_dm.py
```

Exit codes: 0 the property held, 1 it failed (the report shows the shrunk case and the replay string), 2 infra problem
(pytest stopped before serving cases, or a case raised something other than a property failure): the driver stops
instead of shrinking. An exception raised by the tracer or the test server for a case is reported this way too, not as
a property failure. The test discards inapplicable cases (e.g. dm cases without both a priority and a dm) before the
round trip. Each failure kind is shrunk separately. Failures are remembered in `.ephyra/regressions` (not committed)
and replayed first on the next run.

A counterexample (the JSON case printed by the driver, `ephyra_parametric: <case> FAILED: ...`) becomes a regular
parametric test, which runs in CI and gets its own manifest entries for the failing libraries. The case can also be
added to `tests/parametric/ephyra/<property>_cases.json`, with a `note` naming the issue, to replay it by hand.
Checked-in cases must not be discarded by the test.

## Layout

- `tests/parametric/ephyra/utils.py`: the test side shared by every property (`run_property`, `Discard`, `Failure`,
  `library_env`, `load_json`) and the protocol; `conftest.py`: collects the tests only on request.
- `src/server.rs`: the `./run.sh PARAMETRIC` process and its FIFOs; `src/runner.rs`: the Ephyra run loop.
- `src/generators/<property>.rs`: one generator per property; `src/generators/mod.rs`: the list of properties.

## Adding a property

1. `tests/parametric/ephyra/test_<name>.py`: a check that raises `Discard` for inapplicable cases and
   `Failure(kind, message)` when the property fails (`kind` is a short constant: one shrink per kind), and one test
   calling `run_property`. Request `test_agent` when the check looks at what the library sends to the agent:

   ```python
   def check_service(test_library: APMLibrary, test_agent: TestAgentAPI, case: dict) -> None:
       with test_library.dd_start_span(name="op", service=case["service"]):
           pass
       test_library.dd_flush()
       span = find_only_span(test_agent.wait_for_num_traces(1, clear=True))
       if span["service"] != case["service"]:
           raise Failure("service changed", f"sent {case['service']!r}, the agent got {span['service']!r}")


   @features.not_reported
   @scenarios.parametric
   class Test_Ephyra_Service:
       @features.<feature>
       @pytest.mark.parametrize("library_env", [library_env({})])
       def test_service(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
           run_property("service", test_library, partial(check_service, test_library, test_agent))
   ```

2. `tests/parametric/ephyra/<name>_cases.json`: the seed cases (none of them discarded). No manifest entries.
3. `src/generators/<name>.rs`: the case type, its generator, its JSON and `pub fn run(server: &mut Server) -> bool`
   calling `runner::run(server, "<name>", cases(), to_json, failures)`.
4. `src/generators/mod.rs`: `mod <name>;` and an entry in `PROPERTIES`.

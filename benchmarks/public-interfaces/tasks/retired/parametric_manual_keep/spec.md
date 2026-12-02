# Task: manual keep overrides an upstream drop decision

Write a parametric test, run in the **PARAMETRIC** scenario, for manual sampling
(`ensure_that_sampling_is_consistent_across_languages` feature).

Manual keep must take precedence over any other sampling decision, including a drop decision
received from upstream.

Configure the library with Datadog propagation only, automatic sampling disabled (sample rate 0
and a single sampling rule with rate 0), and client-side stats computation disabled (so that
dropped traces are still sent to the agent).

Test that:

- The library extracts Datadog headers carrying trace id `1212121212121212121`, parent id
  `34343434` and a drop decision (sampling priority `0`).
- A span (name, service and resource of your choice) started as a child of that extracted
  context, and manually kept before it finishes, is sent to the agent as a single-span trace.
- That span keeps the extracted trace id and parent id.
- Its sampling priority is "user keep" (`2`), and its decision maker tag (`_dd.p.dm`) is the
  manual mechanism (`-4`).

Write the file at `tests/parametric/test_sampling_manual.py`. Don't edit manifests and don't run
the tests.

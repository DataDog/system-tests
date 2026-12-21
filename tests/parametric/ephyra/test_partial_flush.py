"""Ephyra property partial_flush.

With partial flush on (DD_TRACE_PARTIAL_FLUSH_MIN_SPANS=1), every span reaches the agent exactly once
with its parent, and every chunk carries the final sampling priority (on its first span that has one), `_dd.p.dm`
(consistent across chunks) and the inbound `_dd.origin`.

case {"parents": [index, ...], "finish": [index, ...], "inbound": null | {"priority", "origin"},
"manual": null | ["keep" | "drop", index]}: span i > 0 is a child of span parents[i-1], span 0 (the root) of the
inbound context if any; all spans start, then `manual` applies, then spans finish in `finish` order. A dropped
trace may also not be sent at all.
"""

import contextlib
from functools import partial
from typing import Any

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Failure, library_env, run_property, trace_chunks
from utils import TestAgentAPI, features, pytest, scenarios
from utils.dd_constants import SamplingPriority
from utils.docker_fixtures.spec.trace import ORIGIN, SAMPLING_DECISION_MAKER_KEY, SAMPLING_PRIORITY_KEY


INBOUND_PARENT = 987654321


def check_partial_flush(test_library: APMLibrary, test_agent: TestAgentAPI, case: dict) -> None:
    parents, inbound = case["parents"], case["inbound"]
    manual, manual_index = case["manual"] or ("", 0)
    test_agent.clear()
    root_parent = None
    if inbound is not None:
        headers = [("x-datadog-trace-id", "1234567890123"), ("x-datadog-parent-id", str(INBOUND_PARENT))]
        if inbound["priority"] is not None:
            headers.append(("x-datadog-sampling-priority", str(inbound["priority"])))
        if inbound["origin"] is not None:
            headers.append(("x-datadog-origin", inbound["origin"]))
        root_parent = test_library.dd_extract_headers(headers)
    spans: list[Any] = []
    for i in range(len(parents) + 1):
        parent = root_parent if i == 0 else spans[parents[i - 1]].span_id
        # entered, never exited: spans finish below in the generated order
        spans.append(test_library.dd_start_span(name=f"s{i}", parent_id=parent).__enter__())
    if manual:
        (spans[manual_index].manual_keep if manual == "keep" else spans[manual_index].manual_drop)()
    for i in case["finish"]:
        spans[i].finish()
    test_library.dd_flush()

    inbound_priority = inbound["priority"] if inbound is not None else None
    # a manual drop over an inbound priority is left unchecked: Java keeps the inbound priority (not partial flush)
    expected_priority = {
        "keep": SamplingPriority.USER_KEEP,
        "drop": SamplingPriority.USER_REJECT if inbound_priority is None else None,
    }.get(manual, inbound_priority)
    # a dropped trace may be dropped by the tracer (client-side stats): don't wait long for it
    dropped = manual == "drop" or (expected_priority is not None and expected_priority <= 0)

    trace_id = int(spans[0].trace_id) & (2**64 - 1)
    ids = {f"s{i}": int(span.span_id) for i, span in enumerate(spans)}

    def case_chunks() -> list[list[dict[str, Any]]]:
        # every inbound case continues the same trace id: chunks of an earlier case are told apart by span ids
        return [
            c
            for c in trace_chunks(test_agent)
            if c and c[0]["trace_id"] == trace_id and all(span["span_id"] in ids.values() for span in c)
        ]

    with contextlib.suppress(ValueError):  # missing or duplicated spans: told apart from the chunks below
        test_agent.wait_for_num_spans(len(spans), wait_loops=15 if dropped else 50)
    test_library.dd_flush()  # a duplicate would be sent by now
    chunks = case_chunks()

    names = [[span["name"] for span in chunk] for chunk in chunks]
    context = f"chunks {names}"
    received = sorted(span["name"] for chunk in chunks for span in chunk)
    if len(set(received)) != len(received):
        raise Failure("span received twice", context)
    if not received and dropped:
        return
    if len(received) != len(spans):
        others = {c[0]["trace_id"] for c in trace_chunks(test_agent) if c} - {trace_id}
        raise Failure("span not received", f"{context}, trace id {trace_id}, other trace ids {others}")
    for chunk in chunks:
        for span in chunk:
            i = int(span["name"][1:])
            expected = (INBOUND_PARENT if inbound else 0) if i == 0 else ids[f"s{parents[i - 1]}"]
            if span["span_id"] != ids[span["name"]] or span.get("parent_id", 0) != expected:
                raise Failure("span or parent id changed", f"{span['name']}: {span['span_id']}/{span.get('parent_id')}")

    def first(chunk: list[dict[str, Any]], key: str, field: str) -> Any:  # noqa: ANN401
        return next((span[field][key] for span in chunk if key in span.get(field, {})), None)

    priorities = [first(chunk, SAMPLING_PRIORITY_KEY, "metrics") for chunk in chunks]
    context += f", priorities {priorities}"
    if None in priorities:
        raise Failure("chunk without a sampling priority", context)
    if len(set(priorities)) != 1 or (expected_priority is not None and priorities[0] != expected_priority):
        raise Failure("chunk priority is not the final decision", f"expected {expected_priority}, {context}")
    dms = [first(chunk, SAMPLING_DECISION_MAKER_KEY, "meta") for chunk in chunks]
    context += f", dm {dms}"
    tracer_decided = inbound_priority is None or manual == "keep"
    if len(set(dms)) != 1 or (dms[0] is None and tracer_decided and priorities[0] > 0):
        raise Failure("chunk _dd.p.dm missing or inconsistent", context)
    if inbound is not None and inbound["origin"] is not None:
        origins = [first(chunk, ORIGIN, "meta") for chunk in chunks]
        if any(origin != inbound["origin"] for origin in origins):
            raise Failure("chunk without the inbound _dd.origin", f"{context}, origins {origins}")


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Partial_Flush:
    @features.partial_flush
    @pytest.mark.parametrize(
        "library_env",
        [library_env({"DD_TRACE_PARTIAL_FLUSH_ENABLED": "true", "DD_TRACE_PARTIAL_FLUSH_MIN_SPANS": "1"})],
    )
    def test_partial_flush(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        run_property("partial_flush", test_library, partial(check_partial_flush, test_library, test_agent))

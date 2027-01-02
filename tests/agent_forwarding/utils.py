# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026 Datadog, Inc.

from typing import Any

from utils import interfaces, logger


def _normalize(value: Any) -> Any:  # noqa: ANN401
    """A numeric tag can be an int, a float or a string, depending on the payload format"""
    if isinstance(value, float) and value.is_integer():
        value = int(value)

    return str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value


def assert_tags_forwarded(*tags: str) -> None:
    """Assert that trace-agent forwards the given tags with the value reported by the library.

    It looks at every root span of the scenario that reached the mocked backend. A given request can't be required
    there, as trace-agent legitimately drops P0 traces, but each tag must have been compared at least once.
    """
    forwarded_spans = {
        (trace.trace_id_as_int, int(span["spanID"])): span
        for _, trace in interfaces.mocked_backend.get_traces()
        for span in trace.spans
    }
    compared = dict.fromkeys(tags, 0)

    for trace, library_span in interfaces.library.get_root_spans():
        agent_span = forwarded_spans.get((trace.trace_id_as_int, int(library_span["span_id"])))
        if agent_span is None:
            continue

        for tag in tags:
            expected = library_span.meta.get(tag, library_span.metrics.get(tag))
            if expected is None:
                continue

            if tag == "span.kind":
                # server in legacy payloads, SPAN_KIND_SERVER in v1 payloads
                actual = agent_span.get_span_kind().removeprefix("SPAN_KIND_").lower()
            elif tag == "component" and "componentRef" in agent_span:
                # v1 payloads promote it to a span field
                actual = agent_span["componentRef"]
            else:
                actual = agent_span.get_tag(tag, agent_span.metrics.get(tag))

            assert _normalize(actual) == _normalize(expected), (
                f"trace-agent forwarded {tag}={actual!r} instead of {expected!r} "
                f"({trace.log_filename} -> {agent_span.trace.log_filename})"
            )
            compared[tag] += 1

    logger.info(f"Root spans compared between library and mocked_backend: {compared}")
    for tag, count in compared.items():
        assert count > 0, f"No root span carrying {tag} has been forwarded by trace-agent, nothing was validated"

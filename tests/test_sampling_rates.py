# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

from collections import defaultdict
from collections.abc import Generator
import csv
from random import randint, seed
from typing import Any
from urllib.parse import urlparse

from utils import weblog, interfaces, context, scenarios, features, logger
from utils.dd_constants import SamplingPriority
from utils.dd_types import DataDogAgentTrace, DataDogLibrarySpan, DataDogLibraryTrace

"""Those are the constants used by the sampling algorithm in all the tracers

See https://datadoghq.atlassian.net/wiki/spaces/APM/pages/2564915820/Trace+Ingestion+Mechanisms#From-sampling-rate-to-sampling-decision
"""
SAMPLING_MODULO = 2**64
SAMPLING_KNUTH_FACTOR = 1111111111111111111
MAX_UINT64 = 2**64 - 1


def get_trace_request_path(root_span: DataDogLibrarySpan) -> str | None:
    if root_span.get("type") != "web":
        return None

    url = root_span["meta"].get("http.url")

    if url is None:
        return None

    return urlparse(url).path


def assert_all_traces_requests_forwarded(paths: list[str] | set[str]) -> None:
    path_to_logfile = {}

    # get_root_spans() yields nothing when no root span was collected. Report that explicitly instead
    # of letting it surface as "every path is missing" below.
    root_spans = list(interfaces.library.get_root_spans())
    assert root_spans, "Expected at least one root span"

    for trace, span in root_spans:
        path = get_trace_request_path(span)
        path_to_logfile[path] = trace.data["log_filename"]

    has_error = False
    for path in paths:
        if path in path_to_logfile:
            logger.debug(f"{path}: {path_to_logfile[path]}")
        else:
            logger.error(f"{path}: not transmitted")
            has_error = True

    if has_error:
        raise ValueError("Some path has not been transmitted")


def priority_should_be_kept(sampling_priority: int | SamplingPriority) -> bool:
    """Returns if a given sampling priority means its trace has to be kept.

    See https://datadoghq.atlassian.net/wiki/spaces/APM/pages/2564915820/Trace+Ingestion+Mechanisms
    """

    return sampling_priority in (SamplingPriority.AUTO_KEEP, SamplingPriority.USER_KEEP)


def _is_rescued_by_agent_sampler(trace: DataDogAgentTrace) -> bool:
    """Returns True if trace-agent kept/forwarded a dropped trace via an agent-side sampler
    (rare sampler, error sampler, ETS, or single-span/analytics extraction).
    """
    if isinstance(trace.raw_trace, dict) and (
        trace.raw_trace.get("droppedTrace") or trace.raw_trace.get("dropped_trace")
    ):
        return True

    for span in trace.spans:
        if any(
            span.metrics.get(key) is not None
            for key in (
                "_dd.rare",
                "_dd.errors_sr",
                "_dd.error_tracking_standalone.error",
                "_dd.no_p_sr",
                "_dd.prob_sr",
            )
        ):
            return True

    return False


def _trace_has_keep_priority(trace: DataDogAgentTrace) -> bool:
    return any(
        (priority := span.get_sampling_priority()) is not None and priority_should_be_kept(priority)
        for span in trace.spans
    )


def trace_should_be_kept(sampling_rate: float, trace_id: int):
    """Given a trace_id and a sampling rate, returns if a trace should be kept.

    Reference algorithm described in the priority sampling RFC
    https://github.com/DataDog/architecture/blob/master/rfcs/apm/integrations/priority-sampling/rfc.md
    """

    return ((trace_id * SAMPLING_KNUTH_FACTOR) % SAMPLING_MODULO) <= (sampling_rate * MAX_UINT64)


def generate_request_id() -> Generator[int, Any, Any]:
    i = 0
    while True:
        i += 1
        yield i


request_id_gen = generate_request_id()


@scenarios.sampling
@features.twl_customer_controls_ingestion_dd_trace_sampling_rules
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SamplingRates:
    """Rate at which traces are sampled is the actual sample rate"""

    TOTAL_REQUESTS = 2_000

    def setup_sampling_rates(self):
        self.paths = []
        for i in range(self.TOTAL_REQUESTS):
            p = f"/sample_rate_route/{i}"
            self.paths.append(p)
            weblog.get(p)

    def test_sampling_rates(self):
        """Basic test"""
        assert_all_traces_requests_forwarded(self.paths)

        # test sampling
        sampled_count = {True: 0, False: 0}

        for trace, root_span in interfaces.library.get_root_spans():
            sampling_priority = root_span.get_sampling_priority()
            assert sampling_priority is not None, f"_sampling_priority_v1 is missing in {trace.log_filename}"
            sampled_count[priority_should_be_kept(sampling_priority)] += 1

        trace_count = sum(sampled_count.values())
        # Kept count ~ Binomial(n, p), std_dev = sqrt(n * p * (1 - p)). The tolerance band spans
        # std_devs standard deviations: wide enough a correct tracer virtually never fails on noise.
        std_devs = 5
        std_dev = (trace_count * context.tracer_sampling_rate * (1.0 - context.tracer_sampling_rate)) ** (1 / 2)
        tolerance = std_devs * std_dev
        # E = n * p
        expectation = context.tracer_sampling_rate * trace_count
        if not expectation - tolerance <= sampled_count[True] <= expectation + tolerance:
            raise ValueError(
                f"Sampling rate {context.tracer_sampling_rate}: expected ~{expectation}/{trace_count} kept, "
                f"got {sampled_count[True]}/{trace_count}, outside the +-{tolerance} ({std_devs} std_dev) band. "
                "Probabilistic; rerun, and if it repeats the sampling rate is off."
            )

        agent_traces = list(interfaces.mocked_backend.get_traces())
        assert agent_traces, "Expected trace-agent to forward kept traces to mocked_backend"
        for _, agent_trace in agent_traces:
            assert _trace_has_keep_priority(agent_trace) or _is_rescued_by_agent_sampler(agent_trace), (
                f"trace-agent forwarded an unrescued dropped trace {agent_trace.trace_id} in {agent_trace.log_filename}"
            )


@scenarios.sampling
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SamplingDecisions:
    """Sampling configuration"""

    def setup_sampling_decision(self):
        # Generate enough traces to have a high chance to catch sampling problems
        self.requests = [weblog.get(f"/sample_rate_route/{next(request_id_gen)}") for _ in range(30)]

    def test_sampling_decision(self):
        """Verify that traces are sampled following the sample rate"""

        def validator(trace: DataDogLibraryTrace, root_span: DataDogLibrarySpan):
            sampling_priority = root_span.get_sampling_priority()
            if sampling_priority is None:
                raise ValueError(
                    f"Message: {trace.log_filename}:"
                    "Metric _sampling_priority_v1 should be set on traces that with sampling decision"
                )

            sampling_decision = priority_should_be_kept(sampling_priority)
            expected_decision = trace_should_be_kept(context.tracer_sampling_rate, trace.trace_id_as_int)
            if sampling_decision != expected_decision:
                if sampling_decision and root_span["meta"].get("_dd.p.dm") == "-5":
                    # If the decision maker is set to -5, it means that the trace has been sampled due
                    # to AppSec, it should not impact this test and should be ignored.
                    # In this case it is most likely the Healthcheck as it is the first request
                    # and AppSec WAF always samples the first request.
                    return
                raise ValueError(
                    f"Trace id {root_span['trace_id']}, sampling priority {sampling_priority}, "
                    f"sampling decision {sampling_decision} differs from the expected {expected_decision}"
                )

        # get_root_spans() yields nothing when no root span was collected, so the validator below
        # would never run without this guard
        root_spans = [
            (request, trace, root_span)
            for request in self.requests
            for trace, root_span in interfaces.library.get_root_spans(request=request)
        ]
        assert root_spans, "Expected at least one root span"

        for request, trace, root_span in root_spans:
            validator(trace, root_span)

            sampling_priority = root_span.get_sampling_priority()
            assert sampling_priority is not None
            agent_traces = [agent_trace for _, agent_trace in interfaces.mocked_backend.get_traces(request=request)]
            if priority_should_be_kept(sampling_priority):
                assert any(
                    agent_trace.trace_id_as_int == trace.trace_id_as_int and _trace_has_keep_priority(agent_trace)
                    for agent_trace in agent_traces
                ), f"Expected trace-agent to forward kept trace {trace.trace_id_as_int} for {request.get_rid()}"
            else:
                for agent_trace in agent_traces:
                    assert _is_rescued_by_agent_sampler(agent_trace), (
                        f"Expected trace-agent to drop P0 trace {agent_trace.trace_id} for {request.get_rid()}, "
                        f"but it was forwarded without an agent sampler rescue in {agent_trace.log_filename}"
                    )


@scenarios.sampling
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SamplingDecisionAdded:
    def setup_sampling_decision_added(self):
        seed(1)  # stay deterministic

        self.traces = [{"trace_id": randint(1, MAX_UINT64), "parent_id": randint(1, MAX_UINT64)} for _ in range(20)]

        for trace in self.traces:
            weblog.get(
                f"/sample_rate_route/{next(request_id_gen)}",
                headers={"x-datadog-trace-id": str(trace["trace_id"]), "x-datadog-parent-id": str(trace["parent_id"])},
            )

    def test_sampling_decision_added(self):
        """Verify that the distributed traces without sampling decisions have a sampling decision added"""

        traces = {trace["parent_id"]: trace for trace in self.traces}
        parent_ids = set(traces.keys())
        spans = []

        for data, trace in interfaces.library.get_traces():
            for span in trace:
                if span.get("parent_id") not in parent_ids:
                    continue

                expected_trace_id = traces[span["parent_id"]]["trace_id"]
                spans.append(span)

                assert trace.trace_id_equals(expected_trace_id), (
                    f"Message: {data['log_filename']}: If parent_id matches, "
                    f"trace_id should match too expected trace_id {expected_trace_id} "
                    f"span trace_id : {span['trace_id']}, span parent_id : {span['parent_id']}",
                )

                sampling_priority = span.get_sampling_priority()

                assert sampling_priority is not None, (
                    f"Message: {data['log_filename']}: sampling priority should be set on span {span['span_id']}",
                )

        if len(spans) != len(traces):
            raise ValueError(f"Didn't see all requests, expecting {len(traces)}, saw {len(spans)}")


@scenarios.sampling
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SamplingDeterminism:
    def setup_sampling_determinism(self):
        seed(0)  # stay deterministic

        self.traces_determinism = [
            {"trace_id": randint(1, MAX_UINT64), "parent_id": randint(1, MAX_UINT64)} for _ in range(20)
        ]

        # Send requests with the same trace and parent id twice
        for _ in range(2):
            for trace in self.traces_determinism:
                weblog.get(
                    f"/sample_rate_route/{next(request_id_gen)}",
                    headers={
                        "x-datadog-trace-id": str(trace["trace_id"]),
                        "x-datadog-parent-id": str(trace["parent_id"]),
                    },
                )

    def test_sampling_determinism(self):
        """Verify that the way traces are sampled are at least deterministic on trace and span id"""

        traces = {trace["parent_id"]: trace for trace in self.traces_determinism}
        sampling_decisions_per_trace_id = defaultdict(list)

        for data, trace in interfaces.library.get_traces():
            for span in trace:
                if span.get("parent_id") not in traces:
                    continue

                expected_trace_id = traces[span["parent_id"]]["trace_id"]
                sampling_priority = span.get_sampling_priority()
                sampling_decisions_per_trace_id[expected_trace_id].append(sampling_priority)

                assert span.trace_id_equals(expected_trace_id), (
                    f"Message: {data['log_filename']}: If parent_id matches, "
                    f"trace_id should match too expected trace_id {expected_trace_id} "
                    f"span trace_id : {span['trace_id']}, span parent_id : {span['parent_id']}",
                )

                assert sampling_priority is not None, (
                    f"Message: {data['log_filename']}: sampling priority should be set"
                )

        for trace_id, decisions in sampling_decisions_per_trace_id.items():
            if len(decisions) < 2:
                continue

            if not all(d == decisions[0] for d in decisions):
                raise ValueError(f"Sampling decisions are not deterministic for trace_id {trace_id}: {decisions}")


@scenarios.sampling
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SampleRateFunction:
    @staticmethod
    def _load_csv_sampling_decisions() -> list[tuple[int, float, SamplingPriority]]:
        cases = []
        with open("tests/fixtures/sampling_rates.csv", newline="", encoding="utf-8") as csv_file:
            r = csv.reader(csv_file)
            for row in r:
                trace_id, sampling_rate, sampling_priority = (int(row[0]), float(row[1]), SamplingPriority(int(row[2])))
                if sampling_rate != context.tracer_sampling_rate:
                    # This test can only run on an app with a static sampling rate (default: 0.5).
                    logger.warning(
                        "skipped fixture trace_id:%s because of sampling rate different from %s",
                        trace_id,
                        sampling_rate,
                    )
                    continue
                # Check that the input .csv is valid according to this test's implementation of trace_should_be_kept.
                assert priority_should_be_kept(sampling_priority) is trace_should_be_kept(sampling_rate, trace_id)
                cases.append((trace_id, sampling_rate, sampling_priority))
        return cases

    def setup_sample_rate_function(self):
        self.requests_expected_decision = []

        for trace_id, _, sampling_priority in self._load_csv_sampling_decisions():
            sampling_decision = priority_should_be_kept(sampling_priority)
            # The value of the parent_id doesn't matter.
            parent_id = trace_id
            # Each request hits a different URL to help troubleshooting, it isn't required for the test.
            req = weblog.get(
                f"/sample_rate_route/{next(request_id_gen)}",
                headers={"x-datadog-trace-id": str(trace_id), "x-datadog-parent-id": str(parent_id)},
            )
            # Map request results so that the test can validate them.
            self.requests_expected_decision.append((req, sampling_decision))

    def test_sample_rate_function(self):
        """Tests the sampling decision follows the one from the sampling function specification."""

        for req, expected_sampling_decision in self.requests_expected_decision:
            # Ensure the request succeeded, any failure would make the test incorrect.
            assert req.status_code == 200, "Call to /sample_rate_route/:i failed"

            for data, _, span in interfaces.library.get_spans(request=req):
                # Validate the sampling decision
                trace_id = span["trace_id"]
                sampling_priority = span.get_sampling_priority()
                logger.info(f"Trying to validate trace_id:{trace_id} from {data['log_filename']}")
                logger.info(f"Sampling priority: {sampling_priority}")
                assert sampling_priority is not None, (
                    f"trace_id={trace_id}: Root span has no sampling priority attached"
                )
                actual_sampling_decision = priority_should_be_kept(sampling_priority)
                assert priority_should_be_kept(sampling_priority) is expected_sampling_decision, (
                    f"trace_id={trace_id}, sampling_priority={sampling_priority}, expected_sampling_decision={expected_sampling_decision}, actual_sampling_decision={actual_sampling_decision}"
                )
                break
            else:
                raise ValueError(f"Did not receive spans for req:{req.request}")

            agent_traces = [agent_trace for _, agent_trace in interfaces.mocked_backend.get_traces(request=req)]
            if expected_sampling_decision:
                assert any(_trace_has_keep_priority(agent_trace) for agent_trace in agent_traces), (
                    f"Expected trace-agent to forward kept trace for req {req.get_rid()}"
                )
            else:
                for agent_trace in agent_traces:
                    assert _is_rescued_by_agent_sampler(agent_trace), (
                        f"Expected trace-agent to drop P0 trace {agent_trace.trace_id} for req {req.get_rid()}"
                    )

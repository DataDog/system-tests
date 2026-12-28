# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

import time

from utils import weblog, interfaces, scenarios, features, logger
from utils.proxy.mocked_response import SequentialJsonMockedTracerResponse, send_mocked_tracer_responses


LOW_RATE = 0.1
HIGH_RATE = 1.0


@scenarios.sampling_rate_capping
@features.ensure_that_sampling_is_consistent_across_languages
class Test_SamplingRateCappedIncrease:
    """When the agent returns a new higher sampling rate, the tracer should not jump directly
    to the new rate. Instead, it should cap increases to 2x per flush interval, ramping up
    gradually (e.g. 0.1 -> 0.2 -> 0.4 -> 0.8 -> 1.0).
    """

    NUM_LOW_RATE_RESPONSES = 3
    NUM_HIGH_RATE_RESPONSES = 30

    def setup_sampling_rate_capped_increase(self):
        low_rate_response = {"rate_by_service": {"service:,env:": LOW_RATE}}
        high_rate_response = {"rate_by_service": {"service:,env:": HIGH_RATE}}

        sequence = [low_rate_response] * self.NUM_LOW_RATE_RESPONSES + [
            high_rate_response
        ] * self.NUM_HIGH_RATE_RESPONSES

        # Send mocks for both trace endpoints in one call to avoid overwriting
        mocks = [
            SequentialJsonMockedTracerResponse(path="/v0.4/traces", mocked_json_sequence=sequence),
            SequentialJsonMockedTracerResponse(path="/v0.5/traces", mocked_json_sequence=sequence),
            SequentialJsonMockedTracerResponse(path="/v1.0/traces", mocked_json_sequence=sequence),
        ]
        send_mocked_tracer_responses(mocks)

        # Generate initial traffic until the tracer picks up the low rate
        for i in range(40):
            weblog.get(f"/sample_rate_route/{i}")

        # Wait for a span with the low agent_psr to appear
        def wait_for_low_rate(_data: dict) -> bool:
            for _, span in interfaces.library.get_root_spans():
                agent_psr = span.get("metrics", {}).get("_dd.agent_psr")
                if agent_psr is not None and abs(agent_psr - LOW_RATE) < 0.01:
                    return True
            return False

        interfaces.library.wait_for(wait_for_low_rate, timeout=30)

        # Record how many spans exist before the ramp-up phase
        self.spans_before_ramp = sum(1 for _ in interfaces.library.get_root_spans())

        # Generate traffic in bursts to trigger multiple flush cycles during ramp-up
        # Each burst sends requests, then sleeps to allow the tracer to flush and receive
        # the next mocked response, which should trigger a capped rate increase.
        request_idx = 100
        for _ in range(10):
            for _j in range(20):
                weblog.get(f"/sample_rate_route/{request_idx}")
                request_idx += 1
            time.sleep(2)

        # Wait for a span with the high rate that appeared AFTER the low-rate phase
        def wait_for_high_rate_after_ramp(_data: dict) -> bool:
            for idx, (_, span) in enumerate(interfaces.library.get_root_spans()):
                if idx < self.spans_before_ramp:
                    continue
                agent_psr = span.get("metrics", {}).get("_dd.agent_psr")
                if agent_psr is not None and abs(agent_psr - HIGH_RATE) < 0.01:
                    return True
            return False

        interfaces.library.wait_for(wait_for_high_rate_after_ramp, timeout=40)

    def test_sampling_rate_capped_increase(self):
        """Verify that the tracer ramps up sampling rate gradually instead of jumping directly."""
        # Only look at spans from AFTER the low-rate phase to avoid the default 1.0 at startup
        agent_psr_values = set()
        kept_post_ramp_rates: dict[int, float] = {}

        for idx, (trace, span) in enumerate(interfaces.library.get_root_spans()):
            if idx < self.spans_before_ramp:
                continue
            agent_psr = span.get("metrics", {}).get("_dd.agent_psr")
            if agent_psr is not None:
                rounded = round(agent_psr, 4)
                agent_psr_values.add(rounded)
                priority = span.get_sampling_priority()
                if priority is not None and priority > 0:  # AUTO_KEEP (1) or USER_KEEP (2)
                    kept_post_ramp_rates[trace.trace_id_as_int] = rounded

        logger.info(f"Observed _dd.agent_psr values (ramp phase): {sorted(agent_psr_values)}")

        assert any(abs(v - LOW_RATE) < 0.01 for v in agent_psr_values), (
            f"Expected to see the low rate ({LOW_RATE}) in _dd.agent_psr values: {sorted(agent_psr_values)}"
        )
        assert any(abs(v - HIGH_RATE) < 0.01 for v in agent_psr_values), (
            f"Expected to see the high rate ({HIGH_RATE}) in _dd.agent_psr values: {sorted(agent_psr_values)}"
        )

        # Key assertion: at least one intermediate value strictly between LOW_RATE and HIGH_RATE
        intermediate_values = [v for v in agent_psr_values if LOW_RATE + 0.01 < v < HIGH_RATE - 0.01]
        assert len(intermediate_values) > 0, (
            f"Expected at least one intermediate _dd.agent_psr value between {LOW_RATE} and {HIGH_RATE}, "
            f"but only saw: {sorted(agent_psr_values)}. "
            "The tracer should cap sampling rate increases to 2x per interval, not jump directly."
        )

        assert kept_post_ramp_rates, "Expected at least one kept post-ramp trace with _dd.agent_psr"
        matched_backend_traces = 0
        for _, agent_trace in interfaces.mocked_backend.get_traces():
            expected_rate = kept_post_ramp_rates.get(agent_trace.trace_id_as_int)
            if expected_rate is None:
                continue
            matched_backend_traces += 1
            backend_rates = [
                round(agent_psr, 4)
                for span in agent_trace.spans
                if (agent_psr := span.metrics.get("_dd.agent_psr")) is not None
            ]
            assert any(abs(rate - expected_rate) < 0.0001 for rate in backend_rates), (
                f"Expected trace-agent to preserve _dd.agent_psr={expected_rate} on kept post-ramp trace "
                f"{agent_trace.trace_id}, got {backend_rates}"
            )
        assert matched_backend_traces > 0, (
            "Expected trace-agent to forward kept post-ramp traces with _dd.agent_psr to mocked_backend"
        )

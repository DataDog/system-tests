# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2026 Datadog, Inc.

from utils import context_propagation as cp
from utils import pytest, scenarios


@scenarios.test_the_test
class Test_ContextPropagationHelpers:
    def test_make_propagation_case_deterministic_and_valid(self):
        case = cp.make_propagation_case("http-basic")
        assert case == cp.make_propagation_case("http-basic")
        assert len(case.trace_id) == 32
        assert len(case.parent_id) == 16
        assert case.traceparent == f"00-{case.trace_id}-{case.parent_id}-01"
        assert int(case.dd_trace_id_low) == int(case.trace_id[16:], 16)
        assert int(case.dd_parent_id_dec) == int(case.parent_id, 16)

    def test_normalize_headers_shapes(self):
        assert cp.normalize_headers({"Traceparent": "00-a-b-01", "Baggage": ["k=v", "x=y"]}) == {
            "traceparent": ["00-a-b-01"],
            "baggage": ["k=v", "x=y"],
        }
        assert cp.normalize_headers([{"key": "Baggage", "value": "a=1"}, {"name": "X-Custom", "value": "2"}]) == {
            "baggage": ["a=1"],
            "x-custom": ["2"],
        }

    def test_traceparent_assertions(self):
        case = cp.make_propagation_case("tp")
        new_span = "1234567890abcdef"
        assert new_span != case.parent_id
        cp.assert_traceparent({"traceparent": [f"00-{case.trace_id}-{new_span}-01"]}, case)
        # Accept additional W3C trace-flags bits (e.g. random bit 0x02 -> 03) when sampled bit matches.
        cp.assert_traceparent({"traceparent": [f"00-{case.trace_id}-{new_span}-03"]}, case)

        with pytest.raises(AssertionError, match="sampled bit"):
            cp.assert_traceparent({"traceparent": [f"00-{case.trace_id}-{new_span}-00"]}, case)

        with pytest.raises(AssertionError, match="new child span_id"):
            cp.assert_traceparent({"traceparent": [case.traceparent]}, case)

        with pytest.raises(AssertionError, match="Expected trace_id"):
            cp.assert_traceparent({"traceparent": [f"00-{'a' * 32}-{new_span}-01"]}, case)

    def test_tracestate_vendor_assertions(self):
        case = cp.make_propagation_case("ts")
        cp.assert_tracestate_vendor(
            {"tracestate": [f"dd=s:1;p:1234567890abcdef,{case.tracestate}"]},
            case,
        )
        with pytest.raises(AssertionError, match="dropped"):
            cp.assert_tracestate_vendor({"tracestate": ["dd=s:1"]}, case)

    def test_baggage_assertions(self):
        case = cp.make_propagation_case("bg")
        cp.assert_baggage(
            {
                "baggage": [
                    f"routing-key={case.baggage_items['routing-key']};prop=1, extra-key={case.baggage_items['extra-key']}"
                ]
            },
            case,
        )
        with pytest.raises(AssertionError, match="Expected baggage item"):
            cp.assert_baggage({"baggage": ["routing-key=wrong"]}, case)

    def test_ot_baggage_and_datadog_and_canary(self):
        case = cp.make_propagation_case("other")
        new_parent_dec = str(int("1234567890abcdef", 16))
        headers = {
            case.ot_baggage_header: [case.ot_baggage_value],
            "x-datadog-trace-id": [case.dd_trace_id_low],
            "x-datadog-parent-id": [new_parent_dec],
        }
        cp.assert_ot_baggage(headers, case)
        cp.assert_datadog_headers(headers, case)
        cp.assert_canary_not_leaked(headers, case)

        with pytest.raises(AssertionError, match="leaked"):
            cp.assert_canary_not_leaked({case.canary_header: [case.canary_value]}, case)

    def test_grpc_metadata_headers_normalization(self):
        case = cp.make_propagation_case("grpc-meta")
        new_span = "abcdef1234567890"
        new_parent_dec = str(int(new_span, 16))
        raw_grpc_metadata = {
            "Traceparent": [f"00-{case.trace_id}-{new_span}-01"],
            "tracestate": [f"dd=s:1;p:{new_span}", case.tracestate],
            "baggage": [
                f"routing-key={case.baggage_items['routing-key']}",
                f"extra-key={case.baggage_items['extra-key']}",
            ],
            case.ot_baggage_header: [case.ot_baggage_value],
            "x-datadog-trace-id": [case.dd_trace_id_low],
            "x-datadog-parent-id": [new_parent_dec],
        }
        headers = cp.normalize_headers(raw_grpc_metadata)
        cp.assert_traceparent(headers, case)
        cp.assert_tracestate_vendor(headers, case)
        cp.assert_baggage(headers, case)
        cp.assert_ot_baggage(headers, case)
        cp.assert_datadog_headers(headers, case)
        cp.assert_canary_not_leaked(headers, case)

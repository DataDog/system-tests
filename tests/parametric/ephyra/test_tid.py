"""Ephyra property tid.

With datadog,tracecontext,b3multi propagation, every outbound encoding of the trace id (traceparent,
x-datadog-trace-id + _dd.p.tid, tracestate t.tid, x-b3-traceid) is lowercase hex and names one 128-bit trace, the
inbound one when the tracer continues it.

case {"mode": "w3c" | "dd" | "both", "low", "upper", "parent_id", "sampled", "tid": null | str, "upcase_ids"}
"""

from functools import partial
import re

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Discard, Failure, library_env, run_property, tracestate_members
from utils import features, pytest, scenarios


HEX16 = re.compile(r"[0-9a-f]{16}")
OUT_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}")
OUT_B3 = re.compile(r"[0-9a-f]{16}|[0-9a-f]{32}")


def tid_upper(tid: str | None) -> set[int]:
    """Upper 64 bits a tracer may derive from a propagated tid: an invalid tid is ignored, uppercase hex may be."""
    if tid is not None and HEX16.fullmatch(tid):
        return {int(tid, 16)}
    if tid is not None and HEX16.fullmatch(tid.lower()):
        return {0, int(tid, 16)}
    return {0}


def check_tid(test_library: APMLibrary, case: dict) -> None:
    low, upper, tid = case["low"], case["upper"], case["tid"]
    trace_hex = f"{upper:016x}{low:016x}"
    if case["upcase_ids"]:
        trace_hex = trace_hex.upper()
    sampled = int(case["sampled"])
    headers = []
    if case["mode"] in ("w3c", "both"):
        headers.append(("traceparent", f"00-{trace_hex}-{case['parent_id']:016x}-0{sampled}"))
        headers.append(("tracestate", f"dd=s:{sampled}" + (f";t.tid:{tid}" if tid is not None else "")))
    if case["mode"] in ("dd", "both"):
        headers += [
            ("x-datadog-trace-id", str(low)),
            ("x-datadog-parent-id", str(case["parent_id"])),
            ("x-datadog-sampling-priority", str(sampled)),
        ]
        if tid is not None:
            headers.append(("x-datadog-tags", f"_dd.p.tid={tid}"))
    if case["mode"] == "both" and upper not in tid_upper(tid):
        raise Discard("datadog and tracecontext name different traces")  # conflict resolution is another property
    # tracecontext alone: the traceparent id. With Datadog headers, their tid may decide (uppercase input may be rejected)
    uppers = {upper} if case["mode"] == "w3c" else tid_upper(tid) | ({upper} if case["mode"] == "both" else set())
    expected = {u << 64 | low for u in uppers}

    out = test_library.dd_make_child_span_and_get_headers(headers)

    context = f"inbound {headers}, outbound {out}"
    ids = {}
    if "traceparent" not in out or "x-datadog-trace-id" not in out:
        raise Failure("traceparent or x-datadog-trace-id missing", context)
    match = OUT_TRACEPARENT.fullmatch(out["traceparent"])
    if not match:
        raise Failure("malformed outbound traceparent", context)
    ids["traceparent"] = int(match[1], 16)
    tags = dict(t.partition("=")[::2] for t in out.get("x-datadog-tags", "").split(",") if t)
    out_tid = tags.get("_dd.p.tid", "0" * 16)
    if not HEX16.fullmatch(out_tid):
        raise Failure("malformed outbound _dd.p.tid", context)
    ids["datadog"] = int(out_tid, 16) << 64 | int(out["x-datadog-trace-id"])
    dd_member = dict(tracestate_members(out.get("tracestate", ""))).get("dd", "")
    ts_tid = next((f[len("t.tid:") :] for f in dd_member.split(";") if f.startswith("t.tid:")), None)
    if ts_tid is not None:
        if not HEX16.fullmatch(ts_tid):
            raise Failure("malformed outbound tracestate t.tid", context)
        ids["tracestate t.tid"] = int(ts_tid, 16) << 64 | ids["traceparent"] & (2**64 - 1)
    if "x-b3-traceid" in out:
        if not OUT_B3.fullmatch(out["x-b3-traceid"]):
            raise Failure("malformed outbound x-b3-traceid", context)
        ids["b3"] = int(out["x-b3-traceid"], 16)
    if len(set(ids.values())) != 1:
        named = {style: f"{trace_id:032x}" for style, trace_id in ids.items()}
        raise Failure("outbound styles name different traces", f"{named} {context}")
    if ids["traceparent"] & (2**64 - 1) == low and ids["traceparent"] not in expected:
        raise Failure("continued trace has another trace id", f"{ids['traceparent']:032x} {context}")


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Tid:
    @features.trace_id_128_bit_generation_propagation
    @pytest.mark.parametrize(
        "library_env", [library_env({"DD_TRACE_PROPAGATION_STYLE": "datadog,tracecontext,b3multi"})]
    )
    def test_tid(self, test_library: APMLibrary) -> None:
        run_property("tid", test_library, partial(check_tid, test_library))

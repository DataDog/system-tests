"""Ephyra properties: each test checks one property of the tracer over a list of cases.

By default a test evaluates the cases checked in for its property in ephyra_cases.json (seed cases and shrunk
counterexamples), and fails on the first case that breaks the property. Two variables change the cases:
- EPHYRA_PARAMETRIC_CASES='[case, ...]': evaluate these cases instead.
- EPHYRA_PARAMETRIC_PIPE=<dir>: serve utils/scripts/ephyra_parametric, which generates and shrinks cases: one JSON
  case per line read from <dir>/cases, one JSON verdict per line written to <dir>/verdicts until EOF. A verdict is
  {"ok": true}, {"discard": reason}, {"ok": false, "kind", "message"} (kind is a short constant naming the failure)
  or {"error"}.
EPHYRA_PARAMETRIC_LIBRARY_ENV='{...}' adds variables to the library environment of every test.

Properties and their cases:
- dm: `_dd.p.dm` survives Datadog extract -> inject.
  case {"trace_id", "parent_id", "priority", "dm", "tags": [[key, value], ...], "origin"} (nullable fields may be null)
- tracestate: other vendors' tracestate members are passed through verbatim after one leading dd member (which may be
  dropped when the inbound dd value leaves no room for the last parent id), and the outbound tracestate is
  well-formed (W3C Trace Context 3.3).
  case {"trace_id", "parent_id", "sampled", "members": [[key, value], ...], "dd": null | {"s", "o", "tags"}, "dd_pos"}
- baggage: a well-formed inbound baggage header decodes to the same map as the outbound header and as the baggage the
  tracer exposes (W3C Baggage).
  case {"trace_id", "parent_id", "items": [[key, value], ...]} (raw values, percent-encoded here)
- tid: with datadog,tracecontext,b3multi propagation, every outbound encoding of the trace id (traceparent,
  x-datadog-trace-id + _dd.p.tid, tracestate t.tid, x-b3-traceid) is lowercase hex and names one 128-bit trace,
  the inbound one when the tracer continues it.
  case {"mode": "w3c" | "dd" | "both", "low", "upper", "parent_id", "sampled", "tid": null | str, "upcase_ids"}
- sampling: `_dd.rule_psr` names the first rule of "sampling_rules" in ephyra_cases.json (the
  DD_TRACE_SAMPLING_RULES of the library, every rate distinct) that the reference matcher selects.
  case {"probes": [{"rule", "metric", "value"}]}: one root span per probe, with rule `rule`'s single tag (meta, or
  metric if `metric`) or field set to `value`.
- partial_flush: with partial flush on (DD_TRACE_PARTIAL_FLUSH_MIN_SPANS=1), every span reaches the agent exactly
  once with its parent, and every chunk carries the final sampling priority (on its first span that has one),
  `_dd.p.dm` (consistent across chunks) and the inbound `_dd.origin`.
  case {"parents": [index, ...], "finish": [index, ...], "inbound": null | {"priority", "origin"},
  "manual": null | ["keep" | "drop", index]}: span i > 0 is a child of span parents[i-1], span 0 (the root) of the
  inbound context if any; all spans start, then `manual` applies, then spans finish in `finish` order. A dropped
  trace may also not be sent at all.
"""

import base64
from collections.abc import Callable
from functools import partial
import json
import os
from pathlib import Path
import re
import time
from typing import Any
import urllib.parse

import msgpack

from utils import TestAgentAPI, features, pytest, scenarios
from utils.dd_constants import SamplingPriority
from utils.docker_fixtures.spec.trace import (
    ORIGIN,
    SAMPLING_DECISION_MAKER_KEY,
    SAMPLING_PRIORITY_KEY,
    SAMPLING_RULE_PRIORITY_RATE,
)
from utils.proxy.traces.trace_v1 import deserialize_v1_trace

from .conftest import APMLibrary

CASES_VAR = "EPHYRA_PARAMETRIC_CASES"
PIPE_VAR = "EPHYRA_PARAMETRIC_PIPE"
CHECKED_IN = json.loads(Path(__file__).with_name("ephyra_cases.json").read_text(encoding="utf-8"))
SAMPLING_RULES: list[dict] = CHECKED_IN["sampling_rules"]
for _rule in SAMPLING_RULES:
    for _pattern in [_rule.get(f) for f in ("service", "name", "resource")] + list(_rule.get("tags", {}).values()):
        if _pattern is not None and _pattern.count("*") > 3:
            raise ValueError(f"keep the rule bank small: {_rule}")


class Discard(Exception):  # noqa: N818
    """The case does not apply."""


class Failure(Exception):  # noqa: N818
    """The property failed: `kind` names the failure (shrink signature), the message describes it."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def check_dm(test_library: APMLibrary, case: dict) -> None:
    # without an inbound priority the sampler runs and sets its own decision maker
    if case["priority"] is None or case["dm"] is None:
        raise Discard("needs a priority and a dm")
    headers = [("x-datadog-trace-id", str(case["trace_id"])), ("x-datadog-parent-id", str(case["parent_id"]))]
    headers.append(("x-datadog-sampling-priority", str(case["priority"])))
    if case["origin"] is not None:
        headers.append(("x-datadog-origin", case["origin"]))
    tags = [f"{SAMPLING_DECISION_MAKER_KEY}=-{case['dm']}"] + [f"_dd.p.{key}={value}" for key, value in case["tags"]]
    headers.append(("x-datadog-tags", ",".join(tags)))

    outbound = test_library.dd_make_child_span_and_get_headers(headers)

    expected = f"{SAMPLING_DECISION_MAKER_KEY}=-{case['dm']}"
    if expected not in outbound.get("x-datadog-tags", "").split(","):
        raise Failure(
            "_dd.p.dm not propagated",
            f"{expected} missing from outbound x-datadog-tags={outbound.get('x-datadog-tags')!r} (inbound {headers})",
        )


# W3C Trace Context 3.3.1.3.1/3.3.1.3.2
TS_KEY = re.compile(r"[a-z][a-z0-9_\-*/]{0,255}|[a-z0-9][a-z0-9_\-*/]{0,240}@[a-z][a-z0-9_\-*/]{0,13}")
TS_VALUE = re.compile(r"[\x20-\x2b\x2d-\x3c\x3e-\x7e]*[\x21-\x2b\x2d-\x3c\x3e-\x7e]")  # length checked apart
TS_MAX_LEN = 512  # vendors may truncate beyond this, keep inbound well below it


def tracestate_members(header: str) -> list[tuple[str, str]]:
    members = []
    for member in header.split(","):
        key, _, value = member.strip(" \t").partition("=")
        members.append((key, value))
    return members


def check_tracestate(test_library: APMLibrary, case: dict) -> None:
    foreign = [(key, value) for key, value in case["members"]]
    if len({key for key, _ in foreign}) != len(foreign):
        raise Discard("duplicate foreign keys")
    members = [f"{key}={value}" for key, value in foreign]
    # the inbound dd value plus the last parent id may not fit in 256 chars: dropping the dd member is one way out
    dd_may_drop = False
    if case["dd"] is not None:
        dd = case["dd"]
        fields = ([f"s:{dd['s']}"] if dd["s"] is not None else []) + ([f"o:{dd['o']}"] if dd["o"] else [])
        fields += [f"t.{key}:{value}" for key, value in dd["tags"]]
        dd_value = ";".join(fields)
        if len(dd_value) > 256 or not TS_VALUE.fullmatch(dd_value):
            raise Discard("inbound dd value empty, too long or malformed")
        members.insert(case["dd_pos"] % (len(members) + 1), f"dd={dd_value}")
        dd_may_drop = len(dd_value) + len(";p:") + 16 > 256
    inbound = ",".join(members)
    if len(inbound) > TS_MAX_LEN - 64:
        raise Discard("inbound tracestate close to 512 chars")
    for key, value in foreign:
        if not TS_KEY.fullmatch(key) or not TS_VALUE.fullmatch(value):
            raise ValueError(f"generator produced an invalid member {key}={value}")
    traceparent = f"00-{case['trace_id']:032x}-{case['parent_id']:016x}-0{int(case['sampled'])}"
    headers = [("traceparent", traceparent), ("tracestate", inbound)]

    outbound = test_library.dd_make_child_span_and_get_headers(headers)

    context = f"inbound tracestate {inbound!r}, outbound {outbound.get('tracestate')!r}"
    if "tracestate" not in outbound:
        raise Failure("no outbound tracestate", context)
    out = tracestate_members(outbound["tracestate"])
    if len(out) > 32:
        raise Failure("more than 32 members", context)
    dd_count = [key for key, _ in out].count("dd")
    if not (dd_count == 0 and dd_may_drop) and (dd_count != 1 or out[0][0] != "dd"):
        raise Failure("not exactly one leading dd member", context)
    if dd_count and len(out[0][1]) > 256:
        raise Failure("dd value over 256 chars", f"{len(out[0][1])} chars in {context}")
    for key, value in out:
        if not TS_KEY.fullmatch(key) or not TS_VALUE.fullmatch(value) or len(value) > 256:
            raise Failure("malformed member", f"{key}={value!r} in {context}")
    if out[dd_count:] != foreign:
        raise Failure("foreign members not passed through", context)


# W3C Baggage: baggage-octet, everything else (and "%") is percent-encoded
BAGGAGE_SAFE = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) not in '",;\\%')


def baggage_decode(header: str) -> dict[str, str]:
    items = {}
    for member in header.split(","):
        key, _, value = member.split(";")[0].partition("=")
        items[urllib.parse.unquote(key.strip(), errors="replace")] = urllib.parse.unquote(
            value.strip(), errors="replace"
        )
    return items


def check_baggage(test_library: APMLibrary, case: dict) -> None:
    items = {key: value for key, value in case["items"]}
    if len(items) != len(case["items"]):
        raise Discard("duplicate keys")
    inbound = ",".join(f"{key}={urllib.parse.quote(value, safe=BAGGAGE_SAFE)}" for key, value in items.items())
    headers = [
        ("x-datadog-trace-id", str(case["trace_id"])),
        ("x-datadog-parent-id", str(case["parent_id"])),
        ("x-datadog-sampling-priority", "1"),
        ("baggage", inbound),
    ]

    with test_library.dd_extract_headers_and_make_child_span("ephyra", headers) as span:
        exposed = span.get_all_baggage()
        outbound = {k.lower(): v for k, v in test_library.dd_inject_headers(span.span_id)}

    context = f"items {items!r}, inbound baggage {inbound!r}, outbound {outbound.get('baggage')!r}"
    if exposed != items:
        raise Failure("exposed baggage differs", f"exposed {exposed!r}, {context}")
    if "baggage" not in outbound:
        raise Failure("no outbound baggage", context)
    if baggage_decode(outbound["baggage"]) != items:
        raise Failure(
            "outbound baggage decodes differently", f"decoded {baggage_decode(outbound['baggage'])!r}, {context}"
        )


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


# Reference semantics: the tag sampling RFC (Feb 2024 revision) cited by test_trace_sampling.py, as encoded by
# Test_Trace_Sampling_Tags_Feb2024_Revision and dd-trace-py (ddtrace/internal/glob_matching.py, sampling_rule.py):
# "*" is any sequence, "?" one character, nothing else is special, case-insensitive, the whole subject must match;
# a rule's tag must be present; an integer-valued metric is matched as str(int(v)), another metric only by an
# all-"*" pattern.
DEFAULT_FIELDS = {"service": "ephyra", "name": "ephyra.span", "resource": "ephyra.res"}
FIELDS = tuple(DEFAULT_FIELDS)


class Ambiguous(Exception):  # noqa: N818
    """The reference does not decide this probe (non-integer metric vs a "?" wildcards-only pattern)."""


def glob_match(pattern: str, subject: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern.lower())
    return re.fullmatch(regex, subject.lower(), re.DOTALL) is not None


def tag_match(pattern: str, value: str | float | None) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return glob_match(pattern, value)
    if float(value).is_integer():
        return glob_match(pattern, str(int(value)))
    if set(pattern) == {"*"}:
        return True
    if set(pattern) <= {"*", "?"}:
        raise Ambiguous
    return False


def reference_rule(rules: list[dict], fields: dict[str, str], tag: tuple[str, str | float] | None) -> int:
    for i, rule in enumerate(rules):
        if not all(glob_match(rule[f], fields[f]) for f in FIELDS if f in rule):
            continue
        if all(tag_match(p, tag[1] if tag and tag[0] == k else None) for k, p in rule.get("tags", {}).items()):
            return i
    raise ValueError("the rule bank has no catch-all")


def rule_str(rules: list[dict], i: int | None) -> str:
    return "none" if i is None else f"#{i} {json.dumps(rules[i])}"


def check_sampling(test_library: APMLibrary, test_agent: TestAgentAPI, case: dict) -> None:
    rules = SAMPLING_RULES
    probes = []
    for probe in case["probes"]:
        rule = rules[probe["rule"]]
        if probe["value"] == "":
            raise Discard("empty value (tracers may drop it, which is a different question)")
        fields = dict(DEFAULT_FIELDS)
        tag = None
        if "tags" in rule:
            tag = (next(iter(rule["tags"])), probe["value"])
        else:
            fields[next(f for f in FIELDS if f in rule)] = probe["value"]
        probes.append((probe, fields, tag))

    test_agent.clear()
    span_ids = []
    for probe, fields, tag in probes:
        with test_library.dd_start_span(
            name=fields["name"], service=fields["service"], resource=fields["resource"]
        ) as span:
            if tag is not None:
                if probe["metric"]:
                    span.set_metric(tag[0], tag[1])
                else:
                    span.set_meta(tag[0], tag[1])
        span_ids.append(span.span_id)
    test_library.dd_flush()
    spans = {span["span_id"]: span for trace in test_agent.wait_for_num_traces(len(probes)) for span in trace}

    rates = [rule["sample_rate"] for rule in rules]
    for (probe, _, tag), span_id in zip(probes, span_ids, strict=True):
        span = spans[int(span_id)]
        try:
            expected = reference_rule(rules, {f: span[f] for f in FIELDS}, tag)
        except Ambiguous:
            continue
        psr = span["metrics"].get(SAMPLING_RULE_PRIORITY_RATE)
        actual = next((i for i, r in enumerate(rates) if psr is not None and abs(psr - r) < 1e-6), None)
        if actual == expected:
            continue
        if tag is None:
            what = next(f for f in FIELDS if f in rules[probe["rule"]])
        elif not probe["metric"]:
            what = "meta"
        else:
            what = "integer metric" if float(tag[1]).is_integer() else "non-integer metric"
        actual_tags = rules[actual].get("tags", {}) if actual is not None else {}
        if actual is None:
            kind = "rule_psr matches no rule"
        elif expected == probe["rule"]:
            kind = f"{what}: matching rule not applied"
        elif actual == probe["rule"]:
            kind = f"{what}: non-matching rule applied"
        elif actual_tags and (tag is None or tag[0] not in actual_tags):
            kind = "a rule on an absent tag applied"
        else:
            kind = f"{what}: another rule applied"
        raise Failure(
            kind,
            f"value {probe['value']!r} ({'metric' if probe['metric'] else 'meta'}) for rule {probe['rule']}, "
            f"span { ({f: span[f] for f in FIELDS}) }: expected {rule_str(rules, expected)}, "
            f"got rule_psr={psr} ({rule_str(rules, actual)})",
        )


INBOUND_PARENT = 987654321
V05_FIELDS = ("service", "name", "resource", "trace_id", "span_id", "parent_id", "start", "duration", "error")


def trace_chunks(test_agent: TestAgentAPI) -> list[list[dict[str, Any]]]:
    """Chunks as sent by the tracer (/test/session/traces merges the chunks of a trace)."""
    chunks = []
    for request in test_agent.requests():
        path = urllib.parse.urlsplit(request["url"]).path
        if not path.endswith("/traces"):
            continue
        body = base64.b64decode(request["body"])
        if path == "/v1.0/traces":
            chunks += v1_chunks(body)
            continue
        payload = msgpack.unpackb(body, strict_map_key=False)
        if path == "/v0.4/traces":
            chunks += payload
        elif path == "/v0.5/traces":
            strings, traces = payload
            for trace in traces:
                chunk = []
                for raw in trace:
                    span = dict(zip(V05_FIELDS, raw[:9], strict=True))
                    for key in ("service", "name", "resource"):
                        span[key] = strings[span[key]]
                    span["meta"] = {strings[k]: strings[v] for k, v in raw[9].items()}
                    span["metrics"] = {strings[k]: v for k, v in raw[10].items()}
                    chunk.append(span)
                chunks.append(chunk)
        else:
            raise ValueError(f"unsupported trace payload {path}")
    return chunks


def v1_chunks(body: bytes) -> list[list[dict[str, Any]]]:
    """v1.0 chunks as v0.4 spans: the chunk-level priority, origin and decision maker go on the first span."""
    chunks = []
    for raw in deserialize_v1_trace(body).get("chunks", []):
        trace_id = int(raw["trace_id"], 16) & (2**64 - 1)
        spans = []
        for raw_span in raw.get("spans", []):
            span = {k: raw_span.get(k) for k in ("service", "name", "resource", "span_id", "parent_id")}
            attributes = raw_span.get("attributes", {})
            span["meta"] = {k: v for k, v in attributes.items() if isinstance(v, str)}
            span["metrics"] = {k: v for k, v in attributes.items() if not isinstance(v, str)}
            span["trace_id"] = trace_id
            spans.append(span)
        if spans:
            if raw.get("priority") is not None:
                spans[0]["metrics"][SAMPLING_PRIORITY_KEY] = raw["priority"]
            if raw.get("origin"):
                spans[0]["meta"][ORIGIN] = raw["origin"]
            if raw.get("sampling_mechanism"):
                spans[0]["meta"][SAMPLING_DECISION_MAKER_KEY] = f"-{raw['sampling_mechanism']}"
        chunks.append(spans)
    return chunks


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

    chunks: list[list[dict[str, Any]]] = []
    deadline = time.monotonic() + (1.5 if dropped else 5)
    while time.monotonic() < deadline:
        chunks = case_chunks()
        if sum(len(c) for c in chunks) >= len(spans):
            test_library.dd_flush()  # a duplicate would be sent by now
            chunks = case_chunks()
            break
        time.sleep(0.05)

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


def library_env(extra: dict[str, str]) -> dict[str, str]:
    return extra | json.loads(os.environ.get("EPHYRA_PARAMETRIC_LIBRARY_ENV", "{}"))


def verdict(check: Callable[[dict], None], case: dict) -> dict:
    try:
        check(case)
    except Discard as e:
        return {"discard": str(e)}
    except Failure as e:
        return {"ok": False, "kind": e.kind, "message": str(e)}
    return {"ok": True}


def run_property(name: str, test_library: APMLibrary, check: Callable[[dict], None]) -> None:
    """Evaluate the cases of property `name`: EPHYRA_PARAMETRIC_PIPE or EPHYRA_PARAMETRIC_CASES if set, else the
    checked-in ones. Both variables apply to every selected test: select the single test of the property.
    """
    with test_library:
        if PIPE_VAR not in os.environ:
            cases = json.loads(os.environ[CASES_VAR]) if CASES_VAR in os.environ else CHECKED_IN[name]
            for case in cases:
                result = verdict(check, case)
                assert "discard" not in result, f"case {case} discarded: {result['discard']}"
                assert result["ok"], f"{result['kind']}: {result['message']} (case {case})"
            return

        pipe = os.environ[PIPE_VAR]
        with (
            open(f"{pipe}/cases", encoding="utf-8") as lines,
            open(f"{pipe}/verdicts", "w", encoding="utf-8") as out,
        ):
            for line in lines:
                try:
                    result = verdict(check, json.loads(line))
                except Exception as e:
                    out.write(json.dumps({"error": repr(e)}) + "\n")
                    out.flush()
                    raise
                out.write(json.dumps(result) + "\n")
                out.flush()


@features.not_reported
@scenarios.parametric
class Test_Ephyra:
    @features.datadog_headers_propagation
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_dm(self, test_library: APMLibrary) -> None:
        run_property("dm", test_library, partial(check_dm, test_library))

    @features.w3c_headers_injection_and_extraction
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_tracestate(self, test_library: APMLibrary) -> None:
        run_property("tracestate", test_library, partial(check_tracestate, test_library))

    @features.datadog_baggage_headers
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_baggage(self, test_library: APMLibrary) -> None:
        run_property("baggage", test_library, partial(check_baggage, test_library))

    @features.trace_id_128_bit_generation_propagation
    @pytest.mark.parametrize(
        "library_env", [library_env({"DD_TRACE_PROPAGATION_STYLE": "datadog,tracecontext,b3multi"})]
    )
    def test_tid(self, test_library: APMLibrary) -> None:
        run_property("tid", test_library, partial(check_tid, test_library))

    @features.trace_sampling
    @pytest.mark.parametrize(
        "library_env",
        [
            library_env(
                {
                    "DD_TRACE_SAMPLING_RULES": json.dumps(SAMPLING_RULES),
                    "DD_TRACE_RATE_LIMIT": "1000000",
                    "DD_TRACE_STATS_COMPUTATION_ENABLED": "false",
                }
            )
        ],
    )
    def test_sampling(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        run_property("sampling", test_library, partial(check_sampling, test_library, test_agent))

    @features.partial_flush
    @pytest.mark.parametrize(
        "library_env",
        [library_env({"DD_TRACE_PARTIAL_FLUSH_ENABLED": "true", "DD_TRACE_PARTIAL_FLUSH_MIN_SPANS": "1"})],
    )
    def test_partial_flush(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        run_property("partial_flush", test_library, partial(check_partial_flush, test_library, test_agent))

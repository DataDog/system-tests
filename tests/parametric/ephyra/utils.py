"""Shared plumbing of the Ephyra properties.

A property is a test_<name>.py file with one test, which calls run_property(name, test_library, check). The tests
never run in CI: they are collected only when one of the variables below is set (see conftest.py). With
EPHYRA_PARAMETRIC=1, a test evaluates the cases checked in for the property in <name>_cases.json, next to the test
(seed cases and earlier counterexamples, each with an optional "note"), and fails on the first case that breaks the
property. Two variables change the cases:
- EPHYRA_PARAMETRIC_CASES='[case, ...]': evaluate these cases instead.
- EPHYRA_PARAMETRIC_PIPE=<dir>: serve utils/formal_verification/ephyra, which generates and shrinks cases: one JSON
  case per line read from <dir>/cases, one JSON verdict per line written to <dir>/verdicts until EOF. A verdict is
  {"ok": true}, {"discard": reason}, {"ok": false, "kind", "message"} (kind is a short constant naming the failure)
  or {"error"}.
EPHYRA_PARAMETRIC_LIBRARY_ENV='{...}' adds variables to the library environment (see library_env).
"""

import base64
from collections.abc import Callable
import json
import os
from pathlib import Path
from typing import Any
import urllib.parse

import msgpack

from tests.parametric.conftest import APMLibrary
from utils import TestAgentAPI
from utils.docker_fixtures.spec.trace import ORIGIN, SAMPLING_DECISION_MAKER_KEY, SAMPLING_PRIORITY_KEY
from utils.proxy.traces.trace_v1 import deserialize_v1_trace

OPT_IN_VAR = "EPHYRA_PARAMETRIC"
CASES_VAR = "EPHYRA_PARAMETRIC_CASES"
PIPE_VAR = "EPHYRA_PARAMETRIC_PIPE"
HERE = Path(__file__).parent


class Discard(Exception):  # noqa: N818
    """The case does not apply."""


class Failure(Exception):  # noqa: N818
    """The property failed: `kind` names the failure (shrink signature), the message describes it."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def load_json(stem: str) -> Any:  # noqa: ANN401
    """The content of <stem>.json, next to the tests."""
    return json.loads((HERE / f"{stem}.json").read_text(encoding="utf-8"))


def library_env(extra: dict[str, str]) -> dict[str, str]:
    """The library environment of a property: `extra` updated with EPHYRA_PARAMETRIC_LIBRARY_ENV."""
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
            cases = json.loads(os.environ[CASES_VAR]) if CASES_VAR in os.environ else load_json(f"{name}_cases")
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


def tracestate_members(header: str) -> list[tuple[str, str]]:
    """The (key, value) members of a tracestate header, in order."""
    members = []
    for member in header.split(","):
        key, _, value = member.strip(" \t").partition("=")
        members.append((key, value))
    return members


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

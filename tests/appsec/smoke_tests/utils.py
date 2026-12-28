# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Shared security smoke tests verifying payload carriers at backend intake."""

import base64
import binascii
import gzip
import json
import re
from typing import Any

import jsonschema
import msgpack

from tests.appsec.utils import IAST_VULNERABILITY_SCHEMA_PATH
from utils import context, interfaces, remote_config as rc, scenarios, weblog
from utils._weblog import HttpResponse
from utils.dd_constants import TRACE_SOURCE_PROPAGATION_KEY, SamplingMechanism, SamplingPriority, SpanKind, TraceSource
from utils.dd_types import AgentTraceFormat, DataDogAgentSpan, is_same_boolean

type _SmokeSpan = DataDogAgentSpan | dict[str, Any]
_OTLP_SPAN_ID_BYTES = 8

SMOKE_RC_RULE_ID = "smoke-rc-0001"
SMOKE_RC_RASP_RULE_ID = "rasp-930-100"
SMOKE_RC_IP_BLOCK_RULE_ID = "blk-001-001"
SMOKE_RC_RULE_FILE: tuple[str, dict[str, object]] = (
    "datadog/2/ASM_DD/rules/config",
    {
        "version": "2.2",
        "metadata": {"rules_version": "2.71.8182"},
        "rules": [
            {
                "id": SMOKE_RC_RULE_ID,
                "name": "Smoke RC rule",
                "tags": {
                    "type": "attack_tool",
                    "category": "attack_attempt",
                    "confidence": "1",
                },
                "conditions": [
                    {
                        "parameters": {
                            "inputs": [
                                {
                                    "address": "server.request.headers.no_cookies",
                                    "key_path": ["x-smoke-test"],
                                }
                            ],
                            "regex": "^rc-smoke$",
                        },
                        "operator": "match_regex",
                    }
                ],
                "transformers": [],
            },
            {
                "id": SMOKE_RC_RASP_RULE_ID,
                "name": "Local file inclusion exploit",
                "tags": {
                    "type": "lfi",
                    "category": "vulnerability_trigger",
                    "confidence": "0",
                    "module": "rasp",
                },
                "conditions": [
                    {
                        "parameters": {
                            "resource": [{"address": "server.io.fs.file"}],
                            "params": [
                                {"address": "server.request.query"},
                                {"address": "server.request.body"},
                                {"address": "server.request.path_params"},
                            ],
                        },
                        "operator": "lfi_detector",
                    }
                ],
                "transformers": [],
                "on_match": ["block"],
            },
            {
                "id": SMOKE_RC_IP_BLOCK_RULE_ID,
                "name": "Block IP Addresses",
                "tags": {
                    "type": "block_ip",
                    "category": "security_response",
                },
                "conditions": [
                    {
                        "parameters": {
                            "inputs": [{"address": "http.client_ip"}],
                            "data": "blocked_ips",
                        },
                        "operator": "ip_match",
                    }
                ],
                "transformers": [],
                "on_match": ["block"],
            },
        ],
    },
)


def assert_ddot_export(request: HttpResponse) -> None:
    accepted_ids = {
        f"0x{hex_id}"
        for tid in interfaces.open_telemetry.get_otel_trace_id(request, accepted_by="agent")
        if (hex_id := interfaces.otlp_trace_id_to_hex(tid))
    }
    assert accepted_ids, "DDOT must accept an OTLP trace for this request"
    # Match by trace ID even if a native chunk lacks the root span, and by
    # request ID in case a fallback produced a new trace. Ignore non-trace traffic.
    rid = request.get_rid()
    for _, trace in interfaces.library.get_traces():
        message = f"Request {rid} was also exported via native trace intake ({trace.log_filename})"
        assert not any(trace.trace_id_equals(tid) for tid in accepted_ids), message
        assert not any(span.get_rid() == rid for span in trace), message


def _is_direct_otlp() -> bool:
    return context.scenario is scenarios.security_smoke_otlp_direct


def _otlp_attrs(span: dict[str, Any]) -> dict[str, Any]:
    attrs = span.get("attributes", {})
    return attrs if isinstance(attrs, dict) else {}


def _is_otlp_root_span(span: dict[str, Any]) -> bool:
    parent_id = span.get("parentSpanId") or span.get("parent_span_id")
    if not parent_id:
        return True
    if not isinstance(parent_id, str):
        return False
    if re.fullmatch(r"0{16}", parent_id):
        return True
    try:
        decoded = base64.b64decode(parent_id, validate=True)
    except (ValueError, binascii.Error):
        return False
    return len(decoded) == _OTLP_SPAN_ID_BYTES and all(byte == 0 for byte in decoded)


def _is_top_level_web_otlp_span(span: dict[str, Any]) -> bool:
    """Mirror logs-backend's OTLP top-level + web/serverless span gate (AppSecApiProcessor)."""
    kind = span.get("kind")
    is_top_level = _is_otlp_root_span(span) or kind in (SpanKind.SERVER.value, SpanKind.CONSUMER.value)
    raw_type = _otlp_attrs(span).get("span.type")
    if isinstance(raw_type, str) and raw_type:
        span_type = raw_type
    elif kind == SpanKind.SERVER.value:
        span_type = "web"
    else:
        span_type = ""
    return is_top_level and span_type in ("web", "serverless")


def _is_bytes_value_carrier(value: object) -> bool:
    return isinstance(value, dict) and set(value) == {"bytesValue"} and isinstance(value["bytesValue"], str)


def assert_direct_otlp_export(request: HttpResponse) -> None:
    """Verify the request was accepted directly by the mocked OTLP intake over HTTPS."""
    api_key = getattr(context.scenario, "weblog_api_key", None)
    dd_site = getattr(context.scenario, "dd_site", None)
    assert isinstance(dd_site, str), f"Scenario must expose dd_site, got: {dd_site!r}"
    assert dd_site, "Scenario dd_site must be non-empty"
    expected_host = f"otlp.{dd_site}"
    accepted_ids = {
        hex_id
        for tid in interfaces.mocked_backend.get_otel_trace_id(request, accepted_by=expected_host, with_api_key=api_key)
        if (hex_id := interfaces.otlp_trace_id_to_hex(tid))
    }
    assert accepted_ids, f"Direct OTLP intake ({expected_host}) must accept an OTLP trace for this request"


def _get_spans(request: HttpResponse) -> list[_SmokeSpan]:
    if _is_direct_otlp():
        api_key = getattr(context.scenario, "weblog_api_key", None)
        return [span for _, _, span in interfaces.mocked_backend.get_otel_spans(request, with_api_key=api_key)]
    return list(interfaces.mocked_backend.get_spans_list(request))


def _span_meta(span: _SmokeSpan) -> dict[str, Any]:
    return _otlp_attrs(span) if isinstance(span, dict) else span.meta


def _is_appsec_event(span: _SmokeSpan) -> bool:
    if isinstance(span, dict):
        # logs-backend routes OTLP intValue to metrics; only boolValue(true) / stringValue("true") land in meta.
        value = _otlp_attrs(span).get("appsec.event")
        return value is True or value == "true"
    return is_same_boolean(actual=span.meta.get("appsec.event"), expected="true")


def _otlp_tracestate_dd_fields(span: dict[str, Any]) -> dict[str, str]:
    raw = span.get("traceState") or span.get("trace_state")
    if not isinstance(raw, str) or not raw:
        return {}
    for member in raw.split(","):
        key, sep, value = member.strip().partition("=")
        if sep and key == "dd":
            fields: dict[str, str] = {}
            for pair in value.split(";"):
                fkey, fsep, fval = pair.partition(":")
                if fsep and fkey:
                    fields[fkey] = fval
            return fields
    return {}


def _is_root_span(span: _SmokeSpan) -> bool:
    if isinstance(span, dict):
        return _is_otlp_root_span(span)
    return span.get("parentID") in (None, 0, "0")


def _span_tag(span: _SmokeSpan, name: str) -> object:
    if isinstance(span, dict):
        return _otlp_attrs(span).get(name)
    return span.get_tag(name)


def _span_resource(span: _SmokeSpan) -> str | None:
    if isinstance(span, dict):
        resource = _otlp_attrs(span).get("resource.name") or span.get("name")
        return resource if isinstance(resource, str) else None
    return span.get_span_resource()


def _span_trace_id_hex(span: _SmokeSpan) -> str | None:
    if isinstance(span, dict):
        return interfaces.otlp_trace_id_to_hex(span.get("traceId") or span.get("trace_id"))
    return str(span.trace.trace_id)


def _sampling_priority(span: _SmokeSpan) -> int | None:
    if isinstance(span, dict):
        value = _otlp_attrs(span).get("_sampling_priority_v1")
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        ts_priority = _otlp_tracestate_dd_fields(span).get("s")
        if ts_priority is not None:
            try:
                return int(ts_priority)
            except ValueError:
                return None
        return None
    return span.get_sampling_priority()


def _structured_payloads(span: _SmokeSpan, key: str, json_tag: str | None = None) -> list[dict[str, Any]]:
    if not isinstance(span, dict):
        return span.get_structured_payloads(key, json_tag)
    # Match logs-backend's computeIfAbsent precedence: bytesValue under key takes precedence over legacy json_tag.
    attrs = _otlp_attrs(span)
    if key in attrs:
        raw = attrs[key]
        assert _is_bytes_value_carrier(raw), f"Expected OTLP bytesValue carrier for {key!r}, got {type(raw).__name__}"
        unpacked = msgpack.unpackb(
            base64.b64decode(raw["bytesValue"], validate=True),
            unicode_errors="replace",
            strict_map_key=False,
        )
        assert isinstance(unpacked, dict), f"Expected decoded dict for {key!r}, got {type(unpacked).__name__}"
        return [unpacked]
    if json_tag is not None and json_tag in attrs:
        raw_json = attrs[json_tag]
        assert isinstance(raw_json, str), f"Expected JSON string for {json_tag!r}, got {type(raw_json).__name__}"
        parsed = json.loads(raw_json)
        assert isinstance(parsed, dict), f"Expected decoded dict for {json_tag!r}, got {type(parsed).__name__}"
        return [parsed]
    return []


def _decode_otlp_schema(value: object, address: str) -> Any:  # noqa: ANN401
    assert isinstance(value, str), f"Expected encoded schema string for {address}, got {type(value).__name__}"
    if value.strip().startswith("["):
        return json.loads(value)
    return json.loads(gzip.decompress(base64.b64decode(value, validate=True)))


def _assert_numeric_metric(span: _SmokeSpan, name: str) -> float:
    source = _otlp_attrs(span) if isinstance(span, dict) else span.metrics
    value = source.get(name)
    assert isinstance(value, (int, float)), f"Backend should receive numeric {name}"
    assert not isinstance(value, bool), f"Backend should receive numeric {name}"
    assert value >= 0, name
    return float(value)


def _attack_spans(request: HttpResponse) -> list[_SmokeSpan]:
    spans = [span for span in _get_spans(request) if _is_appsec_event(span)]
    assert spans, "Backend should receive the detected attack"
    for span in spans:
        assert _sampling_priority(span) == SamplingPriority.USER_KEEP
    return spans


def _has_rule_in_all_reports(span: _SmokeSpan, rule_id: str) -> bool:
    reports = _structured_payloads(span, "appsec", "_dd.appsec.json")
    return bool(reports) and all(
        any(trigger.get("rule", {}).get("id") == rule_id for trigger in report.get("triggers", []))
        for report in reports
    )


def _assert_rasp_attack(
    response: HttpResponse,
    expected_rule: str,
    expected_params: dict[str, dict[str, str]],
    *,
    expect_stack: bool = True,
) -> None:
    """Verify RASP trigger, numeric timing metric, and linked exploit stack carriers at intake."""
    matched_span = False
    for span in _attack_spans(response):
        reports = _structured_payloads(span, "appsec", "_dd.appsec.json")
        assert reports, "Backend should receive an AppSec report"
        stack_ids: set[str] = set()
        for report in reports:
            matched_trigger = False
            for trigger in report.get("triggers", []):
                if trigger.get("rule", {}).get("id") != expected_rule:
                    continue
                for match in trigger.get("rule_matches", []):
                    for params in match.get("parameters", []):
                        if isinstance(params, dict) and all(
                            isinstance(params.get(name), dict)
                            and params[name].get("address") == fields.get("address")
                            and ("value" not in fields or params[name].get("value") == fields["value"])
                            for name, fields in expected_params.items()
                        ):
                            matched_trigger = True
                            if "stack_id" in trigger:
                                stack_ids.add(trigger["stack_id"])
            if not matched_trigger:
                break
        else:
            _assert_numeric_metric(span, "_dd.appsec.rasp.duration")
            if expect_stack:
                assert stack_ids, "RASP trigger should link to an exploit stack"
                stack_payloads = _structured_payloads(span, "_dd.stack")
                assert stack_payloads, "Backend should receive the _dd.stack carrier"
                for stack_payload in stack_payloads:
                    exploits = [s for s in stack_payload.get("exploit", []) if s.get("id") in stack_ids]
                    assert exploits, "Exploit stack ID should match the RASP trigger"
                    for stack in exploits:
                        assert isinstance(stack.get("language"), str)
                        assert stack["language"]
                        frames = stack.get("frames")
                        assert isinstance(frames, list)
                        assert 0 < len(frames) <= 32
            matched_span = True

    assert matched_span, f"No RASP attack found for rule {expected_rule}"


# ---------------------------------------------------------------------------
# Threats
# ---------------------------------------------------------------------------


class BaseThreatsSmokeTests:
    """Trigger a WAF attack and verify tags, retention, numeric metrics, and report carriers at intake."""

    _attack_response: HttpResponse | None = None

    @classmethod
    def _get_attack_response(cls) -> HttpResponse:
        if cls._attack_response is None:
            cls._attack_response = weblog.get(
                "/waf", headers={"User-Agent": "Arachni/v1", "X-Forwarded-For": "42.42.42.42"}
            )
        return cls._attack_response

    def setup_attack_detection_smoke(self) -> None:
        self.r = self._get_attack_response()

    def test_attack_detection_smoke(self) -> None:
        for span in _attack_spans(self.r):
            meta = _span_meta(span)
            assert meta.get("http.client_ip") == "42.42.42.42"
            assert meta.get("http.request.headers.x-forwarded-for") == "42.42.42.42"
            user_agent = meta.get("http.request.headers.user-agent")
            assert isinstance(user_agent, str)
            assert user_agent.startswith("Arachni/v1")
            runtime_family = meta.get("_dd.runtime_family")
            assert isinstance(runtime_family, str)
            assert runtime_family
            assert _assert_numeric_metric(span, "_dd.appsec.enabled") == 1

            reports = _structured_payloads(span, "appsec", "_dd.appsec.json")
            assert reports, "Backend should receive an AppSec report"
            for report in reports:
                triggers = [trigger for trigger in report.get("triggers", []) if trigger["rule"]["id"] == "ua0-600-12x"]
                assert triggers, "Backend should receive the Arachni rule match"
                for trigger in triggers:
                    assert trigger["rule"]["tags"]["type"] in ("attack_tool", "security_scanner")
                    assert trigger["rule"]["tags"]["category"] == "attack_attempt"
                    assert trigger["rule_matches"], "Rule match details should reach intake"
                    for match in trigger["rule_matches"]:
                        assert match["operator"] == "match_regex"
                        assert match["operator_value"]
                        assert match["parameters"]
                        for parameter in match["parameters"]:
                            assert parameter["address"] == "server.request.headers.no_cookies"
                            assert parameter["key_path"][:1] == ["user-agent"]
                            assert parameter["value"].startswith("Arachni/v1")
                            assert parameter["highlight"]

    def setup_waf_monitoring_smoke(self) -> None:
        self.r = self._get_attack_response()

    def test_waf_monitoring_smoke(self) -> None:
        for span in _attack_spans(self.r):
            rules_version = _span_meta(span).get("_dd.appsec.event_rules.version")
            assert isinstance(rules_version, str)
            assert rules_version
            _assert_numeric_metric(span, "_dd.appsec.waf.duration")


# ---------------------------------------------------------------------------
# RASP
# ---------------------------------------------------------------------------


class BaseRaspSmokeTests:
    """Verify RASP attacks, timing metrics, and linked exploit stacks reach intake."""

    def setup_lfi_smoke(self) -> None:
        self.r = weblog.get("/rasp/lfi", params={"file": "../etc/passwd"})

    def test_lfi_smoke(self) -> None:
        _assert_rasp_attack(
            self.r,
            "rasp-930-100",
            {
                "resource": {"address": "server.io.fs.file", "value": "../etc/passwd"},
                "params": {"address": "server.request.query", "value": "../etc/passwd"},
            },
        )

    def setup_ssrf_smoke(self) -> None:
        self.r = weblog.get("/rasp/ssrf", params={"domain": "169.254.169.254"})

    def test_ssrf_smoke(self) -> None:
        _assert_rasp_attack(
            self.r,
            "rasp-934-100",
            {
                "resource": {"address": "server.io.net.url"},
                "params": {"address": "server.request.query", "value": "169.254.169.254"},
            },
        )

    def setup_sqli_smoke(self) -> None:
        self.r = weblog.get("/rasp/sqli", params={"user_id": "' OR 1=1 --"})

    def test_sqli_smoke(self) -> None:
        _assert_rasp_attack(
            self.r,
            "rasp-942-100",
            {
                "resource": {"address": "server.db.statement"},
                "params": {"address": "server.request.query", "value": "' OR 1=1 --"},
            },
        )

    def setup_shi_smoke(self) -> None:
        self.r = weblog.get("/rasp/shi", params={"list_dir": "$(cat /etc/passwd)"})

    def test_shi_smoke(self) -> None:
        _assert_rasp_attack(
            self.r,
            "rasp-932-100",
            {
                "resource": {"address": "server.sys.shell.cmd"},
                "params": {"address": "server.request.query", "value": "$(cat /etc/passwd)"},
            },
        )


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------


class BaseTelemetrySmokeTests:
    """Verify telemetry metrics are forwarded by the agent."""

    def setup_telemetry_smoke(self) -> None:
        weblog.get("/")
        self.r = weblog.get("/waf", headers={"User-Agent": "Arachni/v1"})

    def test_telemetry_smoke(self) -> None:
        telemetry_data = list(interfaces.mocked_backend.get_telemetry_data(flatten_message_batches=False))
        assert telemetry_data, "Agent should forward telemetry data from the library"

        found_metrics = False
        found_waf_metric = False

        for data in telemetry_data:
            content = data.get("request", {}).get("content", {})
            if content.get("request_type") == "generate-metrics":
                found_metrics = True
                for metric_series in content.get("payload", {}).get("series", []):
                    if metric_series.get("metric", "").startswith("waf."):
                        found_waf_metric = True
                        break

            if found_metrics and found_waf_metric:
                break

        assert found_metrics
        assert found_waf_metric


# ---------------------------------------------------------------------------
# Remote Config
# ---------------------------------------------------------------------------


class BaseRemoteConfigSmokeTests:
    """Verify remote config rules are acknowledged, applied, and can block."""

    def setup_remote_config_smoke(self) -> None:
        self.config_state = rc.tracer_rc_state.reset().set_config(*SMOKE_RC_RULE_FILE).apply().state
        self.r = weblog.get("/waf", headers={"X-Smoke-Test": "rc-smoke"})
        rc.tracer_rc_state.reset().apply()

    def test_remote_config_smoke(self) -> None:
        assert self.config_state == rc.ApplyState.ACKNOWLEDGED, (
            f"Remote config should be acknowledged, got {self.config_state}"
        )
        assert any(_has_rule_in_all_reports(span, SMOKE_RC_RULE_ID) for span in _attack_spans(self.r)), (
            "Agent should forward AppSec events for the RC-updated rule"
        )

    def setup_rasp_blocking_smoke(self) -> None:
        """Push RASP LFI blocking rule via RC, then trigger the attack."""
        rc.tracer_rc_state.reset().set_config(*SMOKE_RC_RULE_FILE).apply()
        self.r = weblog.get("/rasp/lfi", params={"file": "../etc/passwd"})
        rc.tracer_rc_state.reset().apply()

    def test_rasp_blocking_smoke(self) -> None:
        assert self.r.status_code == 403
        _assert_rasp_attack(
            self.r,
            "rasp-930-100",
            {
                "resource": {"address": "server.io.fs.file", "value": "../etc/passwd"},
                "params": {"address": "server.request.query", "value": "../etc/passwd"},
            },
            expect_stack=False,
        )

    def setup_ip_blocking_smoke(self) -> None:
        config = {
            "rules_data": [
                {
                    "id": "blocked_ips",
                    "type": "ip_with_expiration",
                    "data": [{"value": "1.2.3.4", "expiration": 9999999999}],
                }
            ]
        }
        rc.tracer_rc_state.reset().set_config(*SMOKE_RC_RULE_FILE).set_config(
            "datadog/2/ASM_DATA/blocked_ips/config", config
        ).apply()
        self.r = weblog.get("/waf", headers={"X-Forwarded-For": "1.2.3.4"})
        rc.tracer_rc_state.reset().apply()

    def test_ip_blocking_smoke(self) -> None:
        assert self.r.status_code == 403
        assert any(_has_rule_in_all_reports(span, SMOKE_RC_IP_BLOCK_RULE_ID) for span in _attack_spans(self.r)), (
            "Agent should forward AppSec events for the blocked IP"
        )


# ---------------------------------------------------------------------------
# API Security
# ---------------------------------------------------------------------------


class BaseApiSecuritySmokeTests:
    """Verify compressed API security schema carriers are decoded at intake."""

    def setup_api_security_smoke(self) -> None:
        self.r = weblog.get("/waf", params={"smoke_query": "example"}, cookies={"smoke_cookie": "example"})

    def test_api_security_smoke(self) -> None:
        expected_fields = (
            ("req.headers", "user-agent"),
            ("req.query", "smoke_query"),
            ("req.cookies", "smoke_cookie"),
        )
        for span in _get_spans(self.r):
            meta = _span_meta(span)
            if not all(f"_dd.appsec.s.{address}" in meta for address, _ in expected_fields):
                continue
            if isinstance(span, dict):
                assert _is_top_level_web_otlp_span(span), (
                    "API Security schemas must be on a top-level web/server OTLP span for AppSecApiProcessor"
                )
            for address, field in expected_fields:
                raw_schema = meta[f"_dd.appsec.s.{address}"]
                schema = _decode_otlp_schema(raw_schema, address) if isinstance(span, dict) else raw_schema
                assert isinstance(schema, list), f"Expected decoded schema list for {address}"
                assert schema, f"Expected decoded schema list for {address}"
                assert isinstance(schema[0], dict), f"Expected schema dict for {address}"
                assert isinstance(schema[0].get(field), list), f"Missing {field!r} in {address} schema"
            return

        raise AssertionError("Backend should receive decoded API Security request schemas")


# ---------------------------------------------------------------------------
# User Events
# ---------------------------------------------------------------------------


class BaseUserEventsSmokeTests:
    """Verify user login events reach intake."""

    def setup_login_success_smoke(self) -> None:
        username_key = "user[username]" if "rails" in context.weblog_variant else "username"
        password_key = "user[password]" if "rails" in context.weblog_variant else "password"
        self.r = weblog.post("/login?auth=local", data={username_key: "test", password_key: "1234"})

    def test_login_success_smoke(self) -> None:
        for span in _get_spans(self.r):
            meta = _span_meta(span)
            if meta.get("_dd.appsec.usr.login") or meta.get("appsec.events.users.login.success.usr.login"):
                return

        raise AssertionError("Backend spans should include user login event tags")


# ---------------------------------------------------------------------------
# IAST
# ---------------------------------------------------------------------------

# The harness mounts this directory in every weblog. No traversal or application file is needed.
_SMOKE_PATH = "/var/log/system-tests"
_SCHEMA = json.loads(IAST_VULNERABILITY_SCHEMA_PATH.read_text(encoding="utf-8"))


def _assert_report(report: dict[str, Any]) -> set[str]:
    """Check the source/evidence link in this carrier and return the referenced stack IDs."""
    jsonschema.validate(report, _SCHEMA)
    source_indices = {
        i
        for i, source in enumerate(report.get("sources", []))
        if source.get("name") == "path" and source.get("value") == _SMOKE_PATH
    }
    assert source_indices, "IAST report lost the submitted path source"

    path_findings = [finding for finding in report["vulnerabilities"] if finding["type"] == "PATH_TRAVERSAL"]
    assert path_findings, "IAST report lost the path finding"
    # Other path findings on the request may come from other sources; only the one for the submitted path is checked.
    findings = [
        finding
        for finding in path_findings
        if any(
            part.get("source") in source_indices and _SMOKE_PATH in part.get("value", "")
            for part in finding["evidence"].get("valueParts", [])
        )
    ]
    assert findings, "IAST evidence does not point to the submitted path"
    stack_ids = set()
    for finding in findings:
        stack_id = finding["location"].get("stackId")
        assert isinstance(stack_id, str), "IAST finding lost its stackId"
        assert stack_id, "IAST finding has an empty stackId"
        stack_ids.add(stack_id)
    return stack_ids


def _assert_stacks(span: _SmokeSpan, expected: set[str]) -> None:
    stacks = _structured_payloads(span, "_dd.stack")
    assert stacks, "Backend did not receive the IAST stack carrier"
    for payload in stacks:
        seen = set()
        for stack in payload.get("vulnerability", []):
            if stack.get("id") in expected:
                assert isinstance(stack.get("language"), str)
                assert stack["language"], "IAST stack lost its language"
                frames = stack.get("frames")
                assert isinstance(frames, list)
                assert frames, "IAST stack lost its frames"
                assert all(isinstance(frame, dict) and frame for frame in frames), "IAST stack has empty frames"
                seen.add(stack["id"])
        assert expected <= seen, f"IAST stacks missing for findings: {expected - seen}"


def _has_executed_sink_metric() -> bool:
    # Telemetry metrics carry no request or span ID, so this cannot be tied to the smoke request: other requests in
    # the scenario that reach a path traversal sink (e.g. /rasp/lfi) emit the same series. It checks that sink
    # telemetry reaches the intake with the expected namespace, metric and tag, not which request produced it.
    for data in interfaces.mocked_backend.get_telemetry_data(flatten_message_batches=False):
        content = data["request"]["content"]
        if content.get("request_type") != "generate-metrics":
            continue
        payload = content["payload"]
        for series in payload.get("series", []):
            if (
                (series.get("namespace") or payload.get("namespace")) == "iast"
                and series.get("metric") == "executed.sink"
                and series.get("type", "count") == "count"
                and "vulnerability_type:path_traversal" in map(str.lower, series.get("tags", []))
                and any(value > 0 for _, value in series.get("points", []))
            ):
                return True
    return False


class BaseIastSmokeTests:
    """Verify the IAST report, stack and retention carriers of a native smoke request, and that path traversal
    sink telemetry reaches the intake (scenario-wide, not correlated to the request).
    """

    def setup_iast_smoke(self) -> None:
        self.r = weblog.post("/iast/path_traversal/test_insecure", data={"path": _SMOKE_PATH})

    def test_iast_smoke(self) -> None:
        assert self.r.status_code == 200
        report_spans = [
            (span, reports)
            for span in _get_spans(self.r)
            if (reports := _structured_payloads(span, "iast", "_dd.iast.json"))
        ]
        assert report_spans, "Backend did not receive an IAST report for this request"
        for span, reports in report_spans:
            assert _sampling_priority(span) == SamplingPriority.USER_KEEP
            if isinstance(span, dict):
                enabled = _otlp_attrs(span).get("_dd.iast.enabled")
            else:
                enabled = span.metrics.get("_dd.iast.enabled", span.meta.get("_dd.iast.enabled"))
            assert not isinstance(enabled, bool)
            assert enabled in (1, 1.0, "1"), f"Unexpected _dd.iast.enabled: {enabled!r}"
            for report in reports:
                _assert_stacks(span, _assert_report(report))
        if not _is_direct_otlp():
            assert _has_executed_sink_metric(), (
                "Backend did not receive positive IAST executed.sink telemetry for path traversal"
            )


# ---------------------------------------------------------------------------
# AI Guard
# ---------------------------------------------------------------------------

# Replays the ALLOW cassette (aiguard_evaluate_post_8919fde6.json). Benign on purpose: AppSec is on
# in smoke scenarios, and an attack-like body could let AppSec keep the trace instead of AI Guard.
_AI_GUARD_SMOKE_MESSAGES = [{"role": "user", "content": "What is the weather like today?"}]


def _attributed_to_ai_guard(span: _SmokeSpan, *, allow_trace_source: bool = False) -> bool:
    # With APM on (or AppSec off), AI Guard is the decision maker. With APM off and AppSec on
    # (APPSEC_STANDALONE_APM_STANDALONE), an SDK such as Java may keep the request span as AppSec
    # (-5) before AI Guard evaluates and record AI Guard in the _dd.p.ts trace source bitmask.
    expected_dm = f"-{SamplingMechanism.AI_GUARD}"
    if isinstance(span, dict):
        attrs = _otlp_attrs(span)
        dd_ts = _otlp_tracestate_dd_fields(span)
        if attrs.get("_dd.p.dm") == expected_dm or dd_ts.get("t.dm") == expected_dm:
            return True
        if not allow_trace_source:
            return False
        trace_source = attrs.get(TRACE_SOURCE_PROPAGATION_KEY) or dd_ts.get("t.ts")
        return (
            isinstance(trace_source, str)
            and bool(re.fullmatch(r"[0-9a-fA-F]{2}", trace_source))
            and bool(int(trace_source, 16) & TraceSource.AI_GUARD)
        )
    if span.trace.format == AgentTraceFormat.efficient_trace_payload_format:
        if (
            isinstance(span.trace.raw_trace, dict)
            and span.trace.raw_trace.get("samplingMechanism") == SamplingMechanism.AI_GUARD
        ):
            return True
    elif span.get_tag("_dd.p.dm") == expected_dm:
        return True
    if not allow_trace_source:
        return False
    trace_source = span.meta.get(TRACE_SOURCE_PROPAGATION_KEY)
    return (
        isinstance(trace_source, str)
        and bool(re.fullmatch(r"[0-9a-fA-F]{2}", trace_source))
        and bool(int(trace_source, 16) & TraceSource.AI_GUARD)
    )


def _ai_guard_evaluation_spans(trace_ids: set[str]) -> list[tuple[_SmokeSpan, int | None]]:
    """Return ``(span, effective_sampling_priority)`` for every ``ai_guard`` span belonging to ``trace_ids``."""
    if _is_direct_otlp():
        api_key = getattr(context.scenario, "weblog_api_key", None)
        # Group spans by (intake request filename, trace_id) so a child ai_guard span in the same OTLP batch
        # as a kept root span inherits that batch's priority (mirroring native chunk-level priority).
        batch_priorities: dict[tuple[str, str], int] = {}
        matched: list[tuple[str, str, dict[str, Any]]] = []
        for data, _, span in interfaces.mocked_backend.get_otel_spans(with_api_key=api_key):
            tid = _span_trace_id_hex(span)
            if tid not in trace_ids:
                continue
            batch_key = (str(data.get("log_filename", "")), tid)
            prio = _sampling_priority(span)
            if prio == SamplingPriority.USER_KEEP:
                batch_priorities[batch_key] = prio
            if _span_resource(span) == "ai_guard":
                matched.append((batch_key[0], tid, span))
        return [
            (
                span,
                _sampling_priority(span) if _sampling_priority(span) is not None else batch_priorities.get((fn, tid)),
            )
            for fn, tid, span in matched
        ]

    return [
        (span, span.get_sampling_priority())
        for _, trace in interfaces.mocked_backend.get_traces()
        if str(trace.trace_id) in trace_ids
        for span in trace.spans
        if span.get_span_resource() == "ai_guard"
    ]


class BaseAiGuardSmokeTests:
    """Verify that an AI Guard evaluation reaches intake, kept and attributed to AI Guard, with its decision and messages."""

    def setup_ai_guard_smoke(self) -> None:
        self.r = weblog.post("/ai_guard/evaluate", json=_AI_GUARD_SMOKE_MESSAGES)

    def test_ai_guard_smoke(self) -> None:
        assert self.r.status_code == 200
        # Only the server span carries the request ID; the evaluation span can arrive in another chunk.
        request_spans = [span for span in _get_spans(self.r) if _is_root_span(span)]
        assert request_spans, "No root span for the evaluation request reached backend intake"
        kept = [span for span in request_spans if _sampling_priority(span) == SamplingPriority.USER_KEEP]
        assert kept, "AI Guard request lost its USER_KEEP priority at intake"
        allow_trace_source = context.scenario is scenarios.appsec_standalone_apm_standalone
        attributed = [span for span in kept if _attributed_to_ai_guard(span, allow_trace_source=allow_trace_source)]
        assert attributed, "AI Guard request lost its AI Guard attribution"
        event_spans = [span for span in attributed if _span_tag(span, "ai_guard.event") in (True, "true")]
        assert event_spans, "AI Guard request lost its ai_guard.event tag at intake"

        trace_ids = {tid for span in event_spans if (tid := _span_trace_id_hex(span)) is not None}
        evaluation_spans = _ai_guard_evaluation_spans(trace_ids)
        assert evaluation_spans, "Request trace reached intake without its AI Guard evaluation"
        for span, priority in evaluation_spans:
            assert priority == SamplingPriority.USER_KEEP, (
                "AI Guard evaluation chunk lost its USER_KEEP priority at intake"
            )
            assert _span_tag(span, "ai_guard.action") == "ALLOW"
            payloads = _structured_payloads(span, "ai_guard")
            assert payloads, "AI Guard evaluation lost its structured payload at intake"
            for payload in payloads:
                assert payload.get("messages") == _AI_GUARD_SMOKE_MESSAGES, "AI Guard messages changed in transit"

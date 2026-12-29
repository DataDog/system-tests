"""Oracles for .NET EVP response classification and SDK error telemetry."""

from collections.abc import Mapping, Sequence
from typing import Any

INTAKE_PATHS = ("/api/v2/exposures", "/api/v2/flagevaluation")


def rejection_lines(logs: str, intake_path: str, level: str) -> list[str]:
    """Read actual managed log records, for the EVP intake path."""
    return [
        line
        for line in logs.splitlines()
        if f"[{level}]" in line and intake_path.lstrip("/") in line and "Feature Flags" in line
    ]


def telemetry_messages(events: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    messages: list[Mapping[str, Any]] = []
    for event in events:
        if event.get("request_type") == "message-batch":
            messages.extend(event["payload"])
        else:
            messages.append(event)
    return messages


def evp_error_telemetry(events: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        log
        for message in telemetry_messages(events)
        if message.get("request_type") == "logs"
        for log in message["payload"]["logs"]
        if "FeatureFlags" in log["message"] or "Feature Flags" in log["message"]
    ]


def assert_credential_diagnostics(logs: str, status: int, *, require_debug: bool = True) -> None:
    for path in INTAKE_PATHS:
        warnings = rejection_lines(logs, path, "WRN")
        assert len(warnings) == 1, f"Expected one credential warning for {path}: {logs}"
        assert str(status) in warnings[0], warnings
        assert "Agent" in warnings[0], warnings
        assert "API key" in warnings[0], warnings
        assert "https://docs.datadoghq.com/feature_flags/" in warnings[0], warnings
        if require_debug:
            assert rejection_lines(logs, path, "DBG"), f"Missing follow-up debug diagnostic for {path}: {logs}"
    assert not any(
        "[ERR]" in line and ("Feature Flags" in line or "FeatureFlags" in line) for line in logs.splitlines()
    ), logs

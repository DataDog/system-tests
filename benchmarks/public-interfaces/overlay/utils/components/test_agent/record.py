# mypy: disable-error-code="empty-body"
"""Record of the test agent, in end-to-end scenarios that use it in place of the agent (SSI scenarios):
what it received, collected once the scenario ran.
"""

from typing import Any

from utils._weblog import HttpResponse


def get_traces(request: HttpResponse | None = None) -> dict[str, Any] | None: ...


def get_telemetry_for_runtime(runtime_id: str | None) -> list[dict[str, Any]]: ...


def get_crashlog_for_runtime(runtime_id: str) -> list[dict[str, Any]]: ...


def get_telemetry_for_autoinject() -> list[dict[str, Any]]: ...


def get_telemetry_for_autoinject_library_entrypoint() -> list[dict[str, Any]]: ...


def get_injection_metadata_for_autoinject() -> list[dict[str, Any]]: ...


def get_telemetry_logs() -> list[dict[str, Any]]: ...


def get_crash_reports() -> list[dict[str, Any]]: ...


def get_telemetry_configurations(service_name: str | None = None, runtime_id: str | None = None) -> dict:
    """Get telemetry configurations for a given runtime ID and service name."""


__all__ = [
    "get_crash_reports",
    "get_crashlog_for_runtime",
    "get_injection_metadata_for_autoinject",
    "get_telemetry_configurations",
    "get_telemetry_for_autoinject",
    "get_telemetry_for_autoinject_library_entrypoint",
    "get_telemetry_for_runtime",
    "get_telemetry_logs",
    "get_traces",
]

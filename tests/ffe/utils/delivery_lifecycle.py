"""Helpers for FFE configuration delivery across process boot and fork."""

from utils import HttpResponse, interfaces, weblog

RC_CONFIG_PATH = "/v0.7/config"
# Path of the full flags configuration in the mocked backend (agentless delivery).
FLAGS_CONFIG_PATH = "/api/v2/feature-flagging/config/rules-based/server"


def evaluate_flag(flag: str) -> HttpResponse:
    return weblog.post(
        "/ffe",
        json={
            "flag": flag,
            "variationType": "STRING",
            "defaultValue": "default",
            "targetingKey": "user-1",
            "attributes": {},
        },
    )


def rc_runtime_ids() -> set[str]:
    """Runtime IDs of the processes that polled Remote Configuration."""
    return {
        data["request"]["content"]["client"]["client_tracer"]["runtime_id"]
        for data in interfaces.library.get_data(path_filters=RC_CONFIG_PATH)
    }


def request_runtime_ids() -> set[str]:
    """Runtime IDs of the processes that served a weblog request.

    Only `rack.request` root spans count: a preloading parent also reports spans, from
    initializers, without serving requests.
    """
    return {
        span["meta"]["runtime-id"]
        for _, span in interfaces.library.get_root_spans()
        if span.get("name") == "rack.request" and "runtime-id" in span.get("meta", {})
    }

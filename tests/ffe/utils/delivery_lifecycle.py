"""Helpers for FFE configuration delivery across process boot and fork."""

from datetime import UTC, datetime, timedelta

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


def first_request_starts() -> dict[str, datetime]:
    """Per runtime ID, when the process began serving its first weblog request.

    Ruby starts Remote Configuration as a request comes in, before it opens the
    `rack.request` span, and stores that wait in `_dd.rc.boot.time` (seconds).
    """
    starts: dict[str, datetime] = {}
    for _, span in interfaces.library.get_root_spans():
        runtime_id = span.get("meta", {}).get("runtime-id")
        if span.get("name") != "rack.request" or runtime_id is None:
            continue
        boot_wait = timedelta(seconds=span.get("metrics", {}).get("_dd.rc.boot.time", 0))
        started = datetime.fromtimestamp(span["start"] / 1e9, tz=UTC) - boot_wait
        if runtime_id not in starts or started < starts[runtime_id]:
            starts[runtime_id] = started
    return starts

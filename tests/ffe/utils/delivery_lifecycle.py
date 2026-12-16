"""Helpers for FFE configuration delivery across process boot and fork."""

from datetime import UTC, datetime, timedelta

from dateutil.parser import isoparse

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


def first_poll_times() -> dict[str, datetime]:
    """Per runtime ID, when the process sent its first Remote Configuration poll."""
    first_polls: dict[str, datetime] = {}
    for data in interfaces.library.get_data(path_filters=RC_CONFIG_PATH):
        runtime_id = data["request"]["content"]["client"]["client_tracer"]["runtime_id"]
        polled_at = isoparse(data["request"]["timestamp_start"])
        if runtime_id not in first_polls or polled_at < first_polls[runtime_id]:
            first_polls[runtime_id] = polled_at
    return first_polls


def serving_runtime_id(response: HttpResponse) -> str | None:
    """Runtime ID of the process whose `rack.request` span served this response."""
    for _, span in interfaces.library.get_root_spans(request=response):
        if span.get("name") == "rack.request" and "runtime-id" in span.get("meta", {}):
            return span["meta"]["runtime-id"]
    return None


def header(headers: list[list[str]], name: str) -> str | None:
    return next((value for key, value in headers if key.lower() == name), None)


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

    The reconstructed start is slightly later than the real one: context extraction
    and the trace proxy middleware run between the end of that wait and the span
    start. A first poll needs a thread start and an HTTP round trip, so it lands
    after that gap in practice, but this is a margin rather than a guarantee.
    """
    starts: dict[str, datetime] = {}
    booted: set[str] = set()
    for _, span in interfaces.library.get_root_spans():
        runtime_id = span.get("meta", {}).get("runtime-id")
        if span.get("name") != "rack.request" or runtime_id is None:
            continue
        boot_time = span.get("metrics", {}).get("_dd.rc.boot.time")
        if boot_time is not None:
            booted.add(runtime_id)
        started = datetime.fromtimestamp(span["start"] / 1e9, tz=UTC) - timedelta(seconds=boot_time or 0)
        if runtime_id not in starts or started < starts[runtime_id]:
            starts[runtime_id] = started

    # Only the first `Tie.boot` call of a process records the wait. If another
    # middleware (such as AppSec's) called it before the tracing middleware, no span
    # carries it and the reconstructed start would miss the whole wait.
    unbooted = starts.keys() - booted
    assert not unbooted, f"No rack.request span recorded _dd.rc.boot.time for runtimes {unbooted}"
    return starts

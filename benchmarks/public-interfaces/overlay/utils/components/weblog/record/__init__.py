# mypy: disable-error-code="empty-body"
"""Record of the weblog: what its library sent to the agent (captured by the proxy), and its logs.

Reading only: usable in test methods, in replay mode, and in setup methods (it then holds what was
captured so far). Grouped by product: `traces`, `appsec`, `telemetry`, `remote_config`,
`profiling`, `open_telemetry`, and `logs` for the weblog's own output.
"""

from collections.abc import Callable, Iterable, Iterator

from utils.components.weblog.record import (
    appsec,
    logs,
    open_telemetry,
    profiling,
    remote_config,
    telemetry,
    traces,
)
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)


def get_data(path_filters: Iterable[str] | str | None = None) -> Iterator[dict]: ...


def validate_one(validator: Callable[[dict], bool], path_filters: Iterable[str] | str | None = None) -> None:
    """Will call validator() on all data sent on path_filters. validator() returns a boolean :
    * True : the payload satisfies the condition, validate_one returns in success
    * False : the payload is ignored
    * If validator() raise an exception. the validate_one will fail

    If no payload satisfies validator(), then validate_one will fail
    """


def validate_all(
    validator: Callable[[dict], None],
    path_filters: Iterable[str] | str | None = None,
    *,
    allow_no_data: bool = False,
) -> None:
    """Will call validator() on all data sent on path_filters
    If ever a validator raise an exception, the validation will fail
    """


def assert_request_header(path_filters: list[str] | str, header_name_pattern: str, header_value_pattern: str) -> None:
    """Assert that a header, and its value are present in all requests for a given path
    header_name_pattern: a regular expression to match the header name (lower case)
    header_value_pattern: a regular expression to match the header value
    """


def assert_response_header(path_filters: list[str] | str, header_name_pattern: str, header_value_pattern: str) -> None:
    """Assert that a header, and its value are present in all requests for a given path
    header_name_pattern: a regular expression to match the header name (lower case)
    header_value_pattern: a regular expression to match the header value
    """


def assert_headers_presence(
    path_filter: Iterable[str] | str,
    request_headers: Iterable[str] = (),
    response_headers: Iterable[str] = (),
    check_condition: Callable[[dict], bool] | None = None,
) -> None: ...


__all__ = [
    "appsec",
    "assert_headers_presence",
    "assert_request_header",
    "assert_response_header",
    "get_data",
    "logs",
    "open_telemetry",
    "profiling",
    "remote_config",
    "telemetry",
    "traces",
    "validate_all",
    "validate_one",
    "validate_process_tags",
    "validate_process_tags_svc",
]

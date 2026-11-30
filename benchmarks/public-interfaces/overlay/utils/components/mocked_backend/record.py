# mypy: disable-error-code="empty-body"
"""Record of the mocked backend: every request it received, whatever the sender.

Decoded payloads sent by the agent are in `utils.components.agent.record`.
"""

from collections.abc import Callable, Iterable, Iterator
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)


def get_data(path_filters: Iterable[str] | str | None = None, *, with_api_key: str | None = None) -> Iterator[dict]:
    """Same as other interfaces. with_api_key: only requests sent with this API key. Each sender (agent, library,
    serverless-init...) uses its own key, it tells where a request comes from.
    """


def get_api_key(data: dict) -> str | None:
    """The API key a request was sent with"""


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


__all__ = [
    "assert_request_header",
    "get_api_key",
    "get_data",
    "validate_all",
    "validate_one",
    "validate_process_tags",
    "validate_process_tags_svc",
]

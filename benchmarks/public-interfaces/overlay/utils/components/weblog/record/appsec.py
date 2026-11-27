# mypy: disable-error-code="empty-body"
"""AppSec data (WAF, RASP, IAST) the weblog's library sent to the agent.

`rules` holds the ids of the default WAF rules, grouped by category (`rules.security_scanner.ua0_600_12x`).
"""

from collections.abc import Callable, Iterator
from typing import Any

from utils import waf_rules as rules
from utils._weblog import HttpResponse
from utils.dd_types import DataDogLibrarySpan, DataDogLibraryTrace


def get_appsec_events(
    request: HttpResponse | None = None, *, full_trace: bool = False
) -> Iterator[tuple[dict, DataDogLibraryTrace, DataDogLibrarySpan, dict[str, Any]]]: ...


def get_legacy_appsec_events(request: HttpResponse | None = None) -> Iterator[tuple[dict, dict]]: ...


def validate_one_appsec(
    request: HttpResponse | None = None,
    validator: Callable[[DataDogLibrarySpan, dict], bool] | None = None,
    *,
    legacy_validator: Callable[[dict], bool] | None = None,
    full_trace: bool = False,
) -> None:
    """Will call validator() on all appsec events. validator() returns a boolean :
    * True : the payload satisfies the condition, validate_one returns in success
    * False : the payload is ignored
    * If validator() raise an exception. the validate_one will fail

    If no payload satisfies validator(), then validate_one will fail
    """


def validate_all_appsec(
    validator: Callable[[DataDogLibrarySpan, dict], None],
    request: HttpResponse | None = None,
    *,
    allow_no_data: bool = False,
    full_trace: bool = False,
) -> None:
    """Will call validator() on all appsec events
    If ever a validator raise an exception, the validation will fail
    """


def assert_no_appsec_event(request: HttpResponse) -> None: ...


def assert_waf_attack(
    request: HttpResponse | None,
    rule: str | type | None = None,
    pattern: str | None = None,
    value: str | None = None,
    address: str | None = None,
    patterns: list[str] | None = None,
    key_path: str | list[str] | None = None,
    *,
    full_trace: bool = False,
    span_validator: Callable[[DataDogLibrarySpan, dict], None] | None = None,
) -> None:
    """Asserts the WAF detected an attack on the provided request.

    If full_trace is True, all events found on the trace(s) created by the request will be looked into, otherwise
    only those with an identified User-Agent matching that of the request will be considered. It is advised to set
    full_trace to True when the events aren't expected to originate from the HTTP layer (e.g: GraphQL tests).
    """


def assert_rasp_attack(request: HttpResponse, rule: str, parameters: dict | None = None) -> None: ...


def add_appsec_reported_header(request: HttpResponse, header_name: str) -> None: ...


def assert_iast_implemented() -> None: ...


__all__ = [
    "add_appsec_reported_header",
    "assert_iast_implemented",
    "assert_no_appsec_event",
    "assert_rasp_attack",
    "assert_waf_attack",
    "get_appsec_events",
    "get_legacy_appsec_events",
    "rules",
    "validate_all_appsec",
    "validate_one_appsec",
]

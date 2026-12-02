# mypy: disable-error-code="empty-body"
"""Remote Config requests the weblog's library sent to the agent, with the states and capabilities it reported.

The remote config itself is served by the proxy, see `utils.components.proxy.live`.
"""

from collections.abc import Callable

from utils.dd_constants import Capabilities, RemoteConfigApplyState
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)


def validate_one_remote_configuration(validator: Callable[[dict], bool]) -> None:
    """Will call validator() on all data sent on renote config. validator() returns a boolean :
    * True : the payload satisfies the condition, validate_one returns in success
    * False : the payload is ignored
    * If validator() raise an exception. the validate_one will fail

    If no payload satisfies validator(), then validate_one will fail
    """


def validate_all_remote_configuration(validator: Callable[[dict], None], *, allow_no_data: bool = False) -> None:
    """Will call validator() on all data sent on remote config
    If ever a validator raise an exception, the validation will fail
    """


def assert_rc_apply_state(product: str, config_id: str, apply_state: RemoteConfigApplyState) -> None:
    """Check that all config_id/product have the expected apply_state returned by the library
    Very simplified version of the assert_rc_targets_version_states

    """


def assert_rc_capability(capability: Capabilities) -> None: ...


def get_rc_capabilities(targets_version: int | None = None) -> set[Capabilities]:
    """Return the RC capabilities advertised by the library.

    If ``targets_version`` is provided, return the capabilities reported in the most recent
    config request that acknowledged that version (config requests are time-ordered), which
    allows asserting how the advertised set changes across activation/deactivation. Otherwise,
    aggregate every capability seen across all config requests.
    """


def assert_rc_targets_version_states(targets_version: int, config_states: list) -> None:
    """Check that for a given targets_version, the config states is the one expected
    EXPERIMENTAL (is it the good testing API ?)
    """


__all__ = [
    "Capabilities",
    "RemoteConfigApplyState",
    "assert_rc_apply_state",
    "assert_rc_capability",
    "assert_rc_targets_version_states",
    "get_rc_capabilities",
    "validate_all_remote_configuration",
    "validate_one_remote_configuration",
    "validate_process_tags",
    "validate_process_tags_svc",
]

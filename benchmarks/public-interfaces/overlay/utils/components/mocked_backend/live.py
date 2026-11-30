# mypy: disable-error-code="empty-body"
"""Live handle of the mocked backend: mocked responses, including the remote config served to the agent,
and the feature flags (FFE) configuration. Needs the mocked backend running: use it in setup methods only.

In parametric tests, the `mocked_backend` fixture gives a `MockedBackend` started for the test.
"""

from collections.abc import Callable, Sequence

from utils._remote_config import RemoteConfigStateResults
from utils._remote_config import _RemoteConfigState as RemoteConfigState
from utils.mocked_backend import MockedBackendServer as MockedBackend
from utils.mocked_backend._backend_ffe import MockedBackendFFEStatus, ResponseFormat
from utils.proxy.mocked_response import MockedBackendResponse
from utils._remote_config import (
    APM_TRACING_CAPABILITIES,
    APM_TRACING_ENV_VAR_NAMES,
    LEGACY_APM_TRACING_CAPABILITIES,
    resolve_sdk_configuration_contract,
    resolve_sdk_configuration_support,
    to_sdk_config_payload,
)
from utils.dd_constants import (
    Capabilities,
    RemoteConfigApplyState,
)

# Remote config

rc_state: RemoteConfigState
"""Remote config state served to the agent, which forwards it to the library. Set or delete files, then
`apply()` it.
"""


def send_state(
    raw_payload: dict,
    *,
    wait_for_acknowledged_status: bool = True,
    state_version: int = -1,
) -> RemoteConfigStateResults:
    """Sends a remote config payload to the library and waits for the config to be applied.
    Then returns a dictionary with the state of each requested file as returned by the library.

    The dictionary keys are the IDs from the files that can be extracted from the path,
    e.g: datadog/2/ASM_FEATURES/asm_features_activation/config => asm_features_activation
    and the values contain the actual state for each file:

    1. a config state acknowledging the config
    2. else if not acknowledged, the last config state received
    3. if no config state received, then a hardcoded one with apply_state=UNKNOWN

    Args:
        raw_payload:
            The raw payload to send to the library.
        wait_for_acknowledged_status:
            If True, waits for the config to be acknowledged by the library.
            Else, only wait for the next request sent to /v0.7/config
        state_version:
            The version of the global state.
            It should be larger than previous versions if you want to apply a new config.

    """


# Mocked responses


def set_mocked_responses(responses: Sequence[MockedBackendResponse]) -> None:
    """Replace the mocked responses set by tests"""


# Feature flags (FFE)


def ffe_reset() -> None: ...


def ffe_set_response(response_id: str, *, response_format: ResponseFormat = "json") -> None: ...


def ffe_set_responses(responses: object, *, response_format: ResponseFormat = "json") -> None: ...


def ffe_set_flag_selection_ignored_reason(reason: str | None) -> None:
    """Ignore valid, non-empty flag selections with this DD-Flag-Selection-Ignored reason; None applies them"""


def ffe_use_suite(suite: str | None) -> None:
    """Serve the JSON FFE configuration from this ffe-system-test-data evaluation suite, filtering selections with
    its flag-tags.json; None serves the root UFC again
    """


def ffe_get_status() -> MockedBackendFFEStatus: ...


# Waiting for data


def wait_for(wait_for_function: Callable[[dict], bool], timeout: int) -> bool: ...


def wait(timeout: int) -> None: ...


__all__ = [
    "APM_TRACING_CAPABILITIES",
    "APM_TRACING_ENV_VAR_NAMES",
    "LEGACY_APM_TRACING_CAPABILITIES",
    "Capabilities",
    "MockedBackend",
    "MockedBackendFFEStatus",
    "MockedBackendResponse",
    "RemoteConfigApplyState",
    "RemoteConfigState",
    "ResponseFormat",
    "ffe_get_status",
    "ffe_reset",
    "ffe_set_flag_selection_ignored_reason",
    "ffe_set_response",
    "ffe_set_responses",
    "ffe_use_suite",
    "rc_state",
    "resolve_sdk_configuration_contract",
    "resolve_sdk_configuration_support",
    "send_state",
    "set_mocked_responses",
    "to_sdk_config_payload",
    "wait",
    "wait_for",
]

# mypy: disable-error-code="empty-body"
"""Live handle of the proxy: mocked responses to the library, including the remote config served on
/v0.7/config. Needs the proxy running: use it in setup methods only.

What the library sent through the proxy is in `utils.components.weblog.record`.
"""

from collections.abc import Sequence
from typing import Any

from utils._remote_config import ClientConfig, RemoteConfigStateResults
from utils._remote_config import _RemoteConfigState as RemoteConfigState
from utils.proxy.mocked_response import (
    MockedTracerResponse,
    SequentialJsonMockedTracerResponse,
    SequentialRemoteConfigJsonMockedTracerResponse,
    StaticJsonMockedTracerResponse,
)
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
"""Remote config state served to the library. Set or delete files, then `apply()` it.

References:
- https://docs.google.com/document/d/1u_G7TOr8wJX0dOM_zUDKuRJgxoJU_hVTd5SeaMucQUs/edit#heading=h.octuyiil30ph
- https://github.com/DataDog/datadog-agent/blob/main/pkg/proto/datadog/remoteconfig/remoteconfig.proto#L180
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


def send_sequential_commands(commands: list[dict], *, wait_for_all_command: bool = True) -> None:
    """DEPRECATED"""


def build_debugger_command(probes: list | None, version: int) -> dict[str, Any]: ...


def send_debugger_command(probes: list, version: int = 1) -> RemoteConfigStateResults:
    """Send a debugger command."""


def build_symdb_command(version: int) -> dict[str, Any]: ...


def send_symdb_command(version: int = 1) -> RemoteConfigStateResults:
    """Send a symbol database command."""


def build_apm_tracing_command(
    version: int,
    prev_payloads: list[dict[str, Any]],
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    use_sdk_config: bool = False,
) -> dict[str, Any]: ...


def send_apm_tracing_command(
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    prev_payloads: list[dict[str, Any]] | None = None,
    version: int = 1,
) -> RemoteConfigStateResults: ...


def build_combined_apm_tracing_and_debugger_command(
    version: int,
    prev_payloads: list[dict[str, Any]],
    probes: list | None = None,
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    use_sdk_config: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a single RC command containing both APM_TRACING and LIVE_DEBUGGING configs.

    Remote Config's client_configs field represents the COMPLETE list of configs that should
    be active. Sending separate payloads causes previously applied configs to be unapplied
    if they're not in the new client_configs list, regardless of product filtering.

    Returns:
        A tuple of (rc_command, apm_config). The caller should update prev_payloads with
        the returned apm_config if tracking state across multiple calls. `apm_config` is always
        in the legacy `lib_config` shape, whatever shape was sent, as that is what the next
        call inherits its defaults from.

    """


def send_combined_apm_tracing_and_debugger_command(
    prev_payloads: list[dict[str, Any]],
    probes: list | None = None,
    *,
    dynamic_instrumentation_enabled: bool | None = None,
    exception_replay_enabled: bool | None = None,
    live_debugging_enabled: bool | None = None,
    code_origin_enabled: bool | None = None,
    dynamic_sampling_enabled: bool | None = None,
    service_name: str | None = "weblog",
    env: str | None = "system-tests",
    version: int = 1,
    wait_for_acknowledged_status: bool = True,
) -> RemoteConfigStateResults:
    """Send a single RC command containing both APM_TRACING and LIVE_DEBUGGING configs.

    Note: This function updates prev_payloads in place with the new config, replacing
    all previous entries. This allows callers to track state across sequential calls.
    wait_for_acknowledged_status is passed to send_state.
    """


def library_supports_sdk_configuration() -> bool:
    """End-to-end flavour of `resolve_sdk_configuration_support`."""


# Mocked responses


def send_mocked_responses(mocks: Sequence[MockedTracerResponse]) -> None:
    """Send multiple mocked tracer responses in a single PUT request."""


__all__ = [
    "APM_TRACING_CAPABILITIES",
    "APM_TRACING_ENV_VAR_NAMES",
    "LEGACY_APM_TRACING_CAPABILITIES",
    "Capabilities",
    "ClientConfig",
    "MockedTracerResponse",
    "RemoteConfigApplyState",
    "RemoteConfigState",
    "SequentialJsonMockedTracerResponse",
    "SequentialRemoteConfigJsonMockedTracerResponse",
    "StaticJsonMockedTracerResponse",
    "build_apm_tracing_command",
    "build_combined_apm_tracing_and_debugger_command",
    "build_debugger_command",
    "build_symdb_command",
    "library_supports_sdk_configuration",
    "rc_state",
    "resolve_sdk_configuration_contract",
    "resolve_sdk_configuration_support",
    "send_apm_tracing_command",
    "send_combined_apm_tracing_and_debugger_command",
    "send_debugger_command",
    "send_mocked_responses",
    "send_sequential_commands",
    "send_state",
    "send_symdb_command",
    "to_sdk_config_payload",
]

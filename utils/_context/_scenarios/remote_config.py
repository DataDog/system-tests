import base64
import json

import pytest

from utils.proxy.mocked_response import MockedBackendResponse
from utils.proxy.rc_response_builder import build_rc_configurations_protobuf

from ._core import DdTraceEndToEndScenario, scenario_groups


class RemoteConfigMockedBackendAsmFeatures(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "REMOTE_CONFIG_MOCKED_BACKEND_ASM_FEATURES",
            rc_api_enabled=True,
            appsec_enabled=False,
            weblog_env={"DD_REMOTE_CONFIGURATION_ENABLED": "true"},
            scenario_groups=[scenario_groups.appsec, scenario_groups.remote_config, scenario_groups.essentials],
        )


class RemoteConfigMockedBackendLiveDebugging(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "REMOTE_CONFIG_MOCKED_BACKEND_LIVE_DEBUGGING",
            rc_api_enabled=True,
            weblog_env={
                "DD_DYNAMIC_INSTRUMENTATION_ENABLED": "1",
                "DD_DEBUGGER_ENABLED": "1",
                "DD_REMOTE_CONFIG_ENABLED": "true",
                "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "1",
            },
            scenario_groups=[scenario_groups.remote_config, scenario_groups.essentials],
        )


class RemoteConfigMockedBackendAsmDd(DdTraceEndToEndScenario):
    """The spec says that if DD_APPSEC_RULES is defined, then rules won't be loaded from remote config.
    In this scenario, we use remote config. By the spec, when remote config is available, rules file
    embedded in the tracer will never be used (it will be the file defined in DD_APPSEC_RULES, or the
    data coming from remote config). So, we set  DD_APPSEC_RULES to None to enable loading rules from
    remote config. And it's okay not testing custom rule set for dev mode, as in this scenario, rules
    are always coming from remote config.
    """

    def __init__(self) -> None:
        super().__init__(
            "REMOTE_CONFIG_MOCKED_BACKEND_ASM_DD",
            rc_api_enabled=True,
            weblog_env={"DD_APPSEC_RULES": None},
            scenario_groups=[
                scenario_groups.appsec,
                scenario_groups.appsec_rasp,
                scenario_groups.remote_config,
                scenario_groups.essentials,
            ],
        )


class RemoteConfigMockedBackendAsmFeaturesNocache(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "REMOTE_CONFIG_MOCKED_BACKEND_ASM_FEATURES_NOCACHE",
            rc_api_enabled=True,
            weblog_env={"DD_APPSEC_ENABLED": "false", "DD_REMOTE_CONFIGURATION_ENABLED": "true"},
            scenario_groups=[scenario_groups.appsec, scenario_groups.remote_config],
        )


_PRODUCT_ADDED_AFTER_POLL_FFE_CONFIG = {
    "createdAt": "2024-04-17T19:40:53.716Z",
    "format": "SERVER",
    "environment": {"name": "Test"},
    "flags": {
        "product-added-after-poll-flag": {
            "key": "product-added-after-poll-flag",
            "enabled": True,
            "variationType": "STRING",
            "variations": {"on": {"key": "on", "value": "on"}},
            "allocations": [
                {"key": "default-allocation", "rules": [], "splits": [{"variationKey": "on", "shards": []}]}
            ],
        }
    },
}


class RemoteConfigProductAddedAfterPoll(DdTraceEndToEndScenario):
    """The real agent polls a mocked backend that holds one Remote Config state, loaded before the agent and the
    weblog start, and never changed. The state has files for ASM, LIVE_DEBUGGING and FFE_FLAGS, besides the
    ASM_FEATURES file that makes the tracer add ASM and the APM_TRACING file that makes it add LIVE_DEBUGGING after
    its first poll. FFE_FLAGS does not depend on a file: the tracer lists it from its start, so only the race with
    its first poll can delay it.

    The agent sends nothing to a client that reports the targets version it already has, whatever products the
    client lists. A tracer that does not report targets version 0 when it adds a product therefore never gets the
    files of that product. The state never changes, so the files can only arrive through that request.
    """

    state_version = 5
    """The version of the state loaded in the mocked backend before the agent and the weblog start"""

    asm_features_path = "datadog/2/ASM_FEATURES/asm_features_activation/config"
    asm_path = "datadog/2/ASM/product-added-after-poll/config"
    apm_tracing_path = "datadog/2/APM_TRACING/product-added-after-poll/config"
    live_debugging_path = "datadog/2/LIVE_DEBUGGING/logProbe_product-added-after-poll/config"
    ffe_flags_path = "datadog/2/FFE_FLAGS/product-added-after-poll/config"

    def __init__(self) -> None:
        super().__init__(
            "REMOTE_CONFIG_PRODUCT_ADDED_AFTER_POLL",
            appsec_enabled=False,
            weblog_env={
                "DD_REMOTE_CONFIGURATION_ENABLED": "true",
                "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "1",
                "DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED": "true",
                "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "remote_config",
                # the provider waits for Remote Configuration, which arrives after the weblog starts
                "DD_EXPERIMENTAL_FLAGGING_PROVIDER_INITIALIZATION_TIMEOUT_MS": "100",
            },
            scenario_groups=[scenario_groups.remote_config],
        )

    def configure(self, config: pytest.Config) -> None:
        # imported here: utils._remote_config imports the context, which imports the scenarios
        from utils._remote_config import (  # noqa: PLC0415
            _build_base_command,
            build_apm_tracing_command,
            to_sdk_config_payload,
        )

        # the trigger of Dynamic Instrumentation, in both shapes: the tracer reads the one it supports, and the
        # shape can't be chosen before the tracer has sent its first poll
        apm_tracing = build_apm_tracing_command(1, [], dynamic_instrumentation_enabled=True)
        apm_tracing_config = json.loads(base64.b64decode(apm_tracing["target_files"][-1]["raw"]))
        apm_tracing_config["sdk_config"] = to_sdk_config_payload(apm_tracing_config)["sdk_config"]

        state = _build_base_command(
            {
                self.asm_features_path: {"asm": {"enabled": True}},
                self.asm_path: {
                    "rules_override": [{"on_match": ["block"], "rules_target": [{"tags": {"confidence": "1"}}]}]
                },
                self.apm_tracing_path: apm_tracing_config,
                self.live_debugging_path: {
                    "id": "product-added-after-poll",
                    "type": "LOG_PROBE",
                    "language": "python",
                    "where": {"typeName": "weblog", "methodName": "handler"},
                    "template": "product added after poll",
                    "segments": [{"str": "product added after poll"}],
                    "captureSnapshot": False,
                    "capture": {"maxReferenceDepth": 3},
                    "sampling": {"snapshotsPerSecond": 100},
                    "evaluateAt": "EXIT",
                },
                self.ffe_flags_path: _PRODUCT_ADDED_AFTER_POLL_FFE_CONFIG,
            },
            self.state_version,
        )
        self.mocked_backend_container.internal_mocked_responses.append(
            MockedBackendResponse(path="/api/v0.1/configurations", content=build_rc_configurations_protobuf(state))
        )
        super().configure(config)

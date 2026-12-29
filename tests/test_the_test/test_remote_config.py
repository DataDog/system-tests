import base64
from collections.abc import Callable
import json
from unittest.mock import patch

from utils import remote_config as rc, scenarios
from utils.dd_constants import Capabilities


@scenarios.test_the_test
def test_debugger_command_none():
    expected = {
        "targets": "ewogICJzaWduYXR1cmVzIjogWwogICAgewogICAgICAia2V5aWQiOiAiMTM5ZTM5NDBlNjRiNTQ5MTcyMjA4OGQ5YTBkNzQxNjI4ZmM4MjZlMDk0NzVkMzQxYTc4MGFjZGUzYzRiODA3MCIsCiAgICAgICJzaWciOiAiNWIyNDJlMDg5MjI0ZWExMzg5MjU0ZGE4MGQxMWQ3MWM4MDNkMGMyMGE1NDg1NzgwMGE2OTM4OWRhZjJlMjQwZTcyNTQ0Mjk0MjAzZWEyZWFmMDdmZjIzNjMxMzJjOGYxYWFmZTg4MTY0MTAwNWIwYzYwNjgwM2M4MWQzMzBiMGQiCiAgICB9CiAgXSwKICAic2lnbmVkIjogewogICAgIl90eXBlIjogInRhcmdldHMiLAogICAgImN1c3RvbSI6IHsKICAgICAgIm9wYXF1ZV9iYWNrZW5kX3N0YXRlIjogImV5Sm1iMjhpT2lBaVltRnlJbjA9IgogICAgfSwKICAgICJleHBpcmVzIjogIjMwMDAtMDEtMDFUMDA6MDA6MDBaIiwKICAgICJzcGVjX3ZlcnNpb24iOiAiMS4wIiwKICAgICJ0YXJnZXRzIjoge30sCiAgICAidmVyc2lvbiI6IDAKICB9Cn0=",
        "target_files": [],
        "client_configs": [],
    }

    obeserved = rc.build_debugger_command(None, 0)

    assert obeserved == expected


@scenarios.test_the_test
def test_debugger_command_one_probe():
    probes = [
        {
            "language": "",
            "id": "log170aa-acda-4453-9111-1478a6method",
            "type": "LOG_PROBE",
            "where": {"typeName": "ACTUAL_TYPE_NAME", "methodName": "Pii", "sourceFile": None},
            "evaluateAt": "EXIT",
            "captureSnapshot": True,
            "capture": {"maxFieldCount": 200},
        }
    ]

    expected = {
        "targets": "ewogICJzaWduYXR1cmVzIjogWwogICAgewogICAgICAia2V5aWQiOiAiMTM5ZTM5NDBlNjRiNTQ5MTcyMjA4OGQ5YTBkNzQxNjI4ZmM4MjZlMDk0NzVkMzQxYTc4MGFjZGUzYzRiODA3MCIsCiAgICAgICJzaWciOiAiZjk0NzliYTAyNDRkYjBlMDAxNjdiZjczNTE0NTQxMWZmOTk3MmU2NWI0Njc5NzllODZjNDRiZmNhZmQ2OGEyNjQ4YzcyOGVkMDEwOTZhNDg4YmQ3ZWJjYTMyZTUzMWNjODdiYjBkYWYxMDA2YWQxODRjNTQ4OTQyN2Q5Nzc4MDMiCiAgICB9CiAgXSwKICAic2lnbmVkIjogewogICAgIl90eXBlIjogInRhcmdldHMiLAogICAgImN1c3RvbSI6IHsKICAgICAgIm9wYXF1ZV9iYWNrZW5kX3N0YXRlIjogImV5Sm1iMjhpT2lBaVltRnlJbjA9IgogICAgfSwKICAgICJleHBpcmVzIjogIjMwMDAtMDEtMDFUMDA6MDA6MDBaIiwKICAgICJzcGVjX3ZlcnNpb24iOiAiMS4wIiwKICAgICJ0YXJnZXRzIjogewogICAgICAiZGF0YWRvZy8yL0xJVkVfREVCVUdHSU5HL2xvZ1Byb2JlX2xvZzE3MGFhLWFjZGEtNDQ1My05MTExLTE0NzhhNm1ldGhvZC9jb25maWciOiB7CiAgICAgICAgImN1c3RvbSI6IHsKICAgICAgICAgICJ2IjogMQogICAgICAgIH0sCiAgICAgICAgImhhc2hlcyI6IHsKICAgICAgICAgICJzaGEyNTYiOiAiZWNmMzQ3ZmIwZWE0NjE2ZmU1NTc2YzIyODNhYWY1NmUyNjFmYmNjZDMxNjJiYTIxZjNjZmQwNDJjM2VjOWFjNSIKICAgICAgICB9LAogICAgICAgICJsZW5ndGgiOiAyODkKICAgICAgfQogICAgfSwKICAgICJ2ZXJzaW9uIjogMQogIH0KfQ==",
        "target_files": [
            {
                "path": "datadog/2/LIVE_DEBUGGING/logProbe_log170aa-acda-4453-9111-1478a6method/config",
                "raw": "ewogICJsYW5ndWFnZSI6ICIiLAogICJpZCI6ICJsb2cxNzBhYS1hY2RhLTQ0NTMtOTExMS0xNDc4YTZtZXRob2QiLAogICJ0eXBlIjogIkxPR19QUk9CRSIsCiAgIndoZXJlIjogewogICAgInR5cGVOYW1lIjogIkFDVFVBTF9UWVBFX05BTUUiLAogICAgIm1ldGhvZE5hbWUiOiAiUGlpIiwKICAgICJzb3VyY2VGaWxlIjogbnVsbAogIH0sCiAgImV2YWx1YXRlQXQiOiAiRVhJVCIsCiAgImNhcHR1cmVTbmFwc2hvdCI6IHRydWUsCiAgImNhcHR1cmUiOiB7CiAgICAibWF4RmllbGRDb3VudCI6IDIwMAogIH0KfQ==",
            }
        ],
        "client_configs": ["datadog/2/LIVE_DEBUGGING/logProbe_log170aa-acda-4453-9111-1478a6method/config"],
    }

    obeserved = rc.build_debugger_command(probes, 1)

    assert obeserved == expected


@scenarios.test_the_test
def test_to_sdk_config_payload():
    """The lib_config object is replaced by an env-var-keyed sdk_config, everything else is kept"""
    observed = rc.to_sdk_config_payload(
        {
            "schema_version": "v1.0.0",
            "action": "enable",
            "service_target": {"service": "weblog", "env": "system-tests"},
            "lib_config": {
                "library_language": "all",
                "library_version": "latest",
                "tracing_enabled": True,
                "dynamic_instrumentation_enabled": False,
                "tracing_sampling_rate": 0.5,
                "code_origin_enabled": None,
            },
        }
    )

    assert observed == {
        "schema_version": "v1.0.0",
        "action": "enable",
        "service_target": {"service": "weblog", "env": "system-tests"},
        "sdk_config": {
            "service_name": "weblog",
            "env": "system-tests",
            "config": {
                "DD_TRACE_ENABLED": "true",
                "DD_DYNAMIC_INSTRUMENTATION_ENABLED": "false",
                "DD_TRACE_SAMPLE_RATE": "0.5",
            },
        },
    }


@scenarios.test_the_test
def test_to_sdk_config_payload_complex_values():
    """Settings that are objects in lib_config are serialized to their environment variable form"""
    observed = rc.to_sdk_config_payload(
        {
            "service_target": {"service": "*", "env": "*"},
            "lib_config": {
                "tracing_header_tags": [
                    {"header": "X-Test-Header", "tag_name": "test_header_rc"},
                    {"header": "Content-Length", "tag_name": ""},
                ],
                "tracing_tags": ["rc_key1:val1", "rc_key2:val2"],
                "tracing_service_mapping": [{"from_key": "inbound", "to_name": "outbound"}],
                "tracing_sampling_rules": [
                    {
                        "sample_rate": 0.8,
                        "service": "test_service",
                        "resource": "*",
                        "tags": [{"key": "tag-a", "value_glob": "tag-a-val*"}],
                        "provenance": "customer",
                    }
                ],
            },
        }
    )

    assert observed["sdk_config"]["config"] == {
        "DD_TRACE_HEADER_TAGS": "X-Test-Header:test_header_rc,Content-Length",
        "DD_TAGS": "rc_key1:val1,rc_key2:val2",
        "DD_SERVICE_MAPPING": "inbound:outbound",
        # the list of tag clauses becomes the map the environment variable expects
        "DD_TRACE_SAMPLING_RULES": (
            '[{"sample_rate": 0.8, "service": "test_service", "resource": "*", '
            '"tags": {"tag-a": "tag-a-val*"}, "provenance": "customer"}]'
        ),
    }


@scenarios.test_the_test
def test_to_sdk_config_payload_handles_projected_and_non_projected_settings():
    """Only settings with an environment-variable projection are included in sdk_config."""
    observed = rc.to_sdk_config_payload(
        {
            "service_target": {"service": "weblog", "env": "system-tests"},
            "lib_config": {
                "dynamic_sampling_enabled": "true",
                "live_debugging_enabled": True,
                "not_a_known_setting": True,
                "exception_replay_enabled": True,
            },
        }
    )

    assert observed["sdk_config"]["config"] == {
        "DD_EXCEPTION_REPLAY_ENABLED": "true",
        "DD_LIVE_DEBUGGING_ENABLED": "true",
    }


@scenarios.test_the_test
def test_to_sdk_config_payload_empty_lib_config():
    """An empty config resets every remotely set value, and stays empty once translated"""
    observed = rc.to_sdk_config_payload({"action": "enable", "lib_config": {"tracing_sampling_rate": None}})

    assert observed == {"action": "enable", "sdk_config": {"config": {}}}


@scenarios.test_the_test
def test_apm_tracing_command_settings_are_all_mapped():
    """Every setting the APM_TRACING builders can emit must have a known sdk_config translation"""
    _, apm_config = rc.build_combined_apm_tracing_and_debugger_command(
        1,
        [],
        dynamic_instrumentation_enabled=True,
        exception_replay_enabled=True,
        live_debugging_enabled=True,
        code_origin_enabled=True,
        dynamic_sampling_enabled=True,
    )
    unknown = set(apm_config["lib_config"]) - set(rc.APM_TRACING_ENV_VAR_NAMES) - rc._LIB_CONFIG_METADATA_KEYS  # noqa: SLF001

    assert not unknown, f"APM_TRACING_ENV_VAR_NAMES is missing an entry for {unknown}"


@scenarios.test_the_test
def test_build_apm_tracing_command_use_sdk_config():
    """The command carries the sdk_config shape, while prev_payloads keeps the legacy one"""
    prev_payloads: list[dict] = []
    command = rc.build_apm_tracing_command(1, prev_payloads, dynamic_instrumentation_enabled=True, use_sdk_config=True)

    sent = json.loads(base64.b64decode(command["target_files"][0]["raw"]))
    assert "lib_config" not in sent
    assert sent["sdk_config"]["config"]["DD_DYNAMIC_INSTRUMENTATION_ENABLED"] == "true"

    # the next command inherits its defaults from prev_payloads, which stays in the legacy shape
    assert prev_payloads[-1]["lib_config"]["dynamic_instrumentation_enabled"] is True


@scenarios.test_the_test
def test_build_apm_tracing_command_legacy_by_default():
    """Libraries that do not advertise SDK_CONFIGURATION keep receiving lib_config"""
    command = rc.build_apm_tracing_command(1, [], dynamic_instrumentation_enabled=True)

    sent = json.loads(base64.b64decode(command["target_files"][0]["raw"]))
    assert "sdk_config" not in sent
    assert sent["lib_config"]["dynamic_instrumentation_enabled"] is True


_MULTICONFIG_LOG_PROBE = {"id": "multiconfig-log-probe", "type": "LOG_PROBE"}
_MULTICONFIG_LOG_PROBE_PATH = "datadog/2/LIVE_DEBUGGING/logProbe_multiconfig-log-probe/config"


def _wildcard_dynamic_instrumentation_disabled_config() -> dict:
    """Return an org-wide APM_TRACING config, in the legacy shape, that disables DI"""
    return {
        "schema_version": "v1.0.0",
        "action": "enable",
        "lib_config": {"tracing_enabled": True, "dynamic_instrumentation_enabled": False},
        "service_target": {"service": "*", "env": "*"},
    }


def _build_weblog_dynamic_instrumentation_enabled_multiconfig_command(
    prev_payloads: list[dict], *, use_sdk_config: bool
) -> dict:
    """Build a multiconfig command adding a weblog config that enables DI, with one log probe"""
    return rc.build_combined_apm_tracing_and_debugger_command_multiconfig(
        1,
        prev_payloads,
        [_MULTICONFIG_LOG_PROBE],
        dynamic_instrumentation_enabled=True,
        exception_replay_enabled=None,
        live_debugging_enabled=None,
        code_origin_enabled=None,
        dynamic_sampling_enabled=None,
        service_name="weblog",
        env="system-tests",
        use_sdk_config=use_sdk_config,
    )


def _sent_apm_tracing_payloads(command: dict) -> list[dict]:
    """Decode the command's APM_TRACING target files, in command order"""
    return [
        json.loads(base64.b64decode(target_file["raw"]))
        for target_file in command["target_files"]
        if "/APM_TRACING/" in target_file["path"]
    ]


@scenarios.test_the_test
def test_build_multiconfig_command_use_sdk_config():
    """Every accumulated and new APM_TRACING payload carries the sdk_config shape"""
    prev_payloads = [_wildcard_dynamic_instrumentation_disabled_config()]
    command = _build_weblog_dynamic_instrumentation_enabled_multiconfig_command(prev_payloads, use_sdk_config=True)

    sent = _sent_apm_tracing_payloads(command)

    assert len(sent) == 2  # the accumulated wildcard config and the new one
    for payload in sent:
        assert "lib_config" not in payload
        assert "sdk_config" in payload
    assert sent[0]["sdk_config"]["service_name"] == "*"
    assert sent[0]["sdk_config"]["config"]["DD_DYNAMIC_INSTRUMENTATION_ENABLED"] == "false"
    assert sent[1]["sdk_config"]["config"]["DD_DYNAMIC_INSTRUMENTATION_ENABLED"] == "true"
    assert _MULTICONFIG_LOG_PROBE_PATH in [target_file["path"] for target_file in command["target_files"]]

    # prev_payloads gains the new config in the legacy shape, as later calls re-send it
    assert len(prev_payloads) == 2
    assert prev_payloads[-1]["lib_config"]["dynamic_instrumentation_enabled"] is True


@scenarios.test_the_test
def test_build_multiconfig_command_legacy_shape():
    """Libraries that do not advertise SDK_CONFIGURATION keep receiving lib_config"""
    prev_payloads = [_wildcard_dynamic_instrumentation_disabled_config()]
    command = _build_weblog_dynamic_instrumentation_enabled_multiconfig_command(prev_payloads, use_sdk_config=False)

    sent = _sent_apm_tracing_payloads(command)

    assert len(sent) == 2
    for payload in sent:
        assert "sdk_config" not in payload
        assert "lib_config" in payload
    assert _MULTICONFIG_LOG_PROBE_PATH in [target_file["path"] for target_file in command["target_files"]]


@scenarios.test_the_test
def test_sdk_configuration_alone_selects_sdk_config():
    """SDK_CONFIGURATION without per-setting APM_TRACING capabilities selects sdk_config."""
    assert rc.resolve_sdk_configuration_contract(
        {
            Capabilities.ASM_ACTIVATION,
            Capabilities.APM_TRACING_MULTICONFIG,
            Capabilities.SDK_CONFIGURATION,
        }
    )


@scenarios.test_the_test
def test_sdk_configuration_with_apm_tracing_capabilities_selects_sdk_config():
    """Node.js uses sdk_config while continuing to advertise per-setting capabilities."""
    capabilities = {
        Capabilities.APM_TRACING_CUSTOM_TAGS,
        Capabilities.APM_TRACING_ENABLED,
        Capabilities.APM_TRACING_HTTP_HEADER_TAGS,
        Capabilities.APM_TRACING_LOGS_INJECTION,
        Capabilities.APM_TRACING_SAMPLE_RATE,
        Capabilities.APM_TRACING_SAMPLE_RULES,
        Capabilities.APM_TRACING_MULTICONFIG,
        Capabilities.APM_TRACING_ENABLE_CODE_ORIGIN,
        Capabilities.APM_TRACING_ENABLE_DYNAMIC_INSTRUMENTATION,
        Capabilities.APM_TRACING_ENABLE_LIVE_DEBUGGING,
        Capabilities.SDK_CONFIGURATION,
    }

    assert rc.resolve_sdk_configuration_contract(capabilities, library_name="nodejs") is True


@scenarios.test_the_test
def test_php_bit_49_collision_with_apm_tracing_capabilities_selects_lib_config():
    """PHP uses bit 49 for ASM_RAW_RESPONSE_BODY and continues to consume lib_config."""
    capabilities = {
        Capabilities.APM_TRACING_CUSTOM_TAGS,
        Capabilities.APM_TRACING_ENABLED,
        Capabilities.APM_TRACING_HTTP_HEADER_TAGS,
        Capabilities.APM_TRACING_LOGS_INJECTION,
        Capabilities.APM_TRACING_SAMPLE_RATE,
        Capabilities.APM_TRACING_SAMPLE_RULES,
        Capabilities.APM_TRACING_MULTICONFIG,
        Capabilities.SDK_CONFIGURATION,
    }

    assert rc.resolve_sdk_configuration_contract(capabilities, library_name="php") is False


@scenarios.test_the_test
def test_apm_tracing_capabilities_without_sdk_configuration_select_lib_config():
    """Per-setting APM_TRACING capabilities without SDK_CONFIGURATION select lib_config."""
    capabilities = {
        Capabilities.APM_TRACING_CUSTOM_TAGS,
        Capabilities.APM_TRACING_ENABLED,
        Capabilities.APM_TRACING_HTTP_HEADER_TAGS,
        Capabilities.APM_TRACING_LOGS_INJECTION,
        Capabilities.APM_TRACING_SAMPLE_RATE,
        Capabilities.APM_TRACING_SAMPLE_RULES,
        Capabilities.APM_TRACING_MULTICONFIG,
    }

    assert rc.resolve_sdk_configuration_contract(capabilities) is False


@scenarios.test_the_test
def test_resolve_sdk_configuration_contract_waits_for_apm_capabilities():
    """Capability registration is inconclusive until an APM_TRACING capability is present."""

    assert rc.resolve_sdk_configuration_contract({Capabilities.ASM_ACTIVATION}) is None
    assert rc.resolve_sdk_configuration_contract(set()) is None

    assert (
        rc.resolve_sdk_configuration_contract(
            {
                Capabilities.ASM_ACTIVATION,
                Capabilities.ASM_AUTO_USER_INSTRUM_MODE,
                Capabilities.SDK_CONFIGURATION,
            }
        )
        is None
    )

    assert (
        rc.resolve_sdk_configuration_contract(
            {Capabilities.APM_TRACING_MULTICONFIG, Capabilities.APM_TRACING_ENABLE_CODE_ORIGIN}
        )
        is False
    )


@scenarios.test_the_test
def test_apm_tracing_capabilities_exclude_sdk_configuration():
    """SDK_CONFIGURATION must not count as evidence that APM_TRACING capabilities registered.

    It is the bit whose meaning is ambiguous, so using it as its own evidence would defeat
    `resolve_sdk_configuration_contract`.
    """
    assert Capabilities.SDK_CONFIGURATION not in rc.APM_TRACING_CAPABILITIES
    assert rc.LEGACY_APM_TRACING_CAPABILITIES <= rc.APM_TRACING_CAPABILITIES
    assert Capabilities.APM_TRACING_MULTICONFIG in rc.APM_TRACING_CAPABILITIES


def _make_rc_poll(runtime_id: str, overwrite_index: int | None) -> dict:
    headers = [("st-proxy-overwrite-rc-response", str(overwrite_index))] if overwrite_index is not None else []
    return {
        "path": "/v0.7/config",
        "request": {"content": {"client": {"client_tracer": {"runtime_id": runtime_id}}}},
        "response": {"headers": headers},
    }


@scenarios.test_the_test
def test_send_sequential_commands_default_waits_for_commands_plus_ack():
    commands = [{"cmd": 0}, {"cmd": 1}]
    polls = [
        _make_rc_poll("rt-1", None),
        _make_rc_poll("rt-1", 0),
        _make_rc_poll("rt-1", 1),
        _make_rc_poll("rt-1", 1),  # 1st ACK (count=3 == len(commands)+1)
    ]
    seen: list[int | None] = []

    def fake_wait_for(fn: Callable[[dict], bool], timeout: int) -> bool:
        del timeout
        for i, p in enumerate(polls):
            if fn(p):
                seen.append(i)
                return True
        return False

    with (
        patch.object(rc.SequentialRemoteConfigJsonMockedTracerResponse, "send"),
        patch.object(rc.library, "wait_for", side_effect=fake_wait_for),
    ):
        rc.send_sequential_commands(commands)

    assert seen == [3]


@scenarios.test_the_test
def test_send_sequential_commands_infers_count_from_expected_requests():
    commands = [{"cmd": 0}, {"cmd": 1}]
    expected_requests = [{"req": 0}, {"req": 1}, {"req": 2}, {"req": 3}]  # len == 4 == len(commands) + 2
    polls = [
        _make_rc_poll("rt-1", 0),
        _make_rc_poll("rt-1", 1),
        _make_rc_poll("rt-1", 1),  # 1st ACK (count=3) - must keep waiting
        _make_rc_poll("rt-1", 1),  # 2nd ACK (count=4) - satisfies expected_requests
    ]
    seen: list[int | None] = []

    def fake_wait_for(fn: Callable[[dict], bool], timeout: int) -> bool:
        del timeout
        for i, p in enumerate(polls):
            if fn(p):
                seen.append(i)
                return True
        return False

    with (
        patch.object(rc.SequentialRemoteConfigJsonMockedTracerResponse, "send"),
        patch.object(rc.library, "wait_for", side_effect=fake_wait_for),
    ):
        rc.send_sequential_commands(commands, expected_requests=expected_requests)

    assert seen == [3]

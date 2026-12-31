"""Offline provider lifecycle through the real OpenFeature SDK, isolated from the tracer."""

import json
import hashlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from utils import features, pytest, scenarios, slow
from utils.docker_fixtures import ParametricTestClientApi as APMLibrary
from utils.mocked_backend import MockedBackendServer
from utils.mocked_backend.ffe import RULES_CONFIG_PATH, load_rules_wire_fixture

WIRE = (Path(__file__).parent / "core-provider-rules-wire.json").read_text()
FETCHED_WIRE = json.dumps(load_rules_wire_fixture())
CONTEXTS = [
    {"targetingKey": "subject-us", "country": "US", "dd_assignment_token": "private-token-us"},
    {"targetingKey": "subject-fr", "country": "FR", "dd_assignment_token": "private-token-fr"},
]
ENCODING_FINGERPRINT = json.dumps(
    {
        "version": 1,
        "sdk": {"name": "browser", "version": "system-test"},
        "capabilities": ["assignment-encoding-flag-key-256-v1"],
    }
)
BASELINE_WIRES = json.loads((Path(__file__).parent / "core-provider-baseline-wires.json").read_text())
PARITY_WIRES = json.loads((Path(__file__).parent / "core-provider-parity-wires.json").read_text())


@pytest.fixture
def library_env(mocked_backend: MockedBackendServer) -> dict[str, str]:
    return {
        "SYSTEM_TESTS_FFE_RULES_BASE_URL": mocked_backend.ffe_library_base_url,
        "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false",
    }


def assert_evaluation(result: dict[str, Any], *, value: bool, variant: str, reason: str) -> None:
    assert result["value"] is value, result
    assert result["reason"] == reason, result
    assert result.get("variant") == variant, result
    assert result.get("errorCode") is None, result


def assert_offline(result: dict[str, Any], mocked_backend: MockedBackendServer, *, exposure_events: int = 0) -> None:
    assert result["startup"]["status"] == "READY", result
    assert result["startup"]["readyEvents"] == 1, result
    assert result["startup"]["httpRequests"] == 0, result
    assert result["status"] == "READY", result
    assert result["errorEvents"] == 0, result
    assert result["httpRequests"] == 0, result
    assert result["exposureEvents"] == exposure_events, result
    assert mocked_backend.ffe_get_requests() == []


@scenarios.parametric
@features.feature_flags_portable_configuration
@slow
class Test_FFE_Core_Provider:
    def test_configuration_codec_roundtrips(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        with test_library:
            for format_ in ("rules", "precomputed", "encoded"):
                result = test_library.ffe_core_provider(
                    {
                        "operation": "roundtrip",
                        "wire": WIRE,
                        "contexts": CONTEXTS,
                        "format": format_,
                        **({"clientFingerprint": ENCODING_FINGERPRINT} if format_ == "encoded" else {}),
                    }
                )
                assert_offline(result, mocked_backend)
                assert result["startup"]["hooks"] == 0
                serialized = json.loads(result["serialized"])
                assert json.loads(result["restored"]) == serialized
                assert_evaluation(result["results"][0], value=True, variant="on", reason="TARGETING_MATCH")
                metadata = result["results"][0]["flagMetadata"]
                assert metadata["__dd_allocation_key"] == "allocation"
                assert metadata["__dd_split_serial_id"] == 7
                assert metadata["__dd_do_log"] is True
                assert metadata["__dd_observe_full_evaluation_data"] is False
                if format_ == "rules":
                    assert set(serialized) == {"version", "rules"}
                    assert serialized["version"] == 1
                    assert serialized["rules"]["etag"] == "rules-etag"
                    assert_evaluation(result["results"][1], value=False, variant="off", reason="SPLIT")
                else:
                    assert set(serialized) == {"version", "precomputed"}
                    assert serialized["version"] == (2 if format_ == "encoded" else 1)
                    snapshot = serialized["precomputed"]
                    assert snapshot["context"] == {"targetingKey": "subject-us", "country": "US"}
                    assert snapshot["fetchedAt"] > 0
                    attributes = json.loads(snapshot["response"])["data"]["attributes"]
                    assert attributes["format"] == "PRECOMPUTED"
                    assert attributes["observeFullEvaluationData"] is False
                    assert attributes["obfuscated"] is (format_ == "encoded")
                    flags = attributes["flags"]
                    if format_ == "encoded":
                        encoding = attributes["obfuscation"]
                        assert encoding["scheme"] == "flag-key-sha256-v1"
                        salt = bytes.fromhex(encoding["salt"])
                        assert len(salt) == 16
                        assert set(flags) == {
                            hashlib.sha256(b"datadog.feature-flags.flag-key.v1\0" + salt + key.encode()).hexdigest()
                            for key in ("test-flag", "prerequisite")
                        }
                    else:
                        assert set(flags) == {"test-flag", "prerequisite"}
                    mismatch = result["results"][1]
                    assert mismatch["value"] is False
                    assert mismatch["reason"] == "ERROR"
                    assert mismatch["errorCode"] == "INVALID_CONTEXT"
                assert "private-token" not in json.dumps(result)

    def test_malformed_configuration_codecs(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        cases = [
            ("private-invalid-json", "configurationError"),
            (json.dumps({"version": 999}), "configurationError"),
            (json.dumps({"version": 1}), None),
            (json.dumps({"version": 1, "rules": {"response": "!private-invalid-protobuf!"}}), "rulesError"),
            (json.dumps({"version": 1, "precomputed": {"response": "private-invalid-json"}}), "precomputedError"),
            (
                json.dumps(
                    {
                        "version": 2,
                        "precomputed": {
                            "response": json.dumps(
                                {
                                    "data": {
                                        "attributes": {
                                            "createdAt": "2026-11-19T00:00:00Z",
                                            "format": "PRECOMPUTED",
                                            "flags": {},
                                            "obfuscated": True,
                                        }
                                    }
                                }
                            )
                        },
                    }
                ),
                "precomputedError",
            ),
        ]
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "invalid-codec",
                    "wire": WIRE,
                    "contexts": CONTEXTS,
                    "invalidWires": [wire for wire, _ in cases],
                }
            )
        assert_offline(result, mocked_backend)
        assert result["configurationChangedEvents"] == 0, result
        assert len(result["rejected"]) == len(cases)
        for rejected, (_, diagnostic) in zip(result["rejected"], cases, strict=True):
            assert rejected["errorName"] == "TypeError"
            assert isinstance(rejected["errorMessage"], str)
            assert rejected["status"] == "READY"
            assert rejected["errorEvents"] == 0
            assert rejected["configurationChangedEvents"] == 0
            assert rejected["unchanged"] is True
            assert {key: isinstance(value, str) for key, value in rejected["diagnostics"].items()} == {
                key: key == diagnostic for key in ("configurationError", "rulesError", "precomputedError")
            }
            assert_evaluation(rejected["result"], value=True, variant="on", reason="TARGETING_MATCH")
        assert "private-invalid" not in json.dumps(result)

    def test_synchronous_bootstrap(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider({"operation": "bootstrap", "wire": WIRE, "contexts": CONTEXTS})

        assert_offline(result, mocked_backend)
        assert result["startup"]["hooks"] == 0
        assert_evaluation(result["results"][0], value=True, variant="on", reason="TARGETING_MATCH")
        assert_evaluation(result["results"][1], value=False, variant="off", reason="SPLIT")

    def test_overlapping_contexts(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider({"operation": "overlap", "wire": WIRE, "contexts": CONTEXTS})

        assert_offline(result, mocked_backend, exposure_events=4)
        assert_evaluation(result["results"][0], value=True, variant="on", reason="TARGETING_MATCH")
        assert_evaluation(result["results"][1], value=False, variant="off", reason="SPLIT")
        observations = {item["subject"]: item for item in result["observations"]}
        assert len(result["observations"]) == 2
        for context, expected in zip(CONTEXTS, [True, False], strict=True):
            observed = observations[context["targetingKey"]]
            assert observed["value"] is expected
            assert len(observed["dependencies"]) == 1
            assert observed["dependencies"][0]["flag"] == "prerequisite"
            assert observed["dependencies"][0]["value"] is expected
            assert observed["consumed"] == []
        exposures = result["exposures"]
        assert len(exposures) == 4, exposures
        assert {(item["subject"]["id"], item["flag"]["key"]) for item in exposures} == {
            (context["targetingKey"], flag) for context in CONTEXTS for flag in ("test-flag", "prerequisite")
        }
        for exposure in exposures:
            expected_country = "US" if exposure["subject"]["id"] == "subject-us" else "FR"
            assert exposure["subject"]["attributes"] == {"country": expected_country}
        assert "private-token" not in json.dumps(result)

    def test_refresh_and_rejected_replacement(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        with test_library:
            for response in ("valid", "forbidden"):
                mocked_backend.client.ffe_set_response(response, response_format="protobuf")
                request_count = len(mocked_backend.ffe_get_requests())
                result = test_library.ffe_core_provider(
                    {
                        "operation": "refresh",
                        "wire": WIRE,
                        "replacementWire": WIRE if response == "valid" else FETCHED_WIRE,
                        "contexts": [CONTEXTS[1]],
                        "fetchOptions": {"distributionChannel": "server", "apiKey": "system-tests-key", "env": "test"},
                    }
                )
                assert result["startup"]["status"] == "READY"
                assert result["startup"]["httpRequests"] == 0
                for phase in ("initial", "duringRefresh"):
                    assert_evaluation(result[phase], value=False, variant="off", reason="SPLIT")
                for phase in ("afterFetch", "afterInvalid"):
                    assert_evaluation(
                        result[phase],
                        value=response == "valid",
                        variant="on" if response == "valid" else "off",
                        reason="SPLIT",
                    )
                assert result["invalidUpdateError"] == "TypeError"
                assert result["unchanged"] is True
                assert result["afterFetchStatus"] == "READY"
                assert result["afterInvalidStatus"] == "READY"
                assert result["errorEvents"] == 0
                if response == "forbidden":
                    assert result["fetchError"] == {"name": "ConfigurationFetchError", "code": "http", "status": 403}
                else:
                    assert "fetchError" not in result
                assert_evaluation(
                    result["afterReplacement"],
                    value=response != "valid",
                    variant="off" if response == "valid" else "on",
                    reason="SPLIT",
                )
                notifications = result["notifications"]
                expected_values = [True, False] if response == "valid" else [True]
                assert len(notifications) == len(expected_values)
                assert result["configurationChangedEvents"] == len(expected_values)
                for notification, value in zip(notifications, expected_values, strict=True):
                    assert notification["status"] == "READY"
                    assert_evaluation(
                        notification["result"], value=value, variant="on" if value else "off", reason="SPLIT"
                    )
                assert result["status"] == "READY"
                assert result["httpRequests"] == 1
                assert result["exposureEvents"] == 0
                requests = mocked_backend.ffe_get_requests()[request_count:]
                assert len(requests) == 1, requests
                url = urlsplit(requests[0]["path"])
                assert url.path == f"{RULES_CONFIG_PATH}/server"
                assert parse_qs(url.query) == {"dd_env": ["test"]}
                assert requests[0]["headers"]["dd-api-key"] == "system-tests-key"

    def test_opt_in_exposure_tracking(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider({"operation": "tracking", "wire": WIRE, "contexts": CONTEXTS})

        assert_offline(result, mocked_backend, exposure_events=8)
        assert result["configurationChangedEvents"] == 2, result
        assert result["startup"]["hooks"] == 0
        assert result["beforeHook"] == 0
        assert result["deduplicated"] == 2
        assert result["failed"]["reason"] == "ERROR"
        assert result["failed"]["errorCode"] == "GENERAL"
        assert result["afterFailure"] == 2
        assert result["afterRetry"] == 4
        assert result["afterClose"] == 4  # The tracking helper owns this cache, not the provider.
        assert result["afterSameGeneration"] == 4
        assert result["afterNewGeneration"] == 6
        exposures = result["exposures"]
        assert len(exposures) == 8
        assert {(item["subject"]["id"], item["flag"]["key"], item["variant"]["key"]) for item in exposures[:4]} == {
            (context["targetingKey"], flag, "on" if context["country"] == "US" else "off")
            for context in CONTEXTS
            for flag in ("test-flag", "prerequisite")
        }
        assert "private-token" not in json.dumps(result)


@scenarios.parametric
@features.feature_flags_portable_configuration
@slow
class Test_FFE_Core_Provider_Rules_Baseline:
    """Portable rules behavior without precomputation or dependent-flag support."""

    def test_local_rules_bootstrap(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-bootstrap",
                    "wire": json.dumps(BASELINE_WIRES["initial"]),
                    "contexts": CONTEXTS * 4,
                }
            )
        self._assert_offline(result, mocked_backend)
        assert len(result["results"]) == 8
        for index, details in enumerate(result["results"]):
            self._assert_result(details, us=index % 2 == 0)
        assert "private-token" not in json.dumps(result)

    def test_rules_wire_roundtrip(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-roundtrip",
                    "wire": json.dumps(BASELINE_WIRES["initial"]),
                    "contexts": CONTEXTS,
                    "format": "rules",
                }
            )
        self._assert_offline(result, mocked_backend)
        for field in ("serialized", "restored"):
            wire = json.loads(result[field])
            assert set(wire) == {"version", "rules"}
            assert wire["version"] == 1
            assert wire["rules"]["etag"] == "baseline-initial"
            assert wire["rules"]["fetchedAt"] == 1793318400000
            assert isinstance(wire["rules"]["response"], str)
            assert wire["rules"]["response"]
        assert len(result["results"]) == 2
        for index, details in enumerate(result["results"]):
            self._assert_result(details, us=index == 0)

    def test_rejected_rules_replacement(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        invalid = [
            "private-invalid-json",
            json.dumps({"version": 999}),
            json.dumps({"version": 1}),
            json.dumps({"version": 1, "rules": {"response": "!private-invalid-protobuf!"}}),
            json.dumps({"version": 1, "rules": {"response": "Cg=="}}),
        ]
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-invalid-codec",
                    "wire": json.dumps(BASELINE_WIRES["initial"]),
                    "contexts": CONTEXTS,
                    "invalidWires": invalid,
                }
            )
        self._assert_offline(result, mocked_backend)
        assert len(result["rejected"]) == len(invalid)
        for rejected in result["rejected"]:
            assert isinstance(rejected["errorName"], str)
            assert rejected["errorName"]
            assert rejected["status"] == "READY"
            assert rejected["errorEvents"] == 0
            assert rejected["configurationChangedEvents"] == 0
            assert rejected["unchanged"] is True
            self._assert_result(rejected["result"], us=True)
        assert "private-invalid" not in json.dumps(result)

    def test_provider_instance_isolation(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-isolation",
                    "wire": json.dumps(BASELINE_WIRES["initial"]),
                    "replacementWire": json.dumps(BASELINE_WIRES["replacement"]),
                    "contexts": CONTEXTS,
                }
            )
        self._assert_offline(result, mocked_backend)
        for phase, values in (
            ("before", [[True, False], [False, True]]),
            ("afterFirst", [[False, True], [False, True]]),
            ("afterSecond", [[False, True], [True, False]]),
        ):
            assert len(result[phase]) == 2
            for provider, expected in zip(result[phase], values, strict=True):
                assert len(provider) == 2
                for index, (details, value) in enumerate(zip(provider, expected, strict=True)):
                    assert_evaluation(
                        details,
                        value=value,
                        variant="on" if value else "off",
                        reason="TARGETING_MATCH" if index == 0 else "SPLIT",
                    )

    def test_typed_values_errors_and_metadata(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        assignments: list[tuple[str, str, Any, Any, Any]] = [
            ("test-flag", "boolean", False, True, False),
            ("string-flag", "string", "default", "checkout", "legacy"),
            ("integer-flag", "integer", 0, 42, -7),
            ("number-flag", "number", 0.0, 1.25, -2.5),
            (
                "object-flag",
                "object",
                {},
                {"nested": {"enabled": True}, "list": [0, False, ""]},
                {"nested": {"enabled": False}, "list": [1]},
            ),
            ("quiet-flag", "boolean", False, True, False),
            ("zero-serial-flag", "boolean", False, True, False),
        ]
        queries = [
            {"flagKey": key, "type": kind, "defaultValue": default, "context": context}
            for key, kind, default, _, _ in assignments
            for context in CONTEXTS
        ]
        queries.extend(
            [
                {"flagKey": "private-missing-flag", "type": "boolean", "defaultValue": False, "context": CONTEXTS[0]},
                {"flagKey": "test-flag", "type": "string", "defaultValue": "default", "context": CONTEXTS[0]},
            ]
        )
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-evaluate",
                    "wire": json.dumps(PARITY_WIRES["typed"]),
                    "contexts": CONTEXTS,
                    "queries": queries,
                }
            )
        self._assert_offline(result, mocked_backend)
        assert len(result["results"]) == len(queries)
        for index, (key, _, _, us, fr) in enumerate(assignments):
            for offset, expected in enumerate((us, fr)):
                details = result["results"][index * 2 + offset]
                assert json.dumps(details["value"], sort_keys=True) == json.dumps(expected, sort_keys=True), details
                assert details["variant"] == ("on" if offset == 0 else "off"), details
                assert details["reason"] == ("TARGETING_MATCH" if offset == 0 else "SPLIT"), details
                assert details.get("errorCode") is None, details
                metadata = details["flagMetadata"]
                assert metadata["__dd_allocation_key"] == ("allocation" if offset == 0 else "fallback")
                assert metadata["__dd_do_log"] is (key != "quiet-flag")
                assert metadata["__dd_observe_full_evaluation_data"] is False
                assert type(metadata["__dd_split_serial_id"]) is int
                assert metadata["__dd_split_serial_id"] == (0 if key == "zero-serial-flag" else 7)
        for details, code, default in zip(
            result["results"][-2:], ("FLAG_NOT_FOUND", "TYPE_MISMATCH"), (False, "default"), strict=True
        ):
            assert details["value"] == default
            assert details["reason"] == "ERROR"
            assert details["errorCode"] == code
        assert "private-token" not in json.dumps(result)

    def test_update_notifications_and_rollback(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-update",
                    "wire": json.dumps(BASELINE_WIRES["initial"]),
                    "replacementWire": json.dumps(BASELINE_WIRES["replacement"]),
                    "contexts": CONTEXTS,
                }
            )
        self._assert_offline(result, mocked_backend)
        for phase, expected in (("before", True), ("after", False), ("afterInvalid", False), ("rollback", True)):
            assert_evaluation(
                result[phase], value=expected, variant="on" if expected else "off", reason="TARGETING_MATCH"
            )
        assert result["invalidRejected"] is True
        assert result["afterInvalidStatus"] == "READY"
        assert result["errorEvents"] == 0
        assert result["configurationChangedEvents"] == 2
        assert result["unchanged"] is True
        assert len(result["notifications"]) == 2
        for notification, expected in zip(result["notifications"], (False, True), strict=True):
            assert notification["status"] == "READY"
            assert_evaluation(
                notification["result"], value=expected, variant="on" if expected else "off", reason="TARGETING_MATCH"
            )
        assert "private-invalid-wire" not in json.dumps(result)

    def test_nested_attribute_rules(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        self._assert_operator(test_library, mocked_backend, "nested", {"profile": {"country": "US"}})

    def test_prefix_rules(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        self._assert_operator(test_library, mocked_backend, "prefix", {"country": "USA"})

    def test_hashed_membership_rules(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        self._assert_operator(test_library, mocked_backend, "hashed", {"country": "US"})

    @staticmethod
    def _assert_operator(
        test_library: APMLibrary, mocked_backend: MockedBackendServer, name: str, attributes: dict[str, Any]
    ) -> None:
        queries = [
            {
                "flagKey": "test-flag",
                "type": "boolean",
                "defaultValue": False,
                "context": {"targetingKey": "operator-match", **attributes},
            },
            {
                "flagKey": "test-flag",
                "type": "boolean",
                "defaultValue": True,
                "context": {"targetingKey": "operator-nonmatch", "country": "FR", "profile": {"country": "FR"}},
            },
        ]
        with test_library:
            result = test_library.ffe_core_provider(
                {
                    "operation": "baseline-evaluate",
                    "wire": json.dumps(PARITY_WIRES[name]),
                    "contexts": [],
                    "queries": queries,
                }
            )
        Test_FFE_Core_Provider_Rules_Baseline._assert_offline(result, mocked_backend)
        assert len(result["results"]) == 2
        for details, us in zip(result["results"], (True, False), strict=True):
            Test_FFE_Core_Provider_Rules_Baseline._assert_result(details, us=us)

    @staticmethod
    def _assert_offline(result: dict[str, Any], mocked_backend: MockedBackendServer) -> None:
        assert result["startup"]["status"] == "READY", result
        assert result["startup"]["hooks"] == 0, result
        assert result["status"] == "READY", result
        assert result["errorEvents"] == 0, result
        assert result["httpRequests"] == 0, result
        assert result["networkAttempts"] == 0, result
        assert mocked_backend.ffe_get_requests() == []

    @staticmethod
    def _assert_result(result: dict[str, Any], *, us: bool) -> None:
        assert_evaluation(result, value=us, variant="on" if us else "off", reason="TARGETING_MATCH" if us else "SPLIT")
        metadata = result["flagMetadata"]
        assert metadata["__dd_allocation_key"] == ("allocation" if us else "fallback")
        assert metadata["__dd_split_serial_id"] == 7
        assert metadata["__dd_do_log"] is True

"""Standalone SSR producer contract; intentionally does not initialize a browser SDK."""

import base64
from datetime import datetime
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from utils import features, pytest, scenarios, slow
from utils.docker_fixtures import ParametricTestClientApi as APMLibrary
from utils.mocked_backend import MockedBackendServer
from utils.mocked_backend.ffe import RULES_CONFIG_PATH, RESPONSE_SECRET, load_rules_wire_fixture

WIRE_FIXTURE = load_rules_wire_fixture()
CLIENT_TOKEN = "system-tests-client-token"
API_KEY = "system-tests-api-key"
CLIENT_OPTIONS = {"distributionChannel": "client", "clientToken": CLIENT_TOKEN, "env": "test env"}
SELECTION_VECTORS_PATH = Path(__file__).parent / "ffe-system-test-data" / "flag-selection" / "selection-vectors.json"
PRECOMPUTE_WIRE = Path(__file__).with_name("precompute-rules-wire.json").read_text()


@pytest.fixture
def library_env(mocked_backend: MockedBackendServer) -> dict[str, str]:
    return {"SYSTEM_TESTS_FFE_RULES_BASE_URL": mocked_backend.ffe_library_base_url}


def _assert_precompute_exposure_control(test_library: APMLibrary) -> None:
    result = test_library.ffe_precompute_configuration(
        {
            "wire": PRECOMPUTE_WIRE,
            "exposureControl": {"flagKey": "checkout", "context": {"targetingKey": "subject-us", "country": "US"}},
        }
    )
    assert "error" not in result, result
    assert result["controlEvaluation"]["value"] is True, result
    assert result["controlEvaluation"]["reason"] == "TARGETING_MATCH", result
    assert result["controlEvaluation"]["variant"] == "enabled", result
    assert result["httpRequests"] == 0, result
    assert result["exposureEvents"] == 1, result


@scenarios.parametric
@features.feature_flags_portable_configuration
@slow
class Test_FFE_Rules_Configuration:
    def test_fetch_and_serialize(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            for channel in (None, "server", "client"):
                case = channel or "default-server"
                options: dict[str, Any] = {"env": "test env"}
                if channel is not None:
                    options["distributionChannel"] = channel
                credential = "clientToken" if channel == "client" else "apiKey"
                options[credential] = CLIENT_TOKEN if channel == "client" else API_KEY
                request_count = len(mocked_backend.ffe_get_requests())
                result = test_library.ffe_fetch_rules_configuration(options)

                assert "error" not in result, (case, result)
                assert isinstance(result["wire"], str), case
                wire = json.loads(result["wire"])
                assert wire["version"] == WIRE_FIXTURE["version"], case
                # Protobuf re-encoding can omit defaults or pack fields differently.
                # Consumer-side semantic round trips are covered by the SDK package tests.
                assert base64.b64decode(wire["rules"]["response"], validate=True), case
                assert wire["rules"]["etag"] == WIRE_FIXTURE["rules"]["etag"], case
                assert isinstance(wire["rules"]["fetchedAt"], (int, float)), case
                assert wire["rules"]["fetchedAt"] > 0, case
                assert CLIENT_TOKEN not in result["wire"], case
                assert API_KEY not in result["wire"], case

                requests = mocked_backend.ffe_get_requests()[request_count:]
                assert len(requests) == 1, (case, requests)
                url = urlsplit(requests[0]["path"])
                assert url.path == f"{RULES_CONFIG_PATH}/{channel or 'server'}", case
                assert parse_qs(url.query) == {"dd_env": ["test env"]}, case
                headers = requests[0]["headers"]
                assert headers["accept"] == "application/protobuf", case
                assert headers.get("dd-client-token") == (CLIENT_TOKEN if channel == "client" else None), case
                assert headers.get("dd-api-key") == (None if channel == "client" else API_KEY), case
                assert headers["dd-client-library-language"] == "nodejs", case
                assert headers["dd-client-library-version"], case
                assert "__BUILD_ENV__" not in headers["dd-client-library-version"], case

    def test_fetch_failure(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        cases: list[tuple[str, str, int | None]] = [
            ("forbidden", "http", 403),
            ("server_error", "http", 500),
            ("redirect", "http", 302),
            ("malformed", "decode", None),
            ("empty", "invalid_response", None),
            ("wrong_content_type", "invalid_response", None),
            ("disconnect", "transport", None),
            ("truncated_body", "transport", None),
        ]
        with test_library:
            for response, code, status in cases:
                mocked_backend.client.ffe_set_response(response, response_format="protobuf")
                request_count = len(mocked_backend.ffe_get_requests())
                result = test_library.ffe_fetch_rules_configuration(CLIENT_OPTIONS)

                assert "wire" not in result, (response, result)
                error = result["error"]
                assert error["name"] == "ConfigurationFetchError", (response, result)
                assert error["code"] == code, (response, result)
                assert error.get("status") == status, (response, result)
                assert CLIENT_TOKEN not in json.dumps(result), response
                assert RESPONSE_SECRET not in json.dumps(result), response
                # Includes redirect protection: no follow-up request or automatic retry.
                requests = mocked_backend.ffe_get_requests()[request_count:]
                assert len(requests) == 1, (response, requests)

    @pytest.mark.parametrize("response", ["delayed", "delayed_body"], ids=["headers", "body"])
    def test_fetch_timeout(self, test_library: APMLibrary, mocked_backend: MockedBackendServer, response: str) -> None:
        mocked_backend.client.ffe_set_response(response, response_format="protobuf")
        # Allow connection setup, but expire before the full delayed response arrives.
        with test_library:
            result = test_library.ffe_fetch_rules_configuration({**CLIENT_OPTIONS, "timeoutMs": 2000})

        assert "wire" not in result
        error = result["error"]
        assert error["name"] == "ConfigurationFetchError"
        assert error["code"] == "timeout"
        assert error.get("status") is None
        assert CLIENT_TOKEN not in json.dumps(result)
        assert RESPONSE_SECRET not in json.dumps(result)
        assert len(mocked_backend.ffe_get_requests()) == 1

    @pytest.mark.parametrize("response", ["delayed", "delayed_body"], ids=["headers", "body"])
    def test_cancel_in_flight(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer, response: str
    ) -> None:
        mocked_backend.client.ffe_set_response(response, response_format="protobuf")
        with test_library:
            result = test_library.ffe_fetch_rules_configuration({**CLIENT_OPTIONS, "abortAfterMs": 2000})

        assert "wire" not in result
        assert result["error"]["name"] == "ConfigurationFetchError"
        assert result["error"]["code"] == "cancelled"
        assert result["error"].get("status") is None
        assert "private-cancellation-reason" not in json.dumps(result)
        assert CLIENT_TOKEN not in json.dumps(result)
        assert len(mocked_backend.ffe_get_requests()) == 1

    def test_cancel_before_request(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        with test_library:
            result = test_library.ffe_fetch_rules_configuration({**CLIENT_OPTIONS, "abort": True})

        assert "wire" not in result
        assert result["error"]["name"] == "ConfigurationFetchError"
        assert result["error"]["code"] == "cancelled"
        assert CLIENT_TOKEN not in json.dumps(result)
        assert API_KEY not in json.dumps(result)
        assert mocked_backend.ffe_get_requests() == []

    def test_reject_invalid_options(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            ("client-token-with-default-server", {"env": "test", "clientToken": CLIENT_TOKEN}),
            ("both-credentials", {**CLIENT_OPTIONS, "apiKey": API_KEY}),
            ("missing-server-key", {"env": "test"}),
            ("missing-client-token", {"distributionChannel": "client", "env": "test"}),
            ("blank-server-key", {"apiKey": " ", "env": "test"}),
            ("blank-client-token", {**CLIENT_OPTIONS, "clientToken": " "}),
            ("credential-newline", {**CLIENT_OPTIONS, "clientToken": f"{CLIENT_TOKEN}\r\nX-Test: value"}),
            ("invalid-channel", {**CLIENT_OPTIONS, "distributionChannel": "unknown"}),
            ("missing-env", {"apiKey": API_KEY}),
            ("blank-env", {**CLIENT_OPTIONS, "env": " "}),
            ("unknown-site", {**CLIENT_OPTIONS, "site": "datadoghq.com.attacker.invalid"}),
            ("site-with-path", {**CLIENT_OPTIONS, "site": "datadoghq.com/path"}),
            ("zero-timeout", {**CLIENT_OPTIONS, "timeoutMs": 0}),
            ("negative-timeout", {**CLIENT_OPTIONS, "timeoutMs": -1}),
        ]
        # Share the container; the endpoint still starts a fresh helper process for each case.
        with test_library:
            for case, options in cases:
                result = test_library.ffe_fetch_rules_configuration(options)
                assert "wire" not in result, (case, result)
                assert result["error"]["name"] == "ConfigurationFetchError", (case, result)
                assert result["error"]["code"] == "invalid_options", (case, result)
                assert CLIENT_TOKEN not in json.dumps(result), case
                assert API_KEY not in json.dumps(result), case
                assert mocked_backend.ffe_get_requests() == [], case


@scenarios.parametric
@features.feature_flags_portable_configuration
@slow
class Test_FFE_Rules_Configuration_Selection:
    @pytest.mark.parametrize("channel", ["client", "server"])
    def test_canonical_selection_vectors(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer, channel: str
    ) -> None:
        vectors = json.loads(SELECTION_VECTORS_PATH.read_text(encoding="utf-8"))
        # Raw-query cases exercise backend percent-decoding, not an SDK option.
        sdk_cases = [vector for vector in vectors["cases"] if "sdk" in vector]
        assert sdk_cases, "No canonical SDK selection vectors found"
        credential = {"clientToken": CLIENT_TOKEN} if channel == "client" else {"apiKey": API_KEY}
        options = {"distributionChannel": channel, "env": "test env", **credential}
        with test_library:
            baseline = test_library.ffe_fetch_rules_configuration(options)
            assert "error" not in baseline, (channel, baseline)
            assert baseline["diagnostics"] == [], (channel, baseline)
            original = json.loads(baseline["wire"])
            for vector in sdk_cases:
                case = (channel, vector["name"])
                selection = {
                    field: vector["query"][parameter]
                    for field, parameter in (
                        ("tags", "selected_flag_tags"),
                        ("keyPatterns", "selected_flag_key_patterns"),
                    )
                    if parameter in vector["query"]
                }
                request_count = len(mocked_backend.ffe_get_requests())
                result = test_library.ffe_fetch_rules_configuration({**options, "flagSelection": selection})
                assert "error" not in result, (case, result)
                requests = mocked_backend.ffe_get_requests()[request_count:]
                assert len(requests) == 1, (case, requests)
                url = urlsplit(requests[0]["path"])
                assert url.path == f"{RULES_CONFIG_PATH}/{channel}", case
                expected_query = {"dd_env": ["test env"]}
                sdk = vector["sdk"]
                if "dropped" in sdk:
                    assert len(result["diagnostics"]) == 1, (case, result)
                    assert result["diagnostics"][0].startswith(f"flagSelection was not sent ({sdk['dropped']}: "), (
                        case,
                        result,
                    )
                    assert result["diagnostics"][0].endswith("). Loading the full flag configuration."), (case, result)
                else:
                    for field, parameter in (
                        ("tags", "selected_flag_tags"),
                        ("keyPatterns", "selected_flag_key_patterns"),
                    ):
                        if sdk["selection"][field]:
                            expected_query[parameter] = sdk["selection"][field]
                    assert result["diagnostics"] == [], (case, result)
                assert parse_qs(url.query, keep_blank_values=True) == expected_query, (case, url.query)

                # The mock deliberately returns its full configuration; do not test
                # the vectors' server-side selectedKeys using an SDK-side filter.
                wire = json.loads(result["wire"])
                assert wire["version"] == original["version"], case
                assert wire["rules"]["response"] == original["rules"]["response"], case
                assert wire["rules"]["etag"] == original["rules"]["etag"], case
                assert CLIENT_TOKEN not in json.dumps(result), case
                assert API_KEY not in json.dumps(result), case

    def test_selection_query_and_unfiltered_response(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        with test_library:
            for channel, credential in (("client", {"clientToken": CLIENT_TOKEN}), ("server", {"apiKey": API_KEY})):
                options = {"distributionChannel": channel, "env": "test env", **credential}
                baseline = test_library.ffe_fetch_rules_configuration(options)
                request_count = len(mocked_backend.ffe_get_requests())
                result = test_library.ffe_fetch_rules_configuration(
                    {
                        **options,
                        "flagSelection": {
                            "tags": [" team:checkout ", "release:summer sale", "team:checkout"],
                            "keyPatterns": [" checkout-banner ", "checkout-*", "checkout-banner"],
                        },
                    }
                )

                assert "error" not in result, (channel, result)
                requests = mocked_backend.ffe_get_requests()[request_count:]
                assert len(requests) == 1, (channel, requests)
                url = urlsplit(requests[0]["path"])
                assert url.path == f"{RULES_CONFIG_PATH}/{channel}", channel
                assert parse_qs(url.query, keep_blank_values=True) == {
                    "dd_env": ["test env"],
                    "selected_flag_tags": ["release:summer sale", "team:checkout"],
                    "selected_flag_key_patterns": ["checkout-*", "checkout-banner"],
                }, (channel, url.query)
                assert "release%3Asummer%20sale" in url.query, channel
                assert "checkout-%2A" in url.query, channel
                headers = requests[0]["headers"]
                assert headers.get("dd-client-token") == (CLIENT_TOKEN if channel == "client" else None), channel
                assert headers.get("dd-api-key") == (API_KEY if channel == "server" else None), channel

                # The mock ignores selection. Retain its full response even though test-flag
                # does not match either requested key pattern.
                wire = json.loads(result["wire"])
                original = json.loads(baseline["wire"])
                assert wire["version"] == original["version"], channel
                assert wire["rules"]["response"] == original["rules"]["response"], channel
                assert wire["rules"]["etag"] == original["rules"]["etag"], channel
                assert result["diagnostics"] == [], (channel, result)

    def test_server_ignored_selection_diagnostics(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        with test_library:
            for channel, credential in (("client", {"clientToken": CLIENT_TOKEN}), ("server", {"apiKey": API_KEY})):
                mocked_backend.client.ffe_set_response("valid", response_format="protobuf")
                options = {"distributionChannel": channel, "env": "test env", **credential}
                baseline = test_library.ffe_fetch_rules_configuration(options)
                original = json.loads(baseline["wire"])
                assert baseline["diagnostics"] == [], (channel, baseline)
                for response, ignored_reason in (
                    ("selection_ignored_empty", ""),
                    ("selection_ignored_tag_load_failed", "tag_load_failed"),
                    ("selection_ignored_unknown", "future_reason"),
                ):
                    mocked_backend.client.ffe_set_response(response, response_format="protobuf")
                    request_count = len(mocked_backend.ffe_get_requests())
                    result = test_library.ffe_fetch_rules_configuration(
                        {**options, "flagSelection": {"keyPatterns": ["non-matching-*"]}}
                    )
                    assert "error" not in result, (channel, ignored_reason, result)
                    requests = mocked_backend.ffe_get_requests()[request_count:]
                    assert len(requests) == 1, (channel, ignored_reason, requests)
                    url = urlsplit(requests[0]["path"])
                    assert url.path == f"{RULES_CONFIG_PATH}/{channel}", (channel, ignored_reason)
                    assert parse_qs(url.query, keep_blank_values=True) == {
                        "dd_env": ["test env"],
                        "selected_flag_key_patterns": ["non-matching-*"],
                    }, (channel, ignored_reason, requests[0])
                    wire = json.loads(result["wire"])
                    assert wire["version"] == original["version"], channel
                    assert wire["rules"]["response"] == original["rules"]["response"], channel
                    assert wire["rules"]["etag"] == original["rules"]["etag"], channel
                    assert result["diagnostics"] == (
                        [
                            f"flagSelection was ignored by the server ({ignored_reason}). Loaded the full flag configuration."
                        ]
                        if ignored_reason
                        else []
                    ), (channel, ignored_reason, result)

    def test_empty_and_url_overflow_selections_are_not_sent(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        cases = {
            "empty": {"tags": [], "keyPatterns": []},
            # Each list and value is valid; the combined encoded URL exceeds 8192 bytes.
            "url-overflow": {
                "tags": [f"team:{index}:" + "a" * 180 for index in range(31)],
                "keyPatterns": [f"flag-{index}-" + "b" * 180 + "*" for index in range(31)],
            },
        }
        with test_library:
            for channel, credential in (("client", {"clientToken": CLIENT_TOKEN}), ("server", {"apiKey": API_KEY})):
                for case, selection in cases.items():
                    request_count = len(mocked_backend.ffe_get_requests())
                    result = test_library.ffe_fetch_rules_configuration(
                        {"distributionChannel": channel, "env": "test env", **credential, "flagSelection": selection}
                    )
                    assert "error" not in result, (channel, case, result)
                    assert json.loads(result["wire"])["rules"]["response"], (channel, case)
                    requests = mocked_backend.ffe_get_requests()[request_count:]
                    assert len(requests) == 1, (channel, case, requests)
                    url = urlsplit(requests[0]["path"])
                    assert url.path == f"{RULES_CONFIG_PATH}/{channel}", (channel, case)
                    assert parse_qs(url.query, keep_blank_values=True) == {"dd_env": ["test env"]}, (
                        channel,
                        case,
                        url.query,
                    )
                    assert result["diagnostics"] == (
                        [
                            "flagSelection was not sent (too_many_values: the request URL is at most 8192 bytes). Loading the full flag configuration."
                        ]
                        if case == "url-overflow"
                        else []
                    ), (channel, case, result)

    def test_invalid_selection_is_not_sent(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        cases = [
            ("malformed-tags", {"tags": "private-selection-value"}, "malformed_selection"),
            (
                "too-many-tags",
                {"tags": [f"private-selection-value-tag:{index}" for index in range(32)]},
                "too_many_values",
            ),
            (
                "too-many-patterns",
                {"keyPatterns": [f"private-selection-value-flag-{index}" for index in range(32)]},
                "too_many_values",
            ),
            ("oversized-tag", {"tags": ["private-selection-value".ljust(201, "x")]}, "invalid_tag"),
            ("oversized-pattern", {"keyPatterns": ["private-selection-value".ljust(201, "x")]}, "invalid_key_pattern"),
        ]
        with test_library:
            for channel, credential in (("client", {"clientToken": CLIENT_TOKEN}), ("server", {"apiKey": API_KEY})):
                options = {"distributionChannel": channel, "env": "test env", **credential}
                baseline = test_library.ffe_fetch_rules_configuration(options)
                original = json.loads(baseline["wire"])
                for case, selection, reason in cases:
                    request_count = len(mocked_backend.ffe_get_requests())
                    result = test_library.ffe_fetch_rules_configuration({**options, "flagSelection": selection})
                    assert "error" not in result, (channel, case, result)
                    wire = json.loads(result["wire"])
                    assert wire["version"] == original["version"], (channel, case)
                    assert wire["rules"]["response"] == original["rules"]["response"], (channel, case)
                    assert wire["rules"]["etag"] == original["rules"]["etag"], (channel, case)
                    assert len(result["diagnostics"]) == 1, (channel, case, result)
                    assert result["diagnostics"][0].startswith(f"flagSelection was not sent ({reason}: "), (
                        channel,
                        case,
                        result,
                    )
                    assert result["diagnostics"][0].endswith("). Loading the full flag configuration."), (
                        channel,
                        case,
                        result,
                    )
                    assert "private-selection-value" not in json.dumps(result), (channel, case)
                    assert CLIENT_TOKEN not in json.dumps(result), (channel, case)
                    assert API_KEY not in json.dumps(result), (channel, case)
                    requests = mocked_backend.ffe_get_requests()[request_count:]
                    assert len(requests) == 1, (channel, case, requests)
                    url = urlsplit(requests[0]["path"])
                    assert url.path == f"{RULES_CONFIG_PATH}/{channel}", (channel, case)
                    assert parse_qs(url.query, keep_blank_values=True) == {"dd_env": ["test env"]}, (
                        channel,
                        case,
                        url.query,
                    )


@scenarios.parametric
@features.feature_flags_portable_configuration
@slow
class Test_FFE_Rules_Configuration_Precompute:
    def test_local_context_assignments_and_metadata(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        contexts = [
            {"targetingKey": "subject-us", "country": "US"},
            {"targetingKey": "subject-ca", "country": "CA"},
        ]
        with test_library:
            _assert_precompute_exposure_control(test_library)
            result = test_library.ffe_precompute_configuration({"wire": PRECOMPUTE_WIRE, "contexts": contexts})
            opted_out_context = {**contexts[0], "dd_experimentation_opt_out_at": "2026-10-01T00:00:00Z"}
            opted_out = test_library.ffe_precompute_configuration(
                {
                    "wire": PRECOMPUTE_WIRE,
                    "contexts": [opted_out_context],
                    "options": {"experimentationOptOutMode": "immediate"},
                }
            )
            default_policy = test_library.ffe_precompute_configuration(
                {"wire": PRECOMPUTE_WIRE, "contexts": [opted_out_context]}
            )

        assert "error" not in result, result
        assert result["httpRequests"] == 0, result
        assert result["exposureEvents"] == 0, result
        assert mocked_backend.ffe_get_requests() == []
        assert len(result["results"]) == len(contexts), result
        for context, output in zip(contexts, result["results"], strict=True):
            wire = json.loads(output["wire"])
            assert set(wire) == {"version", "precomputed"}, wire
            assert wire["version"] == 1
            snapshot = wire["precomputed"]
            assert snapshot["context"] == context
            assert "etag" not in snapshot
            assert snapshot["fetchedAt"] > 0
            attributes = json.loads(snapshot["response"])["data"]["attributes"]
            assert attributes["format"] == "PRECOMPUTED"
            assert attributes["obfuscated"] is False
            assert attributes["environment"] == {"name": "test"}
            assert attributes["observeFullEvaluationData"] is True
            assert "evaluation_options" not in attributes
            assert datetime.fromisoformat(attributes["createdAt"]).timestamp() * 1000 == snapshot["fetchedAt"]
            flags = attributes["flags"]
            # No default assignment is invented for the unassigned or unsupported flags.
            assert set(flags) == {"checkout", "nullable"}, flags
            is_us = context["country"] == "US"
            assert flags["checkout"] == {
                "allocationKey": "us-allocation" if is_us else "fallback",
                "variationKey": "enabled" if is_us else "disabled",
                "variationType": "boolean",
                "variationValue": is_us,
                "reason": "TARGETING_MATCH" if is_us else "DEFAULT",
                "doLog": is_us,
                "serialId": 42 if is_us else 43,
                **(
                    {"features": [{"key": "experiment", "value": "checkout", "destinations": ["HOOK", "EXPOSURE"]}]}
                    if is_us
                    else {}
                ),
            }
            assert flags["checkout"]["variationValue"] is is_us
            assert flags["checkout"]["doLog"] is is_us
            assert flags["nullable"]["variationType"] == "object"
            assert flags["nullable"]["variationValue"] is None
            assert output["errors"] == [{"flagKey": "unsupported", "errorCode": "PARSE_ERROR"}]
            assert "private-source-etag" not in output["wire"]

        assert "error" not in default_policy, default_policy
        assert default_policy["httpRequests"] == 0, default_policy
        assert default_policy["exposureEvents"] == 0, default_policy
        assert len(default_policy["results"]) == 1, default_policy
        default_snapshot = json.loads(default_policy["results"][0]["wire"])["precomputed"]
        assert default_snapshot["context"] == opted_out_context
        default_attributes = json.loads(default_snapshot["response"])["data"]["attributes"]
        assert "evaluation_options" not in default_attributes
        assert default_attributes["flags"]["checkout"]["allocationKey"] == "us-allocation"
        assert default_attributes["flags"]["checkout"]["variationValue"] is True

        assert "error" not in opted_out, opted_out
        assert opted_out["httpRequests"] == 0, opted_out
        assert opted_out["exposureEvents"] == 0, opted_out
        assert len(opted_out["results"]) == 1, opted_out
        opted_out_result = opted_out["results"][0]
        opted_out_snapshot = json.loads(opted_out_result["wire"])["precomputed"]
        assert opted_out_snapshot["context"] == opted_out_context
        opted_out_attributes = json.loads(opted_out_snapshot["response"])["data"]["attributes"]
        assert opted_out_attributes["evaluation_options"] == {"experimentation_opt_out": True}
        assert opted_out_attributes["evaluation_options"]["experimentation_opt_out"] is True
        assert opted_out_attributes["flags"]["checkout"]["variationValue"] is False
        assert opted_out_attributes["flags"]["checkout"]["allocationKey"] == "fallback"
        assert opted_out_attributes["flags"]["checkout"]["reason"] == "DEFAULT"
        assert opted_out_attributes["flags"]["checkout"]["doLog"] is False
        assert opted_out_result["errors"] == [{"flagKey": "unsupported", "errorCode": "PARSE_ERROR"}]

    def test_fetch_once_precompute_multiple_contexts(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        contexts = [{"targetingKey": "subject", "country": country} for country in ("US", "CA")]
        with test_library:
            _assert_precompute_exposure_control(test_library)
            result = test_library.ffe_precompute_configuration({"fetchOptions": CLIENT_OPTIONS, "contexts": contexts})

        assert "error" not in result, result
        assert result["httpRequests"] == 1, result
        assert result["exposureEvents"] == 0, result
        requests = mocked_backend.ffe_get_requests()
        assert len(requests) == 1, requests
        assert urlsplit(requests[0]["path"]).path == f"{RULES_CONFIG_PATH}/client"
        assert len(result["results"]) == 2, result
        for context, output in zip(contexts, result["results"], strict=True):
            wire = json.loads(output["wire"])
            assert set(wire) == {"version", "precomputed"}, wire
            snapshot = wire["precomputed"]
            assert snapshot["context"] == context
            assert "etag" not in snapshot
            flag = json.loads(snapshot["response"])["data"]["attributes"]["flags"]["test-flag"]
            is_us = context["country"] == "US"
            assert flag["variationValue"] is True
            assert flag["variationKey"] == "on"
            assert flag["reason"] == ("TARGETING_MATCH" if is_us else "SPLIT")
            assert flag["allocationKey"] == ("allocation" if is_us else "fallback")
            assert flag["doLog"] is is_us
            assert flag["serialId"] == 7
            assert output["errors"] == []
            assert CLIENT_TOKEN not in output["wire"]
            assert WIRE_FIXTURE["rules"]["etag"] not in output["wire"]

    def test_fetch_failure_before_precompute(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        mocked_backend.client.ffe_set_response("forbidden", response_format="protobuf")
        with test_library:
            _assert_precompute_exposure_control(test_library)
            result = test_library.ffe_precompute_configuration(
                {"fetchOptions": CLIENT_OPTIONS, "contexts": [{"targetingKey": "subject", "country": "US"}]}
            )

        assert "results" not in result, result
        assert result["error"]["name"] == "ConfigurationFetchError", result
        assert result["error"]["code"] == "http", result
        assert result["error"]["status"] == 403, result
        assert result["httpRequests"] == 1, result
        assert result["exposureEvents"] == 0, result
        assert CLIENT_TOKEN not in json.dumps(result)
        assert RESPONSE_SECRET not in json.dumps(result)
        requests = mocked_backend.ffe_get_requests()
        assert len(requests) == 1, requests
        assert urlsplit(requests[0]["path"]).path == f"{RULES_CONFIG_PATH}/client"

    def test_invalid_precompute_inputs(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        cases: list[tuple[str, dict[str, Any], str]] = [
            ("malformed-wire", {"wire": "private-invalid-wire"}, "invalid_configuration"),
            ("empty-configuration", {"wire": json.dumps({"version": 1})}, "invalid_configuration"),
            ("null-context", {"contexts": [None]}, "invalid_context"),
            (
                "invalid-targeting-key",
                {"contexts": [{"targetingKey": 42, "private": "private-context"}]},
                "invalid_context",
            ),
            ("invalid-policy", {"options": {"experimentationOptOutMode": "private-policy"}}, "invalid_options"),
            (
                "invalid-opt-out-timestamp",
                {
                    "contexts": [
                        {"targetingKey": "subject", "dd_experimentation_opt_out_at": "private-not-a-timestamp"}
                    ],
                    "options": {"experimentationOptOutMode": "immediate"},
                },
                "invalid_context",
            ),
        ]
        with test_library:
            _assert_precompute_exposure_control(test_library)
            for case, overrides, code in cases:
                result = test_library.ffe_precompute_configuration(
                    {"wire": PRECOMPUTE_WIRE, "contexts": [{"targetingKey": "subject"}], **overrides}
                )
                assert "results" not in result, (case, result)
                assert result["error"]["name"] == "ConfigurationPrecomputeError", (case, result)
                assert result["error"]["code"] == code, (case, result)
                assert "private-" not in json.dumps(result), (case, result)
                assert result["httpRequests"] == 0, (case, result)
                assert result["exposureEvents"] == 0, (case, result)
                assert mocked_backend.ffe_get_requests() == [], case

"""Parametric FFE configuration-source coverage for a mocked FFE agentless backend.

Feature under test: server SDKs preserve legacy Remote Configuration adopters,
load UFC flag definitions from the agentless HTTP backend by default only after
application provider access, honor explicit source selection and the stable
provider kill switch, and fail fast when the Datadog-hosted endpoint has no API key.

Test strategy: drive SDKs through public configuration-source env vars and
OpenFeature evaluation endpoints, then use the mock FFE agentless backend for
observable HTTP behavior: request path, auth, status transitions, ETag handling,
retries, timeout, and poll overlap. The mock endpoint is passed through the
agentless base URL option; it does not introduce a separate custom source mode.
"""

from collections.abc import Callable
import json
from pathlib import Path
import time
from typing import Any

from utils import pytest

from tests.parametric.conftest import APMLibrary
from tests.parametric.test_ffe.test_dynamic_evaluation import _set_and_wait_ffe_rc, _ffe_evaluate_with_rc_retry
from utils import features, scenarios
from utils.dd_constants import Capabilities, RemoteConfigApplyState
from utils.docker_fixtures import TestAgentAPI
from utils.mocked_backend import MockedBackendServer
from utils.mocked_backend.ffe import (
    CONFIG_PATH,
    EXPECTED_DD_ENV,
    MockedBackendFFEStatus,
)

parametrize = pytest.mark.parametrize

UFC_VALID_FIXTURE = Path(__file__).parent / "ffe-system-test-data" / "ufc-config.json"
RC_PRODUCT = "FFE_FLAGS"
MOCK_STATUS_ATTEMPTS = 25
MOCK_STATUS_INTERVAL_SECONDS = 0.2
NO_MOCK_REQUEST_ATTEMPTS = 7
AGENTLESS_BASE_URL = "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL"
SEMANTICALLY_UNSET_CONFIGURATION_SOURCES: tuple[str | None, ...] = (None, "", "   ")
MISSING_API_KEY_INITIALIZATION_TIMEOUT_MS = 30000
# Agentless without a custom base URL: the SDK selects the Datadog-hosted endpoint.
MISSING_API_KEY_DEFAULT_ENDPOINT: dict[str, Any] = {
    "agentless": False,
    "provider_initialization_timeout_ms": MISSING_API_KEY_INITIALIZATION_TIMEOUT_MS,
}
# Fixed SDKs fail within a second. The bound is below Go's 15 s start deadline and the
# other OpenFeature apps' 30 s initialization timeout. PHP's start does not wait.
MISSING_API_KEY_FAIL_FAST_SECONDS = 10.0

BASE_ENVVARS = {
    "DD_API_KEY": scenarios.parametric.dd_api_key,
    "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false",
    "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
}

AGENTLESS_ENVVARS = {
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_POLL_INTERVAL_SECONDS": "1",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_REQUEST_TIMEOUT_SECONDS": "1",
}

EVALUATION_CASE: dict[str, Any] = {
    "flag": "new-user-onboarding",
    "variation_type": "STRING",
    "default_value": "default",
    "targeting_key": "alice",
    "attributes": {
        "email": "alice@mycompany.com",
        "country": "US",
    },
    "expected_value": "green",
}


def _load_valid_ufc_fixture() -> dict[str, Any]:
    with UFC_VALID_FIXTURE.open() as f:
        return json.load(f)


UFC_VALID_DATA = _load_valid_ufc_fixture()


@pytest.fixture
def library_env(request: pytest.FixtureRequest, mocked_backend: MockedBackendServer) -> dict[str, str | None]:
    params = getattr(request, "param", {})
    if not isinstance(params, dict):
        params = {}

    env: dict[str, str | None] = dict(BASE_ENVVARS)
    if "api_key" in params:
        # None removes DD_API_KEY from the library environment.
        env["DD_API_KEY"] = params["api_key"]
    configuration_source = params.get("configuration_source", "agentless")
    response = params.get("response", "valid")
    responses = params.get("responses")

    if "provider_enabled" in params:
        env["DD_FEATURE_FLAGS_ENABLED"] = str(params["provider_enabled"]).lower()
    if "legacy_provider_enabled" in params:
        env["DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED"] = str(params["legacy_provider_enabled"]).lower()
    if "provider_initialization_timeout_ms" in params:
        env["DD_EXPERIMENTAL_FLAGGING_PROVIDER_INITIALIZATION_TIMEOUT_MS"] = str(
            params["provider_initialization_timeout_ms"]
        )

    if responses is not None:
        mocked_backend.client.ffe_set_responses(responses)
    elif response is not None:
        mocked_backend.client.ffe_set_response(str(response))

    if configuration_source is not None:
        env["DD_FEATURE_FLAGS_CONFIGURATION_SOURCE"] = str(configuration_source)

    if params.get("agentless", True):
        agentless_env = dict(AGENTLESS_ENVVARS)
        if "poll_interval" in params:
            agentless_env["DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_POLL_INTERVAL_SECONDS"] = str(
                params["poll_interval"]
            )
        if "request_timeout" in params:
            agentless_env["DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_REQUEST_TIMEOUT_SECONDS"] = str(
                params["request_timeout"]
            )
        env |= agentless_env
        env["DD_ENV"] = EXPECTED_DD_ENV
        env[AGENTLESS_BASE_URL] = f"{mocked_backend.ffe_library_base_url}{CONFIG_PATH}"

    return env


def _wait_for_status(
    mocked_backend: MockedBackendServer,
    predicate: Callable[[MockedBackendFFEStatus], bool],
    description: str,
) -> MockedBackendFFEStatus:
    last_status: MockedBackendFFEStatus | None = None
    for _ in range(MOCK_STATUS_ATTEMPTS):
        last_status = mocked_backend.client.ffe_get_status()
        if predicate(last_status):
            return last_status
        time.sleep(MOCK_STATUS_INTERVAL_SECONDS)

    pytest.fail(
        f"mock FFE agentless backend status did not reach expected state: {description}; status={last_status}",
        pytrace=False,
    )
    raise AssertionError("unreachable")


def _assert_no_mock_requests(mocked_backend: MockedBackendServer) -> None:
    status: MockedBackendFFEStatus | None = None
    # Seven samples span more than the configured one-second polling interval, so an
    # incorrect eager poll cannot occur just after this assertion and before provider access.
    for _ in range(NO_MOCK_REQUEST_ATTEMPTS):
        status = mocked_backend.client.ffe_get_status()
        assert status["requests_total"] == 0, f"unexpected mock FFE agentless backend request: status={status}"
        time.sleep(MOCK_STATUS_INTERVAL_SECONDS)


def _remote_config_products(test_agent: TestAgentAPI) -> set[str]:
    # Not post_only: golang polls /v0.7/config with GET, every other library with
    # POST. The verb says nothing about which products the body advertises, and
    # the capability assertion next to this one is already unfiltered.
    products: set[str] = set()
    for request in test_agent.rc_requests():
        client = request["body"].get("client", {})
        products.update(client.get("products", []))
    return products


def _assert_ffe_remote_config_activation(test_agent: TestAgentAPI) -> None:
    test_agent.assert_rc_capabilities({Capabilities.FFE_FLAG_CONFIGURATION_RULES})
    assert RC_PRODUCT in _remote_config_products(test_agent)


def _assert_no_ffe_remote_config_activation(test_agent: TestAgentAPI) -> None:
    for _ in range(NO_MOCK_REQUEST_ATTEMPTS):
        capabilities = test_agent.wait_for_rc_capabilities()
        assert Capabilities.FFE_FLAG_CONFIGURATION_RULES not in capabilities
        assert RC_PRODUCT not in _remote_config_products(test_agent)
        time.sleep(MOCK_STATUS_INTERVAL_SECONDS)


def _evaluate(test_library: APMLibrary) -> dict[str, Any]:
    return _ffe_evaluate_with_rc_retry(
        test_library,
        flag=EVALUATION_CASE["flag"],
        variation_type=EVALUATION_CASE["variation_type"],
        default_value=EVALUATION_CASE["default_value"],
        targeting_key=EVALUATION_CASE["targeting_key"],
        attributes=EVALUATION_CASE["attributes"],
    )


def _assert_expected_value(result: dict[str, Any]) -> None:
    assert result.get("value") == EVALUATION_CASE["expected_value"], "unexpected FFE evaluation value"
    assert result.get("errorCode") in {None, ""}
    assert result.get("reason") != "ERROR"


def _assert_default_or_not_ready(result: dict[str, Any]) -> None:
    assert result.get("value") == EVALUATION_CASE["default_value"]
    assert (
        result.get("errorCode")
        in {
            "PROVIDER_NOT_READY",
            "GENERAL",
            "PARSE_ERROR",
        }
        or result.get("reason") == "ERROR"
    )


def _assert_cold_not_ready(test_library: APMLibrary, *, started: bool) -> None:
    if started:
        _assert_default_or_not_ready(_evaluate(test_library))


def _has_status_sequence(status_codes: list[int], expected_status_codes: list[int]) -> bool:
    expected_length = len(expected_status_codes)
    return any(
        status_codes[index : index + expected_length] == expected_status_codes
        for index in range(len(status_codes) - expected_length + 1)
    )


@scenarios.parametric
@features.feature_flags_agentless
class Test_Feature_Flag_Configuration_Source_Selection:
    """Validate source selection for Agent RC and agentless endpoint choices."""

    @parametrize("library_env", [{"configuration_source": "remote_config", "response": "valid"}], indirect=True)
    def test_remote_config_positive_ignores_agentless_env(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # Explicit remote_config is combined with the agentless URL and poller inputs that
        # library_env supplies by default, distinguishing source selection from CDN availability.
        # The RC ACK, product/capability, and evaluation prove RC supplied the UFC data; zero mock
        # requests proves the configured agentless endpoint was not used.
        apply_state = _set_and_wait_ffe_rc(test_agent, UFC_VALID_DATA)
        assert apply_state["apply_state"] == RemoteConfigApplyState.ACKNOWLEDGED.value
        assert apply_state["product"] == RC_PRODUCT
        _assert_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start FFE provider in remote_config mode"
        _assert_expected_value(_evaluate(test_library))

        _assert_no_mock_requests(mocked_backend)

    @parametrize(
        "library_env",
        [{"configuration_source": "remote_config", "provider_enabled": False, "response": "valid"}],
        indirect=True,
    )
    def test_provider_kill_switch_stops_remote_config_subscription(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # remote_config requests the eager RC path, while DD_FEATURE_FLAGS_ENABLED=false supplies
        # the conflicting global kill-switch input and a valid agentless backend remains available.
        # Absence of the FFE RC capability/product and zero mock requests after provider access
        # prove the kill switch prevents both billed delivery paths.
        test_library.ffe_start()
        _assert_no_ffe_remote_config_activation(test_agent)
        _assert_no_mock_requests(mocked_backend)

    @parametrize(
        "library_env",
        [{"configuration_source": "remote_config", "provider_initialization_timeout_ms": 100, "response": "valid"}],
        indirect=True,
    )
    def test_remote_config_without_rc_does_not_fallback_to_agentless(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # Explicit remote_config is tested with usable agentless inputs but without delivering an
        # RC payload, making a tempting fallback destination available when RC has no configuration.
        # A short provider timeout bounds this no-payload test without changing source selection;
        # provider access then crosses the lazy agentless activation boundary without delivering RC.
        # The advertised FFE RC capability proves RC stayed selected, while zero mock requests
        # proves payload absence never changes the configured source to agentless.
        started = test_library.ffe_start()

        _assert_ffe_remote_config_activation(test_agent)
        _assert_no_mock_requests(mocked_backend)
        _assert_cold_not_ready(test_library, started=started)

    @parametrize(
        "library_env",
        [{"configuration_source": source, "response": "valid"} for source in SEMANTICALLY_UNSET_CONFIGURATION_SOURCES],
        indirect=True,
        ids=["source-absent", "source-empty", "source-whitespace"],
    )
    def test_default_agentless_positive(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # An absent, empty, or whitespace-only source with no legacy/stable enablement variable
        # models a new customer whose source is semantically unset; the usable CDN inputs ensure
        # default source selection can complete. Zero startup traffic proves agentless is lazy;
        # evaluation, unauthenticated CONFIG_PATH traffic, and no RC capability prove CDN activation.
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start FFE provider in default agentless mode"
        _assert_expected_value(_evaluate(test_library))

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "valid response request",
        )
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize(
        "library_env",
        [{"configuration_source": None, "provider_enabled": True, "response": "valid"}],
        indirect=True,
    )
    def test_stable_true_preserves_default_agentless(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # DD_FEATURE_FLAGS_ENABLED=true is explicit while source and legacy inputs are absent,
        # proving the stable enable switch does not implicitly select the historical RC source.
        # Startup silence proves agentless remains lazy; the expected value and CDN request after
        # provider access, plus the absent RC capability, prove default agentless remains selected.
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start stable-enabled default agentless provider"
        _assert_expected_value(_evaluate(test_library))

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "stable-enabled default agentless response request",
        )
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize(
        "library_env",
        [
            {"configuration_source": source, "legacy_provider_enabled": True, "response": "valid"}
            for source in SEMANTICALLY_UNSET_CONFIGURATION_SOURCES
        ],
        indirect=True,
        ids=["source-absent", "source-empty", "source-whitespace"],
    )
    def test_legacy_true_preserves_remote_config(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # An absent, empty, or whitespace-only source is semantically unset, while legacy true
        # represents an existing customer whose historical opt-in selected Remote Configuration;
        # valid CDN inputs make accidental migration observable. RC ACK/capability and evaluation
        # prove grandfathering, while zero mock requests proves CDN was never selected.
        apply_state = _set_and_wait_ffe_rc(test_agent, UFC_VALID_DATA)
        assert apply_state["apply_state"] == RemoteConfigApplyState.ACKNOWLEDGED.value
        assert apply_state["product"] == RC_PRODUCT
        _assert_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start grandfathered Remote Config provider"
        _assert_expected_value(_evaluate(test_library))
        _assert_no_mock_requests(mocked_backend)

    @parametrize(
        "library_env",
        [
            {
                "configuration_source": None,
                "provider_enabled": False,
                "legacy_provider_enabled": True,
                "response": "valid",
            }
        ],
        indirect=True,
    )
    def test_provider_kill_switch_overrides_legacy_true(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # Legacy true would grandfather the customer onto RC, while DD_FEATURE_FLAGS_ENABLED=false
        # supplies the conflicting stable global kill switch and a valid CDN remains available.
        # No FFE RC capability/product and zero CDN requests after provider access prove the stable
        # switch wins before legacy source resolution and disables both billed delivery paths.
        test_library.ffe_start()
        _assert_no_ffe_remote_config_activation(test_agent)
        _assert_no_mock_requests(mocked_backend)

    @parametrize(
        "library_env",
        [
            {"configuration_source": source, "legacy_provider_enabled": False, "response": "valid"}
            for source in SEMANTICALLY_UNSET_CONFIGURATION_SOURCES
        ],
        indirect=True,
        ids=["source-absent", "source-empty", "source-whitespace"],
    )
    def test_legacy_false_keeps_provider_disabled(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # An absent, empty, or whitespace-only source is semantically unset, while legacy false
        # models a customer who explicitly disabled the provider despite a usable CDN endpoint.
        # Zero agentless requests and no FFE RC capability/product after provider access prove the
        # legacy false value remains disabled instead of adopting the new default.
        test_library.ffe_start()
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize(
        "library_env",
        [{"configuration_source": "agentless", "legacy_provider_enabled": True, "response": "valid"}],
        indirect=True,
    )
    def test_explicit_agentless_wins_over_legacy_true(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless conflicts intentionally with legacy true,
        # proving that the stable explicit source can migrate a grandfathered RC customer to CDN.
        # Startup silence proves lazy activation; the expected value and backend request after access,
        # together with the absent RC capability, prove agentless wins exclusively.
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start explicit agentless provider"
        _assert_expected_value(_evaluate(test_library))
        _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "explicit agentless response request",
        )
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize(
        "library_env",
        [{"configuration_source": "remote_config", "legacy_provider_enabled": False, "response": "valid"}],
        indirect=True,
    )
    def test_explicit_remote_config_wins_over_legacy_false(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=remote_config conflicts intentionally with legacy
        # false, proving explicit stable source selection takes precedence over compatibility state.
        # RC ACK/capability and the expected evaluation prove RC is active, while zero mock requests
        # proves the available agentless endpoint is not consulted.
        apply_state = _set_and_wait_ffe_rc(test_agent, UFC_VALID_DATA)
        assert apply_state["apply_state"] == RemoteConfigApplyState.ACKNOWLEDGED.value
        assert apply_state["product"] == RC_PRODUCT
        _assert_ffe_remote_config_activation(test_agent)

        assert test_library.ffe_start(), "failed to start explicit Remote Config provider"
        _assert_expected_value(_evaluate(test_library))
        _assert_no_mock_requests(mocked_backend)

    @parametrize(
        "library_env",
        [{"configuration_source": None, "provider_enabled": False, "response": "valid"}],
        indirect=True,
    )
    def test_provider_kill_switch_stops_agentless_polling(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # An absent source would normally choose default agentless, but DD_FEATURE_FLAGS_ENABLED=false
        # supplies the global override while a fully configured mock CDN remains reachable.
        # Zero mock requests and no FFE RC capability/product after provider access prove the stable
        # kill switch blocks both default CDN activation and any RC subscription.
        test_library.ffe_start()
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize("library_env", [{"configuration_source": "invalid", "response": "valid"}], indirect=True)
    def test_invalid_configuration_source_fails_closed(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # An invalid explicit source tests configuration-error handling while valid agentless URL,
        # API-key, and response inputs ensure silence cannot be explained by an unavailable backend.
        # Zero mock requests and no FFE RC capability/product after provider access prove the SDK
        # fails closed instead of guessing a billed delivery path.
        test_library.ffe_start()
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)

    @parametrize("library_env", [{"configuration_source": "offline", "response": "valid"}], indirect=True)
    def test_reserved_offline_configuration_source_fails_closed(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # The reserved offline value is intentionally unsupported today, but it may eventually take
        # a distinct startup-bytes path from an arbitrary invalid source. Valid agentless inputs make
        # a network fallback available, while provider access exercises source resolution. Zero CDN
        # requests and no FFE RC capability/product prove the reserved value fails closed for now.
        test_library.ffe_start()
        _assert_no_mock_requests(mocked_backend)
        _assert_no_ffe_remote_config_activation(test_agent)


@scenarios.parametric
@features.feature_flags_agentless
class Test_Feature_Flag_Configuration_Source_Cold_Failure_And_Recovery:
    """Validate cold-start failure and recovery behavior for agentless configuration source."""

    @parametrize(
        "library_env",
        [{"configuration_source": "agentless", "response": "unauthorized"}],
        indirect=True,
    )
    def test_unauthorized_cold(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # The custom endpoint explicitly returns 401 without relying on a Datadog API key. This
        # isolates endpoint authentication failure while proving the tracer did not disclose its key.
        started = test_library.ffe_start()

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["last_status_code"] in {401, 403},
            "unauthorized_cold auth failure",
        )
        _assert_cold_not_ready(test_library, started=started)
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        "library_env",
        [{"configuration_source": "agentless", "response": "malformed"}],
        indirect=True,
    )
    def test_malformed_cold(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # Explicit agentless with response=malformed keeps transport and HTTP status successful while
        # making the first UFC payload invalid, isolating payload validation. The unauthenticated 200
        # request to CONFIG_PATH proves delivery occurred without disclosing the Datadog API key; the
        # default/not-ready evaluation proves malformed data was not installed.
        started = test_library.ffe_start()

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "malformed_cold response",
        )
        _assert_cold_not_ready(test_library, started=started)
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        "library_env",
        [{"configuration_source": "agentless", "response": "timeout", "poll_interval": "5", "request_timeout": "1"}],
        indirect=True,
    )
    def test_request_timeout_cold(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # response=timeout with a one-second request timeout and five-second poll interval makes the
        # first fetch exceed its per-request budget before another scheduled poll can interfere.
        # The observed CONFIG_PATH request proves the correct endpoint was attempted, while the
        # default/not-ready evaluation proves a timed-out cold fetch cannot initialize the provider.
        started = test_library.ffe_start()

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "request_timeout_cold delayed valid response",
        )
        _assert_cold_not_ready(test_library, started=started)
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        ("library_env", "expected_status_codes"),
        [
            pytest.param(
                {"configuration_source": "agentless", "responses": ["server_error", "valid"]},
                [500, 200],
                id="server-error-to-valid",
            ),
        ],
        indirect=["library_env"],
    )
    def test_bad_to_good_cold_recovery(
        self,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
        expected_status_codes: list[int],
    ) -> None:
        # The explicit agentless response sequence [server_error, valid] drives a cold 500 followed by
        # a successful retry; expected_status_codes makes that transport order part of the test input.
        # Observing 500 then 200 proves retry behavior, and the expected evaluation plus CONFIG_PATH
        # prove the later valid UFC payload recovers an initially unready provider.
        assert test_library.ffe_start(), "failed to start FFE provider for bad_to_good"

        status = _wait_for_status(
            mocked_backend,
            lambda current: _has_status_sequence(current["status_codes"], expected_status_codes),
            f"bad_to_good {expected_status_codes[0]} to 200 recovery",
        )
        _assert_expected_value(_evaluate(test_library))
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        ("library_env", "expected_status_codes"),
        [
            pytest.param(
                {"configuration_source": "agentless", "responses": ["server_error", "not_modified"]},
                [500, 304],
                id="server-error-to-unchanged",
            ),
        ],
        indirect=["library_env"],
    )
    def test_bad_to_unchanged_cold_preserves_not_ready(
        self,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
        expected_status_codes: list[int],
    ) -> None:
        # The explicit agentless sequence [server_error, not_modified] supplies a cold 500 followed by
        # 304 before any last-known-good configuration exists; expected_status_codes fixes that order.
        # Observing the sequence on CONFIG_PATH proves both polls occurred, while the default/not-ready
        # evaluation proves 304 cannot invent state after a failed initial load.
        started = test_library.ffe_start()

        status = _wait_for_status(
            mocked_backend,
            lambda current: _has_status_sequence(current["status_codes"], expected_status_codes),
            f"bad_to_unchanged {expected_status_codes[0]} to 304 cold sequence",
        )
        _assert_cold_not_ready(test_library, started=started)
        assert status["last_path"] == CONFIG_PATH


@scenarios.parametric
@features.feature_flags_agentless
class Test_Feature_Flag_Configuration_Source_Missing_Api_Key:
    """Validate agentless provider startup without DD_API_KEY.

    The Datadog-hosted endpoint requires DD_API_KEY, so the provider must fail at once instead of
    waiting out its initialization timeout. A custom endpoint and Remote Configuration, which the
    error message offers as alternatives, must keep working without a key.
    """

    @parametrize(
        "library_env",
        [
            {**MISSING_API_KEY_DEFAULT_ENDPOINT, "configuration_source": "agentless", "api_key": None},
            {**MISSING_API_KEY_DEFAULT_ENDPOINT, "configuration_source": "agentless", "api_key": ""},
            {
                **MISSING_API_KEY_DEFAULT_ENDPOINT,
                "configuration_source": None,
                "provider_enabled": True,
                "api_key": None,
            },
        ],
        indirect=True,
        ids=["key-absent", "key-empty", "default-source-key-absent"],
    )
    def test_default_endpoint_fails_fast(self, test_library: APMLibrary) -> None:
        # Agentless with no custom base URL selects the Datadog-hosted endpoint. Without a key it can
        # never deliver flags, so a provider that waits for configuration returns only after the
        # timeout (30 s; 15 s in the Go app). Whatever /ffe/start returns, the SDK must then report a
        # failed initialization within the same bound, and evaluations must return the caller default.
        started_at = time.monotonic()
        test_library.ffe_start()
        elapsed_seconds = time.monotonic() - started_at
        assert elapsed_seconds < MISSING_API_KEY_FAIL_FAST_SECONDS, (
            f"provider start took {elapsed_seconds:.1f}s without DD_API_KEY; "
            f"expected under {MISSING_API_KEY_FAIL_FAST_SECONDS:.0f}s"
        )

        result = test_library.ffe_evaluate(
            flag=EVALUATION_CASE["flag"],
            variation_type=EVALUATION_CASE["variation_type"],
            default_value=EVALUATION_CASE["default_value"],
            targeting_key=EVALUATION_CASE["targeting_key"],
            attributes=EVALUATION_CASE["attributes"],
        )
        elapsed_seconds = time.monotonic() - started_at
        assert elapsed_seconds < MISSING_API_KEY_FAIL_FAST_SECONDS, (
            f"start and evaluation took {elapsed_seconds:.1f}s without DD_API_KEY; "
            f"expected under {MISSING_API_KEY_FAIL_FAST_SECONDS:.0f}s"
        )
        assert result.get("providerStatus") in {"ERROR", "FATAL"}, f"initialization did not fail: {result}"
        _assert_default_or_not_ready(result)

    @parametrize(
        "library_env",
        [{"configuration_source": "agentless", "api_key": None, "response": "valid"}],
        indirect=True,
    )
    def test_custom_endpoint_does_not_require_api_key(
        self,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
    ) -> None:
        # The same missing key with a custom base URL isolates the key check to the Datadog-hosted
        # endpoint. The expected value and the request to CONFIG_PATH prove agentless delivery still
        # starts without a key.
        assert test_library.ffe_start(), "failed to start FFE provider with a custom endpoint and no DD_API_KEY"
        _assert_expected_value(_evaluate(test_library))

        status = _wait_for_status(
            mocked_backend,
            lambda current: current["requests_total"] > 0 and current["last_status_code"] == 200,
            "custom endpoint request without DD_API_KEY",
        )
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        "library_env",
        [{"configuration_source": "remote_config", "api_key": None, "agentless": False}],
        indirect=True,
    )
    def test_remote_config_does_not_require_api_key(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        # Remote Configuration reaches flags through the Agent, so the missing key must not block it.
        # The RC acknowledgement and expected value prove the provider loaded flags without a key.
        apply_state = _set_and_wait_ffe_rc(test_agent, UFC_VALID_DATA)
        assert apply_state["apply_state"] == RemoteConfigApplyState.ACKNOWLEDGED.value
        assert apply_state["product"] == RC_PRODUCT

        assert test_library.ffe_start(), "failed to start FFE provider in remote_config mode without DD_API_KEY"
        _assert_expected_value(_evaluate(test_library))


@scenarios.parametric
@features.feature_flags_agentless
class Test_Feature_Flag_Configuration_Source_Warm_State_Preservation:
    """Validate that later agentless failures do not corrupt last-known-good state."""

    @parametrize("library_env", [{"configuration_source": "agentless", "response": "valid"}], indirect=True)
    def test_unauthorized_warm(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # Explicit agentless with an initially valid response establishes last-known-good state before
        # the backend switches to unauthorized, isolating a later authentication failure.
        # The 401/403 and additional CONFIG_PATH request prove the failing poll occurred, while the
        # unchanged expected evaluation proves warm state survives the rejection.
        assert test_library.ffe_start(), "failed to start FFE provider before unauthorized_warm"
        _assert_expected_value(_evaluate(test_library))

        mocked_backend.client.ffe_set_response("unauthorized")
        status = _wait_for_status(
            mocked_backend,
            lambda current: current["last_status_code"] in {401, 403},
            "unauthorized_warm auth failure",
        )
        _assert_expected_value(_evaluate(test_library))
        assert status["requests_total"] > 0
        assert status["observed_dd_api_key"] is None
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        ("library_env", "expected_status_codes"),
        [
            pytest.param(
                {"configuration_source": "agentless", "responses": ["valid", "server_error"]},
                [200, 500],
                id="valid-to-server-error",
            ),
        ],
        indirect=["library_env"],
    )
    def test_good_to_bad_warm_preservation(
        self,
        test_library: APMLibrary,
        mocked_backend: MockedBackendServer,
        expected_status_codes: list[int],
    ) -> None:
        # The explicit agentless response sequence [valid, server_error] creates last-known-good state
        # and then a 500; expected_status_codes makes the successful-to-failing transition observable.
        # The 200-to-500 sequence on CONFIG_PATH proves the failure followed a valid load, while the
        # expected evaluation proves the later server error did not replace warm state.
        assert test_library.ffe_start(), "failed to start FFE provider for good_to_bad"

        status = _wait_for_status(
            mocked_backend,
            lambda current: _has_status_sequence(current["status_codes"], expected_status_codes),
            f"good_to_bad 200 to {expected_status_codes[1]} preservation",
        )
        _assert_expected_value(_evaluate(test_library))
        assert status["last_path"] == CONFIG_PATH

    @parametrize(
        "library_env", [{"configuration_source": "agentless", "responses": ["valid", "not_modified"]}], indirect=True
    )
    def test_good_to_unchanged_etag_sequence(
        self, test_library: APMLibrary, mocked_backend: MockedBackendServer
    ) -> None:
        # Explicit agentless responses [valid, not_modified] exercise conditional polling after a
        # successful load, making the fixture ETag and 304 behavior observable inputs.
        # The 200-to-304 sequence and If-None-Match value prove protocol reuse, while the expected
        # evaluation proves not-modified correctly preserves the installed configuration.
        assert test_library.ffe_start(), "failed to start FFE provider for good_to_unchanged"

        status = _wait_for_status(
            mocked_backend,
            lambda current: _has_status_sequence(current["status_codes"], [200, 304])
            and current["last_if_none_match"] == '"ufc-v1"',
            "good_to_unchanged 200 to 304 ETag sequence",
        )
        _assert_expected_value(_evaluate(test_library))
        assert status["last_path"] == CONFIG_PATH

    @parametrize("library_env", [{"configuration_source": "agentless", "response": "valid"}], indirect=True)
    def test_malformed_warm(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # Explicit agentless first loads valid UFC data, then the runtime response switch supplies a
        # malformed HTTP-200 payload so parsing failure is tested after initialization.
        # A higher request count and CONFIG_PATH prove the malformed poll occurred, while the unchanged
        # expected evaluation proves invalid bytes cannot replace last-known-good state.
        assert test_library.ffe_start(), "failed to start FFE provider before malformed_warm"
        _assert_expected_value(_evaluate(test_library))

        requests_before = mocked_backend.client.ffe_get_status()["requests_total"]
        mocked_backend.client.ffe_set_response("malformed")
        _wait_for_status(
            mocked_backend,
            lambda current: (current["requests_total"] > requests_before and current["last_status_code"] == 200),
            "malformed_warm response",
        )
        _assert_expected_value(_evaluate(test_library))
        assert mocked_backend.client.ffe_get_status()["last_path"] == CONFIG_PATH


@scenarios.parametric
@features.feature_flags_agentless
class Test_Feature_Flag_Configuration_Source_Poller_Concurrency:
    """Validate that agentless polling does not overlap requests under slow responses."""

    @parametrize(
        "library_env",
        [
            {
                "configuration_source": "agentless",
                "response": "valid",
                "poll_interval": "1",
                "request_timeout": "3",
            }
        ],
        indirect=True,
    )
    def test_delayed_no_overlap(self, test_library: APMLibrary, mocked_backend: MockedBackendServer) -> None:
        # An initial valid response makes the provider ready before subsequent responses take 1.5
        # seconds, longer than the one-second poll interval but below the three-second timeout.
        # Two new request starts and one completion prove repeated slow polling exercised an overlap
        # opportunity; max_in_flight == 1 proves the poller serialized those configuration fetches.
        assert test_library.ffe_start(), "failed to start FFE provider for delayed_no_overlap"
        _assert_expected_value(_evaluate(test_library))

        mocked_backend.client.ffe_set_response("delayed_valid")
        requests_before = mocked_backend.client.ffe_get_status()["requests_total"]
        status = _wait_for_status(
            mocked_backend,
            lambda current: (
                current["requests_total"] >= requests_before + 2
                and len(current["status_codes"]) >= 1
                and current["max_in_flight"] >= 1
            ),
            "at least two delayed_no_overlap request starts and one completion",
        )
        assert status["requests_total"] >= requests_before + 2
        assert status["max_in_flight"] == 1
        assert status["last_path"] == CONFIG_PATH

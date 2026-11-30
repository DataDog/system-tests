"""Shared optional-hook contract, asserted against actual Agent intake payloads."""

from collections import Counter
import json
from pathlib import Path
from typing import Any

from tests.parametric.test_ffe.utils import ffe_events_from_requests
from utils import features, pytest, scenarios, slow
from utils.docker_fixtures import ParametricTestClientApi, TestAgentAPI

WIRES = json.loads((Path(__file__).parent / "core-provider-baseline-wires.json").read_text())
TYPED = json.loads((Path(__file__).parent / "core-provider-parity-wires.json").read_text())["typed"]


@pytest.fixture
def agent_env() -> dict[str, str]:
    return {"SYSTEM_TESTS_FFE_INTAKE": "true"}


@pytest.fixture
def library_env() -> dict[str, str]:
    return {"DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false", "DD_REMOTE_CONFIGURATION_ENABLED": "false"}


def probe(library: ParametricTestClientApi, scenario: str, **options: str | bool) -> dict[str, Any]:
    return library.ffe_core_provider(
        {"operation": "tracking-hooks", "scenario": scenario, "wire": json.dumps(TYPED), **options}
    )


def captured(agent: TestAgentAPI) -> dict[str, list[dict[str, Any]]]:
    requests = agent.requests()
    for flag in ("test-flag", "quiet-flag", "zero-serial-flag", "private-missing-flag"):
        decoded = json.dumps(ffe_events_from_requests(requests, flag))
        assert "private-tracking-token" not in decoded
        assert "private-application-hook-error" not in decoded
    result = ffe_events_from_requests(requests, "test-flag")
    assert "after-shutdown-subject" not in json.dumps(result)
    for evaluation in result["EVALUATION"]:
        assert "subject-us" not in json.dumps(evaluation)
        assert "context" not in evaluation
    return result


def ready(result: dict[str, Any]) -> None:
    assert result["before"]["value"] is True, result
    assert result["before"]["errorCode"] is None, result
    assert result["status"] == "READY", result
    assert result["afterShutdown"]["value"] is True, result
    assert result["afterShutdown"]["errorCode"] is None, result


@scenarios.parametric
@features.feature_flags_portable_configuration
@features.feature_flags_exposures
@slow
class Test_FFE_Core_Provider_Tracking:
    @pytest.mark.parametrize("exposures,evaluations", [(False, False), (True, False), (False, True), (True, True)])
    def test_independent_tracking_and_shutdown(
        self, test_library: ParametricTestClientApi, test_agent: TestAgentAPI, *, exposures: bool, evaluations: bool
    ) -> None:
        with test_library:
            result = probe(test_library, "switches", exposureLogging=exposures, evaluationLogging=evaluations)
        ready(result)
        assert len(result["results"]) == 10
        assert all(details["value"] is True and details["errorCode"] is None for details in result["results"])
        assert result["quiet"]["value"] is True
        assert result["zeroSerial"]["value"] is True
        assert result["missing"]["errorCode"] == "FLAG_NOT_FOUND"
        assert result["mismatch"] == {"value": "default", "errorCode": "TYPE_MISMATCH"}
        events = captured(test_agent)
        assert len(events["EXPOSURE"]) == int(exposures), events
        assert sum(event["evaluation_count"] for event in events["EVALUATION"]) == (11 if evaluations else 0), events
        all_events = ffe_events_from_requests(test_agent.requests(), "quiet-flag")
        assert all_events["EXPOSURE"] == []
        assert sum(event["evaluation_count"] for event in all_events["EVALUATION"]) == int(evaluations)
        zero = ffe_events_from_requests(test_agent.requests(), "zero-serial-flag")
        assert len(zero["EXPOSURE"]) == int(exposures)
        for event in zero["EXPOSURE"]:
            assert type(event["serial_id"]) is int
            assert event["serial_id"] == 0
        assert sum(event["evaluation_count"] for event in zero["EVALUATION"]) == int(evaluations)
        missing = ffe_events_from_requests(test_agent.requests(), "private-missing-flag")
        assert missing["EXPOSURE"] == []
        assert sum(event["evaluation_count"] for event in missing["EVALUATION"]) == int(evaluations)

    def test_exposure_deduplication_replacement_and_rollback(
        self, test_library: ParametricTestClientApi, test_agent: TestAgentAPI
    ) -> None:
        with test_library:
            result = probe(
                test_library,
                "generations",
                wire=json.dumps(WIRES["initial"]),
                replacementWire=json.dumps(WIRES["replacement"]),
            )
        ready(result)
        assert [[row["value"] for row in phase] for phase in result["phases"]] == [
            [True, True],
            [True, True],
            [False, False],
            [True, True],
        ]
        events = captured(test_agent)
        assert Counter(event["variant"]["key"] for event in events["EXPOSURE"]) == {"on": 2, "off": 1}, events
        assert sum(event["evaluation_count"] for event in events["EVALUATION"]) == 8, events

    def test_provider_shutdown_keeps_caller_owned_tracking_alive(
        self, test_library: ParametricTestClientApi, test_agent: TestAgentAPI
    ) -> None:
        with test_library:
            result = probe(test_library, "ownership")
        ready(result)
        assert result["first"]["value"] is True
        assert result["survivor"]["value"] is True
        events = captured(test_agent)
        assert {event["subject"]["id"] for event in events["EXPOSURE"]} == {"subject-us", "surviving-subject"}
        assert len(events["EXPOSURE"]) == 2
        assert sum(event["evaluation_count"] for event in events["EVALUATION"]) == 2

    def test_late_hook_error_does_not_consume_exposure(
        self, test_library: ParametricTestClientApi, test_agent: TestAgentAPI
    ) -> None:
        with test_library:
            result = probe(test_library, "late-error")
        ready(result)
        assert result["failed"]["value"] is False
        assert result["failed"]["errorCode"] == "GENERAL"
        assert result["retry"]["value"] is True
        assert result["duplicate"]["value"] is True
        events = captured(test_agent)
        assert len(events["EXPOSURE"]) == 1, events
        assert sum(event["evaluation_count"] for event in events["EVALUATION"]) == 3, events

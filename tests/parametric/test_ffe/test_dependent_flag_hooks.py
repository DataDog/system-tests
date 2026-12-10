"""An OpenFeature after-hook failure must not expose any node of its dependency graph."""

import time
from collections import Counter
from typing import Any

from tests.ffe.utils.fixtures import make_ufc_fixture
from tests.parametric.conftest import APMLibrary, TestAgentAPI
from tests.parametric.test_ffe.utils import ffe_events_from_requests
from utils import features, pytest, remote_config, scenarios, slow

ROOT = "after-hook-root"
PARENT = "after-hook-parent"
MARKERS = ("after-hook-rejected", "after-hook-retried", "after-hook-cached")
SUBJECT = "after-hook-subject"
# Allow the 30-second exposure flush interval plus delivery and scheduling time.
EVENT_DELIVERY_TIMEOUT_SECONDS = 60


def evaluate(test_library: APMLibrary, flag: str, *, fail_after: bool = False) -> dict[str, Any]:
    return test_library.ffe_evaluate(
        flag=flag,
        variation_type="STRING",
        default_value="fallback",
        targeting_key=SUBJECT,
        exposure_hooks=True,
        fail_after_hook=fail_after,
    )


def wait_for_marker(test_agent: TestAgentAPI, marker: str) -> None:
    # Both writers must pass a post-evaluation marker before asserting absence or counts.
    deadline = time.monotonic() + EVENT_DELIVERY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        events = ffe_events_from_requests(test_agent.requests(), marker)
        if events["EXPOSURE"] and events["EVALUATION"]:
            return
        time.sleep(0.1)
    pytest.fail(f"Missing exposure/evaluation delivery marker {marker}: {events}")


def graph_exposures(test_agent: TestAgentAPI) -> list[dict[str, Any]]:
    requests = test_agent.requests()
    return [event for flag in (PARENT, ROOT) for event in ffe_events_from_requests(requests, flag)["EXPOSURE"]]


@scenarios.parametric
@features.feature_flags_exposures
@slow
class Test_FFE_Dependent_Flag_Hooks:
    @pytest.mark.parametrize(
        "library_env",
        [
            {
                "DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED": "true",
                "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "remote_config",
                "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
                "DD_FLAGGING_EVALUATION_COUNTS_ENABLED": "true",
                "DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED": "true",
                "SYSTEM_TESTS_FFE_OPENFEATURE": "true",
            }
        ],
    )
    @pytest.mark.parametrize("agent_env", [{"SYSTEM_TESTS_FFE_INTAKE": "true"}])
    def test_after_hook_failure_preserves_graph_exposures(
        self, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        fixture = make_ufc_fixture(ROOT)
        for flag in (PARENT, *MARKERS):
            fixture["flags"].update(make_ufc_fixture(flag)["flags"])
        fixture["flags"][ROOT]["allocations"][0]["rules"] = [
            {
                "conditions": [
                    {
                        "flagEvaluation": {"key": PARENT},
                        "operator": "ONE_OF",
                        "value": ["on"],
                    }
                ]
            }
        ]
        test_agent.set_remote_config(path="datadog/2/FFE_FLAGS/after-hooks/config", payload=fixture)
        # Startup may time out before the first RC poll; it still registers the provider.
        test_library.ffe_start()
        test_agent.wait_for_rc_apply_state(
            "FFE_FLAGS", state=remote_config.ApplyState.ACKNOWLEDGED, config_id="after-hooks", wait_loops=500
        )
        assert test_library.ffe_start()

        rejected = evaluate(test_library, ROOT, fail_after=True)
        assert rejected["value"] == "fallback", rejected
        assert rejected["reason"] == "ERROR", rejected
        assert rejected["errorCode"] == "GENERAL", rejected
        # OpenFeature adapter exception handlers add errorMessage; SDK rejections do not.
        assert "errorMessage" not in rejected, rejected
        assert evaluate(test_library, MARKERS[0])["value"] == "on-value"
        wait_for_marker(test_agent, MARKERS[0])
        assert graph_exposures(test_agent) == []
        for flag in (PARENT, ROOT):
            records = ffe_events_from_requests(test_agent.requests(), flag)["EVALUATION"]
            assert sum(record["evaluation_count"] for record in records) == 1, records

        expected = Counter((flag, "default-allocation", "on", SUBJECT) for flag in (PARENT, ROOT))
        for marker in MARKERS[1:]:
            accepted = evaluate(test_library, ROOT)
            assert accepted["value"] == "on-value", accepted
            assert accepted["reason"] == "TARGETING_MATCH", accepted
            assert accepted["errorCode"] in (None, ""), accepted
            assert evaluate(test_library, marker)["value"] == "on-value"
            wait_for_marker(test_agent, marker)
            exposures = graph_exposures(test_agent)
            assert (
                Counter(
                    (event["flag"]["key"], event["allocation"]["key"], event["variant"]["key"], event["subject"]["id"])
                    for event in exposures
                )
                == expected
            ), exposures


# Cumulative exports are snapshots; delta exports contain new increments.
MetricSeries = tuple[str, str, str, str, str]
METRIC_ATTRIBUTES = (
    "feature_flag.key",
    "feature_flag.result.variant",
    "feature_flag.result.reason",
    "error.type",
    "feature_flag.result.allocation_key",
)
METRIC_ROOT = "metric-root"
METRIC_PARENT = "metric-parent"
METRIC_MARKER = "metric-delivery-marker"
METRIC_MISSING = "metric-missing"
METRIC_RC_ID = "dependent-metrics"
METRIC_WAIT_SECONDS = 30


def metric_snapshots(test_agent: TestAgentAPI) -> list[Counter[MetricSeries]]:
    snapshots: list[Counter[MetricSeries]] = []
    totals: Counter[MetricSeries] = Counter()
    for export in test_agent.metrics():
        temporality: object = None
        counts: Counter[MetricSeries] = Counter()
        for resource in export.get("resource_metrics", []):
            for scope in resource.get("scope_metrics", []):
                for metric in scope.get("metrics", []):
                    if metric["name"] != "feature_flag.evaluations":
                        continue
                    reported_temporality = metric["sum"]["aggregation_temporality"]
                    assert reported_temporality in (
                        1,
                        2,
                        "AGGREGATION_TEMPORALITY_DELTA",
                        "AGGREGATION_TEMPORALITY_CUMULATIVE",
                    ), metric
                    assert temporality in (None, reported_temporality), metric
                    temporality = reported_temporality
                    for point in metric["sum"]["data_points"]:
                        attrs = {attr["key"]: attr["value"].get("string_value", "") for attr in point["attributes"]}
                        series = (
                            attrs.get(METRIC_ATTRIBUTES[0], ""),
                            attrs.get(METRIC_ATTRIBUTES[1], ""),
                            attrs.get(METRIC_ATTRIBUTES[2], ""),
                            attrs.get(METRIC_ATTRIBUTES[3], ""),
                            attrs.get(METRIC_ATTRIBUTES[4], ""),
                        )
                        counts[series] += int(point["as_int"])
        if counts:
            if temporality in (1, "AGGREGATION_TEMPORALITY_DELTA"):
                totals.update(counts)
            else:
                totals = counts
            snapshots.append(totals.copy())
    return snapshots


def wait_for_metric_snapshot(test_agent: TestAgentAPI) -> Counter[MetricSeries]:
    deadline = time.monotonic() + METRIC_WAIT_SECONDS
    snapshots: list[Counter[MetricSeries]] = []
    while time.monotonic() < deadline:
        snapshots = metric_snapshots(test_agent)
        delivered = [snapshot for snapshot in snapshots if any(series[0] == METRIC_MARKER for series in snapshot)]
        if delivered:
            # The same counter recorded this marker after both root evaluations.
            # Include all preceding increments using the reported export temporality.
            return delivered[-1]
        time.sleep(0.1)
    raise AssertionError(f"No metric export containing the post-evaluation marker: {snapshots}")


@scenarios.parametric
@features.feature_flags_eval_metrics
@slow
class Test_FFE_Dependent_Flag_Metrics:
    @pytest.fixture(autouse=True)
    def evaluation_metrics_endpoint(self, library_env: dict[str, str], test_agent: TestAgentAPI) -> None:
        library_env["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"] = f"http://{test_agent.container_name}:4318/v1/metrics"

    @pytest.mark.parametrize(
        "library_env",
        [
            {
                "DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED": "true",
                "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "remote_config",
                "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
                "DD_FLAGGING_EVALUATION_COUNTS_ENABLED": counts_enabled,
                "DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED": "false",
                "DD_METRICS_OTEL_ENABLED": "true",
                "OTEL_METRIC_EXPORT_INTERVAL": "1000",
                "OTEL_EXPORTER_OTLP_METRICS_PROTOCOL": "http/protobuf",
                "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "cumulative",
                "SYSTEM_TESTS_FFE_OPENFEATURE": "true",
            }
            for counts_enabled in ("true", "false")
        ],
        ids=["evp-counts-on", "evp-counts-off"],
    )
    @pytest.mark.parametrize("outcome", ["success", "after-hook-error", "missing-prerequisite"])
    def test_counts_reached_flags_and_terminal_root(
        self, outcome: str, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        fixture = make_ufc_fixture(METRIC_ROOT, allocation_key="root-allocation")
        for flag in (METRIC_PARENT, METRIC_MARKER):
            fixture["flags"].update(make_ufc_fixture(flag, allocation_key=f"{flag}-allocation")["flags"])
        dependency = METRIC_MISSING if outcome == "missing-prerequisite" else METRIC_PARENT
        # Reaching the same prerequisite twice still counts it once per root call.
        fixture["flags"][METRIC_ROOT]["allocations"][0]["rules"] = [
            {
                "conditions": [
                    {"flagEvaluation": {"key": dependency}, "operator": "ONE_OF", "value": ["on"]} for _ in range(2)
                ]
            }
        ]
        for flag in fixture["flags"].values():
            flag["allocations"][0]["doLog"] = False
        test_agent.set_remote_config(path=f"datadog/2/FFE_FLAGS/{METRIC_RC_ID}/config", payload=fixture)
        # Register before waiting: some SDKs do not request FFE_FLAGS until then.
        test_library.ffe_start()
        test_agent.wait_for_rc_apply_state(
            "FFE_FLAGS", state=remote_config.ApplyState.ACKNOWLEDGED, config_id=METRIC_RC_ID, wait_loops=500
        )
        assert test_library.ffe_start()

        for _ in range(2):
            result = evaluate(test_library, METRIC_ROOT, fail_after=outcome == "after-hook-error")
            assert result["value"] == ("on-value" if outcome == "success" else "fallback"), result
            assert result["reason"] == ("TARGETING_MATCH" if outcome == "success" else "ERROR"), result
            assert (result["errorCode"] or "") == ("" if outcome == "success" else "GENERAL"), result
        marker = evaluate(test_library, METRIC_MARKER)
        assert marker["value"] == "on-value", marker
        assert not marker["errorCode"], marker

        expected: Counter[MetricSeries] = Counter(
            {(METRIC_MARKER, "on", "static", "", f"{METRIC_MARKER}-allocation"): 1}
        )
        if outcome == "missing-prerequisite":
            expected[(METRIC_MISSING, "", "error", "flag_not_found", "")] = 2
        else:
            expected[(METRIC_PARENT, "on", "static", "", f"{METRIC_PARENT}-allocation")] = 2
        if outcome == "success":
            expected[(METRIC_ROOT, "on", "targeting_match", "", "root-allocation")] = 2
        else:
            expected[(METRIC_ROOT, "", "error", "general", "")] = 2
        assert wait_for_metric_snapshot(test_agent) == expected

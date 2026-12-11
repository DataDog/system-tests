from ._core import DdTraceEndToEndScenario, scenario_groups


class UdsScenario(DdTraceEndToEndScenario):
    """Test agent/library communication over Unix Domain Sockets.

    The proxy owns the standard APM and DogStatsD sockets under /var/run/datadog and forwards them through its
    normal HTTP/UDP pipelines so traces, telemetry, and metrics are intercepted like in TCP scenarios.
    """

    def __init__(self) -> None:
        super().__init__(
            "UDS",
            use_uds=True,
            # Avoid the default 30s DogStatsD startup delay in Java so runtime metrics arrive promptly.
            weblog_env={"DD_DOGSTATSD_START_DELAY": "0"},
            runtime_metrics_enabled=True,
            library_interface_timeout=20,
            scenario_groups=[scenario_groups.uds],
        )

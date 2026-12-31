from utils import features, interfaces, scenarios, weblog

RUNTIME_METRICS_WAIT_TIMEOUT = 60


def _get_runtime_metrics() -> tuple[list[dict], list[dict]]:
    runtime_metrics_gauges = [
        metric
        for _, metric in interfaces.mocked_backend.get_metrics()
        if metric["metric"].startswith(("runtime.", "jvm."))
    ]
    runtime_metrics_sketches = [
        metric
        for _, metric in interfaces.mocked_backend.get_sketches()
        if metric["metric"].startswith(("runtime.", "jvm."))
    ]
    return runtime_metrics_gauges, runtime_metrics_sketches


@scenarios.uds
@features.unix_domain_sockets_support_for_traces
@features.unix_domain_sockets_automatic_detection
class Test_UDS_Traces:
    """Verify tracers auto-detect and send traces over the APM Unix Domain Socket."""

    def setup_receive_request_trace(self) -> None:
        self.r = weblog.get("/")

    def test_receive_request_trace(self) -> None:
        assert self.r.status_code == 200
        interfaces.library.assert_trace_exists(self.r)
        interfaces.mocked_backend.assert_trace_exists(self.r)


@scenarios.uds
@features.unix_domain_sockets_support_for_metrics
class Test_UDS_Metrics:
    """Verify tracers send DogStatsD runtime metrics over the DogStatsD Unix Domain Socket."""

    def setup_runtime_metrics(self) -> None:
        self.r = weblog.get("/")
        interfaces.mocked_backend.wait_for(
            lambda _: any(len(metrics) > 0 for metrics in _get_runtime_metrics()),
            timeout=RUNTIME_METRICS_WAIT_TIMEOUT,
        )

    def test_runtime_metrics(self) -> None:
        assert self.r.status_code == 200
        runtime_metrics_gauges, runtime_metrics_sketches = _get_runtime_metrics()
        assert len(runtime_metrics_gauges) > 0 or len(runtime_metrics_sketches) > 0

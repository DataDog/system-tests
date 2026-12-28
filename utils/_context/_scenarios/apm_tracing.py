from ._core import DdTraceEndToEndScenario
from utils.proxy.ports import ProxyPorts
import json


# APM tracing end-to-end scenarios
class ApmTracingE2eOtel(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "APM_TRACING_E2E_OTEL",
            weblog_env={"DD_TRACE_OTEL_ENABLED": "true"},
        )


class ApmTracingE2eSingleSpan(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "APM_TRACING_E2E_SINGLE_SPAN",
            weblog_env={
                "DD_SPAN_SAMPLING_RULES": json.dumps(
                    [{"service": "weblog", "name": "*single_span_submitted", "sample_rate": 1.0, "max_per_second": 50}]
                ),
                "DD_TRACE_SAMPLE_RATE": "0",
            },
        )


class ApmTracingOtlp(DdTraceEndToEndScenario):
    def __init__(self) -> None:
        super().__init__(
            "APM_TRACING_OTLP",
            weblog_env={
                "OTEL_TRACES_EXPORTER": "otlp",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://proxy:{ProxyPorts.otlp_agent}/v1/traces",
                "DD_TRACE_OTEL_ENABLED": "true",
                "DD_GIT_REPOSITORY_URL": "https://github.com/DataDog/system-tests",
                "DD_GIT_COMMIT_SHA": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            },
            include_opentelemetry=True,
            open_telemetry_interface_timeout=5,
        )


class ApmTracingEfficientPayload(DdTraceEndToEndScenario):
    """End-to-end testing scenario focused on efficient payload handling and v1 trace format validation"""

    def __init__(self) -> None:
        super().__init__(
            "APM_TRACING_EFFICIENT_PAYLOAD",
            weblog_env={
                "DD_TRACE_SAMPLE_RATE": "1.0",
                "DD_TRACE_AGENT_PROTOCOL_VERSION": "1.0",
                # same value as DEFAULT, so Test_LibraryHeaders_V1 can check the Datadog-External-Env header
                "DD_EXTERNAL_ENV": "it-false,cn-weblog,pu-75a2b6d5-3949-4afb-ad0d-92ff0674e759",
            },
            agent_env={
                "DD_APM_ENABLE_V1_TRACE_ENDPOINT": "true",
            },
        )

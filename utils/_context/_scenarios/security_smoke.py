"""AAP smoke coverage with native trace export, OTLP through bundled DDOT, and direct OTLP intake."""

from utils import interfaces
from utils._context.constants import ContainerPorts
from utils._context.containers import MOCKED_BACKEND_DOMAIN, VCRCassettesContainer
from utils.proxy.ports import ProxyPorts

from ._core import DdTraceEndToEndScenario, FakeDatadogKey, scenario_groups

_CA_BUNDLE_SOURCE = "./utils/build/docker/agent/ca-certificates.crt"
_CA_BUNDLE_CONTAINER_PATH = "/etc/ssl/certs/ca-certificates.crt"
# The JVM does not read the system CA bundle: it trusts the same CA through a PKCS12 truststore.
_JAVA_TRUSTSTORE_SOURCE = "./utils/proxy/.mitmproxy/mitmproxy-ca-truststore.p12"
_JAVA_TRUSTSTORE_CONTAINER_PATH = "/etc/ssl/certs/mitmproxy-ca-truststore.p12"
_AGENT_ENV_VARS = (
    "DD_AGENT_HOST",
    "DD_DOGSTATSD_HOST",
    "DD_DOGSTATSD_PORT",
    "DD_DOGSTATSD_URL",
    "DD_TRACE_AGENT_HOSTNAME",
    "DD_TRACE_AGENT_PORT",
    "DD_TRACE_AGENT_URL",
)


class SecuritySmoke(DdTraceEndToEndScenario):
    """AppSec payload carrier preservation through classic Agent infrastructure."""

    def __init__(self) -> None:
        super().__init__(
            "SECURITY_SMOKE",
            rc_api_enabled=True,
            other_weblog_containers=(VCRCassettesContainer,),
            weblog_env={
                "DD_AI_GUARD_ENABLED": "true",
                "DD_AI_GUARD_ENDPOINT": f"http://vcr_cassettes:{ContainerPorts.vcr_cassettes}/vcr/aiguard",
                "DD_API_KEY": FakeDatadogKey.AI_GUARD_API,
                "DD_APP_KEY": FakeDatadogKey.AI_GUARD_APP,
                "DD_TELEMETRY_METRICS_ENABLED": "true",
                "DD_TELEMETRY_METRICS_INTERVAL_SECONDS": "2.0",
                "DD_API_SECURITY_REQUEST_SAMPLE_RATE": "1.0",
                "DD_API_SECURITY_SAMPLE_DELAY": "0.0",
            },
            scenario_groups=[scenario_groups.appsec],
        )


class SecuritySmokeOtlp(DdTraceEndToEndScenario):
    """Run the same security checks with Datadog API and OTLP export through bundled DDOT."""

    def __init__(self) -> None:
        super().__init__(
            "SECURITY_SMOKE_OTLP",
            rc_api_enabled=True,
            agent_image_variant="full",
            include_opentelemetry=True,
            open_telemetry_interface_timeout=5,
            other_weblog_containers=(VCRCassettesContainer,),
            weblog_env={
                "DD_AI_GUARD_ENABLED": "true",
                "DD_AI_GUARD_ENDPOINT": f"http://vcr_cassettes:{ContainerPorts.vcr_cassettes}/vcr/aiguard",
                "DD_API_KEY": FakeDatadogKey.AI_GUARD_API,
                "DD_APP_KEY": FakeDatadogKey.AI_GUARD_APP,
                "DD_TELEMETRY_METRICS_ENABLED": "true",
                "DD_TELEMETRY_METRICS_INTERVAL_SECONDS": "2.0",
                "DD_API_SECURITY_REQUEST_SAMPLE_RATE": "1.0",
                "DD_API_SECURITY_SAMPLE_DELAY": "0.0",
                "DD_TRACE_OTEL_ENABLED": "true",
                "DD_TRACE_OTEL_SEMANTICS_ENABLED": "false",
                "OTEL_TRACES_EXPORTER": "otlp",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://proxy:{ProxyPorts.otlp_agent}/v1/traces",
            },
            scenario_groups=[scenario_groups.appsec, scenario_groups.open_telemetry],
        )


class SecuritySmokeOtlpDirect(DdTraceEndToEndScenario):
    """Run the agentless security smoke checks with OTLP exported directly to the OTLP intake over HTTPS."""

    def __init__(self) -> None:
        super().__init__(
            "SECURITY_SMOKE_OTLP_DIRECT",
            include_agent=False,
            use_proxy_for_weblog=False,
            library_interface_timeout=0,
            agent_interface_timeout=5,
            other_weblog_containers=(VCRCassettesContainer,),
            weblog_env={
                "DD_SITE": MOCKED_BACKEND_DOMAIN,
                "DD_API_KEY": FakeDatadogKey.DEFAULT,
                "DD_APP_KEY": FakeDatadogKey.AI_GUARD_APP,
                "DD_AI_GUARD_ENABLED": "true",
                "DD_AI_GUARD_ENDPOINT": f"http://vcr_cassettes:{ContainerPorts.vcr_cassettes}/vcr/aiguard",
                "DD_API_SECURITY_REQUEST_SAMPLE_RATE": "1.0",
                "DD_API_SECURITY_SAMPLE_DELAY": "0.0",
                "DD_REMOTE_CONFIGURATION_ENABLED": "false",
                "DD_TRACE_OTEL_ENABLED": "true",
                "DD_TRACE_OTEL_SEMANTICS_ENABLED": "false",
                "DD_TRACE_REPORT_HOSTNAME": "true",
                "OTEL_TRACES_EXPORTER": "otlp",
                "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"https://otlp.{MOCKED_BACKEND_DOMAIN}/v1/traces",
                "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"dd-api-key={FakeDatadogKey.DEFAULT}",
            },
            scenario_groups=[scenario_groups.appsec, scenario_groups.open_telemetry, scenario_groups.agentless],
        )

        # Trust the mocked backend HTTPS certificate across all OTLP SDK runtimes without proxy indirection.
        self.weblog_infra.library_container.environment |= {
            "SSL_CERT_FILE": _CA_BUNDLE_CONTAINER_PATH,
            "REQUESTS_CA_BUNDLE": _CA_BUNDLE_CONTAINER_PATH,
            "NODE_EXTRA_CA_CERTS": _CA_BUNDLE_CONTAINER_PATH,
            "JDK_JAVA_OPTIONS": (
                f"-Djavax.net.ssl.trustStore={_JAVA_TRUSTSTORE_CONTAINER_PATH} "
                "-Djavax.net.ssl.trustStoreType=PKCS12 -Djavax.net.ssl.trustStorePassword=changeit"
            ),
        }
        self.weblog_infra.library_container.volumes |= {
            _CA_BUNDLE_SOURCE: {"bind": _CA_BUNDLE_CONTAINER_PATH, "mode": "ro"},
            _JAVA_TRUSTSTORE_SOURCE: {"bind": _JAVA_TRUSTSTORE_CONTAINER_PATH, "mode": "ro"},
        }
        # There is no local Agent: remove any Agent target variables so tracers cannot fall back to :8126.
        for env_name in _AGENT_ENV_VARS:
            self.weblog_infra.library_container.environment.pop(env_name, None)

    @property
    def weblog_api_key(self) -> str:
        """The API key the tested weblog sends to the direct OTLP intake with."""
        return self.dd_api_key

    def _stop_weblog(self, *, is_empty_test_run: bool) -> None:
        if not is_empty_test_run:
            # Give the OTLP batch processor its flush window to reach the mocked backend before container shutdown.
            self._wait_interface(interfaces.mocked_backend, self.agent_interface_timeout)
        super()._stop_weblog(is_empty_test_run=is_empty_test_run)

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .ports import ProxyPorts

if TYPE_CHECKING:
    from ._deserializer import Interface


@dataclass(frozen=True)
class Upstream:
    host: str
    port: int
    scheme: Literal["http", "https"] = "http"


@dataclass(frozen=True)
class ProxyRoute:
    interface: "Interface"
    """Name of the interface that stores what this port receives"""

    upstream: Upstream | None
    """Where requests are forwarded. None: the proxy answers them itself"""


AGENT_OTLP_HTTP_PORT = 4318
COLLECTOR_OTLP_HTTP_PORT = 4318


def build_routes(environ: Mapping[str, str]) -> dict[int, ProxyRoute]:
    """The proxy knows where a request comes from and where it goes by the port it is received on.

    As in production, each sender is configured with the endpoint of its own destination: every destination has its
    own proxy port.
    """

    tracing_agent = Upstream(
        environ.get("PROXY_TRACING_AGENT_TARGET_HOST", "agent"),
        int(environ.get("PROXY_TRACING_AGENT_TARGET_PORT", "8127")),
    )
    # the OTLP intake ports forward to the mocked backend, on the intake hostnames derived from its domain. This
    # package can't import utils.mocked_backend: ProxyContainer sets DD_SITE to MOCKED_BACKEND_DOMAIN, the default is
    # the same domain, so that a request never reaches a real intake
    dd_site = environ.get("DD_SITE", "mocked-backend.invalid")

    return {
        ProxyPorts.weblog: ProxyRoute("library", tracing_agent),
        ProxyPorts.python_buddy: ProxyRoute("python_buddy", tracing_agent),
        ProxyPorts.nodejs_buddy: ProxyRoute("nodejs_buddy", tracing_agent),
        ProxyPorts.java_buddy: ProxyRoute("java_buddy", tracing_agent),
        ProxyPorts.ruby_buddy: ProxyRoute("ruby_buddy", tracing_agent),
        ProxyPorts.golang_buddy: ProxyRoute("golang_buddy", tracing_agent),
        # OTLP exporters: one port per destination, the agent and the collector share the OTLP paths
        ProxyPorts.otlp_agent: ProxyRoute("open_telemetry", Upstream("agent", AGENT_OTLP_HTTP_PORT)),
        ProxyPorts.otlp_collector: ProxyRoute(
            "open_telemetry", Upstream("system-tests-collector", COLLECTOR_OTLP_HTTP_PORT)
        ),
        ProxyPorts.otlp_intake_traces: ProxyRoute("open_telemetry", Upstream(f"trace.agent.{dd_site}", 443, "https")),
        ProxyPorts.otlp_intake_metrics: ProxyRoute("open_telemetry", Upstream(f"api.{dd_site}", 443, "https")),
        ProxyPorts.otlp_intake_logs: ProxyRoute(
            "open_telemetry", Upstream(f"http-intake.logs.{dd_site}", 443, "https")
        ),
        # from the OTel collector to the backend
        ProxyPorts.otel_collector: ProxyRoute("otel_collector", None),
    }

from utils import scenarios
from utils._context.containers import ProxyContainer
from utils.mocked_backend import MOCKED_BACKEND_DOMAIN
from utils.proxy.ports import ProxyPorts
from utils.proxy.routes import ProxyRoute, Upstream, build_routes


@scenarios.test_the_test
def test_every_proxy_port_is_routed() -> None:
    routes = build_routes({})
    not_routed = {ProxyPorts.proxy_commands, ProxyPorts.dogstatsd_weblog}  # proxy API, and UDP forwarder

    assert set(routes) == set(ProxyPorts) - not_routed


@scenarios.test_the_test
def test_tracers_are_forwarded_to_the_agent() -> None:
    routes = build_routes({})
    agent = Upstream("agent", 8127)

    assert routes[ProxyPorts.weblog] == ProxyRoute("library", agent)
    for name in ("python", "nodejs", "java", "ruby", "golang"):
        route = routes[ProxyPorts[f"{name}_buddy"]]
        assert (route.interface, route.upstream) == (f"{name}_buddy", agent)


@scenarios.test_the_test
def test_tracing_agent_target_can_be_overridden() -> None:
    # e.g. AWS Lambda scenarios, where the weblog's extension listens on another host and port
    routes = build_routes({"PROXY_TRACING_AGENT_TARGET_HOST": "lambda", "PROXY_TRACING_AGENT_TARGET_PORT": "8888"})

    assert routes[ProxyPorts.weblog].upstream == Upstream("lambda", 8888)


@scenarios.test_the_test
def test_each_otlp_destination_has_its_own_port() -> None:
    routes = build_routes({})

    expected = {
        ProxyPorts.otlp_agent: Upstream("agent", 4318),
        ProxyPorts.otlp_collector: Upstream("system-tests-collector", 4318),
        ProxyPorts.otlp_intake_traces: Upstream("trace.agent.mocked-backend.invalid", 443, "https"),
        ProxyPorts.otlp_intake_metrics: Upstream("api.mocked-backend.invalid", 443, "https"),
        ProxyPorts.otlp_intake_logs: Upstream("http-intake.logs.mocked-backend.invalid", 443, "https"),
    }
    for port, upstream in expected.items():
        assert routes[port] == ProxyRoute("open_telemetry", upstream), port


@scenarios.test_the_test
def test_otel_collector_output_is_answered_by_the_proxy() -> None:
    assert build_routes({})[ProxyPorts.otel_collector] == ProxyRoute("otel_collector", None)


@scenarios.test_the_test
def test_otlp_intake_is_the_mocked_backend() -> None:
    proxy = ProxyContainer(rc_api_enabled=False, meta_structs_disabled=False, span_events=True, enable_ipv6=False)

    for site in (proxy.environment["DD_SITE"], None):  # the default can't reach a real intake either
        routes = build_routes({} if site is None else {"DD_SITE": site})
        assert routes[ProxyPorts.otlp_intake_traces].upstream == Upstream(
            f"trace.agent.{MOCKED_BACKEND_DOMAIN}", 443, "https"
        )

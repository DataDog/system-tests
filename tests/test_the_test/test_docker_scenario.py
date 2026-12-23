from threading import RLock
from pathlib import Path
from unittest.mock import MagicMock

from utils import pytest

from utils import interfaces, scenarios
from utils._context._scenarios._core import FakeDatadogKey
from utils._context._scenarios._core.endtoend import DdTraceEndToEndScenario, DockerScenario, EndToEndScenario
from utils._context._scenarios.aws_lambda import _LambdaScenario
from utils._context._scenarios.open_telemetry import _OpenTelemetryScenario
from utils._context.component_version import ComponentVersion, Version
from utils._context.containers import (
    GoProcessorContainer,
    MsSqlServerContainer,
    ProxyContainer,
    TestedContainer as _TestedContainer,
)

from .utils import extra_hosts_at_start


@scenarios.test_the_test
@pytest.mark.parametrize("library", ["nodejs", "python"])
@pytest.mark.parametrize("local_source", [False, True])
@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize("include_agent", [False, True])
def test_end_to_end_versions_are_available_before_startup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    library: str,
    *,
    local_source: bool,
    replay: bool,
    include_agent: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    scenario = DdTraceEndToEndScenario("FAKE_EARLY_VERSIONS", include_agent=include_agent, use_proxy_for_weblog=False)
    scenario.replay = replay
    scenario.weblog_container.image.labels = {
        "system-tests-library": library,
        "system-tests-library-version": "1.2.3",
        "system-tests-weblog-variant": "fake-weblog",
    }
    scenario.agent_container.image.labels = {"org.opencontainers.image.version": "7.87.0-devel+git.123"}

    if local_source:
        binaries = tmp_path / "binaries"
        binaries.mkdir()
        source = tmp_path / "tracer"
        source.mkdir()
        (binaries / f"{library}-load-from-local").write_text(str(source), encoding="utf-8")
        if library == "nodejs":
            (source / "package.json").write_text('{"version": "2.0.0"}', encoding="utf-8")
        else:
            (source / "ddtrace.egg-info").mkdir()
            (source / "ddtrace.egg-info" / "PKG-INFO").write_text("Version: 2.0.0\n", encoding="utf-8")

    def configure_container(self: _TestedContainer, *, host_log_folder: str, replay: bool) -> None:  # noqa: ARG001
        self.host_log_folder = host_log_folder

    monkeypatch.setattr(_TestedContainer, "configure", configure_container)
    start = MagicMock(side_effect=AssertionError("Configuration must not start containers"))
    monkeypatch.setattr(_TestedContainer, "start", start)
    docker_client = MagicMock()
    monkeypatch.setattr("utils._context._scenarios._core.endtoend.get_docker_client", lambda: docker_client)
    for interface in (
        interfaces.library,
        interfaces.mocked_backend,
        interfaces.library_dotnet_managed,
        interfaces.library_java_tracer,
        interfaces.library_stdout,
        interfaces.agent_stdout,
    ):
        monkeypatch.setattr(interface, "configure", MagicMock())

    config = MagicMock()
    config.option.weblog = "fake-weblog"
    config.option.force_dd_trace_debug = False
    config.option.force_dd_iast_debug = False
    scenario.configure(config)

    expected_version = Version("2.0.0" if local_source else "1.2.3")
    assert scenario.library.version == expected_version
    assert scenario.weblog_container.components == {"library": expected_version, library: expected_version}
    assert scenario.components["library"] == expected_version
    assert scenario.components[library] == expected_version
    if include_agent:
        assert scenario.components["agent"] == Version("7.87.0-devel+git.123")
    else:
        assert "agent" not in scenario.components
    start.assert_not_called()
    docker_client.containers.run.assert_not_called()


@scenarios.test_the_test
@pytest.mark.parametrize("weblog", ["envoy", "haproxy", "apim"])
def test_go_proxy_versions_remain_deferred_until_startup(monkeypatch: pytest.MonkeyPatch, weblog: str) -> None:
    scenario = DdTraceEndToEndScenario("FAKE_PROXY_VERSIONS", include_agent=False, use_proxy_for_weblog=False)
    monkeypatch.setattr(DockerScenario, "configure", MagicMock())
    for interface in (
        interfaces.library,
        interfaces.mocked_backend,
        interfaces.library_dotnet_managed,
        interfaces.library_java_tracer,
        interfaces.library_stdout,
    ):
        monkeypatch.setattr(interface, "configure", MagicMock())

    config = MagicMock()
    config.option.weblog = weblog
    scenario.configure(config)

    assert "library" not in scenario.components
    assert "golang" not in scenario.components
    # Simulate the processor's healthcheck discovering the version at startup.
    processor = scenario.weblog_infra.library_container
    assert isinstance(processor, GoProcessorContainer)
    processor.library = ComponentVersion("golang", "2.0.0")
    warmup = next(warmup for warmup in scenario.warmups if warmup == scenario._set_components)  # noqa: SLF001
    warmup()
    assert scenario.components["library"] == Version("2.0.0")
    assert scenario.components["golang"] == Version("2.0.0")


class FakeContainer(_TestedContainer):
    def __init__(self, name: str, events: list | None = None) -> None:
        super().__init__(name=name, image_name=name)
        self._test_events = events if events is not None else []

    def configure(self, *, host_log_folder: str, replay: bool):  # noqa: ARG002
        self._starting_lock = RLock()

    def start(self, network):  # noqa: ARG002, ANN001
        self._test_events.append(f"start {self.name}")
        self.healthy = True

    def remove(self):
        pass


@scenarios.test_the_test
def test_main():
    events: list[str] = []

    class FakeScenario(DockerScenario):
        def __init__(self) -> None:
            super().__init__(name="fake_scenario", ci_workflow=None)

            container_a = FakeContainer("A", events)
            container_b = FakeContainer("B", events)
            container_c = FakeContainer("C", events)
            container_d = FakeContainer("D", events)

            container_a.depends_on.append(container_b)
            container_a.depends_on.append(container_c)
            container_b.depends_on.append(container_d)
            container_c.depends_on.append(container_d)
            container_b.depends_on.append(container_c)

            self._containers = [container_a, container_b, container_c, container_d]

    scenario = FakeScenario()
    scenario.configure(None)
    scenario.pytest_sessionstart(None)

    assert events == ["start D", "start C", "start B", "start A"]


@scenarios.test_the_test
def test_recursive():
    class FakeScenario(DockerScenario):
        def __init__(self) -> None:
            super().__init__(name="fake_scenario", ci_workflow=None)

            container_a = FakeContainer("A")
            container_b = FakeContainer("B")
            container_c = FakeContainer("C")

            container_a.depends_on.append(container_b)
            container_b.depends_on.append(container_c)
            container_c.depends_on.append(container_a)

            self._containers = [container_a, container_b, container_c]

    scenario = FakeScenario()
    scenario.configure(None)
    with pytest.raises(RuntimeError):
        scenario.pytest_sessionstart(None)


@scenarios.test_the_test
def test_recursive_2():
    """More complex"""

    class FakeScenario(DockerScenario):
        def __init__(self) -> None:
            super().__init__(name="fake_scenario", ci_workflow=None)

            container_a = FakeContainer("A")
            container_b = FakeContainer("B")
            container_c = FakeContainer("D")
            container_d = FakeContainer("E")
            container_e = FakeContainer("F")
            container_f = FakeContainer("G")
            container_g = FakeContainer("G")

            container_a.depends_on.append(container_b)
            container_b.depends_on.append(container_c)
            container_c.depends_on.append(container_d)
            container_d.depends_on.append(container_e)
            container_e.depends_on.append(container_f)
            container_f.depends_on.append(container_g)
            container_g.depends_on.append(container_c)

            self._containers = [container_a]

    scenario = FakeScenario()
    scenario.configure(None)
    with pytest.raises(RuntimeError):
        scenario.pytest_sessionstart(None)


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("include_agent", "is_empty_test_run", "flush"),
    [(True, True, False), (True, False, True), (False, True, False), (False, False, False)],
)
def test_end_to_end_scenario_only_flushes_agent_backed_non_empty_test_runs(
    monkeypatch: pytest.MonkeyPatch, *, include_agent: bool, is_empty_test_run: bool, flush: bool
) -> None:
    scenario = DdTraceEndToEndScenario(
        "FAKE_END_TO_END",
        include_agent=include_agent,
        use_proxy_for_weblog=False,
    )
    scenario.replay = False
    scenario.library_interface_timeout = 0
    scenario.weblog_infra = MagicMock()
    monkeypatch.setattr(scenario, "_wait_interface", MagicMock())

    monkeypatch.setattr(interfaces.library, "check_deserialization_errors", MagicMock())
    monkeypatch.setattr(scenario, "_stop_mocked_backend", MagicMock())
    monkeypatch.setattr(interfaces.mocked_backend, "ingest_all_files", MagicMock())
    monkeypatch.setattr(interfaces.mocked_backend, "check_deserialization_errors", MagicMock())

    scenario._wait_and_stop_containers(  # noqa: SLF001 - focused lifecycle test
        is_empty_test_run=is_empty_test_run
    )

    scenario.weblog_infra.stop.assert_called_once_with(flush=flush)


@scenarios.test_the_test
def test_mocked_backend_agent_sends_to_the_mocked_backend_container(monkeypatch: pytest.MonkeyPatch) -> None:
    scenario = DdTraceEndToEndScenario("FAKE_MOCKED_BACKEND_V2")
    mocked_backend = scenario.mocked_backend_container
    assert mocked_backend in scenario._containers  # noqa: SLF001

    agent = scenario.agent_container
    # every intake hostname is derived from it, and is an alias of the mocked backend
    assert agent.environment["DD_SITE"] == "mocked-backend.invalid"
    assert agent.dd_site == "mocked-backend.invalid"
    assert "DD_DD_URL" not in agent.environment
    assert "DD_PROXY_HTTPS" not in agent.environment
    # reached by its name on the scenario network: no mapping to the docker host
    assert extra_hosts_at_start(monkeypatch, agent) is None

    weblog = MagicMock(depends_on=[])
    scenario.weblog_infra = MagicMock(get_weblog_containers=MagicMock(return_value=[weblog]))
    scenario._set_containers_dependancies()  # noqa: SLF001
    assert mocked_backend in agent.depends_on
    assert mocked_backend in weblog.depends_on


@scenarios.test_the_test
def test_open_telemetry_scenario_agent_sends_to_the_mocked_backend_container() -> None:
    scenario = _OpenTelemetryScenario("FAKE_OTEL", include_intake=False, include_collector=False)
    agent = scenario.agent_container
    # every intake hostname is derived from it, and is an alias of the mocked backend
    assert agent.environment["DD_SITE"] == "mocked-backend.invalid"
    assert "DD_PROXY_HTTPS" not in agent.environment
    assert scenario.mocked_backend_container in agent.depends_on
    # removed in reverse order: the agent stops before the mocked backend, that receives all it sends
    containers = scenario._containers  # noqa: SLF001
    assert containers.index(scenario.mocked_backend_container) < containers.index(agent)


@scenarios.test_the_test
def test_open_telemetry_collector_sends_to_the_mocked_backend_with_a_fake_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # real keys of the host must never reach the collector
    monkeypatch.setenv("DD_API_KEY_3", "real_api_key_of_the_host")
    monkeypatch.setenv("DD_SITE", "datad0g.com")
    collector = _OpenTelemetryScenario("FAKE_OTEL_COLLECTOR").collector_container
    assert collector.environment["DD_API_KEY"] == FakeDatadogKey.OTEL_COLLECTOR
    assert collector.environment["DD_SITE"] == "mocked-backend.invalid"


@scenarios.test_the_test
def test_proxy_forwards_the_otlp_intake_to_the_mocked_backend_whatever_the_host_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DD_SITE", "datad0g.com")
    proxy = ProxyContainer(rc_api_enabled=False, meta_structs_disabled=False, span_events=True, enable_ipv6=False)
    assert proxy.environment["DD_SITE"] == "mocked-backend.invalid"


@scenarios.test_the_test
def test_mocked_backend_does_not_make_the_weblog_databases_depend_on_it() -> None:
    # everything else depends on MsSql, so it starts alone: MsSql depending on the mocked backend would be a cycle
    scenario = DdTraceEndToEndScenario(
        "FAKE_MOCKED_BACKEND_MSSQL",
        other_weblog_containers=(MsSqlServerContainer,),
    )
    scenario._set_containers_dependancies()  # noqa: SLF001

    (mssql,) = [c for c in scenario.weblog_infra.get_containers() if isinstance(c, MsSqlServerContainer)]
    assert scenario.mocked_backend_container not in mssql.depends_on
    assert scenario.mocked_backend_container in scenario.weblog_container.depends_on


@scenarios.test_the_test
def test_lambda_extension_sends_to_the_mocked_backend_container() -> None:
    scenario = _LambdaScenario("FAKE_LAMBDA")
    weblog = scenario.lambda_weblog
    # every intake hostname is derived from it, and is an alias of the mocked backend
    assert weblog.environment["DD_SITE"] == "mocked-backend.invalid"
    assert "DD_PROXY_HTTPS" not in weblog.environment
    assert scenario.mocked_backend_container in weblog.depends_on
    # removed in reverse order: the weblog stops before the mocked backend, that receives all it sends
    containers = scenario._containers  # noqa: SLF001
    assert containers.index(scenario.mocked_backend_container) < containers.index(weblog)


@scenarios.test_the_test
def test_uds_scenario_wires_proxy_and_weblog_without_tcp_agent_env() -> None:
    scenario = DdTraceEndToEndScenario("FAKE_UDS", use_uds=True)

    assert scenario.use_uds is True
    assert scenario.uds_mode is True
    assert scenario.uds_socket == "/var/run/datadog/apm.socket"
    assert scenario.proxy_container.environment["SYSTEM_TESTS_UDS"] == "True"
    assert scenario.weblog_container.environment["DD_APM_RECEIVER_SOCKET"] == "/var/run/datadog/apm.socket"
    assert scenario.weblog_container.environment["DD_DOGSTATSD_SOCKET"] == "/var/run/datadog/dsd.socket"
    for env_var in ("DD_AGENT_HOST", "DD_TRACE_AGENT_PORT", "DD_DOGSTATSD_HOST"):
        assert env_var not in scenario.weblog_container.environment


@scenarios.test_the_test
def test_uds_scenario_rejects_incompatible_options() -> None:
    with pytest.raises(ValueError, match="use_uds requires use_proxy"):
        DdTraceEndToEndScenario("FAKE_UDS_NO_PROXY", use_uds=True, use_proxy_for_weblog=False)

    with pytest.raises(ValueError, match="use_uds is incompatible with enable_ipv6"):
        EndToEndScenario("FAKE_UDS_IPV6", weblog_categories=[], use_uds=True, enable_ipv6=True)

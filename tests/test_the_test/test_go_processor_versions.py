import json
from pathlib import Path
from unittest.mock import MagicMock

from utils import interfaces, pytest, scenarios
from utils._context._scenarios._core.endtoend import DdTraceEndToEndScenario
from utils._context.component_version import Version
from utils._context.containers import (
    ApimCalloutContainer,
    ExternalProcessingContainer,
    GoProcessorContainer,
    StreamProcessingOffloadContainer,
    TestedContainer as _TestedContainer,
)


@scenarios.test_the_test
@pytest.mark.parametrize("weblog", ["envoy", "haproxy", "apim", "net-http"])
@pytest.mark.parametrize("replay", [False, True])
def test_library_version_is_exposed_before_container_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, weblog: str, *, replay: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    scenario = DdTraceEndToEndScenario("FAKE_EARLY_GO_VERSION", include_agent=False, use_proxy_for_weblog=False)
    scenario.replay = replay

    def configure_container(self: _TestedContainer, *, host_log_folder: str, replay: bool) -> None:  # noqa: ARG001
        self.host_log_folder = host_log_folder
        self.image.labels = {
            "org.opencontainers.image.version": "v2.4.0-dev+abcdef",
            "system-tests-library": "golang",
            "system-tests-library-version": "2.4.0-dev+abcdef",
            "system-tests-weblog-variant": "net-http",
        }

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
    ):
        monkeypatch.setattr(interface, "configure", MagicMock())

    config = MagicMock()
    config.option.weblog = weblog
    config.option.force_dd_trace_debug = False
    config.option.force_dd_iast_debug = False
    scenario.configure(config)

    assert scenario.library.name == "golang"
    assert scenario.library.version == Version("2.4.0-dev+abcdef")
    assert scenario.components["library"] == Version("2.4.0-dev+abcdef")
    assert scenario.components["golang"] == Version("2.4.0-dev+abcdef")
    start.assert_not_called()
    docker_client.containers.run.assert_not_called()


@scenarios.test_the_test
@pytest.mark.parametrize(
    "container_type", [ExternalProcessingContainer, StreamProcessingOffloadContainer, ApimCalloutContainer]
)
@pytest.mark.parametrize("version", [None, ""])
def test_go_processor_requires_image_version_label(
    monkeypatch: pytest.MonkeyPatch, container_type: type[GoProcessorContainer], version: str | None
) -> None:
    monkeypatch.setattr(_TestedContainer, "configure", MagicMock())
    processor = container_type()
    processor.image.labels = {} if version is None else {"org.opencontainers.image.version": version}

    with pytest.raises(pytest.exit.Exception, match="has no org.opencontainers.image.version label"):
        processor.configure(host_log_folder="unused", replay=False)


@scenarios.test_the_test
@pytest.mark.parametrize(
    "version",
    [
        "contrib-envoyproxy-go-control-plane-v2.12.0",
        "contrib-haproxy-stream-processing-offload-v2.12.0",
        "contrib-azure-apim-callout-v2.12.0",
        "nightly",
    ],
)
def test_go_processor_rejects_legacy_image_labels(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    monkeypatch.setattr(_TestedContainer, "configure", MagicMock())
    processor = ExternalProcessingContainer()
    processor.image.labels = {"org.opencontainers.image.version": version}

    with pytest.raises(pytest.exit.Exception, match="Rebuild the image.*healthcheck version") as error:
        processor.configure(host_log_folder="unused", replay=False)

    assert processor.image.name in str(error.value)
    assert version in str(error.value)
    assert error.value.returncode == 1


@scenarios.test_the_test
@pytest.mark.parametrize(
    "container_type", [ExternalProcessingContainer, StreamProcessingOffloadContainer, ApimCalloutContainer]
)
@pytest.mark.parametrize("reported_version", ["2.12.0", "2.11.0"])
def test_go_processor_checks_runtime_version_without_replacing_image_version(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    container_type: type[GoProcessorContainer],
    reported_version: str,
) -> None:
    processor = container_type()
    processor.host_project_dir = str(tmp_path)
    log_folder = tmp_path / "logs" / "docker" / processor.name
    log_folder.mkdir(parents=True)
    (log_folder / "image.json").write_text(
        json.dumps({"Config": {"Labels": {"org.opencontainers.image.version": "v2.12.0"}}}), encoding="utf-8"
    )
    # Replay reads the real saved-image metadata, without Docker or a running processor.
    processor.configure(host_log_folder="logs", replay=True)
    library = processor.library
    assert library.version == Version("2.12.0")
    Path(processor.healthcheck_log_file).write_text(
        json.dumps({"library": {"language": "golang", "version": reported_version}}), encoding="utf-8"
    )
    monkeypatch.setattr("utils._context.containers.logger.stdout", MagicMock())

    if reported_version == "2.12.0":
        processor.post_start()
    else:
        with pytest.raises(pytest.exit.Exception, match="processor runs golang@2.11.0.*labeled golang@2.12.0"):
            processor.post_start()
    assert processor.library is library

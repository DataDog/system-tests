import pytest

from utils import interfaces
from utils._context.component_version import Version
from utils._context.containers import MockedBackendContainer, OpenTelemetryCollectorContainer, PostgresContainer
from utils._logger import logger
from utils.mocked_backend import MOCKED_BACKEND_DOMAIN

from ._core import DockerScenario, FakeDatadogKey, scenario_groups


class OtelCollectorScenario(DockerScenario):
    otel_collector_version: Version
    postgres_container: PostgresContainer

    collector_api_key = FakeDatadogKey.OTEL_COLLECTOR
    """API key of the collector: it tells, in the mocked backend, what the collector sent"""

    collector_hostname = "system-tests-collector"
    """Fixed hostname of the Datadog exporter: it doesn't detect the one of the machine running the tests"""

    _nothing_listens = "127.0.0.1:9"
    """In the collector container: a connection there fails at once"""

    def __init__(self) -> None:
        super().__init__(
            "OTEL_COLLECTOR",
            github_workflow="endtoend",
            scenario_groups=[scenario_groups.end_to_end, scenario_groups.all, scenario_groups.open_telemetry],
            # nothing goes through the proxy: the collector sends straight to the mocked backend
            use_proxy=False,
        )

        self.postgres_container = PostgresContainer()
        self._containers.append(self.postgres_container)

        # it serves HTTPS on its domain, and on the intake hostnames derived from it (see MOCKED_BACKEND_DOMAIN)
        self.mocked_backend_container = MockedBackendContainer(tls=True)
        self._containers.append(self.mocked_backend_container)

        self.collector_container = OpenTelemetryCollectorContainer(
            config_file="./utils/build/docker/e2eotel/otelcol-config.yml",
            environment={
                "DD_API_KEY": self.collector_api_key,
                # like a customer setup: the Datadog exporter derives every intake hostname from it, and they are all
                # aliases of the mocked backend container
                "DD_SITE": MOCKED_BACKEND_DOMAIN,
                "COLLECTOR_HOSTNAME": self.collector_hostname,
                # Even with a fixed hostname, the exporter asks every cloud metadata service for one, in parallel, and
                # keeps the fixed one. These requests must not leave the container: on a GitHub runner, Azure's would
                # be answered. They are plain HTTP, unlike the ones to the mocked backend: a proxy where nothing
                # listens fails them. Except GCP's, that ignores proxies: it goes to its metadata host instead
                "HTTP_PROXY": f"http://{self._nothing_listens}",
                "GCE_METADATA_HOST": self._nothing_listens,
                "AWS_EC2_METADATA_DISABLED": "true",
            },
            volumes={
                # it trusts the certificate of the mocked backend: it comes from utils/proxy/.mitmproxy/
                "./utils/build/docker/agent/ca-certificates.crt": {
                    "bind": "/etc/ssl/certs/ca-certificates.crt",
                    "mode": "ro",
                },
                "./utils/build/docker/e2eotel/": {
                    "bind": "/etc/config/",
                    "mode": "ro",
                },
            },
        )
        # after the mocked backend: close_targets removes the containers in reverse order, so it receives what the
        # collector sends until the collector stops
        self._containers.append(self.collector_container)

    def configure(self, config: pytest.Config) -> None:
        super().configure(config)

        self.collector_container.depends_on.append(self.postgres_container)
        self.collector_container.depends_on.append(self.mocked_backend_container)

        postgres_image = self.postgres_container.image.name
        image_parts = postgres_image.split(":")
        docker_image_name = image_parts[0] if len(image_parts) > 0 else "unknown"
        docker_image_tag = image_parts[1] if len(image_parts) > 1 else "unknown"

        self.collector_container.environment["DOCKER_IMAGE_NAME"] = docker_image_name
        self.collector_container.environment["DOCKER_IMAGE_TAG"] = docker_image_tag

        interfaces.mocked_backend.configure(self.host_log_folder, replay=self.replay)
        self.otel_collector_version = Version(self.collector_container.image.labels["org.opencontainers.image.version"])

        self.components["otel_collector"] = self.otel_collector_version

        self.warmups.append(self._print_otel_collector_version)

        if not self.replay:
            self.warmups.insert(1, self._start_interfaces_watchdog)

    def _start_interfaces_watchdog(self):
        super().start_interfaces_watchdog([interfaces.mocked_backend])

    def _print_otel_collector_version(self):
        logger.stdout(f"Otel collector: {self.otel_collector_version}")

    def post_setup(self, session: pytest.Session):  # noqa: ARG002
        # if no test are run, skip interface timeouts
        # is_empty_test_run = session.config.option.skip_empty_scenario and len(session.items) == 0

        try:
            self._wait_and_stop_containers()
        finally:
            self.close_targets()

    def _wait_and_stop_containers(self):
        if self.replay:
            logger.terminal.write_sep("-", "Load all data from logs")
            logger.terminal.flush()

            interfaces.mocked_backend.load_data_from_logs()
        else:
            logger.terminal.write_sep("-", f"Wait for {interfaces.mocked_backend} (20s)")
            logger.terminal.flush()

            interfaces.mocked_backend.wait(20)
            self.collector_container.stop()
            # stopped last: it receives what the collector sends until it stops
            self.mocked_backend_container.stop()
            # the watchdog polls files about once per second: the last ones may not be ingested yet. Nothing else
            # can arrive now, so ingest them all instead of waiting an arbitrary time
            interfaces.mocked_backend.ingest_all_files()

        interfaces.mocked_backend.check_deserialization_errors()

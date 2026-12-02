"""HTTPS routing for standalone rules helpers without SDK transport overrides."""

from collections.abc import Generator
from contextlib import contextmanager
import io
import ipaddress
from pathlib import Path
import shlex
import tarfile
from typing import TYPE_CHECKING

from utils import scenarios
from utils._context.containers import MockedBackendContainer
from utils._context.docker import get_docker_client
from utils.docker_fixtures import ParametricTestClientApi, TestAgentAPI
from utils.mocked_backend._backend_ffe import MockedBackendFFERequest

if TYPE_CHECKING:
    from utils.mocked_backend._client import MockedBackendClient

RULES_HOSTS = ("ufc-client.ff-cdn.datad0g.com", "ufc-server.ff-cdn.datad0g.com")
RULES_CA_PATH = "/etc/system-tests-ffe-ca.pem"


class HTTPSRulesBackend:
    def __init__(self, container: MockedBackendContainer, network: str) -> None:
        self.container = container
        self.network = network
        self.client: MockedBackendClient = container.client

    def ffe_get_requests(self) -> list[MockedBackendFFERequest]:
        return self.client.ffe_get_requests()

    def route(self, library: ParametricTestClientApi) -> None:
        """Configure trust and DNS only in this disposable test-library container."""
        ca = Path(self.container.tls_ca_file).read_bytes()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            info = tarfile.TarInfo(Path(RULES_CA_PATH).name)
            info.size = len(ca)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(ca))
        assert library.container.put_archive("/etc", archive.getvalue())
        address = str(
            ipaddress.ip_address(
                self.container.runtime_container.attrs["NetworkSettings"]["Networks"][self.network]["IPAddress"]
            )
        )
        hosts = shlex.quote(f"{address} {' '.join(RULES_HOSTS)}")
        result = library.container.exec_run(["sh", "-c", f"printf '%s\\n' {hosts} >> /etc/hosts"], user="0")
        assert result.exit_code == 0, result.output.decode()


@contextmanager
def https_rules_backend(agent: TestAgentAPI, test_id: str) -> Generator[HTTPSRulesBackend, None, None]:
    container = MockedBackendContainer(tls=True)
    container.name = f"ffe-rules-{test_id}"
    # Per-library /etc/hosts entries avoid competing aliases across xdist workers.
    container.network_aliases = []
    container.volumes["./tests/parametric/test_ffe/rules-wire.json"] = {
        "bind": "/app/tests/parametric/test_ffe/rules-wire.json",
        "mode": "ro",
    }
    container.configure(host_log_folder=scenarios.parametric.host_log_folder, replay=False)
    try:
        container.start(get_docker_client().networks.get(agent.network))
        assert container.healthy, "HTTPS rules backend did not become healthy"
        yield HTTPSRulesBackend(container, agent.network)
    finally:
        container.remove()

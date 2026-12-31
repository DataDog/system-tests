import contextlib
import io
from collections.abc import Generator, Mapping
from pathlib import Path
import secrets
import sys
import tarfile
from typing import TextIO
from urllib.parse import urlparse
import uuid

from docker.errors import NotFound
from docker.models.containers import Container
import pytest

from utils._logger import logger
from utils._context.docker import get_docker_client
from utils.mocked_backend._utils import HOST_DOCKER_INTERNAL


HOST_GATEWAY_EXTRA_HOSTS = {HOST_DOCKER_INTERNAL: "host-gateway"}

INVOCATION_LABEL = "system-tests.invocation-id"

_TEST_ID_BYTES = 8


def new_test_id() -> str:
    return secrets.token_hex(_TEST_ID_BYTES)


def get_host_port(worker_id: str, base_port: int) -> int:
    """Deterministic port allocation for each worker"""

    if worker_id == "master":  # xdist disabled
        return base_port

    if worker_id.startswith("gw"):
        return base_port + int(worker_id[2:])

    raise ValueError(f"Unexpected worker_id: {worker_id}")


def compute_volumes(volumes: dict[str, str]) -> dict[str, dict]:
    """Convert volumes to the format expected by the docker-py API"""
    fixed_volumes: dict[str, dict] = {}
    for key, value in volumes.items():
        # when host path starts with ./, resolve it from cwd()
        fixed_key = str(Path.cwd().joinpath(key)) if key.startswith("./") else key

        if isinstance(value, dict):
            fixed_volumes[fixed_key] = value
        elif isinstance(value, str):
            fixed_volumes[fixed_key] = {"bind": value, "mode": "rw"}
        else:
            raise TypeError(f"Unexpected type for volume {key}: {type(value)}")

    return fixed_volumes


def extra_hosts_for_environment(env: Mapping[str, str | None]) -> dict[str, str] | None:
    for value in env.values():
        if urlparse(str(value)).hostname == HOST_DOCKER_INTERNAL:
            return dict(HOST_GATEWAY_EXTRA_HOSTS)
    return None


@contextlib.contextmanager
def docker_run(
    image: str,
    name: str,
    env: dict[str, str],
    volumes: dict[str, str],
    network: str,
    ports: dict[str, int],
    log_file: TextIO,
    command: list[str] | None = None,
    extra_hosts: dict[str, str] | None = None,
    stop_timeout: int = 1,
    folders_to_collect: dict[str, Path] | None = None,
) -> Generator[Container, None, None]:
    """Run a docker container in detached mode and stop it on teardown.

    ``stop_timeout`` is the SIGTERM grace period (seconds) before SIGKILL. The default of 1s
    keeps cheap shutdown for fixtures that hold no state (e.g. the test agent). Containers that
    run user code with background threads holding host ports (e.g. parametric library clients
    with gRPC/OTLP exporters) should pass a larger value so those threads can drain cleanly;
    SIGKILLing mid-shutdown can leave host ports in TIME_WAIT and cause rare startup flakes for
    the next test on the same xdist worker.

    ``folders_to_collect`` maps folders of the container to host folders. They are copied once the
    container is stopped, before it is removed, so files the container wrote (e.g. tracer log files)
    can be inspected after the test. Folders missing in the container are ignored.
    """
    logger.info(f"Run container {name} from image {image} with ports {ports}")

    invocation_id = uuid.uuid4().hex

    try:
        container: Container = get_docker_client().containers.run(
            image,
            name=name,
            environment=env,
            volumes=compute_volumes(volumes),
            network=network,
            ports=ports,
            command=command,
            extra_hosts=extra_hosts,
            labels={INVOCATION_LABEL: invocation_id},
            detach=True,
        )
        logger.debug(f"Container {name} successfully started")
    except Exception as e:
        cleanup_errors = []
        try:
            created_containers = get_docker_client().containers.list(
                filters={"label": f"{INVOCATION_LABEL}={invocation_id}"}, all=True
            )
        except Exception as cleanup_error:
            cleanup_errors.append(cleanup_error)
        else:
            for created in created_containers:
                try:
                    created.remove(force=True)
                except NotFound:
                    pass
                except Exception as cleanup_error:
                    cleanup_errors.append(cleanup_error)

        cleanup_details = ""
        if cleanup_errors:
            cleanup_details = "; cleanup also failed: " + "; ".join(str(error) for error in cleanup_errors)
        pytest.fail(f"Failed to run container {name}: {e}{cleanup_details}")

    try:
        yield container
    finally:
        logger.info(f"Stopping {name}")
        try:
            container.stop(timeout=stop_timeout)
            log_file.write(container.logs().decode("utf-8"))
            log_file.flush()
            for container_folder, host_folder in (folders_to_collect or {}).items():
                _collect_folder(container, container_folder, host_folder)
        finally:
            active_error = sys.exception()
            try:
                container.remove(force=True)
            except NotFound:
                pass
            except Exception as remove_error:
                if active_error is None:
                    raise
                active_error.add_note(f"Container removal also failed: {remove_error}")


def _collect_folder(container: Container, container_folder: str, host_folder: Path) -> None:
    """Copy a folder of a (possibly stopped) container on the host. Best effort: never fails the test"""
    try:
        stream, _ = container.get_archive(container_folder)
        archive = io.BytesIO(b"".join(stream))
        host_folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(host_folder, filter="data")
    except NotFound:
        pass
    except Exception as e:
        logger.warning(f"Failed to collect {container_folder} from {container.name}: {e}")

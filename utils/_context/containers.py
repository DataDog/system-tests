from abc import ABC
from functools import cache
import os
import platform
import re
import stat
import sys
import json
from typing import cast, Literal
from http import HTTPStatus
from pathlib import Path
import time
from threading import RLock, Thread

import docker
from docker.errors import APIError
from docker.models.containers import Container, ExecResult
from docker.models.networks import Network
import pytest
import requests

from utils._context.component_version import ComponentVersion, Version
from utils._context.docker import get_docker_client, log_host_diagnostics
from utils._context._image_mirror import mirror_image
from utils._context.constants import ContainerPorts
from utils.base_images.base_image import base_image_aliases
from utils._context.weblog_metadata import WeblogMetaData
from utils.docker_fixtures._core import extra_hosts_for_environment
from utils.proxy.config import DEFAULT_APM_RECEIVER_SOCKET, DEFAULT_DOGSTATSD_RECEIVER_SOCKET
from utils.proxy.tuf import get_tuf_root_json
from utils.mocked_backend import MOCKED_BACKEND_DOMAIN, MockedBackendClient, MockedBackendServer
from utils.mocked_backend.ffe import EVALUATION_SUITES_RELATIVE_PATH, UFC_FIXTURE_RELATIVE_PATH
from utils.proxy.ports import ProxyPorts
from utils.proxy.mocked_response import (
    RemoveMetaStructsSupport,
    MockedTracerResponse,
    MockedBackendResponse,
    SetSpanEventFlags,
    SetClientDropP0s,
    SetObfuscationVersion,
    AddRemoteConfigEndpoint,
    StaticJsonMockedTracerResponse,
)
from utils._logger import logger
from utils._weblog import weblog
from utils import interfaces
from utils.k8s_lib_injection.k8s_weblog import K8sWeblog
from utils.interfaces._library.core import LibraryInterfaceValidator
from utils.interfaces import StdoutLogsInterface, LibraryStdoutInterface


_DEFAULT_NETWORK_NAME = "system-tests_default"
_NETWORK_NAME = "bridge" if "GITLAB_CI" in os.environ else _DEFAULT_NETWORK_NAME
# Host folder shared by the agent and the weblog for their Unix sockets, one per log folder. It's kept out of
# the log folder: CI jobs upload `logs*/` as artifacts, and artifact uploaders can't read socket files.
_AGENT_SOCKET_HOST_DIR = ".sockets"
_APM_SOCKET_CONTAINER_DIR = "/var/run/datadog"


def create_network() -> Network:
    for network in get_docker_client().networks.list(names=[_NETWORK_NAME]):
        logger.debug(f"Network {_NETWORK_NAME} still exists")
        return network

    logger.debug(f"Create network {_NETWORK_NAME}")
    return get_docker_client().networks.create(_NETWORK_NAME, check_duplicate=True)


_VOLUME_INJECTOR_NAME = "volume-inject"

# Creating and starting a container usually takes a few seconds. Above that, log the host state.
_SLOW_CONTAINER_START_SECONDS = 20
# How long to try to replace a leftover container that holds the name of a container to start
_CONFLICT_RECOVERY_SECONDS = 60
_CONFLICT_RETRY_DELAY = 2


def create_inject_volume():
    logger.debug(f"Create volume {_VOLUME_INJECTOR_NAME}")
    get_docker_client().volumes.create(_VOLUME_INJECTOR_NAME)


@cache
def _load_image_archive(archive: Path) -> str:
    """Load a `docker save` archive, and return the name of the image it contains"""

    # never logger.stdout() here: containers are also built by utils/scripts/get-image-list.py, whose stdout is a
    # compose document
    logger.info(f"Loading image from {archive}")
    # the tags of the archive, as reported by docker: unlike images.load(), it doesn't include the other tags the
    # loaded image may already have locally
    tags = []
    with archive.open("rb") as f:
        for chunk in get_docker_client().api.load_image(f):
            if "error" in chunk:
                pytest.exit(f"Failed to load {archive}: {chunk['error']}", 1)
            if chunk.get("stream", "").startswith("Loaded image: "):
                tags.append(chunk["stream"].removeprefix("Loaded image: ").strip())

    if len(tags) != 1:
        pytest.exit(f"{archive} must contain one tagged image, it contains {tags}", 1)

    return tags[0]


class TestedContainer:
    _container: Container = None
    _starting_lock: RLock
    host_log_folder: str

    # https://docker-py.readthedocs.io/en/stable/containers.html
    def __init__(
        self,
        name: str = "",
        image_name: str = "",
        *,
        allow_old_container: bool = False,
        binary_file_name: str | None = None,
        cap_add: list[str] | None = None,
        command: str | list[str] | None = None,
        environment: dict[str, str | None] | None = None,
        extra_hosts: dict[str, str] | None = None,
        healthcheck: dict | None = None,
        local_image_only: bool = False,
        ports: dict | None = None,
        security_opt: list[str] | None = None,
        stdout_interface: StdoutLogsInterface | None = None,
        user: str | None = None,
        volumes: dict | None = None,
        working_dir: str | None = None,
        pid_mode: str | None = None,
        cgroupns: str | None = None,
        mounts: list[docker.types.Mount] | None = None,
        network_aliases: list[str] | None = None,
    ) -> None:
        assert name
        assert image_name

        self.name = name
        self.host_project_dir = os.environ.get("SYSTEM_TESTS_HOST_PROJECT_DIR", str(Path.cwd()))
        self.allow_old_container = allow_old_container

        self.image = ImageInfo(
            self._get_image_name(binary_file_name, default_name=image_name), local_image_only=local_image_only
        )
        self.healthcheck = healthcheck

        # healthy values:
        # None: container did not tried to start yet, or hasn't be started for another reason
        # False: container is not healthy
        # True: container is healthy
        self.healthy: bool | None = None

        self.environment = environment or {}
        self.extra_hosts = extra_hosts
        self.volumes = volumes or {}
        self.ports = ports or {}
        self.depends_on: list[TestedContainer] = []
        self._starting_thread: Thread | None = None
        self.stdout_interface = stdout_interface
        self.working_dir = working_dir
        self.command = command
        self.user = user
        self.cap_add = cap_add
        self.security_opt = security_opt
        self.ulimits: list | None = None
        self.privileged = False
        self.pid_mode = pid_mode
        self.cgroupns = cgroupns
        # Unlike volumes, a bind mount listed here fails container creation when its source is
        # missing, instead of being created as an empty directory by the docker daemon.
        self.mounts = mounts
        # other names other containers of the network can reach it with
        self.network_aliases = network_aliases or []

    def _get_image_name(self, binary_file_name: str | None, default_name: str) -> str:
        # if the container provide binary_file_name, the image to use for this container is, by order of precedence:
        # * the image in binaries/{binary_file_name}.tar, a `docker save` archive, loaded instead of pulled
        # * the image named in binaries/{binary_file_name}
        # * default_name
        if binary_file_name is None:
            return default_name

        archive = Path(f"binaries/{binary_file_name}.tar")
        if archive.is_file():
            return _load_image_archive(archive)

        try:
            with open(f"binaries/{binary_file_name}", encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return default_name

    def enable_ptrace(self) -> None:
        """Allow processes in this container to be traced from outside, e.g. by py-spy"""

        self.cap_add = self.cap_add if self.cap_add is not None else []

        if "SYS_PTRACE" not in self.cap_add:
            self.cap_add.append("SYS_PTRACE")

    def enable_core_dumps(self) -> None:
        """Modify container options to enable the possibility of core dumps"""

        self.cap_add = self.cap_add if self.cap_add is not None else []

        if "SYS_PTRACE" not in self.cap_add:
            self.cap_add.append("SYS_PTRACE")
        if "SYS_ADMIN" not in self.cap_add:
            self.cap_add.append("SYS_ADMIN")

        self.privileged = True
        self.ulimits = [docker.types.Ulimit(name="core", soft=-1, hard=-1)]

    def get_image_list(self, library: str, weblog: str) -> list[str]:  # noqa: ARG002
        """Returns the image list that will be loaded to be able to run/build the container"""
        return [self.image.name]

    def configure(self, *, host_log_folder: str, replay: bool):
        self.host_log_folder = host_log_folder
        if not replay:
            self.stop_previous_container()
            self._starting_lock = RLock()

            Path(self.log_folder_path).mkdir(mode=0o777, exist_ok=True, parents=True)
            Path(f"{self.log_folder_path}/logs").mkdir(mode=0o777, exist_ok=True, parents=True)

            self.image.load()
            self.image.save_image_info(self.log_folder_path)
        else:
            self.image.load_from_logs(self.log_folder_path)

        if self.stdout_interface:
            self.stdout_interface.configure(host_log_folder, replay=replay)

        logger.info(f"Using {self.image.name} for container {self.name}")

    @property
    def container_name(self):
        return f"system-tests-{self.name}"

    @property
    def log_folder_path(self):
        return f"{self.host_project_dir}/{self.host_log_folder}/docker/{self.name}"

    def _mount_agent_socket_dir(self) -> None:
        socket_dir = Path(self.host_project_dir) / _AGENT_SOCKET_HOST_DIR / self.host_log_folder
        socket_dir.mkdir(mode=0o777, exist_ok=True, parents=True)
        # Unlike the log folder, this one isn't reset at each run: drop the sockets a previous run left behind
        for path in socket_dir.iterdir():
            if path.is_socket():
                path.unlink()
        self.volumes[f"./{_AGENT_SOCKET_HOST_DIR}/{self.host_log_folder}"] = {
            "bind": _APM_SOCKET_CONTAINER_DIR,
            "mode": "rw",
        }

    def get_existing_container(self) -> Container:
        for container in get_docker_client().containers.list(all=True, filters={"name": self.container_name}):
            if container.name == self.container_name:
                logger.debug(f"Container {self.container_name} found")
                return container

        return None

    def stop_previous_container(self):
        if self.allow_old_container:
            return

        if old_container := self.get_existing_container():
            logger.debug(f"Kill old container {self.container_name}")
            old_container.remove(force=True)

    def start(self, network: Network) -> Container:
        """Start the actual underlying Docker container directly"""

        if self._container:
            # container is already started, some scenarios actively starts some containers
            # before calling async_start()
            return

        if old_container := self.get_existing_container():
            if self.allow_old_container:
                self._container = old_container
                logger.debug(f"Use old container {self.container_name}")

                old_container.restart()

                return

            raise ValueError("Old container still exists")

        self._fix_host_pwd_in_volumes()

        logger.info(f"Start container {self.container_name}")

        started_at = time.monotonic()
        try:
            try:
                self._container = self._run_container(network)
            except APIError as e:
                # APIError is a RequestException: it must be handled first
                if e.status_code != HTTPStatus.CONFLICT:
                    raise
                self._container = self._replace_conflicting_container(network, e)
        except requests.exceptions.RequestException as e:
            if not isinstance(e, APIError):
                # e.g. ReadTimeout: the daemon did not answer in time (it may still create the container)
                log_host_diagnostics(f"{self.container_name} failed after {time.monotonic() - started_at:.0f}s")
            raise

        if (duration := time.monotonic() - started_at) > _SLOW_CONTAINER_START_SECONDS:
            log_host_diagnostics(f"{self.container_name} took {duration:.0f}s to start")

        self.healthy = self.wait_for_health()
        if self.healthy:
            self.warmup()

        self._container.reload()
        # with open(f"{self.log_folder_path}/container.json", "w", encoding="utf-8") as f:
        #     json.dump(self._container.attrs, f, indent=2)

    def _replace_conflicting_container(self, network: Network, error: APIError) -> Container:
        """The name is taken by a container that the previous checks didn't see: a create request that timed out
        client-side in a previous scenario, completed by the daemon after that scenario's cleanup. Remove it, and retry.
        """
        logger.warning(f"{self.container_name} already exists ({error.explanation}), removing it")
        # No attempt starts after the deadline. Each docker call is bounded by the docker client timeout.
        deadline = time.monotonic() + _CONFLICT_RECOVERY_SECONDS
        while True:
            try:
                get_docker_client().api.remove_container(self.container_name, force=True)
            except APIError as e:
                # 404: the daemon is still creating it. 409: its removal is already in progress.
                if e.status_code not in (HTTPStatus.NOT_FOUND, HTTPStatus.CONFLICT):
                    raise
                logger.info(f"Can't remove {self.container_name} yet ({e.explanation})")

            try:
                return self._run_container(network)
            except APIError as e:
                if e.status_code != HTTPStatus.CONFLICT or time.monotonic() + _CONFLICT_RETRY_DELAY > deadline:
                    raise

            time.sleep(_CONFLICT_RETRY_DELAY)

    def _run_container(self, network: Network) -> Container:
        return get_docker_client().containers.run(
            image=self.image.name,
            name=self.container_name,
            hostname=self.name,
            environment=self.environment,
            extra_hosts=self.extra_hosts,
            # auto_remove=True,
            detach=True,
            network=network.name,
            networking_config=(
                {network.name: get_docker_client().api.create_endpoint_config(aliases=self.network_aliases)}
                if self.network_aliases
                else None
            ),
            volumes=self.volumes,
            ports=self.ports,
            working_dir=self.working_dir,
            command=self.command,
            user=self.user,
            cap_add=self.cap_add,
            security_opt=self.security_opt,
            privileged=self.privileged,
            ulimits=self.ulimits,
            pid_mode=self.pid_mode,
            cgroupns=self.cgroupns,
            mounts=self.mounts,
        )

    def async_start(self, network: Network) -> Thread:
        """Start the container and its dependencies in a thread with circular dependency detection"""
        self.check_circular_dependencies([])

        return self.async_start_recursive(network)

    def network_ipv6(self, network: Network) -> str:
        self._container.reload()
        return self._container.attrs["NetworkSettings"]["Networks"][network.name]["GlobalIPv6Address"]

    def network_ip(self, network: Network) -> str:
        self._container.reload()
        return self._container.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]

    def check_circular_dependencies(self, seen: list):
        """Check if the container has a circular dependency"""
        if self in seen:
            dependencies = " -> ".join([s.name for s in seen] + [self.name])
            raise RuntimeError(f"Circular dependency detected between containers: {dependencies}")

        seen.append(self)

        for dependency in self.depends_on:
            dependency.check_circular_dependencies(list(seen))

    def async_start_recursive(self, network: Network):
        """Recursive version of async_start for circular dependency detection"""
        with self._starting_lock:
            if self._starting_thread is None:
                self._starting_thread = Thread(
                    target=self._start_with_dependencies, name=f"start_{self.name}", kwargs={"network": network}
                )
                self._starting_thread.start()

        return self._starting_thread

    def _start_with_dependencies(self, network: Network):
        """Start all dependencies of a container and then start the container"""
        threads = [dependency.async_start_recursive(network) for dependency in self.depends_on]

        for thread in threads:
            thread.join()

        for dependency in self.depends_on:
            if not dependency.healthy:
                return

        # this function is executed in a thread
        # the main thread will take care of the exception
        try:
            self.start(network)
        except Exception as e:
            logger.exception(f"Error while starting {self.name}: {e}")
            self.healthy = False

    def warmup(self):
        """If some stuff must be done after healthcheck"""

    def post_start(self):
        """If some stuff must be done after the container is started"""

    @property
    def healthcheck_log_file(self):
        return f"{self.log_folder_path}/healthcheck.log"

    def wait_for_health(self) -> bool:
        if self.healthcheck:
            exit_code, output = self.execute_command(**self.healthcheck)

            with open(self.healthcheck_log_file, "w", encoding="utf-8") as f:
                f.write(output)

            if exit_code != 0:
                logger.stdout(f"Healthcheck failed for {self.name}:\n{output}")
                return False

            logger.info(f"Healthcheck successful for {self.name}")

        return True

    def exec_run(self, cmd: str, *, demux: bool = False) -> ExecResult:
        return self._container.exec_run(cmd, demux=demux)

    def get_archive(self, path: str):
        """Return a tar archive of a path inside the container (wraps Docker SDK get_archive)."""
        return self._container.get_archive(path)

    def execute_command(
        self, test: str, retries: int = 10, interval: float = 1_000_000_000, start_period: float = 0
    ) -> tuple[int, str]:
        """Execute a command inside a container. Useful for healthcheck and warmups.
        test is a command to be executed, interval, timeout and start_period are in us (microseconds)
        This function does not raise any exception, it returns a tuple with the exit code and the output
        The exit code is 0 (success) or any other integer (failure)

        Note that timeout is not supported by the docker SDK
        """

        cmd = test

        if not isinstance(cmd, str):
            assert cmd[0] == "CMD-SHELL", "Only CMD-SHELL is supported"
            cmd = cmd[1]

        interval = interval / 1_000_000_000
        start_period = start_period / 1_000_000_000

        if start_period:
            time.sleep(start_period)

        logger.info(f"Executing command {cmd} for {self.name}")

        result = None

        for i in range(retries + 1):
            try:
                result = self._container.exec_run(cmd)

                logger.debug(f"Try #{i} for {self.name}: {result}")

                if result.exit_code == 0:
                    break

            except APIError as e:
                logger.exception(f"Try #{i} failed")
                return 1, f"Command {cmd} failed for {self._container.name}: {e.explanation}"

            except Exception as e:
                logger.debug(f"Try #{i}: {e}")

            self._container.reload()
            if self._container.status != "running":
                return 1, f"Container {self._container.name} is not running"

            time.sleep(interval)

        if not result:
            return 1, f"Command {cmd} can't be executed for {self._container.name}"

        return result.exit_code, result.output.decode("utf-8")

    def _fix_host_pwd_in_volumes(self):
        # on docker compose, volume host path can starts with a "."
        # it means the current path on host machine. It's not supported in bare docker
        # replicate this behavior here
        host_pwd = self.host_project_dir

        result = {}
        for host_path, container_path in self.volumes.items():
            if host_path.startswith("./"):
                corrected_host_path = f"{host_pwd}{host_path[1:]}"
                result[corrected_host_path] = container_path
            else:
                result[host_path] = container_path

        self.volumes = result

    @property
    def runtime_container(self) -> Container:
        """Return the live Docker object backing this configured container."""
        if self._container is None:
            raise RuntimeError(f"Container {self.name} has not been started")
        return self._container

    def stop(self, *, timeout: int | None = None) -> None:
        self._starting_thread = None

        logger.debug(f"Stopping container {self.name}")

        if self._container:
            self._container.reload()
            if self._container.status != "running":
                self.healthy = False
                pytest.exit(f"Container {self.name} is not running ({self._container.status}), please check logs", 1)

            try:
                if timeout is None:
                    self._container.stop()
                else:
                    self._container.stop(timeout=timeout)
            except requests.exceptions.Timeout as e:
                pytest.exit(
                    f"Container {self.name} failed to stop: the docker client timed out waiting for a response "
                    f"from the daemon. This may mean the container's process did not exit within the stop grace "
                    f"period, or that the docker daemon/host is overloaded and unresponsive. ({e})",
                    1,
                )

            if not self.healthy:
                pytest.exit(f"Container {self.name} is not healthy, please check logs", 1)

    def collect_logs(self):
        TAIL_LIMIT = 50  # noqa: N806
        SEP = "=" * 30  # noqa: N806

        data = (
            ("stdout", self._container.logs(stdout=True, stderr=False)),
            ("stderr", self._container.logs(stdout=False, stderr=True)),
        )
        for output_name, raw_output in data:
            filename = f"{self.log_folder_path}/{output_name}.log"
            with open(filename, "wb") as f:
                f.write(raw_output)

            if not self.healthy:
                decoded_output = raw_output.decode("utf-8")

                logger.stdout(f"\n{SEP} {self.name} {output_name.upper()} last {TAIL_LIMIT} lines {SEP}")
                logger.stdout(f"-> See {filename} for full logs")
                logger.stdout("")
                # print last <tail> lines in stdout
                logger.stdout("\n".join(decoded_output.splitlines()[-TAIL_LIMIT:]))
                logger.stdout("")

    def remove(self):
        logger.debug(f"Removing container {self.name}")

        if self._container:
            try:
                # collect logs before removing
                self.collect_logs()
                self._container.remove(force=True)
            except APIError as e:
                # Sometimes, the container does not exists.
                # We can safely ignore this, because if it's another issue
                # it will be killed at startup
                logger.info(f"Fail to remove container {self.name} ({e})")

        if self.stdout_interface is not None:
            self.stdout_interface.load_data()

    def is_removed(self) -> bool:
        """Check that the container has been removed."""
        return self.get_existing_container() is None

    def _set_aws_auth_environment(self):
        # Set default AWS values
        if "AWS_REGION" not in self.environment:
            self.environment["AWS_REGION"] = "us-east-1"
            self.environment["AWS_DEFAULT_REGION"] = "us-east-1"

        if "AWS_SECRET_ACCESS_KEY" not in self.environment:
            self.environment["AWS_SECRET_ACCESS_KEY"] = "not-secret"  # noqa: S105

        if "AWS_ACCESS_KEY_ID" not in self.environment:
            self.environment["AWS_ACCESS_KEY_ID"] = "not-secret"


class SqlDbTestedContainer(TestedContainer):
    def __init__(
        self,
        name: str,
        *,
        image_name: str,
        db_user: str,
        environment: dict[str, str | None] | None = None,
        allow_old_container: bool = False,
        healthcheck: dict | None = None,
        stdout_interface: StdoutLogsInterface | None = None,
        command: str | None = None,
        ports: dict | None = None,
        user: str | None = None,
        volumes: dict | None = None,
        cap_add: list[str] | None = None,
        db_password: str | None = None,
        db_instance: str | None = None,
        db_host: str | None = None,
        dd_integration_service: str | None = None,
    ) -> None:
        super().__init__(
            image_name=image_name,
            name=name,
            environment=environment,
            stdout_interface=stdout_interface,
            healthcheck=healthcheck,
            allow_old_container=allow_old_container,
            ports=ports,
            command=command,
            user=user,
            volumes=volumes,
            cap_add=cap_add,
        )
        self.dd_integration_service = dd_integration_service
        self.db_user = db_user
        self.db_password = db_password
        self.db_host = db_host
        self.db_instance = db_instance


class ImageInfo:
    """data on docker image. data comes from `docker inspect`"""

    def __init__(self, image_name: str, *, local_image_only: bool):
        # local_image_only: boolean
        # True if the image is only available locally and can't be loaded from any hub

        self.env: dict[str, str] | None = None
        self.labels: dict[str, str] = {}
        # When the image mirror is enabled (USE_IMAGE_MIRROR), pull from the
        # mirror; keep the original ref for diagnostics if the mirror pull fails.
        self.original_name = image_name
        self.name = mirror_image(image_name)
        self.local_image_only = local_image_only

    def _pull_with_retries(self, max_retries: int = 4, delay: int = 4):
        """Pull a docker image with retries on transient errors (500s, timeouts, etc.)."""
        for attempt in range(max_retries):
            try:
                kwargs: dict[str, str] = {}
                if sys.platform == "darwin" and platform.machine() == "arm64":
                    kwargs["platform"] = "linux/amd64"
                return get_docker_client().images.pull(self.name, **kwargs)
            except (docker.errors.APIError, requests.exceptions.ConnectionError) as e:
                if attempt < max_retries - 1:
                    logger.stdout(f"Failed to pull {self.name} (attempt {attempt + 1}/{max_retries}): {e}")
                    time.sleep(delay)
                    delay *= 2
                else:
                    raise

        return None  # unreachable, but satisfies linter

    def load(self):
        try:
            self._image = get_docker_client().images.get(self.name)
        except docker.errors.ImageNotFound:
            if self.local_image_only:
                pytest.exit(f"Image {self.name} not found locally, please build it", 1)

            logger.stdout(f"Pulling {self.name}")
            try:
                self._image = self._pull_with_retries()
            except (docker.errors.APIError, requests.exceptions.ConnectionError):
                if self.name != self.original_name:
                    # The mirror rewrote this ref but the mirror copy could not be
                    # pulled. Don't silently fall back to the original registry:
                    # that would mask an incomplete mirror and could pull a
                    # different digest than the one that was mirrored.
                    logger.stdout(
                        f"Could not pull mirrored image {self.name} (mirror of {self.original_name}). "
                        "The mirror may be incomplete — regenerate it with "
                        "utils/scripts/update_mirror_images.py and check the mirror_images CI job."
                    )
                raise

        self._init_from_attrs(self._image.attrs)

    def load_from_logs(self, dir_path: str):
        with open(f"{dir_path}/image.json", encoding="utf-8") as f:
            attrs = json.load(f)

        self._init_from_attrs(attrs)

    def _init_from_attrs(self, attrs: dict):
        self.env = {}
        if attrs["Config"].get("Env"):
            for var in attrs["Config"]["Env"]:
                key, value = var.split("=", 1)
                if value:
                    self.env[key] = value

        if "Labels" in attrs["Config"]:
            self.labels = attrs["Config"]["Labels"]

    def save_image_info(self, dir_path: str):
        with open(f"{dir_path}/image.json", encoding="utf-8", mode="w") as f:
            json.dump(self._image.attrs, f, indent=2)


class ProxyContainer(TestedContainer):
    def __init__(
        self,
        *,
        rc_api_enabled: bool,
        rc_backend_enabled: bool = False,
        meta_structs_disabled: bool,
        span_events: bool,
        client_drop_p0s: bool | None = None,
        obfuscation_version: int | None | Literal["MISSING"] = None,
        enable_ipv6: bool,
        use_uds: bool = False,
    ) -> None:
        """Parameters:
        span_events: Whether the agent supports the native serialization of span events
        rc_backend_enabled: Whether the agent gets remote config from the (mocked) backend, instead of the proxy
            mocking the tracer remote config

        """
        self.use_uds = use_uds

        # Adjust healthcheck for IPv6 scenarios
        host_target = "::1" if enable_ipv6 else "localhost"
        socket_family = "socket.AF_INET6" if enable_ipv6 else "socket.AF_INET"
        healthcheck_script = (
            f"import socket; s=socket.socket({socket_family}); s.settimeout(2); "
            f"s.connect(('{host_target}', {ProxyPorts.weblog})); s.close()"
        )
        if use_uds:
            healthcheck_script += (
                f"; import os, stat; "
                f"u=socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); u.settimeout(2); "
                f"u.connect('{DEFAULT_APM_RECEIVER_SOCKET}'); u.close(); "
                f"assert stat.S_ISSOCK(os.stat('{DEFAULT_DOGSTATSD_RECEIVER_SOCKET}').st_mode)"
            )

        super().__init__(
            image_name="datadog/system-tests:proxy-v1",
            name="proxy",
            environment={
                # the OTLP intake port forwards to the mocked backend, like the senders of every scenario
                "DD_SITE": MOCKED_BACKEND_DOMAIN,
                "DD_API_KEY": os.environ.get("DD_API_KEY"),
                "DD_APP_KEY": os.environ.get("DD_APP_KEY"),
                "SYSTEM_TESTS_IPV6": str(enable_ipv6),
                "SYSTEM_TESTS_UDS": str(use_uds),
            },
            working_dir="/app",
            volumes={
                "./utils/proxy": {"bind": "/app/proxy", "mode": "ro"},
            },
            ports={f"{ProxyPorts.proxy_commands}/tcp": ("127.0.0.1", ProxyPorts.proxy_commands)},
            command="python -m proxy.core",
            healthcheck={
                "test": f'python -c "{healthcheck_script}"',
                "retries": 30,
            },
        )

        self.internal_mocked_tracer_responses: list[MockedTracerResponse] = [SetSpanEventFlags(span_events=span_events)]

        if meta_structs_disabled:
            self.internal_mocked_tracer_responses.append(RemoveMetaStructsSupport())

        if client_drop_p0s is not None:
            self.internal_mocked_tracer_responses.append(SetClientDropP0s(client_drop_p0s=client_drop_p0s))

        if obfuscation_version is not None:
            self.internal_mocked_tracer_responses.append(SetObfuscationVersion(obfuscation_version=obfuscation_version))

        if rc_api_enabled:
            # add the remote config endpoint on available agent endpoints
            self.internal_mocked_tracer_responses.append(AddRemoteConfigEndpoint())
            # Only add static tracer-facing RC mock if NOT in backend mode
            # In backend mode, tracer requests pass through to agent
            if not rc_backend_enabled:
                self.internal_mocked_tracer_responses.append(
                    StaticJsonMockedTracerResponse(path="/v0.7/config", mocked_json={})
                )

    def configure(self, *, host_log_folder: str, replay: bool):
        super().configure(host_log_folder=host_log_folder, replay=replay)
        if self.use_uds:
            self._mount_agent_socket_dir()

        # Write tracer mocked responses JSON
        tracer_mocks_path = f"{self.log_folder_path}/{MockedTracerResponse.internal_filename}"
        with Path(tracer_mocks_path).open(encoding="utf-8", mode="w") as f:
            json.dump([resp.to_json() for resp in self.internal_mocked_tracer_responses], f, indent=2)

        # in any info printed in stdout, log filename should be the same as the host.
        # In the host, they are accessible in ./logs_<scenario_name>
        # In proxy container, since only the container code is mounted in /app/proxy, and the working dir is /app,
        # we need to mount the log folder in /app/logs_<scenario_name>, and give this name to the proxy.
        # With that, the proxy will save all files as "./logs_<scenario_name>/...", which can be readed directly
        # in the host from the root of system-tests
        self.environment["SYSTEM_TESTS_LOG_FOLDER"] = f"./{host_log_folder}"
        self.volumes[f"./{host_log_folder}/interfaces/"] = {"bind": f"/app/{host_log_folder}/interfaces", "mode": "rw"}

        # mount mocked responses valid for the entire scenario
        self.volumes[tracer_mocks_path] = {"bind": f"/app/logs/{MockedTracerResponse.internal_filename}", "mode": "ro"}

    def remove(self):
        # Proxy writes flows on a background thread (see utils/proxy/_flow_writer.py). Its response hook
        # acknowledges the tracer as soon as a flow is queued, so writes may still be in flight at teardown.
        # TestedContainer.remove() calls docker rm --force which sends SIGKILL and skips the proxy's done
        # hook, losing queued flows. Pre-stop so docker sends SIGTERM first and the done hook flushes.
        if self._container:
            try:
                self._container.stop(timeout=30)
            except APIError as e:
                logger.info(f"Fail to stop container {self.name} before remove ({e})")
        super().remove()


class MockedBackendContainer(TestedContainer):
    """The mocked backend (utils/mocked_backend), standing in for the Datadog backend in its own container.
    What it receives is recorded in the logs folder, and read by interfaces.mocked_backend.
    """

    # With tls, it serves HTTPS instead of HTTP, for MockedBackendServer.tls_hostnames: for senders that only speak
    # HTTPS to the intake hostnames derived from DD_SITE (e.g. an SDK sending exposures directly). Its certificate is
    # signed by the mitmproxy CA: these senders must trust it
    tls_ca_file = "utils/proxy/.mitmproxy/mitmproxy-ca-cert.pem"

    def __init__(self, *, tls: bool = False) -> None:
        self.tls = tls
        self.scheme = "https" if tls else "http"
        self.internal_mocked_responses: list[MockedBackendResponse] = []
        """Responses served for the whole session (like the proxy's internal ones), unless a test sets its own"""
        # the default HTTPS port: senders build the intake URLs from DD_SITE, without port
        self.port = 443 if tls else 4900
        # in the healthcheck, the certificate is checked against localhost
        health_context = f"ssl.create_default_context(cafile='/app/{self.tls_ca_file}')" if tls else "None"
        super().__init__(
            # it has every dependency of utils/mocked_backend
            image_name="datadog/system-tests:proxy-v1",
            # a valid hostname: some HTTP clients reject an underscore
            name="mocked-backend",
            # Docker rejects aliases on the default bridge network. End-to-end scenarios never use it: they create
            # their own network (system-tests-ipv4 or -ipv6, see DockerScenario._create_network). Only
            # create_network() uses bridge, on GitLab (see _NETWORK_NAME), for Docker SSI and the fuzzer, which don't
            # start this container. If one ever does, map these hostnames with extra_hosts on the senders instead
            network_aliases=list(MockedBackendServer.tls_hostnames) if tls else None,
            working_dir="/app",
            volumes={
                # without utils/__init__.py: utils is a namespace package, and the rest of utils is not needed
                "./utils/mocked_backend": {"bind": "/app/utils/mocked_backend", "mode": "ro"},
                "./utils/proxy": {"bind": "/app/utils/proxy", "mode": "ro"},
                # served as the FFE agentless configuration
                f"./{UFC_FIXTURE_RELATIVE_PATH}": {"bind": f"/app/{UFC_FIXTURE_RELATIVE_PATH}", "mode": "ro"},
                # served instead with client.ffe_use_suite, with the tags its flag selection matches against
                f"./{EVALUATION_SUITES_RELATIVE_PATH}": {
                    "bind": f"/app/{EVALUATION_SUITES_RELATIVE_PATH}",
                    "mode": "ro",
                },
            },
            # for the control endpoints, used from the host. Docker picks a free host port
            ports={f"{self.port}/tcp": ("127.0.0.1", None)},
            healthcheck={
                "test": f"python -c \"import ssl, urllib.request; print(urllib.request.urlopen('{self.scheme}://localhost:{self.port}/system-tests/health', timeout=2, context={health_context}).read().decode())\"",  # noqa: E501
                "retries": 30,
            },
        )

    def configure(self, *, host_log_folder: str, replay: bool):
        super().configure(host_log_folder=host_log_folder, replay=replay)

        # Same relative path in the container and on the host, so recorded log filenames are the same
        log_folder = f"{host_log_folder}/interfaces/mocked_backend"
        self.volumes[f"./{log_folder}"] = {"bind": f"/app/{log_folder}", "mode": "rw"}
        self.command = [
            "python",
            "-m",
            "utils.mocked_backend",
            "--port",
            str(self.port),
            "--log-folder",
            log_folder,
        ]
        if self.tls:
            self.command += ["--tls"]

        if self.internal_mocked_responses:
            # not in the recordings folder: interfaces.mocked_backend reads every JSON file there
            mocks_path = f"{self.log_folder_path}/{MockedBackendResponse.internal_filename}"
            with Path(mocks_path).open(encoding="utf-8", mode="w") as f:
                json.dump([mock.to_json() for mock in self.internal_mocked_responses], f, indent=2)
            container_mocks_path = f"/app/{MockedBackendResponse.internal_filename}"
            self.volumes[mocks_path] = {"bind": container_mocks_path, "mode": "ro"}
            self.command += ["--internal-mocked-responses-file", container_mocks_path]

    @property
    def container_url(self) -> str:
        """The URL other containers use to reach the mocked backend"""
        if self.tls:
            # its domain, on the default HTTPS port
            return f"https://{MOCKED_BACKEND_DOMAIN}"
        return f"http://{self.name}:{self.port}"

    @property
    def client(self) -> MockedBackendClient:
        """Client of the control endpoints, from the host"""
        host_port = self.runtime_container.attrs["NetworkSettings"]["Ports"][f"{self.port}/tcp"][0]["HostPort"]
        return MockedBackendClient(
            f"{self.scheme}://127.0.0.1:{host_port}", verify=self.tls_ca_file if self.tls else True
        )


class LambdaProxyContainer(TestedContainer):
    def __init__(
        self,
        *,
        lambda_weblog_host: str,
        lambda_weblog_port: str,
    ) -> None:
        self.host_port = weblog.port
        self.container_port = "7777"

        super().__init__(
            image_name="datadog/system-tests:lambda-proxy-v1",
            name="lambda-proxy",
            environment={
                "RIE_HOST": lambda_weblog_host,
                "RIE_PORT": lambda_weblog_port,
            },
            volumes={"./utils/build/docker/lambda_proxy": {"bind": "/app", "mode": "ro"}},
            ports={
                f"{self.host_port}/tcp": self.container_port,
            },
            healthcheck={
                "test": f"curl --fail --silent --show-error --max-time 2 localhost:{self.container_port}/healthcheck",
                "retries": 60,
            },
        )

    def post_start(self):
        super().post_start()

        logger.stdout(f"Proxied event type: {self.environment.get('LAMBDA_EVENT_TYPE')}")


def _add_environment_extra_hosts(container: TestedContainer) -> None:
    """Map host.docker.internal when the container's environment points to it. Done right before the
    container starts, as scenarios may still update the environment after it is instantiated (e.g. to
    point it to a mocked backend). On Linux docker hosts, host.docker.internal only resolves with it.
    """
    container.extra_hosts = {
        **(container.extra_hosts or {}),
        **(extra_hosts_for_environment(container.environment) or {}),
    } or None


ADP_IMAGE = "datadog/agent-data-plane-dev:v162656583-6c557460"
"""Agent Data Plane (ADP) from DataDog/saluki main at 6c557460357, on the Saluki pipeline 162656583"""

ADP_AGENT_IMAGE = "system-tests/agent-adp:local"
"""The classic agent image with ADP_IMAGE in it, built from utils/build/docker/agent/adp"""


class AgentContainer(TestedContainer):
    apm_receiver_port: int = 8127
    trace_agent_receiver_port: int = 8128
    """With ADP, ADP serves apm_receiver_port, and the trace-agent listens on this port behind it"""
    dogstatsd_port: int = 8125
    agent_version: Version

    def __init__(
        self,
        *,
        dd_api_key: str,
        rc_backend_enabled: bool = False,
        mocked_backend: bool = False,
        environment: dict[str, str | None] | None = None,
        agent_image_variant: Literal["classic", "full"] = "classic",
    ) -> None:
        self.agent_image_variant: Literal["classic", "full"] = agent_image_variant
        """'classic': datadog/agent:latest (core/trace agent with built-in OTLP receiver, binaries/agent-image).
        'full': datadog/agent:latest-full (adds bundled DDOT Collector otel-agent, binaries/agent-image-full).
        """

        environment = environment or {}
        environment.update(
            {
                "DD_ENV": "system-tests",
                "DD_HOSTNAME": "test",
                # with the mocked backend, like a customer setup: every intake hostname, remote config included, is
                # derived from it, and is an alias of the mocked backend container
                "DD_SITE": MOCKED_BACKEND_DOMAIN if mocked_backend else os.environ.get("DD_SITE", "datad0g.com"),
                "DD_APM_RECEIVER_PORT": str(self.apm_receiver_port),
                "DD_DOGSTATSD_PORT": str(self.dogstatsd_port),
                "DD_API_KEY": dd_api_key,
            }
        )

        # Remote config from the backend: the TUF roots validate the responses of the mocked backend
        if rc_backend_enabled:
            tuf_root_json = get_tuf_root_json()
            environment["DD_REMOTE_CONFIGURATION_ENABLED"] = "true"
            environment["DD_REMOTE_CONFIGURATION_REFRESH_INTERVAL"] = "5s"
            environment["DD_REMOTE_CONFIGURATION_CONFIG_ROOT"] = tuf_root_json
            environment["DD_REMOTE_CONFIGURATION_DIRECTOR_ROOT"] = tuf_root_json

        image_name = "datadog/agent:latest"
        binary_file_name = "agent-image"
        healthcheck_test = (
            f"curl --fail --silent --show-error --max-time 2 http://localhost:{self.apm_receiver_port}/info"
        )

        if agent_image_variant == "full":
            image_name = "datadog/agent:latest-full"
            binary_file_name = "agent-image-full"
            # Enable DDOT's otel-agent OTLP endpoint instead of the core Agent OTLP endpoint.
            environment.update(
                {
                    "DD_OTELCOLLECTOR_ENABLED": "true",
                    "DD_OTLP_CONFIG_TRACES_ENABLED": "false",
                    "DD_OTLP_CONFIG_METRICS_ENABLED": "false",
                    "DD_OTLP_CONFIG_LOGS_ENABLED": "false",
                }
            )
            healthcheck_test = (
                "sh -c 'curl --fail --silent --show-error --max-time 2 --output /dev/null "
                '--header "Content-Type: application/json" --data "{}" http://localhost:4318/v1/traces && '
                f"{healthcheck_test}'"
            )
        elif agent_image_variant == "classic":
            # ADP serves the trace intake endpoints and processes the traces itself. It proxies every other endpoint
            # to the trace-agent behind it. Only the trace pipeline of ADP runs.
            environment.update(
                {
                    "DD_DATA_PLANE_ENABLED": "true",
                    "DD_DATA_PLANE_DOGSTATSD_ENABLED": "false",
                    "DD_DATA_PLANE_OTLP_ENABLED": "false",
                    "DD_DATA_PLANE_EXPERIMENTAL_APM_ENABLED": "true",
                    "DD_DATA_PLANE_EXPERIMENTAL_APM_NATIVE_TRACE_INTAKE": "true",
                    "DD_DATA_PLANE_EXPERIMENTAL_APM_PROXY_DESTINATION": f"http://127.0.0.1:{self.trace_agent_receiver_port}",
                    # ADP takes over the receiver that the core agent configures (DD_APM_RECEIVER_*). Only the
                    # trace-agent reads TRACE_AGENT_DD_APM_RECEIVER_*, as DD_APM_RECEIVER_*, and listens behind ADP
                    # (see utils/build/docker/agent/adp/trace-run).
                    "DD_APM_RECEIVER_SOCKET": "/var/run/datadog/adp-apm.socket",
                    "TRACE_AGENT_DD_APM_RECEIVER_PORT": str(self.trace_agent_receiver_port),
                    "TRACE_AGENT_DD_APM_RECEIVER_SOCKET": "/var/run/datadog/apm.socket",
                }
            )
        else:
            raise ValueError(f"Unsupported agent_image_variant: {agent_image_variant!r}")

        super().__init__(
            name="agent",
            image_name=image_name,
            binary_file_name=binary_file_name,
            environment=environment,
            healthcheck={
                "test": healthcheck_test,
                "retries": 60,
            },
            stdout_interface=interfaces.agent_stdout,
            volumes={
                # this certificate comes from utils/proxy/.mitmproxy/mitmproxy-ca-cert.cer
                "./utils/build/docker/agent/ca-certificates.crt": {
                    "bind": "/etc/ssl/certs/ca-certificates.crt",
                    "mode": "ro",
                },
                "./utils/build/docker/agent/datadog.yaml": {"bind": "/etc/datadog-agent/datadog.yaml", "mode": "ro"},
            },
        )

        self.adp_base_image: str | None = None
        """The agent image that ADP_AGENT_IMAGE adds ADP to: the image the classic variant would run without ADP"""
        if agent_image_variant == "classic":
            self.adp_base_image = self.image.name
            self.image = ImageInfo(ADP_AGENT_IMAGE, local_image_only=True)

    def get_image_list(self, library: str, weblog: str) -> list[str]:
        if self.adp_base_image is None:
            return super().get_image_list(library, weblog)

        # the images that ADP_AGENT_IMAGE is built from
        return [self.adp_base_image, mirror_image(ADP_IMAGE)]

    def _build_adp_agent_image(self) -> None:
        assert self.adp_base_image is not None
        # like the base image, ADP comes from the image mirror when it is enabled (USE_IMAGE_MIRROR)
        adp_image = mirror_image(ADP_IMAGE)
        logger.stdout(f"Build {ADP_AGENT_IMAGE} from {self.adp_base_image} and {adp_image}")
        get_docker_client().images.build(
            path="utils/build/docker/agent/adp",
            tag=ADP_AGENT_IMAGE,
            buildargs={"AGENT_IMAGE": self.adp_base_image, "ADP_IMAGE": adp_image},
            rm=True,
        )

    def configure(self, *, host_log_folder: str, replay: bool):
        if self.adp_base_image is not None and not replay:
            self._build_adp_agent_image()

        super().configure(host_log_folder=host_log_folder, replay=replay)

        # read from the image, so that the version is known before the agent starts
        version = self.image.labels.get("org.opencontainers.image.version", "")
        if not version:
            pytest.exit(
                f"The agent image {self.image.name} has no org.opencontainers.image.version label, "
                "so its version can't be known before it starts. Add this label to the image.",
                1,
            )
        self.agent_version = ComponentVersion("agent", version).version

    def post_start(self):
        with open(self.healthcheck_log_file, encoding="utf-8") as f:
            data = json.load(f)

        reported_version = Version(data["version"])
        # dev images labels have more build metadata than /info: compare without it
        # e.g. 7.87.0-devel+git.810.4e18469.pipeline.153953738 vs 7.87.0-devel+git.810.4e18469
        if reported_version.truncate("prerelease") != self.agent_version.truncate("prerelease"):
            pytest.exit(
                f"The agent runs {reported_version}, but its image {self.image.name} is labeled {self.agent_version}",
                1,
            )

        logger.stdout(f"Agent: {self.agent_version}")
        logger.stdout(f"Backend: {self.dd_site}")

    def start(self, network: Network) -> Container:
        _add_environment_extra_hosts(self)
        return super().start(network)

    @property
    def dd_site(self) -> str:
        return str(self.environment["DD_SITE"])


class ServerlessInitContainer(TestedContainer):
    """Run serverless-init as the local trace and Feature Flags relay."""

    apm_receiver_port = 8126

    def __init__(self, *, dd_api_key: str) -> None:
        apm_receiver_port_hex = f"{self.apm_receiver_port:04X}"
        super().__init__(
            name="ffe-serverless-init",
            image_name="datadog/serverless-init:1.10.4",
            environment={
                "DD_API_KEY": dd_api_key,
                "DD_SITE": MOCKED_BACKEND_DOMAIN,
                "DD_SERVICE": "ffe-system-tests-serverless-init",
                "DD_ENV": "system-tests",
                "DD_APM_ENABLED": "true",
                "DD_APM_NON_LOCAL_TRAFFIC": "true",
                # Feature Flags events go to the event platform intake derived from DD_SITE, served by the mocked
                # backend (MockedBackendContainer(tls=True)). Send everything else to the mocked backend too
                "DD_DD_URL": f"https://{MOCKED_BACKEND_DOMAIN}",
                "DD_APM_DD_URL": f"https://{MOCKED_BACKEND_DOMAIN}",
                "DD_SERVERLESS_FLUSH_STRATEGY": "periodically,100",
                "DD_SKIP_SSL_VALIDATION": "true",
            },
            # This image has no HTTP client. Inspect the kernel socket table instead.
            healthcheck={
                "test": (
                    "/bin/sh -c 'for table in /proc/net/tcp /proc/net/tcp6; do "
                    "while read -r _ local_address _ state _; do "
                    f'[ "${{local_address##*:}}" = "{apm_receiver_port_hex}" ] '
                    '&& [ "$state" = "0A" ] && exit 0; '
                    'done < "$table"; done; exit 1'
                    "'"
                ),
                "retries": 60,
            },
        )

    @property
    def serverless_init_version(self) -> Version:
        """Read the serverless-init version from the image metadata."""
        version = self.image.labels.get("org.opencontainers.image.version")
        if not version:
            raise ValueError("The serverless-init image has no OCI version label")
        return Version(version)


class BuddyContainer(TestedContainer):
    def __init__(
        self,
        name: str,
        image_name: str,
        host_port: int,
        trace_agent_port: int,
        environment: dict[str, str | None],
    ) -> None:
        super().__init__(
            name=name,
            image_name=image_name,
            healthcheck={"test": "curl --fail --silent --show-error --max-time 2 localhost:7777", "retries": 60},
            ports={"7777/tcp": host_port},
            environment={
                **environment,
                "DD_SERVICE": name,
                "DD_ENV": "system-tests",
                "DD_VERSION": "1.0.0",
                # "DD_TRACE_DEBUG": "true",
                "DD_AGENT_HOST": "proxy",
                "DD_TRACE_AGENT_PORT": str(trace_agent_port),
                "SYSTEM_TESTS_AWS_URL": "http://localstack-main:4566",
            },
        )

        self._set_aws_auth_environment()

    @property
    def interface(self) -> LibraryInterfaceValidator:
        result = getattr(interfaces, self.name)
        assert result is not None, "Interface is not set"
        return result


def dockerfile_image_list(dockerfile: Path) -> list[str]:
    """Return the images pulled by the FROM lines of a Dockerfile.

    ARG defaults are substituted, unresolved placeholders are kept as-is. system-tests
    base-image aliases are skipped: they are not pulled by the Dockerfile, build.sh supplies
    them as named build contexts (see utils/base_images/base_image.py).
    """
    result: list[str] = []
    args: dict[str, str] = {}

    pattern = re.compile(r"^FROM\s+(?:--\S+\s+)*(?P<image_name>\S+)", re.IGNORECASE)
    arg_pattern = re.compile(r"^ARG\s+(?P<arg_name>[^\s]+)\s*=\s*(?P<arg_value>[^\s]+)")
    dockerfile_text = dockerfile.read_text()
    base_aliases = base_image_aliases(dockerfile_text)
    for line in dockerfile_text.splitlines():
        if match := arg_pattern.match(line):
            args[match.group("arg_name")] = match.group("arg_value")

        if match := pattern.match(line):
            image_name = match.group("image_name")
            if image_name in base_aliases:
                continue

            for name, value in args.items():
                image_name = image_name.replace(f"${name}", value)

            result.append(image_name)

    return result


class WeblogContainer(TestedContainer):
    stdout_interface: LibraryStdoutInterface

    # properties set during configure()
    weblog_variant: str
    _library: ComponentVersion

    def __init__(
        self,
        *,
        environment: dict[str, str | None] | None = None,
        tracer_sampling_rate: float | None = None,
        appsec_enabled: bool = True,
        iast_enabled: bool = True,
        runtime_metrics_enabled: bool = False,
        additional_trace_header_tags: tuple[str, ...] = (),
        use_proxy: bool = True,
        use_uds: bool = False,
        volumes: dict | None = None,
    ) -> None:
        self._use_uds = use_uds
        self.host_port = weblog.port
        self.container_port = 7777

        self.host_grpc_port = weblog.grpc_port
        self.container_grpc_port = 7778

        volumes = {} if volumes is None else volumes

        base_environment: dict[str, str | None] = {
            # Datadog setup
            "DD_SERVICE": "weblog",
            "DD_VERSION": "1.0.0",
            "DD_TAGS": "key1:val1,key2:val2",
            "DD_ENV": "system-tests",
            "DD_TRACE_LOG_DIRECTORY": "/var/log/system-tests",
            # for remote configuration tests
            "DD_RC_TUF_ROOT": get_tuf_root_json(),
        }

        # Basic env set for all scenarios
        base_environment["DD_TELEMETRY_METRICS_ENABLED"] = "true"
        base_environment["DD_TELEMETRY_HEARTBEAT_INTERVAL"] = self.telemetry_heartbeat_interval

        # Python lib has different env var until we enable Telemetry Metrics by default
        base_environment["_DD_TELEMETRY_METRICS_ENABLED"] = "true"
        base_environment["DD_TELEMETRY_METRICS_INTERVAL_SECONDS"] = self.telemetry_heartbeat_interval

        if runtime_metrics_enabled:
            base_environment["DD_RUNTIME_METRICS_ENABLED"] = "true"

        if appsec_enabled:
            base_environment["DD_APPSEC_ENABLED"] = "true"
            base_environment["DD_APPSEC_WAF_TIMEOUT"] = "10000000"  # 10 seconds
            base_environment["DD_APPSEC_TRACE_RATE_LIMIT"] = "10000"

        if iast_enabled:
            base_environment["DD_IAST_ENABLED"] = "true"
            # Python lib has Code Security debug env var
            base_environment["_DD_IAST_DEBUG"] = "true"
            base_environment["DD_IAST_REQUEST_SAMPLING"] = "100"
            base_environment["DD_IAST_MAX_CONCURRENT_REQUESTS"] = "10"
            base_environment["DD_IAST_DEDUPLICATION_ENABLED"] = "false"
            base_environment["DD_IAST_VULNERABILITIES_PER_REQUEST"] = "10"
            base_environment["DD_IAST_MAX_CONTEXT_OPERATIONS"] = "10"

        if tracer_sampling_rate:
            base_environment["DD_TRACE_SAMPLE_RATE"] = str(tracer_sampling_rate)
            base_environment["DD_TRACE_SAMPLING_RULES"] = json.dumps([{"sample_rate": tracer_sampling_rate}])

        if use_uds:
            base_environment["DD_APM_RECEIVER_SOCKET"] = DEFAULT_APM_RECEIVER_SOCKET
            base_environment["DD_DOGSTATSD_SOCKET"] = DEFAULT_DOGSTATSD_RECEIVER_SOCKET
        elif use_proxy:
            # set the tracer to send data to runner (it will forward them to the agent)
            base_environment["DD_AGENT_HOST"] = "proxy"
            base_environment["DD_DOGSTATSD_HOST"] = "proxy"
            base_environment["DD_TRACE_AGENT_PORT"] = self.trace_agent_port
        else:
            base_environment["DD_AGENT_HOST"] = "agent"
            base_environment["DD_TRACE_AGENT_PORT"] = str(AgentContainer.apm_receiver_port)

        # overwrite values with those set in the scenario
        environment = base_environment | (environment or {})

        super().__init__(
            image_name="system_tests/weblog",
            name="weblog",
            environment=environment,
            volumes=volumes,
            # ddprof's perf event open is blocked by default by docker's seccomp profile
            # This is worse than the line above though prevents mmap bugs locally
            security_opt=["seccomp=unconfined"],
            healthcheck={
                "test": f"curl --fail --silent --show-error --max-time 2 localhost:{self.container_port}/healthcheck",
                "retries": 60,
            },
            ports={
                f"{self.host_port}/tcp": self.container_port,
                f"{self.host_grpc_port}/tcp": self.container_grpc_port,
            },
            stdout_interface=interfaces.library_stdout,
            local_image_only=True,
            command="./app.sh",
        )

        self.tracer_sampling_rate = tracer_sampling_rate
        self.additional_trace_header_tags = additional_trace_header_tags

    def start(self, network: Network) -> Container:
        _add_environment_extra_hosts(self)
        return super().start(network)

    @property
    def trace_agent_port(self):
        return ProxyPorts.weblog

    def get_image_list(self, library: str | None, weblog: str | None) -> list[str]:
        """Returns images needed to build the weblog"""

        # If an image is saved as a file in binaries, we don't need any image
        filename = f"binaries/{library}-{weblog}-weblog.tar.zst"
        if Path(filename).is_file():
            return []

        # else, parse the Dockerfile and extract all images reference in a FROM section"""
        result: list[str] = []

        if not library or not weblog:
            return result

        if weblog in ("envoy", "haproxy", "apim"):
            # Those are not based on a dockerfile. TODO : weblog abstraction
            return result

        return dockerfile_image_list(Path(f"utils/build/docker/{library}/{weblog}.Dockerfile"))

    def _mount_sca_cve_file(self, library: str) -> None:
        """When the scenario sets _DD_APPSEC_SCA_CVE_FILE, mount there the synthetic SCA advisories of the library"""
        container_path = self.environment.get("_DD_APPSEC_SCA_CVE_FILE")
        if container_path is None:
            return

        # Lambda tracers read the same advisory format as their regular counterpart
        host_path = Path("utils/build/docker") / library.removesuffix("_lambda") / "sca_advisories.json"
        if not host_path.is_file():
            raise FileNotFoundError(f"_DD_APPSEC_SCA_CVE_FILE is set, but {host_path} does not exist for {library}")

        self.volumes[f"./{host_path}"] = {"bind": container_path, "mode": "ro"}

    def configure(self, *, host_log_folder: str, replay: bool):
        super().configure(host_log_folder=host_log_folder, replay=replay)

        self.volumes[f"./{self.host_log_folder}/docker/weblog/logs/"] = {"bind": "/var/log/system-tests", "mode": "rw"}

        library = self.image.labels["system-tests-library"]
        self._library = ComponentVersion(library, self.image.labels["system-tests-library-version"])
        self.weblog_variant = self.image.labels["system-tests-weblog-variant"]

        if self.uds_mode:
            self._mount_agent_socket_dir()
            self.environment["DD_APM_RECEIVER_SOCKET"] = DEFAULT_APM_RECEIVER_SOCKET
            self.environment["DD_DOGSTATSD_SOCKET"] = DEFAULT_DOGSTATSD_RECEIVER_SOCKET
            for agent_transport_env in (
                "DD_AGENT_HOST",
                "DD_TRACE_AGENT_PORT",
                "DD_TRACE_AGENT_URL",
                "DD_DOGSTATSD_HOST",
                "DD_DOGSTATSD_PORT",
                "DD_DOGSTATSD_URL",
            ):
                self.environment.pop(agent_transport_env, None)

        # Some weblogs like uwsgi-poc may have known connection issues, when cpu is under heavy load.
        # In this case, we retry the request a few times if the connection was aborted to avoid flaky tests.
        if self.weblog_variant == "uwsgi-poc":
            weblog.set_request_default_retry(5)

        self._set_aws_auth_environment()
        self._mount_sca_cve_file(library)

        metadata = next((w for w in WeblogMetaData.load(library) if w.name == self.weblog_variant), None)
        if metadata is not None and metadata.request_timeout is not None:
            logger.info(f"Weblog {self.weblog_variant} declares a {metadata.request_timeout}s request timeout")
            weblog.set_default_timeout(metadata.request_timeout)

        header_tags = ""
        if library in ("cpp_nginx", "cpp_httpd", "dotnet", "java", "python"):
            header_tags = "user-agent:http.request.headers.user-agent"
        elif library in ("golang", "nodejs", "php", "ruby", "rust"):
            header_tags = "user-agent"
        else:
            header_tags = ""

        if library == "java":
            # The tracer logs to a dedicated file, so that the other loggers of the weblog can't interleave
            # their lines with its multi-line logs. JDK_JAVA_OPTIONS is read by the java launcher only, so it
            # does not replace the JAVA_TOOL_OPTIONS set by the weblogs
            log_file_option = (
                f"-Ddatadog.slf4j.simpleLogger.logFile=/var/log/system-tests/{interfaces.JAVA_TRACER_LOG_FILENAME}"
            )
            existing_options = self.environment.get("JDK_JAVA_OPTIONS")
            self.environment["JDK_JAVA_OPTIONS"] = (
                f"{existing_options} {log_file_option}" if existing_options else log_file_option
            )

            if not replay:
                # Created by the tracer, the file would get the umask of the app server: Liberty's server script
                # removes all permissions for others (umask o=), so the host user could not read it
                log_file = Path(f"{self.log_folder_path}/logs/{interfaces.JAVA_TRACER_LOG_FILENAME}")
                log_file.unlink(missing_ok=True)
                log_file.touch()
                log_file.chmod(0o666)

        if library == "ruby" and "rails" in self.weblog_variant:
            # Ensure ruby on rails apps log to stdout
            self.environment["RAILS_LOG_TO_STDOUT"] = "true"

        if len(self.additional_trace_header_tags) != 0:
            header_tags += f",{','.join(self.additional_trace_header_tags)}"

        self.environment["DD_TRACE_HEADER_TAGS"] = header_tags

        # Workaround: Once the dd-trace-go fix is merged that avoids a go panic for
        # DD_TRACE_PROPAGATION_EXTRACT_FIRST=true when context propagation fails,
        # we can remove the DD_TRACE_PROPAGATION_EXTRACT_FIRST=false override
        if library == "golang":
            self.environment["DD_TRACE_PROPAGATION_EXTRACT_FIRST"] = "false"

        # Workaround: We may want to define baggage in our list of propagators, but the cpp library
        # has strict checks on tracer startup that will fail to launch the application
        # when it encounters unfamiliar configurations. Override the configuration that the cpp
        # weblog container sees so we can still run tests
        if library in ("cpp_nginx", "cpp_httpd"):
            extract_config = self.environment.get("DD_TRACE_PROPAGATION_STYLE_EXTRACT")
            if extract_config and "baggage" in extract_config:
                self.environment["DD_TRACE_PROPAGATION_STYLE_EXTRACT"] = extract_config.replace("baggage", "").strip(
                    ","
                )
            # specify if the scenario is DD_TRACE_PROPAGATION_DEFAULT
            # then use the default configuration values

        if library == "nodejs":
            try:
                with open("./binaries/nodejs-load-from-local", encoding="utf-8") as f:
                    path = f.read().strip(" \r\n")
                    path_str = str(Path(path).resolve())
                    self.volumes[path_str] = {
                        "bind": "/volumes/dd-trace-js",
                        "mode": "rw",
                    }
                    package = json.loads((Path(path_str) / "package.json").read_text(encoding="utf-8"))
                    self._library = ComponentVersion(library, package["version"])
            except Exception:
                logger.info("No local dd-trace-js found")

        if library == "python":
            try:
                with open("./binaries/python-load-from-local", encoding="utf-8") as f:
                    path = f.read().strip(" \r\n")
                    source = os.path.join(str(Path.cwd()), path)
                    resolved_path = Path(source).resolve()
                    self.volumes[str(resolved_path)] = {"bind": "/volumes/dd-trace-py", "mode": "ro"}
                    self.environment["PYTHONPATH"] = f"{resolved_path!s}/ddtrace/bootstrap:/volumes/dd-trace-py"
                    # set by `pip install -e .` in the checkout, it's what ddtrace.__version__ reports
                    pkg_info = resolved_path / "ddtrace.egg-info" / "PKG-INFO"
                    if pkg_info.exists():
                        for line in pkg_info.read_text(encoding="utf-8").splitlines():
                            if line.startswith("Version: "):
                                self._library = ComponentVersion(library, line.removeprefix("Version: ").strip())
                                break
            except FileNotFoundError:
                logger.info("No local dd-trace-py found, do not mount any volume or set any python path")

        if library in ("php", "cpp_nginx"):
            self.enable_core_dumps()

        if library == "python":
            # py-spy dumps this weblog's thread stacks when a remote config apply
            # stalls (see utils/_remote_config.py), and needs ptrace to do so
            self.enable_ptrace()

    def warmup_request(self, timeout: int = 10):
        weblog.get("/", timeout=timeout)

    def flush(self) -> None:
        if self.library.name not in (
            "nodejs",
            "python",
            "ruby",
        ):
            return

        try:
            r = weblog.get("/flush", timeout=10)
            assert r.status_code == HTTPStatus.OK
        except Exception as e:
            self.healthy = False
            logger.stdout(f"Warning: Failed to flush weblog, please check {self.log_folder_path}/stdout.log ({e})")

    def set_weblog_domain_for_ipv6(self, network: Network):
        if sys.platform == "linux":
            # on Linux, with ipv6 mode, we can't use localhost anymore for a reason I ignore
            # To fix, we use the container ipv4 address as weblog doamin, as it's accessible from host
            weblog.domain = self.network_ip(network)
            logger.info(f"Linux => Using Container IPv6 address [{weblog.domain}] as weblog domain")

        elif sys.platform == "darwin":
            # on Mac, this ipv4 address can't be used, because container IP are not accessible from host
            # as they are on an network intermal to the docker VM. But we can still use localhost.
            logger.info("Mac => Using localhost as weblog domain")
        else:
            pytest.exit(f"Unsupported platform {sys.platform} with ipv6 enabled", 1)

    def post_start(self):
        logger.debug(f"Docker host is {weblog.domain}")

        with open(self.healthcheck_log_file, encoding="utf-8") as f:
            data = json.load(f)
            lib = data["library"]

        reported_library = ComponentVersion(lib["name"], lib["version"])
        if reported_library.name != self._library.name or reported_library.version != self._library.version:
            pytest.exit(
                f"The weblog runs {reported_library}, but its image was built with {self._library}",
                1,
            )
        self._library = reported_library

        logger.stdout(f"Library: {self.library}")

        if self._container is not None:
            exit_code, output = self.exec_run("cat /binaries/metadata.txt")
            if exit_code == 0 and output:
                logger.stdout(f"Library metadata:\n{output.decode('utf-8', errors='replace').strip()}")

        if self.uds_mode:
            logger.stdout(f"UDS socket: {self.uds_socket}")

        logger.stdout(f"Weblog variant: {self.weblog_variant}")

        self.stdout_interface.init_patterns(self.library)

    @property
    def library_name(self) -> str:
        return self.image.labels["system-tests-library"]

    @property
    def library(self) -> ComponentVersion:
        assert self._library is not None, "Library version is not set"
        return self._library

    @property
    def uds_socket(self) -> str | None:
        return self.environment.get("DD_APM_RECEIVER_SOCKET", None) if self._use_uds else None

    @property
    def uds_mode(self) -> bool:
        return self._use_uds

    @property
    def telemetry_heartbeat_interval(self):
        return 2


class LambdaWeblogContainer(WeblogContainer):
    def __init__(
        self,
        *,
        dd_api_key: str,
        environment: dict[str, str | None] | None = None,
        volumes: dict | None = None,
        trace_managed_services: bool = False,
    ):
        environment = (environment or {}) | {
            "DD_HOSTNAME": "test",
            # like the agent: every intake hostname is derived from it, and is an alias of the mocked backend
            "DD_SITE": MOCKED_BACKEND_DOMAIN,
            "DD_API_KEY": dd_api_key,
            "DD_SERVERLESS_FLUSH_STRATEGY": "periodically,100",
            # the extension only trusts its compiled-in roots: add the bundle mounted below, with the CA signing
            # the mocked backend certificate
            "DD_TLS_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
            "DD_TRACE_MANAGED_SERVICES": str(trace_managed_services).lower(),
        }

        volumes = volumes or {}

        environment["DD_LOG_LEVEL"] = "debug"
        volumes.update(
            {
                "./utils/build/docker/agent/ca-certificates.crt": {
                    "bind": "/etc/ssl/certs/ca-certificates.crt",
                    "mode": "ro",
                },
                "./utils/build/docker/agent/datadog.yaml": {
                    "bind": "/var/task/datadog.yaml",
                    "mode": "ro",
                },
            }
        )

        super().__init__(
            environment=environment,
            volumes=volumes,
        )

        # Set the container port to the one used by the one of the Lambda RIE
        self.container_port = 8080

        # Replace healthcheck with a custom one for Lambda
        healthcheck_event = json.dumps({"healthcheck": True})
        self.healthcheck = {
            "test": f"curl --fail --silent --show-error --max-time 2 -XPOST -d '{healthcheck_event}' http://localhost:{self.container_port}/2015-03-31/functions/function/invocations",
            "retries": 60,
        }
        # Remove port bindings, as only the LambdaProxyContainer needs to expose a server
        self.ports = {}


class PostgresContainer(SqlDbTestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="postgres:alpine",
            name="postgres",
            healthcheck={"test": "pg_isready -q -U postgres -d system_tests_dbname", "retries": 30},
            user="postgres",
            environment={"POSTGRES_PASSWORD": "password", "PGPORT": "5433"},
            volumes={
                "./utils/build/docker/postgres-init-db.sh": {
                    "bind": "/docker-entrypoint-initdb.d/init_db.sh",
                    "mode": "ro",
                }
            },
            stdout_interface=interfaces.postgres,
            dd_integration_service="postgresql",
            db_user="system_tests_user",
            db_password="system_tests",  # noqa: S106
            db_host="postgres",
            db_instance="system_tests_dbname",
        )


class MongoContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(image_name="mongo:latest", name="mongodb", allow_old_container=True)


class KafkaContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            # TODO: Look into apache/kafka-native but it doesn't include scripts.
            image_name="apache/kafka:3.7.1",
            name="kafka",
            environment={
                "KAFKA_PROCESS_ROLES": "broker,controller",
                "KAFKA_NODE_ID": "1",
                "KAFKA_LISTENERS": "PLAINTEXT://:9092,CONTROLLER://:9093",
                "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@kafka:9093",
                "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
                "CLUSTER_ID": "5L6g3nShT-eMCtK--X86sw",
                "KAFKA_ADVERTISED_LISTENERS": "PLAINTEXT://kafka:9092",
                "KAFKA_INTER_BROKER_LISTENER_NAME": "PLAINTEXT",
                "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
                "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
                "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
            },
            allow_old_container=True,
            healthcheck={
                "test": ["CMD-SHELL", "/opt/kafka/bin/kafka-topics.sh --bootstrap-server 127.0.0.1:9092 --list"],
                "start_period": 1 * 1_000_000_000,
                "interval": 1 * 1_000_000_000,
                # "timeout": 1 * 1_000_000_000,
                "retries": 30,
            },
        )

    def warmup(self):
        topic = "dsm-system-tests-queue"
        server = "127.0.0.1:9092"

        kafka_options = f"--topic {topic} --bootstrap-server {server}"

        commands = [
            f"/opt/kafka/bin/kafka-topics.sh --create {kafka_options}",
            f'bash -c "echo hello | /opt/kafka/bin/kafka-console-producer.sh {kafka_options}"',
            f"/opt/kafka/bin/kafka-console-consumer.sh {kafka_options} --max-messages 1 --group testgroup1 --from-beginning",  # noqa: E501
        ]

        for command in commands:
            exit_code, output = self.execute_command(test=command, interval=1 * 1_000_000_000, retries=30)
            if exit_code != 0:
                logger.stdout(f"Command {command} failed for {self._container.name}: {output}")
                self.healthy = False
                return


class CassandraContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="cassandra:latest",
            name="cassandra_db",
            allow_old_container=True,
        )


class RabbitMqContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="rabbitmq:3.12-management-alpine",
            name="rabbitmq",
            allow_old_container=True,
            ports={"5672": ("127.0.0.1", 5672)},
            # Wait for the AMQP listener, opened at the end of the broker boot, so that weblogs do not get
            # "Connection refused". Do not use rabbitmq-diagnostics: run as root (docker exec) before the
            # broker creates its Erlang cookie, it creates a cookie the broker cannot read, and the broker crashes.
            healthcheck={"test": "nc -z 127.0.0.1 5672", "retries": 60},
        )


class ElasticMQContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="softwaremill/elasticmq-native:1.6.11",
            name="elasticmq",
            environment={"ELASTICMQ_OPTS": "-Dnode-address.hostname=0.0.0.0"},
            ports={9324: 9324},
            volumes={"/var/run/docker.sock": {"bind": "/var/run/docker.sock", "mode": "rw"}},
            allow_old_container=True,
        )


class LocalstackContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="localstack/localstack:4.1",
            name="localstack-main",
            environment={
                "LOCALSTACK_SERVICES": "kinesis,sqs,sns,xray",
                "EXTRA_CORS_ALLOWED_HEADERS": "x-amz-request-id,x-amzn-requestid,x-amzn-trace-id",
                "EXTRA_CORS_EXPOSE_HEADERS": "x-amz-request-id,x-amzn-requestid,x-amzn-trace-id",
                "AWS_DEFAULT_REGION": "us-east-1",
                "FORCE_NONINTERACTIVE": "true",
                "START_WEB": "0",
                "DEBUG": "1",
                "SQS_PROVIDER": "elasticmq",
                "DOCKER_HOST": "unix:///var/run/docker.sock",
            },
            ports={"4566": ("127.0.0.1", 4566)},
            volumes={"/var/run/docker.sock": {"bind": "/var/run/docker.sock", "mode": "rw"}},
        )


class LocalstackKinesisContainer(LocalstackContainer):
    def __init__(self) -> None:
        super().__init__()
        # The first Kinesis call installs and starts the mock backend. Wait for it before test traffic.
        self.healthcheck = {
            "test": "timeout 3s env AWS_MAX_ATTEMPTS=1 awslocal kinesis list-streams --region us-east-1 --no-paginate",
            "retries": 30,
            "interval": 5_000_000_000,
        }


class MySqlContainer(SqlDbTestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="mysql/mysql-server:8.0.32",
            name="mysqldb",
            command="--lc-messages-dir=/usr/share/mysql-8.0/english "
            "--default-authentication-plugin=mysql_native_password",
            environment={
                "MYSQL_DATABASE": "mysql_dbname",
                "MYSQL_USER": "mysqldb",
                "MYSQL_ROOT_PASSWORD": "mysqldb",
                "MYSQL_PASSWORD": "mysqldb",
            },
            allow_old_container=True,
            healthcheck={"test": "/healthcheck.sh", "retries": 60},
            dd_integration_service="mysql",
            db_user="mysqldb",
            db_password="mysqldb",  # noqa: S106
            db_host="mysqldb",
            db_instance="mysql_dbname",
        )


class MsSqlServerContainer(SqlDbTestedContainer):
    def __init__(self) -> None:
        options = "-S 127.0.0.1 -U sa -P 'yourStrong(!)Password' -Q 'SELECT 1' -b -C"
        healthcheck = {
            # Using 127.0.0.1 here instead of localhost to avoid using IPv6 in some systems.
            # -C : trust self signed certificates
            # Fall back to mssql-tools (arm64) if mssql-tools18 (x86_64) is absent
            "test": (
                'bash -c "'
                f"(/opt/mssql-tools18/bin/sqlcmd {options}) 2>/dev/null || "
                f"/opt/mssql-tools/bin/sqlcmd {options}"
                '"'
            ),
            "retries": 20,
        }

        super().__init__(
            image_name="mcr.microsoft.com/mssql/server:2022-latest",
            name="mssql",
            cap_add=["SYS_PTRACE"],
            user="root",
            environment={"ACCEPT_EULA": "1", "MSSQL_SA_PASSWORD": "yourStrong(!)Password"},
            allow_old_container=True,
            ports={"1433/tcp": ("127.0.0.1", 1433)},
            #  volumes={f"./{host_log_folder}/data-mssql": {"bind": "/var/opt/mssql/data", "mode": "rw"}},
            healthcheck=healthcheck,
            dd_integration_service="mssql",
            db_user="SA",
            db_password="yourStrong(!)Password",  # noqa: S106
            db_host="mssql",
            db_instance="master",
        )


class OpenTelemetryCollectorContainer(TestedContainer):
    def __init__(
        self,
        config_file: str = "./utils/build/docker/otelcol-config.yaml",
        environment: dict[str, str | None] | None = None,
        volumes: dict | None = None,
    ) -> None:
        self.config_file = config_file

        # a remote docker host publishes the ports on its own address. Otherwise (no DOCKER_HOST, or a local unix
        # socket, e.g. colima), they are on localhost
        self._otel_host = "localhost"
        if "DOCKER_HOST" in os.environ:
            m = re.match(r"(?:ssh:|tcp:|fd:|)//(?:[^@]+@|)([^:]+)", os.environ["DOCKER_HOST"])
            if m is not None:
                self._otel_host = m.group(1)

        self._otel_port = 13133

        super().__init__(
            name="collector",
            image_name="otel/opentelemetry-collector-contrib:0.137.0",
            binary_file_name="otel_collector-image",
            command="--config=/etc/config/otelcol-config.yml",
            environment=environment,
            volumes=volumes,
            ports={"13133/tcp": ("0.0.0.0", 13133)},  # noqa: S104
            user=f"{os.getuid()}:{os.getgid()}",
        )

    def configure(self, *, host_log_folder: str, replay: bool) -> None:
        super().configure(host_log_folder=host_log_folder, replay=replay)

        self.volumes[f"{self.log_folder_path}/logs"] = {"bind": "/var/log/system-tests", "mode": "rw"}
        self.volumes[self.config_file] = {"bind": "/etc/config/otelcol-config.yml", "mode": "ro"}

    # Override wait_for_health because we cannot do docker exec for container opentelemetry-collector-contrib
    def wait_for_health(self) -> bool:
        time.sleep(20)  # It takes long for otel collector to start

        for i in range(61):
            try:
                r = requests.get(f"http://{self._otel_host}:{self._otel_port}", timeout=1)
                logger.debug(f"Healthcheck #{i} on {self._otel_host}:{self._otel_port}: {r}")
                if r.status_code == HTTPStatus.OK:
                    return True
            except Exception as e:
                logger.debug(f"Healthcheck #{i} on {self._otel_host}:{self._otel_port}: {e}")
            time.sleep(1)

        logger.stdout(f"{self._otel_host}:{self._otel_port} never answered to healthcheck request")
        return False

    def start(self, network: Network) -> Container:
        # config_file is mounted in the container, and depending on umask,
        # it might have no read permissions for other users, which is required within
        # the container. So set them here.
        prev_mode = Path(self.config_file).stat().st_mode
        new_mode = prev_mode | stat.S_IROTH
        if prev_mode != new_mode:
            Path(self.config_file).chmod(new_mode)

        return super().start(network)


class APMTestAgentContainer(TestedContainer):
    def __init__(self, agent_port: int = 8126) -> None:
        super().__init__(
            image_name="ghcr.io/datadog/dd-apm-test-agent/ddapm-test-agent:v1.31.1",
            name="ddapm-test-agent",
            environment={
                "SNAPSHOT_CI": "0",
                "DD_APM_RECEIVER_SOCKET": "/var/run/datadog/apm.socket",
                "PORT": str(agent_port),
            },
            healthcheck={
                "test": f"curl --fail --silent --show-error http://localhost:{agent_port}/info",
                "retries": 60,
            },
            ports={agent_port: ("127.0.0.1", agent_port)},
            allow_old_container=False,
        )

    def configure(self, *, host_log_folder: str, replay: bool) -> None:
        super().configure(host_log_folder=host_log_folder, replay=replay)
        self._mount_agent_socket_dir()


class VCRCassettesContainer(TestedContainer):
    """VCR cassettes container for recording and replaying HTTP interactions.

    Will mount the folder ./utils/build/docker/vcr/cassettes to /cassettes inside the container.

    The endpoint will be made available to weblogs at 'http://vcr_cassettes:{proxy_port}/vcr'
    """

    def __init__(self, vcr_port: int = ContainerPorts.vcr_cassettes) -> None:
        super().__init__(
            image_name="ghcr.io/datadog/dd-apm-test-agent/ddapm-test-agent:v1.67.0",
            name="vcr_cassettes",
            environment={
                "PORT": str(vcr_port),
                "VCR_CASSETTES_DIRECTORY": "/cassettes",
                "VCR_PROVIDER_MAP": "aiguard=https://app.datadoghq.com/api/v2/ai-guard",
                "VCR_IGNORE_HEADERS": "content-security-policy",
            },
            healthcheck={
                "test": f"curl --fail --silent --show-error http://localhost:{vcr_port}/info",
                "retries": 60,
            },
            volumes={
                "./utils/build/docker/vcr/cassettes": {
                    "bind": "/cassettes",
                    "mode": "ro",
                },
            },
            ports={vcr_port: ("127.0.0.1", vcr_port)},
            allow_old_container=False,
        )

    def set_generate_cassettes_mode(self):
        """Switch to record mode: remove read-only cassettes mount so the container
        records fresh cassettes to its internal filesystem.
        """
        del self.volumes["./utils/build/docker/vcr/cassettes"]


class MountInjectionVolume(TestedContainer):
    def __init__(self, name: str) -> None:
        super().__init__(
            image_name="",
            name=name,
            command="/bin/true",
            volumes={_VOLUME_INJECTOR_NAME: {"bind": "/datadog-init/package", "mode": "rw"}},
        )

    def _lib_init_image(self, lib_init_image: str):
        self.image = ImageInfo(lib_init_image, local_image_only=False)
        # .NET compatible with former folder layer
        if "dd-lib-dotnet-init" in lib_init_image:
            self.volumes = {
                _VOLUME_INJECTOR_NAME: {"bind": "/datadog-init/monitoring-home", "mode": "rw"},
            }

    def remove(self):
        super().remove()
        get_docker_client().api.remove_volume(_VOLUME_INJECTOR_NAME)


class WeblogInjectionInitContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="docker.io/library/weblog-injection:latest",
            name="weblog-injection-init",
            ports={"18080": ("127.0.0.1", 8080)},
            allow_old_container=True,
            volumes={_VOLUME_INJECTOR_NAME: {"bind": "/datadog-lib", "mode": "rw"}},
        )

    def set_environment_for_library(self, library: ComponentVersion):
        lib_inject_props = {}
        for lang_env_vars in K8sWeblog.manual_injection_props["js" if library.name == "nodejs" else library.name]:
            lib_inject_props[lang_env_vars["name"]] = lang_env_vars["value"]
        lib_inject_props["DD_AGENT_HOST"] = "ddapm-test-agent"
        lib_inject_props["DD_TRACE_DEBUG"] = "true"
        self.environment = lib_inject_props


class DockerSSIContainer(TestedContainer):
    def __init__(self, extra_env_vars: dict | None = None) -> None:
        environment = {
            "DD_DEBUG": "true",
            "DD_TRACE_DEBUG": "true",
            "DD_TRACE_SAMPLE_RATE": "1",
            "DD_TELEMETRY_METRICS_INTERVAL_SECONDS": "0.5",
            "DD_TELEMETRY_HEARTBEAT_INTERVAL": "0.5",
        }
        if extra_env_vars is not None:
            environment.update(extra_env_vars)
        super().__init__(
            image_name="docker.io/library/weblog-injection:latest",
            name="weblog-injection",
            ports={"18080": ("127.0.0.1", 18080), "8080": ("127.0.0.1", 8080), "9080": ("127.0.0.1", 9080)},
            healthcheck={"test": "sh /healthcheck.sh", "retries": 60},
            allow_old_container=False,
            environment=cast("dict[str, str | None]", environment),
        )

    def configure(self, *, host_log_folder: str, replay: bool) -> None:
        super().configure(host_log_folder=host_log_folder, replay=replay)
        self._mount_agent_socket_dir()

    def get_env(self, env_var: str):
        """Get env variables from the container"""
        env = (self.image.env or {}) | self.environment
        return env.get(env_var)


class DummyServerContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="jasonrm/dummy-server:latest",
            name="http-app",
            healthcheck={"test": "wget http://localhost:8080", "retries": 10},
        )


class InternalServerContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="demisto/fastapi:0.116.1.4266494",
            name="internal_server",
            healthcheck={"test": "wget http://internal_server:8089", "retries": 10},
            working_dir="/app",
            command="uvicorn app:app --host 0.0.0.0 --port 8089",
            volumes={
                "./utils/build/docker/internal_server/app.py": {"bind": "/app/app.py", "mode": "ro"},
            },
        )


class EnvoyContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="envoyproxy/envoy:v1.31-latest",
            name="envoy",
            volumes={"./utils/build/docker/golang/envoy/envoy.yaml": {"bind": "/etc/envoy/envoy.yaml", "mode": "ro"}},
            ports={"80": ("127.0.0.1", weblog.port)},
            healthcheck={
                "test": "/bin/bash -c \"\
                    exec 3<>/dev/tcp/127.0.0.1/80 || exit 1;\
                    echo -e 'GET / HTTP/1.1\r\nHost: system-tests\r\nUser-Agent: systemtests-healthcheck\r\n\r\n' >&3;\
                    cat <&3 | grep -q '200'\"",
                "retries": 10,
            },
        )


class GoProcessorContainer(TestedContainer, ABC):
    library: ComponentVersion

    def post_start(self):
        with open(self.healthcheck_log_file, encoding="utf-8") as f:
            data = json.load(f)
            lib = data["library"]

        assert lib["language"] == "golang"
        self.library = ComponentVersion("golang", lib["version"])

        logger.stdout(f"Library: {self.library}")
        logger.stdout(f"Processor image: {self.image.name}")


class ExternalProcessingContainer(GoProcessorContainer):
    def __init__(
        self,
        env: dict[str, str | None] | None = None,
        volumes: dict[str, dict[str, str]] | None = None,
    ) -> None:
        environment: dict[str, str | None] = {
            "DD_APPSEC_ENABLED": "true",
            "DD_SERVICE": "service_test",
            "DD_ENV": "system-tests",
            "DD_AGENT_HOST": "proxy",
            "DD_TRACE_AGENT_PORT": str(ProxyPorts.weblog),
            "DD_APPSEC_WAF_TIMEOUT": "1s",
            # The callout defaults APM tracing to false, which rate-limits ordinary traces
            # and makes APM assertions nondeterministic.
            "DD_APM_TRACING_ENABLED": "true",
        }

        if env:
            environment.update(env)

        if volumes is None:
            volumes = {}

        super().__init__(
            image_name="ghcr.io/datadog/dd-trace-go/service-extensions-callout:latest",
            binary_file_name="golang-service-extensions-callout-image",
            name="extproc",
            volumes=volumes,
            environment=environment,
            healthcheck={
                "test": "wget -qO- http://localhost:80/",
                "retries": 10,
            },
        )


class HAProxyContainer(TestedContainer):
    def __init__(self) -> None:
        super().__init__(
            image_name="haproxy:3.2",
            name="haproxy",
            volumes={
                "./utils/build/docker/golang/haproxy/haproxy.cfg": {
                    "bind": "/usr/local/etc/haproxy/haproxy.cfg",
                    "mode": "ro",
                },
                "./utils/build/docker/golang/haproxy/spoe.cfg": {
                    "bind": "/usr/local/etc/haproxy/spoe.cfg",
                    "mode": "ro",
                },
                "./utils/build/docker/golang/haproxy/datadog_aap_blocking_response.lua": {
                    "bind": "/etc/haproxy/lua/datadog_aap_blocking_response.lua",
                    "mode": "ro",
                },
            },
            ports={"80": ("127.0.0.1", weblog.port)},
            healthcheck={
                "test": "/bin/bash -c \"\
                    exec 3<>/dev/tcp/127.0.0.1/80 || exit 1;\
                    echo -e 'GET / HTTP/1.1\r\nHost: system-tests\r\nUser-Agent: systemtests-healthcheck\r\n\r\n' >&3;\
                    cat <&3 | grep -q '200'\"",
                "retries": 10,
            },
        )


class StreamProcessingOffloadContainer(GoProcessorContainer):
    library: ComponentVersion

    def __init__(
        self,
        env: dict[str, str | None] | None = None,
        volumes: dict[str, dict[str, str]] | None = None,
    ) -> None:
        environment: dict[str, str | None] = {
            "DD_APPSEC_ENABLED": "true",
            "DD_SERVICE": "service_test",
            "DD_ENV": "system-tests",
            "DD_AGENT_HOST": "proxy",
            "DD_TRACE_AGENT_PORT": str(ProxyPorts.weblog),
            "DD_APPSEC_WAF_TIMEOUT": "1s",
            "DD_APM_TRACING_ENABLED": "true",
        }

        if env:
            environment.update(env)

        if volumes is None:
            volumes = {}

        super().__init__(
            image_name="ghcr.io/datadog/dd-trace-go/haproxy-spoa:latest",
            binary_file_name="golang-haproxy-spoa-image",
            name="stream-processing-offload",
            volumes=volumes,
            environment=environment,
            healthcheck={
                "test": "wget -qO- http://localhost:3080/",
                "retries": 10,
            },
        )


class ApimGatewayContainer(TestedContainer):
    """Stand-in for the Azure APIM gateway: a stdlib-only Go shim compiled at container start"""

    def __init__(self) -> None:
        super().__init__(
            # already mirrored: mirror_images.lock.yaml:325, curated at mirror_images.yaml:90
            image_name="golang:1.26-alpine",
            name="apim-gateway",
            working_dir="/app",
            # there is no dockerfile for this weblog (build_mode: none), the shim sources are
            # mounted and compiled on start
            command="go run .",
            # GOTOOLCHAIN is deliberately not set: it is already `local` in this image
            environment={"CGO_ENABLED": "0"},
            volumes={
                "./utils/build/docker/golang/apim/main.go": {"bind": "/app/main.go", "mode": "ro"},
                "./utils/build/docker/golang/apim/go.mod": {"bind": "/app/go.mod", "mode": "ro"},
            },
            ports={"80": ("127.0.0.1", weblog.port)},
            healthcheck={
                # golang:1.26-alpine ships busybox but no bash, so the /bin/bash + /dev/tcp
                # healthcheck used by EnvoyContainer and HAProxyContainer is not usable here
                "test": "wget -qO- http://localhost:80/",
                # `go run .` compiles the shim on every container start, and since Go 1.20 ships
                # no prebuilt std it rebuilds net/http and crypto/tls from source into an empty
                # GOCACHE. That measured ~12s wall locally but ~13s of CPU, so a contended
                # 2-vCPU runner can take substantially longer.
                #
                # execute_command retries until the first success and stops, so a high retry
                # count costs nothing on a fast start but keeps a slow runner from failing the
                # whole scenario. start_period is an unconditional sleep here, not a Docker
                # grace period, so it is omitted: probing immediately detects a fast start
                # sooner than any blind wait would.
                "retries": 60,
                "interval": 1_000_000_000,
            },
        )


class ApimCalloutContainer(GoProcessorContainer):
    """dd-trace-go apim-callout processor, driven by the apim-gateway shim"""

    def __init__(
        self,
        env: dict[str, str | None] | None = None,
        volumes: dict[str, dict[str, str]] | None = None,
    ) -> None:
        environment: dict[str, str | None] = {
            "DD_APPSEC_ENABLED": "true",
            "DD_SERVICE": "service_test",
            "DD_ENV": "system-tests",
            "DD_AGENT_HOST": "proxy",
            "DD_TRACE_AGENT_PORT": str(ProxyPorts.weblog),
            # not inherited: this lives in ExternalProcessingContainer, not in GoProcessorContainer
            "DD_APPSEC_WAF_TIMEOUT": "1s",
            # required, do not remove: the callout's own getDefaultEnvVars() defaults this to
            # "false" whenever the variable is empty, which rate-limits ordinary traces to one per
            # minute and makes APM assertions nondeterministic
            "DD_APM_TRACING_ENABLED": "true",
        }

        if env:
            environment.update(env)

        if volumes is None:
            volumes = {}

        super().__init__(
            image_name="ghcr.io/datadog/dd-trace-go/apim-callout:latest",
            binary_file_name="golang-apim-callout-image",
            name="apim-callout",
            volumes=volumes,
            environment=environment,
            healthcheck={
                "test": "wget -qO- http://localhost:8081/",
                "retries": 10,
            },
        )

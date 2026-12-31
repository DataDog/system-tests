import base64
from collections.abc import Generator
import contextlib
import datetime
import gzip
import hashlib
from http import HTTPStatus
import json
from pathlib import Path
import os
import time
from typing import TypedDict, Any, cast
import urllib.parse

import msgpack
import pytest
import requests
from retry import retry

from utils._logger import logger
from utils._context._image_mirror import mirror_image
from utils.dd_constants import RemoteConfigApplyState, Capabilities
from .spec import remoteconfig
from .spec.trace import V06StatsPayload
from .spec.trace import decode_v06_stats
from .spec.trace import Trace

from ._core import HOST_GATEWAY_EXTRA_HOSTS, get_host_port, get_docker_client, docker_run

# Default container-internal OTLP ports for the test-agent. The pooled parametric agent
# (DockerFixturesScenario.get_agent_pool) is created with these, and the poolable check
# in tests/parametric/conftest.py only pools tests that use them — a test that
# parametrizes a custom OTLP port needs a fresh agent listening on that port. Single
# source of truth so the pool creator and the poolable check cannot drift apart.
DEFAULT_OTLP_HTTP_PORT = 4318
DEFAULT_OTLP_GRPC_PORT = 4317

# The pinned test agent only registers FFE exposures on EVP v2. Opt-in tests use
# its supported app factory to register the remaining FFE intake routes with the
# existing recording/200-response handler; no requests are sent to Datadog.
_FFE_INTAKE_COMMAND = """
import os
from aiohttp import web
from ddapm_test_agent.agent import main, make_app


def make_ffe_app(**kwargs):
    kwargs["agent_url"] = ""
    app = make_app(**kwargs)
    # Record the real SDK request before substituting an intentionally rejected
    # response. All non-FFE routes, including RC and telemetry, remain unchanged.
    status = int(os.environ.get("SYSTEM_TESTS_FFE_INTAKE_STATUS", "200"))
    if status not in (200, 400, 401, 403, 407, 413):
        raise ValueError("Unsupported FFE intake status")

    @web.middleware
    async def reject_ffe(request, handler):
        response = await handler(request)
        if request.path in intake_paths and status != 200:
            return web.Response(status=status)
        return response

    intake_paths = {
        f"/evp_proxy/{version}/api/v2/{signal}"
        for version in ("v2", "v4")
        for signal in ("exposures", "flagevaluation")
    }
    app.middlewares.append(reject_ffe)
    agent = app["agent"]
    paths = (
        "/evp_proxy/v2/api/v2/flagevaluation",
        "/evp_proxy/v4/api/v2/exposures",
        "/evp_proxy/v4/api/v2/flagevaluation",
    )
    agent._forward_endpoints.extend(paths)
    app.add_routes([web.post(path, agent.handle_evp_proxy_v2_api_v2_exposures) for path in paths])
    return app


main(app_factory=make_ffe_app)
"""


def _request_token(request: pytest.FixtureRequest) -> str:
    token = ""
    token += request.module.__name__
    token += f".{request.cls.__name__}" if request.cls else ""
    token += f".{request.node.name}"
    return token


def _agent_log_path(host_log_folder: str, request: "pytest.FixtureRequest") -> str:
    cls_name = request.cls.__name__ if request.cls else "NoClass"
    return f"{host_log_folder}/outputs/{cls_name}/{request.node.name}/agent_log.log"


class AgentRequest(TypedDict):
    method: str
    url: str
    headers: dict[str, str]
    body: str


class AgentRequestV06Stats(AgentRequest):
    body: V06StatsPayload  # type: ignore[misc]


class TestAgentFactory:
    """Handle everything to create the TestAgentApi
    This class is responsible to:
    * build the image
    * expose a ready to call function that runs the container and returns the client that will be used in tests
    """

    def __init__(self, image: str):
        # Pull/run from the mirror when USE_IMAGE_MIRROR is enabled (no-op otherwise).
        self.image = mirror_image(image)
        self.host_log_folder = ""

    def configure(self, host_log_folder: str):
        self.host_log_folder = host_log_folder

    @retry(delay=10, tries=3)
    def pull(self) -> None:
        if len(self.host_log_folder) == 0:
            pytest.exit("You need to call TestAgentFactory.configure()")

        if len(get_docker_client().images.list(name=self.image)) == 0:
            logger.stdout(f"Pull test agent image {self.image}...")
            get_docker_client().images.pull(self.image)

    @contextlib.contextmanager
    def start_agent(
        self,
        *,
        request: pytest.FixtureRequest,
        worker_id: str,
        container_name: str,
        docker_network: str,
        agent_env: dict[str, str],
        container_otlp_http_port: int,
        container_otlp_grpc_port: int,
        agent_port_base: int = 4600,
        otlp_http_port_base: int = 4701,
        otlp_grpc_port_base: int = 4802,
    ) -> Generator["TestAgentAPI", None, None]:
        """Start a test-agent container and yield its API, tearing it down on exit.

        A context manager so the container + log file are released cleanly on any error
        during setup or teardown. The fresh-per-test path uses it directly with `with`;
        the pooled path (WorkerAgentPool) keeps it open across tests via an ExitStack and
        closes it at pool shutdown.
        """
        env = {
            "ENABLED_CHECKS": "trace_count_header",
            "OTLP_HTTP_PORT": str(container_otlp_http_port),
            "OTLP_GRPC_PORT": str(container_otlp_grpc_port),
            # Register the AI Guard REST API as a VCR upstream so the AI Guard/OpenAI integration
            # can be replayed. Additive: extends the image's built-in providers (openai, anthropic,
            # ...) without overriding them (see dd-apm-test-agent vcr_proxy.PROVIDER_BASE_URLS).
            "VCR_PROVIDER_MAP": "aiguard=https://app.datadoghq.com/api/v2/ai-guard",
            "VCR_CASSETTES_DIRECTORY": "/vcr-cassettes",
        }
        if os.getenv("DEV_MODE") is not None:
            env["SNAPSHOT_CI"] = "0"
        env |= agent_env

        host_port = get_host_port(worker_id, agent_port_base)
        otlp_http_host_port = get_host_port(worker_id, otlp_http_port_base)
        otlp_grpc_host_port = get_host_port(worker_id, otlp_grpc_port_base)

        log_path = _agent_log_path(self.host_log_folder, request)
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        logger.stdout(f"REUSE-POC agent container created: {container_name}")

        with (
            open(log_path, "w+", encoding="utf-8") as log_file,
            docker_run(
                image=self.image,
                command=["python", "-c", _FFE_INTAKE_COMMAND]
                if agent_env.get("SYSTEM_TESTS_FFE_INTAKE") == "true"
                else None,
                name=container_name,
                env=env,
                volumes={
                    "./snapshots": "/snapshots",
                    "./tests/integration_frameworks/utils/vcr-cassettes": "/vcr-cassettes",
                },
                ports={
                    "8126/tcp": host_port,
                    f"{container_otlp_http_port}/tcp": otlp_http_host_port,
                    f"{container_otlp_grpc_port}/tcp": otlp_grpc_host_port,
                },
                log_file=log_file,
                network=docker_network,
                extra_hosts=dict(HOST_GATEWAY_EXTRA_HOSTS),
            ),
        ):
            client = TestAgentAPI(
                container_name,
                8126,
                self.host_log_folder,
                pytest_request=request,
                otlp_http_host_port=otlp_http_host_port,
                host_port=host_port,
                network=docker_network,
            )
            time.sleep(0.2)  # the trace agent takes ~200ms to start
            expected_version = agent_env.get("TEST_AGENT_VERSION", "test")
            logger.debug("Wait for the test agent to be ready...")
            for _ in range(100):
                try:
                    resp = client.info()
                except Exception:
                    # no log here, as it's noisy
                    time.sleep(0.1)
                else:
                    if resp["version"] != expected_version:
                        pytest.fail(
                            f"Agent version {resp['version']} is running instead of the test agent.",
                            pytrace=False,
                        )
                    logger.info("Test agent is ready")
                    break
            else:
                pytest.fail(f"Could not connect to test agent, check the log file {log_file.name}.", pytrace=False)

            yield client

    @contextlib.contextmanager
    def get_test_agent_api(
        self,
        request: pytest.FixtureRequest,
        worker_id: str,
        container_name: str,
        docker_network: str,
        agent_env: dict[str, str],
        container_otlp_http_port: int,
        container_otlp_grpc_port: int,
    ) -> Generator["TestAgentAPI", None, None]:
        try:
            with self.start_agent(
                request=request,
                worker_id=worker_id,
                container_name=container_name,
                docker_network=docker_network,
                agent_env=agent_env,
                container_otlp_http_port=container_otlp_http_port,
                container_otlp_grpc_port=container_otlp_grpc_port,
            ) as client:
                # If the snapshot mark is on the test case then do a snapshot test
                marks = list(request.node.iter_markers(name="snapshot"))
                assert len(marks) <= 1, "Multiple snapshot marks detected"
                if marks:
                    snap = marks[0]
                    assert len(snap.args) == 0, "only keyword arguments are supported by the snapshot decorator"
                    if "token" not in snap.kwargs:
                        snap.kwargs["token"] = _request_token(request).replace(" ", "_").replace(os.path.sep, "_")
                    with client.snapshot_context(**snap.kwargs):
                        yield client
                else:
                    yield client
        finally:
            log_path = _agent_log_path(self.host_log_folder, request)
            request.node.add_report_section("teardown", "Test Agent Output", f"Log file:\n./{log_path}")


class TestAgentAPI:
    """API to interact with the test agent server running in a docker container."""

    __test__ = False  # pytest must not collect it

    def __init__(
        self,
        container_name: str,
        container_port: int,
        host_log_folder: str,
        host_port: int,
        otlp_http_host_port: int,
        pytest_request: pytest.FixtureRequest,
        network: str,
    ):
        self.container_name = container_name
        self.container_port = container_port
        self.network = network
        self._host_log_folder = host_log_folder

        self.host = "localhost"
        self.host_port = host_port
        self.otlp_http_host_port = otlp_http_host_port

        self._session = requests.Session()
        self._pytest_request = pytest_request
        cls_name = pytest_request.cls.__name__ if pytest_request.cls else "NoClass"
        self.log_path = f"{host_log_folder}/outputs/{cls_name}/{pytest_request.node.name}/agent_api.log"
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)

    def rebind_request(self, pytest_request: "pytest.FixtureRequest") -> None:
        """Re-point per-test API logging at the current test (used on reuse)."""
        self._pytest_request = pytest_request
        cls_name = pytest_request.cls.__name__ if pytest_request.cls else "NoClass"
        self.log_path = f"{self._host_log_folder}/outputs/{cls_name}/{pytest_request.node.name}/agent_api.log"
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)

    def _url(self, path: str) -> str:
        return urllib.parse.urljoin(f"http://{self.host}:{self.host_port}", path)

    def _otlp_url(self, path: str) -> str:
        return urllib.parse.urljoin(f"http://{self.host}:{self.otlp_http_host_port}", path)

    def _write_log(self, log_type: str, json_trace: Any):  # noqa: ANN401
        with open(self.log_path, "a") as log:
            log.write(f"\n{log_type}>>>>\n")
            log.write(json.dumps(json_trace))

    def traces(self, *, clear: bool = False, **kwargs: Any) -> list[Trace]:  # noqa: ANN401
        resp = self._session.get(self._url("/test/session/traces"), **kwargs)
        if clear:
            self.clear()
        resp_json = resp.json()
        self._write_log("traces", resp_json)
        return resp_json

    def otlp_requests(self) -> list[AgentRequest]:
        """Read the shared request history through the agent's OTLP HTTP port."""
        resp = self._session.get(self._otlp_url("/test/session/requests"))
        resp.raise_for_status()
        return resp.json()

    def metrics(self, *, clear: bool = False, **kwargs: Any) -> list[Any]:  # noqa: ANN401
        resp = self._session.get(self._otlp_url("/test/session/metrics"), **kwargs)
        if clear:
            self.clear()
        resp_json = resp.json()
        self._write_log("metrics", resp_json)
        return cast("list[Any]", resp_json)

    def set_remote_config(self, path: str, payload: dict, *, version: int | None = None) -> None:
        if version is None:
            resp = self._session.post(
                self._url("/test/session/responses/config/path"), json={"path": path, "msg": payload}
            )
        else:
            response = self._build_config_path_response([{"path": path, "msg": payload}], version=version)
            resp = self._session.post(self._url("/test/session/responses/config"), data=response)
        assert resp.status_code == HTTPStatus.ACCEPTED

    def get_remote_config(self):
        resp = self._session.get(self._url("/v0.7/config"))
        resp_json = resp.json()
        result = []
        if resp_json and resp_json["target_files"]:
            target_files = resp_json["target_files"]
            for target in target_files:
                path = target["path"]
                msg = json.loads(str(base64.b64decode(target["raw"]), encoding="utf-8"))
                result.append({"path": path, "msg": msg})
        return result

    def add_remote_config(self, path: str, payload: dict):
        current_rc = self.get_remote_config()
        current_rc.append({"path": path, "msg": payload})
        remote_config_payload = self._build_config_path_response(current_rc)
        resp = self._session.post(self._url("/test/session/responses/config"), remote_config_payload)
        assert resp.status_code == HTTPStatus.ACCEPTED

    @staticmethod
    def _build_config_path_response(config: list, *, version: int = 0) -> str:
        expires_date = datetime.datetime.strftime(
            datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=1), "%Y-%m-%dT%H:%M:%SZ"
        )
        roots = [
            str(
                base64.b64encode(
                    bytes(
                        json.dumps(
                            {
                                "signatures": [],
                                "signed": {
                                    "_type": "root",
                                    "consistent_snapshot": True,
                                    "expires": "1986-12-11T00:00:00Z",
                                    "keys": {},
                                    "roles": {},
                                    "spec_version": "1.0",
                                    "version": 2,
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                ),
                encoding="utf-8",
            )
        ]

        client_configs = []
        target_files = []
        targets_tmp = {}
        for item in config:
            client_configs.append(item["path"])
            item["msg_enc"] = bytes(json.dumps(item["msg"]), encoding="utf-8")
            tf = {
                "path": item["path"],
                "raw": str(base64.b64encode(item["msg_enc"]), encoding="utf-8"),
            }
            target_files.append(tf)
            targets_tmp[item["path"]] = {
                "custom": {"c": [""], "v": version},
                "hashes": {"sha256": hashlib.sha256(item["msg_enc"]).hexdigest()},
                "length": len(item["msg_enc"]),
            }

        data = {
            "signatures": [{"keyid": "", "sig": ""}],
            "signed": {
                "_type": "targets",
                "custom": {"opaque_backend_state": ""},
                "expires": expires_date,
                "spec_version": "1.0.0",
                "targets": targets_tmp,
                "version": version,
            },
        }
        targets = str(base64.b64encode(bytes(json.dumps(data), encoding="utf-8")), encoding="utf-8")
        remote_config_payload = {
            "roots": roots,
            "targets": targets,
            "target_files": target_files,
            "client_configs": client_configs,
        }
        return json.dumps(remote_config_payload)

    def set_trace_delay(self, delay: int):
        resp = self._session.post(self._url("/test/settings"), json={"trace_request_delay": delay})
        assert resp.status_code == HTTPStatus.ACCEPTED

    def raw_telemetry(self, *, clear: bool = False):
        raw_reqs = self.requests()
        reqs = []
        for req in raw_reqs:
            if req["url"].endswith("/telemetry/proxy/api/v2/apmtelemetry"):
                reqs.append(req)
        if clear:
            self.clear()
        return reqs

    def telemetry(self, *, clear: bool = False):
        resp = self._session.get(self._url("/test/session/apmtelemetry"))
        if clear:
            self.clear()
        return resp.json()

    # def tracestats(self, **kwargs: Any):
    #     resp = self._session.get(self._url("/test/session/stats"), **kwargs)
    #     resp_json = resp.json()
    #     self._write_log("tracestats", resp_json)
    #     return resp_json

    def requests(self) -> list[AgentRequest]:
        resp = self._session.get(self._url("/test/session/requests"))
        resp_json = resp.json()
        self._write_log("requests", resp_json)
        return resp_json

    def uses_v1_trace_payloads(self) -> bool:
        """Whether every captured trace request uses the V1 intake protocol.

        The normalized spans do not retain their original encoding. Keep legacy
        requirements when requests are absent or include a legacy trace payload.
        """
        paths = [urllib.parse.urlsplit(request["url"]).path for request in self.requests()]
        trace_paths = [path for path in paths if path.endswith("/traces")]
        return bool(trace_paths) and all(path == "/v1.0/traces" for path in trace_paths)

    def rc_requests(self, *, post_only: bool = False):
        reqs = self.requests()
        rc_reqs = [r for r in reqs if r["url"].endswith("/v0.7/config") and (not post_only or r["method"] == "POST")]
        for r in rc_reqs:
            r["body"] = json.loads(base64.b64decode(r["body"]).decode("utf-8"))
        return rc_reqs

    def get_tracer_flares(self):
        resp = self._session.get(self._url("/test/session/tracerflares"))
        resp_json = resp.json()
        self._write_log("tracerflares", resp_json)
        return resp_json

    def get_v06_stats_requests(self) -> list[AgentRequestV06Stats]:
        raw_requests = [r for r in self.requests() if "/v0.6/stats" in r["url"]]

        agent_requests = []
        for raw in raw_requests:
            agent_requests.append(
                AgentRequestV06Stats(
                    method=raw["method"],
                    url=raw["url"],
                    headers=raw["headers"],
                    body=decode_v06_stats(base64.b64decode(raw["body"])),
                )
            )
        return agent_requests

    def wait_for_num_v06_stats(self, num: int, *, wait_loops: int = 200) -> list[AgentRequestV06Stats]:
        """Wait for at least `num` /v0.6/stats requests to be received by the test agent.

        Native client-side stats are flushed on the concentrator's bucket boundary rather than
        synchronously on flush, so callers asserting their presence must poll.
        """
        requests: list[AgentRequestV06Stats] = []
        for _ in range(wait_loops):
            requests = self.get_v06_stats_requests()
            if len(requests) >= num:
                return requests
            time.sleep(0.1)
        raise ValueError(f"Number ({num}) of /v0.6/stats requests not received, got {len(requests)}")

    def clear(self) -> None:
        # Drops recorded requests (traces, telemetry, integrations) only. Also used
        # mid-test by the clear=True helpers, so it must NOT touch the remote-config the
        # agent serves -- wiping a test's active RC mid-test would change tracer behavior
        # before the test asserts it. The pooled-reuse RC reset lives in
        # reset_remote_config(), called only between tests. Safety-critical for reuse (a
        # silent failure leaves the next test on dirty state), so surface a bad status.
        self._session.get(self._url("/test/session/clear")).raise_for_status()
        # The OTLP test-agent's clear is best-effort and can return non-2xx (e.g. 400);
        # don't fail the reset on it (matches the original fire-and-forget behavior).
        self._session.get(self._otlp_url("/test/session/clear"))

    def reset_remote_config(self) -> None:
        """Restore the served remote-config to the empty `{}` state a fresh agent has.

        Kept out of `clear()` on purpose: `clear()` is also invoked mid-test by the
        `clear=True` helpers, where wiping the active config would flip what the tracer
        polls before the test asserts on it. Only the pooled-reuse path (between tests)
        calls this, so a pooled non-snapshot test starts from a clean RC baseline --
        e.g. the dynamic-config sampling tests assert the default rate before applying
        their own RC. `/test/session/clear` does not reset RC (RemoteConfigServer
        keeps `_responses` keyed by token), and non-snapshot tests share the default
        token, so a prior test's RC would otherwise leak in.
        """
        self._session.post(self._url("/test/session/responses/config"), json={}).raise_for_status()

    def info(self):
        resp = self._session.get(self._url("/info"))

        if resp.status_code != HTTPStatus.OK:
            message = f"Test agent unexpected {resp.status_code} response: {resp.text}"
            logger.error(message)
            raise ValueError(message)

        resp_json = resp.json()
        self._write_log("info", resp_json)
        return resp_json

    def _decode_llmobs_body(self, body_b64: str) -> list[Any]:
        """Decode base64 body; handle gzip (Java), then JSON or MessagePack (Java) encoding.

        Returns a list of events (each event is a dict with 'spans'). Java can send multiple
        concatenated msgpack objects in one request; we use Unpacker to decode all of them
        (same as llm-obs test/conftest.py).
        """
        decoded = base64.b64decode(body_b64)
        if decoded[:2] == b"\x1f\x8b":
            decoded = gzip.decompress(decoded)
        # JSON (Python/Node tracer): starts with { or [
        if decoded.lstrip().startswith((b"{", b"[")):
            parsed = json.loads(decoded)
            return [parsed] if isinstance(parsed, dict) else parsed
        # MessagePack (Java tracer): binary format; may be multiple concatenated objects
        unpacker = msgpack.Unpacker(unicode_errors="replace", strict_map_key=False)
        unpacker.feed(decoded)
        return list(unpacker)

    def llmobs_requests(self) -> list[Any]:
        reqs = [
            r
            for r in self.requests()
            if r["url"].endswith("/evp_proxy/v2/api/v2/llmobs") or r["url"].endswith("/evp_proxy/v4/api/v2/llmobs")
        ]

        events = []
        for r in reqs:
            events.append(self._decode_llmobs_body(r["body"]))
        return events

    def llmobs_evaluations_requests(self) -> list[Any]:
        reqs = [
            r
            for r in self.requests()
            if r["url"].endswith("/evp_proxy/v2/api/intake/llm-obs/v1/eval-metric")
            or r["url"].endswith("/evp_proxy/v2/api/intake/llm-obs/v2/eval-metric")
        ]
        # One decoded body per request (evaluations are typically single JSON per request)
        decoded_per_request = [self._decode_llmobs_body(r["body"]) for r in reqs]
        return [events[0] for events in decoded_per_request]

    @contextlib.contextmanager
    def snapshot_context(self, token: str, ignores: list[str] | None = None):
        ignores = ignores or []
        try:
            resp = self._session.get(self._url(f"/test/session/start?test_session_token={token}"))
            resp.raise_for_status()
        except Exception as e:
            raise RuntimeError(f"Could not connect to test agent: {e}") from e
        else:
            yield self
            # Query for the results of the test.
            resp = self._session.get(
                self._url(f"/test/session/snapshot?ignores={','.join(ignores)}&test_session_token={token}")
            )
            if resp.status_code != HTTPStatus.OK:
                raise RuntimeError(resp.text)

    @contextlib.contextmanager
    def vcr_context(self, cassette_prefix: str = "", **test_params_for_cassette_prefix: Any):  # noqa: ANN401
        """Starts a VCR context manager, which will prefix all recorded cassettes from the test agent with the
        given prefix. If no prefix is provided, the test name will be used.
        """
        test_name = cassette_prefix or self._pytest_request.node.originalname

        for param, value in test_params_for_cassette_prefix.items():
            test_name += f"_{param}_{value}"

        try:
            resp = self._session.post(self._url("/vcr/test/start"), json={"test_name": test_name})
            resp.raise_for_status()
        except Exception as e:
            raise RuntimeError(f"Could not connect to test agent: {e}") from e
        else:
            yield self
            resp = self._session.post(self._url("/vcr/test/stop"))
            resp.raise_for_status()

    def wait_for_num_traces(
        self, num: int, *, clear: bool = False, wait_loops: int = 30, sort_by_start: bool = True
    ) -> list[Trace]:
        """Wait for `num` traces to be received from the test agent.

        Returns after the number of traces has been received or raises otherwise after 2 seconds of polling.

        When sort_by_start=True returned traces are sorted by the span start time to simplify assertions by knowing that
        returned traces are in the same order as they have been created.
        """
        num_received = None
        traces = []
        for _ in range(wait_loops):
            try:
                traces = self.traces(clear=False)
            except requests.exceptions.RequestException:
                pass
            else:
                num_received = len(traces)
                if num_received == num:
                    if clear:
                        self.clear()
                    if sort_by_start:
                        for trace in traces:
                            # The testagent may receive spans and trace chunks in any order,
                            # so we sort the spans by start time if needed
                            trace.sort(key=lambda x: x["start"])
                        return sorted(traces, key=lambda t: t[0]["start"])
                    return traces
            time.sleep(0.1)
        raise ValueError(f"Number ({num}) of traces not available from test agent, got {num_received}:\n{traces}")

    def wait_for_llmobs_requests(self, num: int, *, wait_loops: int = 30, sort_by_start: bool = True) -> list[Any]:
        """Wait for `num` LLMobs requests to be received from the test agent."""
        num_received = None
        llmobs_requests = []
        for _ in range(wait_loops):
            try:
                llmobs_requests = self.llmobs_requests()
            except requests.exceptions.RequestException:
                pass
            else:
                num_received = len(llmobs_requests)
                if num_received == num:
                    llmobs_events = [span for request in llmobs_requests for span in request]
                    if sort_by_start:
                        return sorted([event["spans"][0] for event in llmobs_events], key=lambda t: t["start_ns"])
                    return llmobs_events
            time.sleep(0.1)
        raise ValueError(
            f"Number ({num}) of traces not available from test agent, got {num_received}:\n{llmobs_requests}"
        )

    def wait_for_llmobs_span_events(self, num: int, *, wait_loops: int = 30, settle_loops: int = 5) -> list[Any]:
        """Wait for `num` LLMObs span events, counted across all LLMObs requests.

        Use it instead of wait_for_llmobs_requests when a test expects several span events: the tracer can send
        them in one request or in several ones.

        When `num` span events are received, the test agent is polled `settle_loops` more times, and all received
        span events are returned, sorted by start time. So an extra span event is returned too, and the caller must
        assert the exact count.
        Raises if fewer than `num` span events are received after `wait_loops` polls.
        """

        def get_span_events() -> list[Any] | None:
            try:
                llmobs_requests = self.llmobs_requests()
            except requests.exceptions.RequestException:
                return None
            return [span for request in llmobs_requests for event in request for span in event["spans"]]

        span_events: list[Any] = []
        for _ in range(wait_loops):
            span_events = get_span_events() or span_events
            if len(span_events) >= num:
                break
            time.sleep(0.1)
        else:
            raise ValueError(
                f"Number ({num}) of LLMObs span events not available from test agent, "
                f"got {len(span_events)}:\n{span_events}"
            )

        for _ in range(settle_loops):
            time.sleep(0.1)
            span_events = get_span_events() or span_events

        return sorted(span_events, key=lambda span: span["start_ns"])

    def wait_for_llmobs_evaluations_requests(self, num: int, *, wait_loops: int = 30) -> list[Any]:
        """Wait for `num` LLMobs evaluations requests to be received from the test agent."""
        num_received = None
        llmobs_evaluations_requests = []
        for _ in range(wait_loops):
            try:
                llmobs_evaluations_requests = self.llmobs_evaluations_requests()
            except requests.exceptions.RequestException:
                pass
            else:
                num_received = len(llmobs_evaluations_requests)
                if num_received == num:
                    return llmobs_evaluations_requests
            time.sleep(0.1)
        raise ValueError(
            f"""Number ({num}) of LLMobs evaluations requests not available from test agent, got {num_received}:
            {llmobs_evaluations_requests}"""
        )

    def wait_for_num_spans(
        self, num: int, *, clear: bool = False, wait_loops: int = 30, sort_by_start: bool = True
    ) -> list[Trace]:
        """Wait for `num` spans to be received from the test agent.

        Returns after the number of spans has been received or raises otherwise after 2 seconds of polling.

        When sort_by_start=True returned traces are sorted by the span start time to simplify assertions by knowing that
        returned traces are in the same order as they have been created.
        """
        num_received = None
        for _ in range(wait_loops):
            try:
                traces = self.traces(clear=False)
            except requests.exceptions.RequestException:
                pass
            else:
                num_received = 0
                for trace in traces:
                    num_received += len(trace)
                if num_received == num:
                    if clear:
                        self.clear()

                    if sort_by_start:
                        for trace in traces:
                            # The testagent may receive spans and trace chunks in any order,
                            # so we sort the spans by start time if needed
                            trace.sort(key=lambda x: x["start"])
                        return sorted(traces, key=lambda t: t[0]["start"])
                    return traces
            time.sleep(0.1)
        raise ValueError(f"Number ({num}) of spans not available from test agent, got {num_received}")

    def wait_for_num_otlp_metrics(self, num: int, *, wait_loops: int = 80) -> list[Any]:
        """Wait for `num` metrics to be received from the test agent."""
        metrics = []
        for _ in range(wait_loops):
            try:
                metrics = self.metrics()
            except requests.exceptions.RequestException:
                pass
            else:
                if len(metrics) >= num:
                    return metrics
            time.sleep(0.1)
        raise ValueError(f"Number ({num}) of metrics not available from test agent, got {len(metrics)}")

    @staticmethod
    def _otlp_metrics_fingerprint(metrics_payload: dict) -> str:
        return json.dumps(metrics_payload, sort_keys=True)

    def otlp_metrics_fingerprints(self) -> set[str]:
        """Return a fingerprint of every OTLP metrics payload received so far.

        Pass the result to `wait_for_new_otlp_metric` to ignore these payloads, because the test agent
        does not guarantee the order in which it returns them.
        """
        return {self._otlp_metrics_fingerprint(payload) for payload in self.metrics()}

    def wait_for_new_otlp_metric(self, name: str, ignored: set[str], *, wait_loops: int = 80) -> list[dict]:
        """Wait for an OTLP metrics payload containing the metric `name` that is not in `ignored`.

        Returns every received payload whose fingerprint is not in `ignored`.
        """
        for _ in range(wait_loops):
            try:
                payloads = [p for p in self.metrics() if self._otlp_metrics_fingerprint(p) not in ignored]
            except requests.exceptions.RequestException:
                pass
            else:
                if any(
                    metric["name"] == name
                    for payload in payloads
                    for resource_metrics in payload["resource_metrics"]
                    for scope_metrics in resource_metrics["scope_metrics"]
                    for metric in scope_metrics["metrics"]
                ):
                    return payloads
            time.sleep(0.1)
        raise ValueError(f"No new OTLP metrics payload containing {name} received from test agent")

    def wait_for_otlp_requests(self, path: str, *, timeout: float = 5) -> list[AgentRequest]:
        """Return requests to `path`, or an empty list when the polling window expires."""
        deadline = time.monotonic() + timeout
        while True:
            matching = [
                request for request in self.otlp_requests() if urllib.parse.urlsplit(request["url"]).path == path
            ]
            if matching or time.monotonic() >= deadline:
                return matching
            time.sleep(0.1)

    def wait_for_telemetry_event(self, event_name: str, *, clear: bool = False, wait_loops: int = 200):
        """Wait for and return the given telemetry event from the test agent."""
        for _ in range(wait_loops):
            try:
                events = self.telemetry(clear=False)
            except requests.exceptions.RequestException:
                pass
            else:
                for event in events:
                    e = self._get_telemetry_event(event, event_name)
                    if e:
                        if clear:
                            self.clear()
                        return e
            time.sleep(0.01)
        raise AssertionError(f"Telemetry event {event_name} not found")

    def wait_for_telemetry_configurations(
        self,
        *,
        service: str | None = None,
        runtime_id: str | None = None,
        clear: bool = False,
        wait_loops: int = 100,
    ) -> dict[str, list[dict[str, Any]]]:
        """Waits for and returns configurations captured in telemetry events.

        Telemetry events can be found in `app-started` or `app-client-configuration-change` events.
        Returns a dictionary where keys are configuration names and values are lists of
        configuration dictionaries, allowing for multiple entries per configuration name
        with different origins.
        """
        events: list[dict[str, Any]] = []
        configurations: dict[str, list[dict[str, Any]]] = {}
        for _ in range(wait_loops):
            with contextlib.suppress(requests.exceptions.RequestException):
                events = self.telemetry(clear=False)
            if events:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("No telemetry events were found. Ensure the application is sending telemetry events.")

        events.sort(key=lambda event: event["tracer_time"])
        for event in events:
            if runtime_id is not None and event.get("runtime_id") != runtime_id:
                continue
            if service is not None and event["application"]["service_name"] != service:
                continue
            for event_type in ["app-started", "app-client-configuration-change"]:
                telemetry_event = self._get_telemetry_event(event, event_type)
                if telemetry_event:
                    for config in telemetry_event.get("payload", {}).get("configuration", []):
                        configurations.setdefault(config["name"], []).append(config)
        for payload in configurations.values():
            payload.sort(key=lambda item: item.get("seq_id") or 0, reverse=True)
        if clear:
            self.clear()
        return configurations

    def wait_for_telemetry_runtime_id(self, *, exclude: str | None = None, wait_loops: int = 400) -> str:
        observed_runtime_ids: set[str] = set()
        for _ in range(wait_loops):
            events: list[dict[str, Any]] = []
            with contextlib.suppress(requests.exceptions.RequestException):
                events = self.telemetry(clear=False)
            events.sort(key=lambda event: event["tracer_time"], reverse=True)
            for event in events:
                telemetry_event = self._get_telemetry_event(event, "app-started")
                if telemetry_event is None:
                    continue
                runtime_id = telemetry_event.get("runtime_id") or event.get("runtime_id")
                if runtime_id is None:
                    continue
                observed_runtime_ids.add(runtime_id)
                if runtime_id != exclude:
                    return runtime_id
            time.sleep(0.01)
        raise AssertionError(f"No telemetry runtime ID found excluding {exclude}. Observed: {observed_runtime_ids}")

    def get_telemetry_config_by_origin(
        self,
        configurations: dict[str, list[dict]],
        config_name: str,
        origin: str,
        *,
        fallback_to_first: bool = False,
        return_value_only: bool = False,
    ) -> dict | str | int | bool | None:
        """Get a telemetry configuration by name and origin.

        Args:
            configurations: The dict returned by wait_for_telemetry_configurations()
            config_name: The configuration name to look for
            origin: The origin to look for (e.g., "default", "env_var", "fleet_stable_config")
            fallback_to_first: If True, return the first config if no config with the specified origin is found
            return_value_only: If True, return only the "value" field, otherwise return the full config dict

        Returns:
            The configuration dict, the value, or None depending on parameters

        """
        config_list = configurations.get(config_name, [])
        if not config_list:
            return None

        # Try to find config with the specified origin
        config = next((cfg for cfg in config_list if cfg.get("origin") == origin), None)

        # Fallback to first config if requested and no origin match found
        if config is None and fallback_to_first and config_list:
            config = config_list[0]

        if config is None:
            return None

        return config.get("value") if return_value_only else config

    def wait_for_telemetry_metrics(self, metric_name: str | None = None, *, clear: bool = False, wait_loops: int = 100):
        """Get the telemetry metrics from the test agent."""
        metrics = []

        for _ in range(wait_loops):
            for event in self.telemetry(clear=False):
                telemetry_event = self._get_telemetry_event(event, "generate-metrics")
                logger.debug("Found telemetry event: %s", telemetry_event)
                if telemetry_event is None:
                    continue
                for series in telemetry_event["payload"]["series"]:
                    if metric_name is None or series["metric"] == metric_name:
                        metrics.append(series)
                        break
            metrics.sort(key=lambda x: (x["metric"], x["tags"]))
            time.sleep(0.01)

        if clear:
            self.clear()
        return metrics

    def _get_telemetry_event(self, event: dict, request_type: str):
        """Extracts telemetry events from a message batch or returns the telemetry event if it
        matches the expected request_type and was not emitted from a sidecar.
        """
        if not event:
            return None
        if event["request_type"] == "message-batch":
            for message in event["payload"]:
                if message["request_type"] == request_type:
                    if message.get("application", {}).get("language_version") != "SIDECAR":
                        return message
        elif event["request_type"] == request_type:
            if event.get("application", {}).get("language_version") != "SIDECAR":
                return event
        return None

    def count_telemetry_events(self, event_name: str) -> int:
        """Count telemetry events of the given type, using the same logic as _get_telemetry_event.

        Handles both top-level events and events inside message-batch payloads, excluding
        sidecar-originated events.
        """
        try:
            events: list[Any] = self.telemetry(clear=False)
        except requests.exceptions.RequestException:
            return 0

        count: int = 0
        for event in events:
            if not event:
                continue
            if event.get("request_type") == event_name:
                count += int(event.get("application", {}).get("language_version") != "SIDECAR")
            elif event.get("request_type") == "message-batch":
                count += sum(
                    1
                    for message in event.get("payload", [])
                    if message.get("request_type") == event_name
                    and message.get("application", {}).get("language_version") != "SIDECAR"
                )

        return count

    def wait_for_rc_apply_state(
        self,
        product: str,
        state: RemoteConfigApplyState,
        *,
        clear: bool = False,
        wait_loops: int = 100,
        post_only: bool = False,
        config_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Wait for the given RemoteConfig apply state to be received by the test agent.

        When config_id is provided, only match config_states whose id equals config_id.
        This avoids matching stale ACKs from a prior RC update (e.g. for dotnet/php/ruby).
        """
        logger.info(f"Wait for RemoteConfig apply state {state} for product {product}")
        rc_reqs: list[Any] = []
        last_known_state: int | None = None
        for _ in range(wait_loops):
            try:
                rc_reqs = self.rc_requests(post_only=post_only)
            except requests.exceptions.RequestException:
                logger.exception("Error getting RC requests")
            else:
                # Look for the given apply state in the requests.
                logger.debug(f"Check {len(rc_reqs)} RC requests")
                for req in rc_reqs:
                    if req["body"]["client"]["state"].get("config_states") is None:
                        logger.debug("No config_states in request")
                        continue

                    for cfg_state in req["body"]["client"]["state"]["config_states"]:
                        if cfg_state["product"] != product:
                            logger.debug(f"Product {cfg_state['product']} does not match {product}")
                        elif cfg_state["apply_state"] != state.value:
                            if last_known_state != cfg_state["apply_state"]:
                                # this condition prevent to spam logs, because the last known state
                                # will probably be the same as the current state
                                last_known_state = cfg_state["apply_state"]
                                logger.debug(f"Apply state {cfg_state['apply_state']} does not match {state}")
                        elif config_id and str(cfg_state.get("id")) != str(config_id):
                            logger.debug(f"Config state id {cfg_state.get('id')!r} does not match {config_id!r}")
                        else:
                            logger.info(f"Found apply state {state} for product {product}")
                            if clear:
                                self.clear()
                            return cfg_state
            time.sleep(0.01)
        raise AssertionError(f"No RemoteConfig apply status found, got requests {rc_reqs}")

    def wait_for_rc_capabilities(self, wait_loops: int = 100) -> set[Capabilities]:
        """Wait for RC capabilities to be reported by the tracer and return the most recent set seen.

        The tracer's RC capabilities bitmask is monotonically increasing: capabilities are added
        as products start but never removed. Earlier requests may therefore carry a partial set
        (e.g. only AppSec capabilities, before APM capabilities are registered). Using the most
        recent non-empty request gives the fullest picture of what the tracer actually supports.
        """
        for _ in range(wait_loops):
            try:
                rc_reqs = self.rc_requests()
            except requests.exceptions.RequestException:
                pass
            else:
                # Walk all requests newest-first and return the first (most recent) non-empty set.
                for req in reversed(rc_reqs):
                    raw_caps = req["body"]["client"].get("capabilities")
                    if not raw_caps:
                        continue

                    # Capabilities can be a base64 encoded string or an array of numbers. This is due
                    # to the Go json library used in the trace agent accepting and being able to decode
                    # both: https://go.dev/play/p/fkT5Q7GE5VD
                    decoded_capabilities = bytes(raw_caps) if isinstance(raw_caps, list) else base64.b64decode(raw_caps)

                    int_capabilities = int.from_bytes(decoded_capabilities, byteorder="big")

                    if int_capabilities >= (1 << 64):
                        raise AssertionError(f"RemoteConfig capabilities should only use 64 bits, {int_capabilities}")

                    valid_bits = sum(1 << c for c in Capabilities)
                    if int_capabilities & ~valid_bits != 0:
                        raise AssertionError(
                            f"RC capabilities contains unknown bits: {bin(int_capabilities & ~valid_bits)}"
                        )

                    capabilities_seen = remoteconfig.human_readable_capabilities(int_capabilities)
                    if capabilities_seen:
                        return capabilities_seen
            time.sleep(0.01)
        raise AssertionError("RemoteConfig capabilities were empty")

    def assert_rc_capabilities(self, expected_capabilities: set[Capabilities], wait_loops: int = 100) -> None:
        """Assert that the tracer reports all expected RC capabilities, polling up to wait_loops cycles."""
        seen_capabilities = self.wait_for_rc_capabilities(wait_loops)
        missing_capabilities = expected_capabilities.difference(seen_capabilities)
        if missing_capabilities:
            raise AssertionError(
                f"RemoteConfig capabilities missing: {missing_capabilities}; seen: {seen_capabilities}"
            )

    def wait_for_tracer_flare(self, case_id: str | None = None, *, clear: bool = False, wait_loops: int = 100):
        """Wait for the tracer-flare to be received by the test agent."""
        for _ in range(wait_loops):
            try:
                tracer_flares = self.get_tracer_flares()
            except requests.exceptions.RequestException:
                pass
            else:
                # Look for the given case_id in the tracer-flares.
                for tracer_flare in tracer_flares:
                    if case_id is None or tracer_flare["case_id"] == case_id:
                        if clear:
                            self.clear()
                        return tracer_flare
            time.sleep(0.01)
        raise AssertionError("No tracer-flare received")

    def logs(self) -> list[Any]:
        url = self._otlp_url("/test/session/logs")
        resp = self._session.get(url)
        return cast("list[Any]", resp.json())

    def wait_for_num_log_payloads(self, num: int, wait_loops: int = 30) -> list[Any]:
        """Wait for `num` logs to be received from the test agent."""
        for _ in range(wait_loops):
            logs = self.logs()
            if len(logs) >= num:
                return logs
            time.sleep(0.1)
        raise ValueError(f"Number {num} of logs not available from test agent, got {len(logs)}")

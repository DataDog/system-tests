"""Exercise the rejection injector and prove the diagnostic oracle rejects regressions."""

import ast
import asyncio
import os
from types import SimpleNamespace
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.parametric.test_ffe.evp_rejection import (
    assert_credential_diagnostics,
    evp_error_telemetry,
    telemetry_messages,
)
from utils import features, pytest, scenarios
from utils.docker_fixtures._test_agent import _FFE_INTAKE_COMMAND


def _diagnostics() -> str:
    return "\n".join(
        f"[{level}] Feature Flags {path} {message}"
        for path in ("api/v2/exposures", "api/v2/flagevaluation")
        for level, message in (
            ("WRN", "Agent rejected HTTP 403. Check the API key. https://docs.datadoghq.com/feature_flags/"),
            ("DBG", "batch dropped: Agent returned HTTP 403"),
        )
    )


@scenarios.test_the_test
@features.not_reported
@pytest.mark.parametrize("status", [200, 400, 401, 403, 407, 413])
def test_injector_records_requests_and_preserves_other_routes(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEM_TESTS_FFE_INTAKE_STATUS", str(status))
    received: list[tuple[str, bytes]] = []

    async def record(request: web.Request) -> web.Response:
        received.append((request.path, await request.read()))
        return web.json_response({"recorded": True})

    def make_app(**_kwargs: object) -> web.Application:
        app = web.Application()
        app["agent"] = SimpleNamespace(_forward_endpoints=[], handle_evp_proxy_v2_api_v2_exposures=record)
        app.router.add_post("/evp_proxy/v2/api/v2/exposures", record)
        app.router.add_post("/v0.7/config", record)
        app.router.add_post("/telemetry/proxy/api/v2/apmtelemetry", record)
        return app

    # Exercise the production command's app factory with real aiohttp routing and
    # middleware, replacing only the pinned agent's recording implementation.
    factory = next(node for node in ast.parse(_FFE_INTAKE_COMMAND).body if isinstance(node, ast.FunctionDef))
    namespace: dict[str, Any] = {"os": os, "web": web, "make_app": make_app}
    exec(compile(ast.Module(body=[factory], type_ignores=[]), "ffe-intake-command", "exec"), namespace)  # noqa: S102

    async def exercise() -> None:
        async with TestClient(TestServer(namespace["make_ffe_app"]())) as client:
            paths = [
                f"/evp_proxy/{version}/api/v2/{signal}"
                for version in ("v2", "v4")
                for signal in ("exposures", "flagevaluation")
            ]
            for path in paths:
                response = await client.post(path, data=b"real-sdk-payload")
                assert response.status == status
            for path in ("/v0.7/config", "/telemetry/proxy/api/v2/apmtelemetry"):
                response = await client.post(path, data=b"control")
                assert response.status == 200
                assert await response.json() == {"recorded": True}
            assert received == [(path, b"real-sdk-payload") for path in paths] + [
                ("/v0.7/config", b"control"),
                ("/telemetry/proxy/api/v2/apmtelemetry", b"control"),
            ]

    asyncio.run(exercise())


@scenarios.test_the_test
@features.not_reported
@pytest.mark.parametrize(
    "mutation",
    ["none", "missing-signal-warning", "duplicate-warning", "wrong-status", "error-level", "missing-debug"],
)
def test_credential_diagnostic_oracle(mutation: str) -> None:
    logs = _diagnostics()
    if mutation == "missing-signal-warning":
        logs = "\n".join(line for line in logs.splitlines() if not ("flagevaluation" in line and "[WRN]" in line))
    elif mutation == "duplicate-warning":
        logs += "\n" + logs.splitlines()[0]
    elif mutation == "wrong-status":
        logs = logs.replace("403", "401")
    elif mutation == "error-level":
        logs = logs.replace("[WRN]", "[ERR]")
    elif mutation == "missing-debug":
        logs = "\n".join(line for line in logs.splitlines() if "[DBG]" not in line)
    if mutation == "none":
        assert_credential_diagnostics(logs, 403)
    else:
        with pytest.raises(AssertionError):
            assert_credential_diagnostics(logs, 403)


@scenarios.test_the_test
@features.not_reported
@pytest.mark.parametrize("batched", [False, True])
def test_telemetry_oracle_sees_both_feature_flags_templates(*, batched: bool) -> None:
    errors = [
        {"message": "Feature Flags credential failure", "level": "ERROR"},
        {"message": "FeatureFlags flagevaluation Agent request rejected as invalid", "level": "ERROR"},
    ]
    messages: list[dict[str, Any]] = [
        {"request_type": "logs", "payload": {"logs": [*errors, {"message": "unrelated", "level": "ERROR"}]}},
        {"request_type": "app-closing"},
    ]
    events: list[dict[str, Any]] = [{"request_type": "message-batch", "payload": messages}] if batched else messages
    assert telemetry_messages(events) == messages
    assert evp_error_telemetry(events) == errors
    assert evp_error_telemetry([{"request_type": "app-closing"}]) == []

"""The Python rules-fetch adapter isolates SDK execution and preserves failures."""

import json
import os
from pathlib import Path
import subprocess
import sys
import ssl
from unittest.mock import patch

import requests
from cryptography import x509

from utils import pytest, scenarios
from utils.build.docker.python.parametric.apm_test_client import ffe_rules_configuration as probe
from utils.mocked_backend import MockedBackendServer
from utils._context.containers import MockedBackendContainer
from utils.mocked_backend._tls import generate_certificate
from utils.parametric.ffe import RULES_HOSTS


@scenarios.test_the_test
def test_rules_fetch_child_is_isolated_and_keeps_tls_settings() -> None:
    with (
        patch.dict(os.environ, {"PYTHONPATH": "private-bootstrap", "SSL_CERT_FILE": "/tmp/test-ca.pem"}),
        patch.object(
            probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout='{"wire":"x"}')
        ) as run,
    ):
        assert probe.invoke({"env": "test"}) == {"wire": "x"}
    command = run.call_args.args[0]
    assert command[:2] == [sys.executable, "-I"]
    assert Path(command[2]) == Path(probe.__file__).resolve()
    assert json.loads(command[3]) == {"env": "test"}
    assert run.call_args.kwargs["timeout"] == 10
    assert run.call_args.kwargs["check"] is True
    assert "PYTHONPATH" not in run.call_args.kwargs["env"]
    assert run.call_args.kwargs["env"]["SSL_CERT_FILE"] == "/tmp/test-ca.pem"


@scenarios.test_the_test
@pytest.mark.parametrize("stdout", ["[]", "not-json"])
def test_rules_fetch_rejects_invalid_child_output(stdout: str) -> None:
    with (
        patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=stdout)),
        pytest.raises(ValueError),
    ):
        probe.invoke({"env": "test"})


@scenarios.test_the_test
@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("python", 10), subprocess.CalledProcessError(1, "python")])
def test_rules_fetch_preserves_process_failures(error: subprocess.SubprocessError) -> None:
    with patch.object(probe.subprocess, "run", side_effect=error), pytest.raises(type(error)):
        probe.invoke({"env": "test"})


@scenarios.test_the_test
def test_remote_rules_request_capture_excludes_its_controls() -> None:
    server = MockedBackendServer(port=0)
    try:
        client = server.client
        assert client.ffe_get_requests() == []
        client.ffe_set_response("valid", response_format="protobuf")
        response = requests.get(
            f"{server.base_url}/api/v2/feature-flagging/config/rules-based/client?dd_env=test",
            headers={"Accept": "application/protobuf", "dd-client-token": "test-token"},
            timeout=5,
        )
        assert response.status_code == 200
        captured = client.ffe_get_requests()
        assert captured == server.ffe_get_requests()
        assert len(captured) == 1
        assert captured[0]["headers"]["dd-client-token"] == "test-token"
        assert client.ffe_get_requests() == captured
        client.ffe_reset()
        assert client.ffe_get_requests() == []
    finally:
        server.close()


@scenarios.test_the_test
def test_staging_rules_hostnames_are_covered_by_the_trusted_mock_certificate() -> None:
    certificate, _ = generate_certificate(MockedBackendServer.tls_hostnames)
    names = x509.load_pem_x509_certificate(certificate).extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert set(RULES_HOSTS).issubset(names.value.get_values_for_type(x509.DNSName))
    server = MockedBackendServer(port=0, tls=True)
    try:
        # This is certificate verification with the CA, not verify=False.
        response = requests.get(
            f"{server.base_url}/system-tests/ffe/requests", verify=MockedBackendContainer.tls_ca_file, timeout=5
        )
        assert response.status_code == 200
        assert response.json() == {"requests": []}
        assert ssl.create_default_context(cafile=MockedBackendContainer.tls_ca_file).verify_mode == ssl.CERT_REQUIRED
    finally:
        server.close()

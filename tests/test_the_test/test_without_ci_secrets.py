"""Tests of utils/ci/without_ci_secrets.sh, that runs system-tests commands without the secrets of the CI job.

DDCI_TOKEN_REGISTRY is read by the docker credential helper "ci" (docker-credential-ci, in the CI image) to
authenticate to registry.ddbuild.io. The wrapper must keep it out of the command environment (the test runner
fails in CI if it finds a secret there), while docker clients run by the command still authenticate the same way.
"""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import time

from utils import pytest
from utils import scenarios


WRAPPER = str(Path("utils/ci/without_ci_secrets.sh").resolve())

DDCI_VARIABLES = {
    "DDCI_CONVERT_TO_TICINO_TOKENS": "sentinel-flag-value",
    "DDCI_TOKEN_GITRETRIEVER": "sentinel-not-a-secret-1",
}

REGISTRIES = ("registry.ddbuild.io", "registry-staging.ddbuild.io")
ECR_REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"
STATIC_REGISTRY = "static.example.com"

# A fake docker-credential-ci, with the contract of the real one: the token is read from DDCI_TOKEN_REGISTRY
FAKE_HELPER = textwrap.dedent(
    """
    import json, os, sys
    if sys.argv[1:] != ["get"]:
        sys.exit("not implemented")
    server_url = sys.stdin.read().strip()
    token = os.environ.get("DDCI_TOKEN_REGISTRY")
    if not token:
        sys.exit("docker-credential-ci: DDCI_TOKEN_REGISTRY is not set")
    print(json.dumps({"ServerURL": server_url, "Username": "Bearer", "Secret": token}))
    """
)

# Run by the wrapper: resolve the credentials like docker clients do (docker-py, used by the test runner)
RESOLVE_CREDENTIALS = textwrap.dedent(
    """
    import json, os, stat, sys
    from docker import auth

    config = auth.load_config()
    result = {"registries": {}}
    for registry in sys.argv[2:]:
        authconfig = auth.resolve_authconfig(config, registry) or {}
        result["registries"][registry] = [authconfig.get("username") or authconfig.get("Username"),
                                          authconfig.get("password") or authconfig.get("Password")]
    result["cred_helpers"] = dict(config.cred_helpers)
    result["ddci_variables"] = sorted(name for name in os.environ if name.startswith("DDCI_"))
    result["docker_config"] = os.environ.get("DOCKER_CONFIG")
    result["caller_variable"] = os.environ.get("CALLER_VARIABLE")
    if result["docker_config"]:
        folder = result["docker_config"]
        result["folder_mode"] = oct(stat.S_IMODE(os.stat(folder).st_mode))
        result["config_mode"] = oct(stat.S_IMODE(os.stat(os.path.join(folder, "config.json")).st_mode))
        result["buildx_is_link"] = os.path.islink(os.path.join(folder, "buildx"))
        # the command may create builders: it must land in the caller's docker config
        with open(os.path.join(folder, "buildx", "created_by_command"), "w") as f:
            f.write("ok")
    with open(sys.argv[1], "w") as f:
        json.dump(result, f)
    sys.exit(int(os.environ.get("EXIT_CODE", "0")))
    """
)


def _docker_home(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A HOME with the docker config of the CI image, and a fake docker-credential-ci in PATH"""
    home = tmp_path / "home"
    docker_folder = home / ".docker"
    (docker_folder / "buildx").mkdir(parents=True)
    (docker_folder / "buildx" / "current").write_text("existing builder state")
    (docker_folder / "contexts").mkdir()

    config = {
        "auths": {STATIC_REGISTRY: {"auth": "dXNlcjpwYXNz"}},  # user:pass
        "credHelpers": {REGISTRIES[0]: "ci", REGISTRIES[1]: "ci", ECR_REGISTRY: "ecr-login"},
    }
    (docker_folder / "config.json").write_text(json.dumps(config))

    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    helper = bin_folder / "docker-credential-ci"
    helper.write_text(f"#!{sys.executable}\n{FAKE_HELPER}")
    helper.chmod(0o755)

    env = {
        "HOME": str(home),
        "PATH": f"{bin_folder}:/usr/bin:/bin",
        "PYTHONPATH": str(Path.cwd()),
        "CALLER_VARIABLE": "kept",
    }
    return home, env


def _resolve(env: dict[str, str], output: Path, *, wrapped: bool) -> subprocess.CompletedProcess:
    command = [sys.executable, "-c", RESOLVE_CREDENTIALS, str(output), *REGISTRIES, STATIC_REGISTRY]
    if wrapped:
        command = [WRAPPER, *command]
    return subprocess.run(command, env=env, text=True, capture_output=True, check=False)


TOKEN_VARIANTS = [
    "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJzeXN0ZW0tdGVzdHMifQ.c2lnbmF0dXJl",  # JWT (Ticino signed)
    "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0In0=.c2ln==",  # base64 padding
    "Bearer eyJhbGciOiJSUzI1NiJ9.e30.c2ln",  # starts like an authorization header
    "token:with:colons",  # the auth entry is "Bearer:<token>": only the first colon separates
    'token-with-"quotes"-and-\\backslash',  # must stay valid JSON
]


@scenarios.test_the_test
@pytest.mark.parametrize("token", TOKEN_VARIANTS, ids=["jwt", "padding", "bearer-prefix", "colons", "json-chars"])
def test_registry_credentials_are_kept_for_docker(tmp_path: Path, token: str):
    home, env = _docker_home(tmp_path)
    config_before = (home / ".docker" / "config.json").read_text()
    env |= DDCI_VARIABLES | {"DDCI_TOKEN_REGISTRY": token}

    # reference: what docker clients resolve without the wrapper, with the helper reading the environment
    reference = tmp_path / "reference.json"
    assert _resolve(env, reference, wrapped=False).returncode == 0
    expected = json.loads(reference.read_text())["registries"]
    assert expected[REGISTRIES[0]] == ["Bearer", token]

    wrapped = tmp_path / "wrapped.json"
    result = _resolve(env | {"EXIT_CODE": "7"}, wrapped, wrapped=True)
    data = json.loads(wrapped.read_text())

    assert result.returncode == 7, result.stderr  # exit code of the command
    assert token not in result.stdout + result.stderr

    assert data["registries"] == expected  # same credentials, the helper is not used anymore
    assert data["ddci_variables"] == []
    assert data["caller_variable"] == "kept"

    # private copy of the docker config, removed at the end
    assert data["folder_mode"] == "0o700"
    assert data["config_mode"] == "0o600"
    assert not Path(data["docker_config"]).exists()

    # the caller's docker config is unchanged, and still used for anything else
    assert (home / ".docker" / "config.json").read_text() == config_before
    assert data["buildx_is_link"]
    assert (home / ".docker" / "buildx" / "created_by_command").read_text() == "ok"


@scenarios.test_the_test
def test_other_credential_helpers_are_unchanged(tmp_path: Path):
    _, env = _docker_home(tmp_path)
    env |= {"DDCI_TOKEN_REGISTRY": TOKEN_VARIANTS[0]}
    output = tmp_path / "output.json"

    assert _resolve(env, output, wrapped=True).returncode == 0

    data = json.loads(output.read_text())
    assert data["cred_helpers"] == {ECR_REGISTRY: "ecr-login"}  # only the "ci" helper is replaced
    assert data["registries"][STATIC_REGISTRY] == ["user", "pass"]  # existing static credentials are kept


@scenarios.test_the_test
def test_without_ddci_helper_the_token_is_only_removed(tmp_path: Path):
    home, env = _docker_home(tmp_path)
    (home / ".docker" / "config.json").write_text(json.dumps({"credHelpers": {ECR_REGISTRY: "ecr-login"}}))
    env |= DDCI_VARIABLES | {"DDCI_TOKEN_REGISTRY": TOKEN_VARIANTS[0], "EXIT_CODE": "3"}
    output = tmp_path / "output.json"

    result = _resolve(env, output, wrapped=True)
    data = json.loads(output.read_text())

    assert result.returncode == 3
    assert data["ddci_variables"] == []
    assert data["docker_config"] is None  # no private docker config
    assert data["caller_variable"] == "kept"


@scenarios.test_the_test
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signals_are_forwarded_and_the_private_config_removed(tmp_path: Path, signum: signal.Signals):
    _, env = _docker_home(tmp_path)
    env |= {"DDCI_TOKEN_REGISTRY": TOKEN_VARIANTS[0]}
    ready = tmp_path / "ready"

    # handles the signal, and exits with a specific exit code
    command = textwrap.dedent(
        f"""
        import os, signal, sys, time
        signal.signal({int(signum)}, lambda *_: sys.exit(42))
        with open({str(ready)!r}, "w") as f:
            f.write(os.environ["DOCKER_CONFIG"])
        time.sleep(60)
        sys.exit(1)
        """
    )
    process = subprocess.Popen([WRAPPER, sys.executable, "-c", command], env=env)
    try:
        for _ in range(100):
            if ready.exists() and ready.read_text():
                break
            time.sleep(0.1)
        private_docker_config = Path(ready.read_text())
        assert private_docker_config.exists()

        process.send_signal(signum)
        assert process.wait(timeout=30) == 42
    finally:
        process.kill()

    assert not private_docker_config.exists()


@scenarios.test_the_test
def test_ddci_variables_do_not_fail_the_strict_runner():
    """Same boundary as the GitLab jobs: <wrapper> ./run.sh, in CI, with the variables injected by DDCI"""
    hidden = ("CI", "GITHUB_ACTIONS", "GITLAB_CI")
    env = {name: value for name, value in os.environ.items() if name not in hidden and not name.startswith("DDCI_")}
    env |= {"CI": "true", "GITLAB_CI": "true", "DDCI_TOKEN_REGISTRY": "sentinel-not-a-secret-2"} | DDCI_VARIABLES

    result = subprocess.run(
        [WRAPPER, "./run.sh", "MOCK_THE_TEST", "--collect-only"], env=env, text=True, capture_output=True, check=False
    )

    output = result.stdout + result.stderr
    assert "look like secrets" not in output, output
    assert result.returncode == 0, output


@scenarios.test_the_test
def test_private_config_is_not_readable_by_others(tmp_path: Path):
    """The umask of the caller must not loosen the permissions of the copied credentials"""
    _, env = _docker_home(tmp_path)
    env |= {"DDCI_TOKEN_REGISTRY": TOKEN_VARIANTS[0]}
    output = tmp_path / "output.json"

    result = subprocess.run(
        [
            "/bin/sh",
            "-c",
            'umask 000; exec "$@"',
            "sh",
            WRAPPER,
            sys.executable,
            "-c",
            RESOLVE_CREDENTIALS,
            str(output),
        ],
        env=env,
        check=False,
    )

    assert result.returncode == 0
    data = json.loads(output.read_text())
    assert data["folder_mode"] == "0o700"
    assert data["config_mode"] == "0o600"

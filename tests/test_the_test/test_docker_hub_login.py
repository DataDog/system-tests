import os
from pathlib import Path
import subprocess

from utils import pytest, scenarios

SCRIPT = Path(__file__).resolve().parents[2] / "utils" / "scripts" / "docker-hub-login.sh"
CLOUDFLARE = (
    'Error response from daemon: Get "https://registry-1.docker.io/v2/": 403 Forbidden: <title>Just a moment...</title>'
)


def _run(tmp_path: Path, answers: list[tuple[int, str]], **env: str) -> tuple[subprocess.CompletedProcess[str], int]:
    """Run the script with a fake `docker` answering each `docker login` call with the next (exit code, output)."""
    for i, (code, output) in enumerate(answers, 1):
        (tmp_path / f"answer{i}").write_text(f"{code}\n{output}\n")
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'n=$(( $(cat "$STATE/count" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STATE/count"\n'
        'cat > "$STATE/stdin$n"\n'
        '{ read -r code; cat; } < "$STATE/answer$n" >&2; exit "$code"\n'
    )
    fake.chmod(0o755)
    result = subprocess.run(
        [str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}",
            "STATE": str(tmp_path),
            "DOCKER_HUB_LOGIN_DELAYS": "0 0 0",
            "DOCKER_LOGIN": "user",
            "DOCKER_LOGIN_PASS": "token",
            **env,
        },
    )
    count_file = tmp_path / "count"
    return result, int(count_file.read_text()) if count_file.exists() else 0


@scenarios.test_the_test
class Test_DockerHubLogin:
    def test_success(self, tmp_path: Path):
        result, calls = _run(tmp_path, [(0, "Login Succeeded")])
        assert result.returncode == 0
        assert calls == 1
        assert (tmp_path / "stdin1").read_text() == "token"  # through stdin, never on the command line

    def test_cloudflare_challenge_is_retried(self, tmp_path: Path):
        result, calls = _run(tmp_path, [(1, CLOUDFLARE), (1, "429 Too Many Requests"), (0, "Login Succeeded")])
        assert result.returncode == 0
        assert calls == 3

    def test_retries_are_bounded(self, tmp_path: Path):
        result, calls = _run(tmp_path, [(1, CLOUDFLARE)] * 6)
        assert result.returncode == 1
        assert calls == 4

    def test_wrong_credentials_fail_fast(self, tmp_path: Path):
        result, calls = _run(tmp_path, [(1, "Error response from daemon: incorrect username or password")])
        assert result.returncode == 1
        assert calls == 1

    @pytest.mark.parametrize("missing", ["DOCKER_LOGIN", "DOCKER_LOGIN_PASS"])
    def test_missing_credentials(self, tmp_path: Path, missing: str):
        result, calls = _run(tmp_path, [(0, "Login Succeeded")], **{missing: ""})
        assert result.returncode == 1
        assert calls == 0

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

from utils import scenarios

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / ".github/actions/pull_images/main.sh"

CLOUDFLARE_HTML = (
    "Image datadog/system-tests:proxy-v1 Error Head "
    '"https://registry-1.docker.io/v2/datadog/system-tests/manifests/proxy-v1": '
    'denied: <!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title>'
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script></head></html>'
)
CLOUDFLARE_WAF_HTML = (
    'Error response from daemon: Head "https://registry-1.docker.io/v2/datadog/agent/manifests/latest": '
    "denied: <!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head></html>"
)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _write_outcomes(state_dir: Path, kind: str, outcomes: list[tuple[int, str]]) -> None:
    for index, (code, output) in enumerate(outcomes, start=1):
        (state_dir / f"{kind}_{index}.code").write_text(str(code), encoding="utf-8")
        (state_dir / f"{kind}_{index}.out").write_text(output, encoding="utf-8")


def _run_pull_images(
    tmp_path: Path,
    *,
    login_outcomes: list[tuple[int, str]] | None = None,
    pull_outcomes: list[tuple[int, str]] | None = None,
    credentials: tuple[str, str] | None = None,
    github_actions: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """Run `.github/actions/pull_images/main.sh` with stubbed `docker`, `timeout`, and `sleep` binaries."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    docker_calls_log = state_dir / "docker_calls.log"
    sleep_calls_log = state_dir / "sleep_calls.log"
    _write_outcomes(state_dir, "login", login_outcomes or [])
    _write_outcomes(state_dir, "pull", pull_outcomes or [])

    _write_executable(
        bin_dir / "timeout",
        '#!/usr/bin/env bash\nshift\nexec "$@"\n',
    )
    _write_executable(
        bin_dir / "sleep",
        f'#!/usr/bin/env bash\necho "$1" >> "{sleep_calls_log}"\n',
    )
    _write_executable(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
set -euo pipefail
state_dir="{state_dir}"
printf '%s\\n' "$*" >> "{docker_calls_log}"
kind="pull"
if [ "${{1:-}}" = "login" ]; then
  kind="login"
fi
count_file="${{state_dir}}/${{kind}}.count"
count=0
if [ -f "${{count_file}}" ]; then
  count="$(cat "${{count_file}}")"
fi
count=$((count + 1))
printf '%s' "${{count}}" > "${{count_file}}"
code_file="${{state_dir}}/${{kind}}_${{count}}.code"
out_file="${{state_dir}}/${{kind}}_${{count}}.out"
if [ ! -f "${{code_file}}" ]; then
  exit 0
fi
if [ -s "${{out_file}}" ]; then
  cat "${{out_file}}"
  printf '\\n'
fi
exit "$(cat "${{code_file}}")"
""",
    )

    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    if credentials is not None:
        env["DOCKERHUB_USERNAME"], env["DOCKERHUB_TOKEN"] = credentials
    if github_actions:
        env["GITHUB_ACTIONS"] = "true"

    result = subprocess.run(
        ["/usr/bin/env", "bash", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
    )

    docker_calls = docker_calls_log.read_text(encoding="utf-8").splitlines() if docker_calls_log.is_file() else []
    sleep_calls = sleep_calls_log.read_text(encoding="utf-8").splitlines() if sleep_calls_log.is_file() else []
    return result, docker_calls, sleep_calls


@scenarios.test_the_test
class Test_PullImages:
    def test_persistent_cloudflare_challenge_stops_early_without_credentials(self, tmp_path: Path) -> None:
        """Repeated Cloudflare bot challenges fail after 3 attempts instead of burning 16 attempts (~59m)."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            pull_outcomes=[(1, CLOUDFLARE_HTML)] * 5,
            github_actions=True,
        )

        assert result.returncode == 1
        assert len(docker_calls) == 3
        assert sleep_calls == ["10", "20"]
        assert "Docker Hub credentials not provided, skipping Docker Hub login" in result.stdout
        assert (
            "::error::Running docker compose pull failed after 3 consecutive Cloudflare bot challenges."
            in result.stdout
        )
        assert "DOCKERHUB_USERNAME and DOCKERHUB_TOKEN" in result.stdout

    def test_persistent_cloudflare_challenge_with_credentials_skips_relogin(self, tmp_path: Path) -> None:
        """A Cloudflare HTML 403 (`denied:`) does not trigger Docker Hub re-login and omits the missing-creds hint."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            login_outcomes=[(0, "Login Succeeded")],
            pull_outcomes=[(1, CLOUDFLARE_WAF_HTML)] * 5,
            credentials=("dd-ci", "test-value"),
        )

        assert result.returncode == 1
        assert docker_calls == [
            "login --username dd-ci --password-stdin",
            "compose --progress plain pull",
            "compose --progress plain pull",
            "compose --progress plain pull",
        ]
        assert sleep_calls == ["10", "20"]
        assert "Running docker compose pull failed after 3 consecutive Cloudflare bot challenges." in result.stdout
        assert "DOCKERHUB_USERNAME and DOCKERHUB_TOKEN" not in result.stdout

    def test_transient_cloudflare_challenge_retries_and_succeeds(self, tmp_path: Path) -> None:
        """A one-off Cloudflare challenge is still retried and succeeds when the next attempt clears."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            pull_outcomes=[(1, CLOUDFLARE_HTML), (1, CLOUDFLARE_HTML), (0, "Pulled")],
        )

        assert result.returncode == 0
        assert len(docker_calls) == 3
        assert sleep_calls == ["10", "20"]

    def test_non_cloudflare_error_resets_cloudflare_counter(self, tmp_path: Path) -> None:
        """Only consecutive Cloudflare challenges trigger early termination."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            pull_outcomes=[
                (1, CLOUDFLARE_HTML),
                (1, CLOUDFLARE_HTML),
                (1, "net/http: TLS handshake timeout"),
                (1, CLOUDFLARE_HTML),
                (1, CLOUDFLARE_HTML),
                (0, "Pulled"),
            ],
        )

        assert result.returncode == 0
        assert len(docker_calls) == 6
        assert sleep_calls == ["10", "20", "40", "80", "160"]

    def test_registry_auth_error_still_triggers_relogin(self, tmp_path: Path) -> None:
        """Non-Cloudflare registry auth errors keep triggering Docker Hub re-login before the next attempt."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            login_outcomes=[(0, "Login Succeeded"), (0, "Login Succeeded")],
            pull_outcomes=[(1, "unauthorized: authentication required"), (0, "Pulled")],
            credentials=("dd-ci", "test-value"),
        )

        assert result.returncode == 0
        assert docker_calls == [
            "login --username dd-ci --password-stdin",
            "compose --progress plain pull",
            "login --username dd-ci --password-stdin",
            "compose --progress plain pull",
        ]
        assert sleep_calls == ["10"]

    def test_cloudflare_challenge_on_login_stops_early(self, tmp_path: Path) -> None:
        """Cloudflare challenges returned by `docker login` are also capped at 3 consecutive attempts."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            login_outcomes=[(1, CLOUDFLARE_HTML)] * 5,
            credentials=("dd-ci", "test-value"),
        )

        assert result.returncode == 1
        assert len(docker_calls) == 3
        assert sleep_calls == ["10", "20"]
        assert "Logging in to Docker Hub failed after 3 consecutive Cloudflare bot challenges." in result.stdout

    def test_wrong_credentials_still_fails_immediately(self, tmp_path: Path) -> None:
        """Rejected credentials remain non-retryable and fail on the first attempt."""
        result, docker_calls, sleep_calls = _run_pull_images(
            tmp_path,
            login_outcomes=[(1, "Error response from daemon: incorrect username or password")],
            credentials=("dd-ci", "invalid-value"),
        )

        assert result.returncode == 1
        assert len(docker_calls) == 1
        assert sleep_calls == []
        assert "non-retryable error: incorrect username or password" in result.stdout

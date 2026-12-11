from __future__ import annotations

import os
import shutil
from pathlib import Path
import subprocess

from utils import pytest, scenarios


SCRIPT = Path("utils/scripts/load-binary.sh")
C_LIBRARY_PROD_IMAGE = "install.datadoghq.com/apm-library-c-package:latest"
C_INJECTOR_PROD_IMAGE = "install.datadoghq.com/apm-inject-package:latest"
C_LIBRARY_SHA = "1" * 40
C_INJECTOR_SHA = "2" * 40


def _write_executable(path: Path, contents: str) -> None:
    path.write_text(contents, encoding="utf-8")
    path.chmod(0o755)


def _run_loader(
    tmp_path: Path,
    version: str,
    *,
    target: str = "c",
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    binaries_dir = tmp_path / "binaries"
    bin_dir.mkdir()
    binaries_dir.mkdir()

    _write_executable(
        bin_dir / "curl",
        f"""#!/usr/bin/env bash
set -eu
url="${{!#}}"
printf '%s\\n' "$url" >> "$CURL_CALLS"
if [[ "${{MISSING_BRANCH:-}}" != "" && "$url" == *"${{MISSING_BRANCH}}"* ]]; then
    exit 22
fi
if [[ "$url" == *"DataDog/dd-trace-c"* ]]; then
    response='{{"commit":{{"sha":"{C_LIBRARY_SHA}"}}}}'
else
    response='{{"commit":{{"sha":"{C_INJECTOR_SHA}"}}}}'
fi
previous=
for argument in "$@"; do
    if [[ "$previous" == "--output" ]]; then
        # branch lookups are written to a file too (curl_get), downloads get their URL as content
        if [[ "$url" == *"/branches/"* ]]; then
            printf '%s\\n' "$response" > "$argument"
        else
            printf '%s\\n' "$url" > "$argument"
        fi
        exit 0
    fi
    previous="$argument"
done
printf '%s\\n' "$response"
""",
    )
    _write_executable(
        bin_dir / "docker",
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$DOCKER_CALLS"
if [[ "${FAIL_IMAGE:-}" != "" && "$*" == *"$FAIL_IMAGE"* ]]; then
    exit 1
fi
""",
    )

    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "BINARIES_DIR": str(binaries_dir),
        "CURL_CALLS": str(tmp_path / "curl-calls"),
        "DOCKER_CALLS": str(tmp_path / "docker-calls"),
    }
    env.pop("LIBRARY_TARGET_BRANCH", None)
    env.pop("AUTO_INJECT_TARGET_BRANCH", None)
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), target, version],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


@scenarios.test_the_test
class Test_LoadBinaryC:
    def test_native_library_is_loaded_by_auto_inject(self) -> None:
        dockerfile = Path("utils/build/docker/c/perl-mojolicious.Dockerfile").read_text(encoding="utf-8")
        launcher = Path("utils/build/docker/c/perl-mojolicious/app.sh").read_text(encoding="utf-8")

        assert "DD_INJECT_NATIVE=always" in dockerfile
        assert "DD_TRACE_HOOK_MODULES=socket" in dockerfile
        assert "libdd_autoinstrument.so" not in launcher
        assert 'export LD_PRELOAD="${launcher}${LD_PRELOAD:+:${LD_PRELOAD}}"' in launcher

    def test_production_package_defaults(self, tmp_path: Path) -> None:
        result = _run_loader(tmp_path, "prod")

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "binaries/c-library-image").read_text(encoding="utf-8").strip() == C_LIBRARY_PROD_IMAGE
        assert (tmp_path / "binaries/c-injector-image").read_text(encoding="utf-8").strip() == C_INJECTOR_PROD_IMAGE
        docker_calls = (tmp_path / "docker-calls").read_text(encoding="utf-8")
        assert C_LIBRARY_PROD_IMAGE in docker_calls
        assert C_INJECTOR_PROD_IMAGE in docker_calls

    def test_development_package_defaults_to_production_without_overrides(self, tmp_path: Path) -> None:
        result = _run_loader(tmp_path, "dev")

        assert result.returncode == 0, result.stderr
        assert not (tmp_path / "curl-calls").exists()
        assert (tmp_path / "binaries/c-library-image").read_text(encoding="utf-8").strip() == C_LIBRARY_PROD_IMAGE
        assert (tmp_path / "binaries/c-injector-image").read_text(encoding="utf-8").strip() == C_INJECTOR_PROD_IMAGE
        docker_calls = (tmp_path / "docker-calls").read_text(encoding="utf-8")
        assert C_LIBRARY_PROD_IMAGE in docker_calls
        assert C_INJECTOR_PROD_IMAGE in docker_calls

    def test_single_branch_override_keeps_other_component_on_production(self, tmp_path: Path) -> None:
        result = _run_loader(tmp_path, "dev", extra_env={"LIBRARY_TARGET_BRANCH": "feature/c-client"})

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "binaries/c-library-image").read_text(encoding="utf-8").strip() == (
            f"installtesting.datad0g.com/apm-library-c-package:{C_LIBRARY_SHA}"
        )
        assert (tmp_path / "binaries/c-injector-image").read_text(encoding="utf-8").strip() == C_INJECTOR_PROD_IMAGE

    def test_independent_branch_overrides_resolve_to_sha_tags(self, tmp_path: Path) -> None:
        result = _run_loader(
            tmp_path,
            "dev",
            extra_env={
                "LIBRARY_TARGET_BRANCH": "feature/c-client",
                "AUTO_INJECT_TARGET_BRANCH": "feature/injector",
            },
        )

        assert result.returncode == 0, result.stderr
        curl_calls = (tmp_path / "curl-calls").read_text(encoding="utf-8")
        assert "feature%2Fc-client" in curl_calls
        assert "feature%2Finjector" in curl_calls
        assert (tmp_path / "binaries/c-library-image").read_text(encoding="utf-8").strip() == (
            f"installtesting.datad0g.com/apm-library-c-package:{C_LIBRARY_SHA}"
        )
        assert (tmp_path / "binaries/c-injector-image").read_text(encoding="utf-8").strip() == (
            f"installtesting.datad0g.com/apm-inject-package:{C_INJECTOR_SHA}"
        )

    def test_missing_branch_fails_before_package_validation(self, tmp_path: Path) -> None:
        result = _run_loader(
            tmp_path,
            "dev",
            extra_env={"LIBRARY_TARGET_BRANCH": "missing", "MISSING_BRANCH": "missing"},
        )

        assert result.returncode != 0
        assert "Unable to resolve branch 'missing' in DataDog/dd-trace-c" in result.stderr
        assert not (tmp_path / "docker-calls").exists()

    def test_missing_package_fails_with_clear_error(self, tmp_path: Path) -> None:
        result = _run_loader(
            tmp_path,
            "dev",
            extra_env={"FAIL_IMAGE": "apm-inject-package"},
        )

        assert result.returncode != 0
        assert "OCI package does not exist or is not accessible" in result.stderr


@scenarios.test_the_test
class Test_LoadBinaryJava:
    @pytest.mark.parametrize("branch", [None, "feature/flagging"])
    def test_development_agent_and_provider_use_same_branch(self, tmp_path: Path, branch: str | None) -> None:
        extra_env = {"LIBRARY_TARGET_BRANCH": branch} if branch else {}
        result = _run_loader(tmp_path, "dev", target="java", extra_env=extra_env)

        assert result.returncode == 0, result.stderr
        base_url = f"https://s3.us-east-1.amazonaws.com/dd-trace-java-builds/{branch or 'master'}"
        for artifact in ("dd-java-agent.jar", "dd-openfeature.jar"):
            assert (tmp_path / "binaries" / artifact).read_text(encoding="utf-8").strip() == f"{base_url}/{artifact}"
        assert (tmp_path / "curl-calls").read_text().splitlines() == [
            f"{base_url}/dd-java-agent.jar",
            f"{base_url}/dd-openfeature.jar",
        ]

    @pytest.mark.parametrize("branch", [None, "feature/flagging"])
    def test_lambda_development_build_loads_only_agent(self, tmp_path: Path, branch: str | None) -> None:
        extra_env = {"MISSING_BRANCH": "dd-openfeature.jar"}
        if branch:
            extra_env["LIBRARY_TARGET_BRANCH"] = branch
        result = _run_loader(tmp_path, "dev", target="java_lambda", extra_env=extra_env)

        assert result.returncode == 0, result.stderr
        agent_url = f"https://s3.us-east-1.amazonaws.com/dd-trace-java-builds/{branch or 'master'}/dd-java-agent.jar"
        assert (tmp_path / "binaries/dd-java-agent.jar").read_text().strip() == agent_url
        assert not (tmp_path / "binaries/dd-openfeature.jar").exists()
        assert (tmp_path / "curl-calls").read_text().splitlines() == [agent_url]

    def test_missing_development_provider_fails(self, tmp_path: Path) -> None:
        result = _run_loader(tmp_path, "dev", target="java", extra_env={"MISSING_BRANCH": "dd-openfeature.jar"})

        assert result.returncode != 0
        assert (tmp_path / "binaries/dd-java-agent.jar").exists()
        assert not (tmp_path / "binaries/dd-openfeature.jar").exists()


GO_SHA = "3" * 40


def _stub_tools(tmp_path: Path, *, git: str) -> Path:
    """Stubs on PATH: git runs the given script, curl and docker fail (offline), sleep returns at once."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _write_executable(stubs / "git", f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$GIT_CALLS"\n{git}\n')
    for tool in ("curl", "docker"):
        _write_executable(stubs / tool, f"#!/bin/sh\necho 'unexpected {tool} call' >&2\nexit 97\n")
    _write_executable(stubs / "sleep", "#!/bin/sh\nexit 0\n")
    return stubs


def _run_golang(tmp_path: Path, *, git: str, branch: str | None = None) -> subprocess.CompletedProcess[str]:
    stubs = _stub_tools(tmp_path, git=git)
    binaries_dir = tmp_path / "binaries"
    binaries_dir.mkdir()
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "BINARIES_DIR": str(binaries_dir),
        "GIT_CALLS": str(tmp_path / "git-calls"),
    }
    if branch:
        env["LIBRARY_TARGET_BRANCH"] = branch
    return subprocess.run(["bash", str(SCRIPT), "golang"], check=False, capture_output=True, text=True, env=env)


@scenarios.test_the_test
class Test_LoadBinaryGolang:
    """The last commit of the dd-trace-go branch comes from git ls-remote: no GitHub API, no token, no rate limit."""

    @pytest.mark.parametrize("branch", [None, "user/my-branch"])
    def test_branch_commit(self, tmp_path: Path, branch: str | None) -> None:
        result = _run_golang(tmp_path, git=f'printf "{GO_SHA}\\trefs/heads/x\\n"', branch=branch)

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "git-calls").read_text().splitlines() == [
            f"ls-remote https://github.com/DataDog/dd-trace-go refs/heads/{branch or 'main'}"
        ]
        modules = (tmp_path / "binaries" / "golang-load-from-go-get").read_text().splitlines()
        assert modules[0] == f"github.com/DataDog/dd-trace-go/v2@{GO_SHA}"
        assert all(module.endswith(f"@{GO_SHA}") for module in modules)

    def test_missing_branch_fails(self, tmp_path: Path) -> None:
        """Git ls-remote succeeds without output: the GitHub API used to give dd-trace-go/v2@null."""
        result = _run_golang(tmp_path, git="exit 0", branch="missing")

        assert result.returncode != 0
        assert "Branch 'missing' not found in https://github.com/DataDog/dd-trace-go" in result.stderr
        assert not (tmp_path / "binaries" / "golang-load-from-go-get").exists()

    def test_transient_failure_is_retried(self, tmp_path: Path) -> None:
        git = f'if [ "$(wc -l < "$GIT_CALLS")" -lt 3 ]; then exit 128; fi\nprintf "{GO_SHA}\\trefs/heads/main\\n"'
        result = _run_golang(tmp_path, git=git)

        assert result.returncode == 0, result.stderr
        assert len((tmp_path / "git-calls").read_text().splitlines()) == 3
        assert "failed (attempt 2/4), retrying" in result.stderr

    def test_persistent_failure_fails(self, tmp_path: Path) -> None:
        result = _run_golang(tmp_path, git="exit 128")

        assert result.returncode != 0
        assert len((tmp_path / "git-calls").read_text().splitlines()) == 4
        assert "Unable to resolve branch 'main'" in result.stderr


@scenarios.test_the_test
class Test_LoadBinaryFromClone:
    """Like the GitLab dev binaries job: run from the root of a system-tests clone, into the default binaries/."""

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            (
                "agent",
                {
                    "agent-image": "datadog/agent-dev:master-py3\n",
                    "agent-image-full": "datadog/agent-dev:master-py3-full\n",
                },
            ),
            ("python", {"python-load-from-s3": "main\n"}),
        ],
    )
    def test_offline(self, tmp_path: Path, target: str, expected: dict[str, str]) -> None:
        clone = tmp_path / "system-tests"
        (clone / "utils" / "scripts").mkdir(parents=True)
        (clone / "binaries").mkdir()
        for name in ("load-binary.sh", "docker_base_image.sh"):
            shutil.copy2(SCRIPT.parent / name, clone / "utils" / "scripts" / name)
        stubs = _stub_tools(tmp_path, git="exit 97")
        env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp_path), "GIT_CALLS": str(tmp_path / "git-calls")}

        result = subprocess.run(
            ["./utils/scripts/load-binary.sh", target], cwd=clone, check=False, capture_output=True, text=True, env=env
        )

        assert result.returncode == 0, result.stderr
        assert {path.name: path.read_text() for path in (clone / "binaries").iterdir()} == expected
        # load-binary.sh calls ../utils/scripts from binaries/ (e.g. docker_base_image.sh for dotnet and php)
        assert (clone / "binaries" / ".." / "utils" / "scripts" / "docker_base_image.sh").is_file()

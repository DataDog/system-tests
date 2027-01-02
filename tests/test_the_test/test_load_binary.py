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
    bin_dir.mkdir(exist_ok=True)
    binaries_dir.mkdir(exist_ok=True)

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
        if [[ "$url" == *"api.github.com/repos/"*"/branches/"* ]]; then
            printf '%s\\n' "$response" > "$argument"
        elif [[ "$url" == *"/datadog-setup.php" ]]; then
            printf '%s\\n' "${{PHP_SETUP_CONTENT:-<?php define('RELEASE_VERSION', urlencode('{PHP_LATEST_VERSION}'));}}" > "$argument"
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
    env.pop("DOCKER_DEFAULT_PLATFORM", None)
    env.pop("DOCKER_PLATFORM", None)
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


PHP_LATEST_VERSION = "1.14.0+dev.abcdef1234"
PHP_LATEST_VERSION_ENCODED = "1.14.0%2Bdev.abcdef1234"
PHP_BRANCH_VERSION = "1.15.0+dev.9876543210"
PHP_BRANCH_VERSION_ENCODED = "1.15.0%2Bdev.9876543210"


def _run_php_loader(
    tmp_path: Path,
    version: str = "dev",
    *,
    branch: str | None = None,
    arch: str = "x86_64",
    missing_url_substring: str | None = None,
    setup_content: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    scripts_dir = tmp_path / "utils" / "scripts"
    bin_dir.mkdir(exist_ok=True)
    scripts_dir.mkdir(parents=True, exist_ok=True)

    _write_executable(
        bin_dir / "uname",
        f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" ]]; then
    printf '%s\\n' "{arch}"
    exit 0
fi
exec /usr/bin/uname "$@"
""",
    )
    _write_executable(
        scripts_dir / "docker_base_image.sh",
        """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$DOCKER_BASE_IMAGE_CALLS"
image="$1"
target_dir="$2"
mkdir -p "$target_dir"
printf '%s\\n' "$image" > "$target_dir/datadog-setup.php"
printf '%s\\n' "$image" > "$target_dir/dd-library-php-prod-x86_64-linux-gnu.tar.gz"
""",
    )

    php_env: dict[str, str] = {"DOCKER_BASE_IMAGE_CALLS": str(tmp_path / "docker-base-image-calls")}
    if branch is not None:
        php_env["LIBRARY_TARGET_BRANCH"] = branch
    if missing_url_substring is not None:
        php_env["MISSING_BRANCH"] = missing_url_substring
    if setup_content is not None:
        php_env["PHP_SETUP_CONTENT"] = setup_content
    if extra_env:
        php_env.update(extra_env)

    return _run_loader(tmp_path, version, target="php", extra_env=php_env)


@scenarios.test_the_test
class Test_LoadBinaryPhp:
    @pytest.mark.parametrize(
        ("branch", "expected_slug"),
        [
            ("user.name/My_Feature--Branch", "user-name-my-feature-branch"),
            ("---Leading/Trailing---", "leading-trailing"),
            ("a" * 62 + "/b", "a" * 62),
            ("feature/café", "feature-caf"),
        ],
    )
    @pytest.mark.parametrize(("uname_arch", "expected_arch"), [("x86_64", "x86_64"), ("arm64", "aarch64")])
    def test_development_branch_loads_versioned_bundle_from_s3(
        self, tmp_path: Path, branch: str, expected_slug: str, uname_arch: str, expected_arch: str
    ) -> None:
        setup_content = f"<?php define('RELEASE_VERSION', urlencode('{PHP_BRANCH_VERSION}'));"
        result = _run_php_loader(
            tmp_path,
            "dev",
            branch=branch,
            arch=uname_arch,
            setup_content=setup_content,
            extra_env={"LC_ALL": "en_US.UTF-8"},
        )

        assert result.returncode == 0, result.stderr
        base_url = f"https://s3.us-east-1.amazonaws.com/dd-trace-php-builds/branches/{expected_slug}"
        expected_setup_url = f"{base_url}/datadog-setup.php"
        expected_tarball_url = (
            f"{base_url}/{PHP_BRANCH_VERSION_ENCODED}/"
            f"dd-library-php-{PHP_BRANCH_VERSION_ENCODED}-{expected_arch}-linux-gnu.tar.gz"
        )
        assert (tmp_path / "curl-calls").read_text(encoding="utf-8").splitlines() == [
            expected_setup_url,
            expected_tarball_url,
        ]
        assert not (tmp_path / "docker-base-image-calls").exists()
        assert not (tmp_path / "docker-calls").exists()
        assert (tmp_path / "binaries" / "datadog-setup.php").read_text(encoding="utf-8").strip() == setup_content
        tarball = tmp_path / "binaries" / f"dd-library-php-{PHP_BRANCH_VERSION}-{expected_arch}-linux-gnu.tar.gz"
        assert tarball.read_text(encoding="utf-8").strip() == expected_tarball_url
        assert not (tmp_path / "binaries" / "temp").exists()

    def test_release_branch_const_version_loads_from_s3(self, tmp_path: Path) -> None:
        setup_content = "<?php const RELEASE_VERSION = '1.14.0';"
        result = _run_php_loader(tmp_path, "dev", branch="ddtrace-1.14", arch="x86_64", setup_content=setup_content)

        assert result.returncode == 0, result.stderr
        base_url = "https://s3.us-east-1.amazonaws.com/dd-trace-php-builds/branches/ddtrace-1-14"
        expected_tarball_url = f"{base_url}/1.14.0/dd-library-php-1.14.0-x86_64-linux-gnu.tar.gz"
        assert (tmp_path / "curl-calls").read_text(encoding="utf-8").splitlines() == [
            f"{base_url}/datadog-setup.php",
            expected_tarball_url,
        ]
        tarball = tmp_path / "binaries" / "dd-library-php-1.14.0-x86_64-linux-gnu.tar.gz"
        assert tarball.read_text(encoding="utf-8").strip() == expected_tarball_url

    @pytest.mark.parametrize(
        ("platform_env", "expected_arch"),
        [
            ({"DOCKER_DEFAULT_PLATFORM": "linux/amd64"}, "x86_64"),
            ({"DOCKER_PLATFORM": "--platform linux/amd64"}, "x86_64"),
            ({"DOCKER_DEFAULT_PLATFORM": "linux/arm64/v8"}, "aarch64"),
        ],
    )
    def test_development_branch_honors_docker_platform_override(
        self, tmp_path: Path, platform_env: dict[str, str], expected_arch: str
    ) -> None:
        host_arch = "arm64" if expected_arch == "x86_64" else "x86_64"
        result = _run_php_loader(tmp_path, "dev", branch="feature/cross-arch", arch=host_arch, extra_env=platform_env)

        assert result.returncode == 0, result.stderr
        expected_tarball = (
            tmp_path / "binaries" / f"dd-library-php-{PHP_LATEST_VERSION}-{expected_arch}-linux-gnu.tar.gz"
        )
        assert expected_tarball.is_file()

    @pytest.mark.parametrize("branch", [None, "master"])
    def test_development_default_or_master_loads_from_latest_s3(self, tmp_path: Path, branch: str | None) -> None:
        result = _run_php_loader(tmp_path, "dev", branch=branch, arch="x86_64")

        assert result.returncode == 0, result.stderr
        expected_setup_url = "https://s3.us-east-1.amazonaws.com/dd-trace-php-builds/latest/datadog-setup.php"
        expected_tarball_url = (
            f"https://s3.us-east-1.amazonaws.com/dd-trace-php-builds/{PHP_LATEST_VERSION_ENCODED}/"
            f"dd-library-php-{PHP_LATEST_VERSION_ENCODED}-x86_64-linux-gnu.tar.gz"
        )
        assert (tmp_path / "curl-calls").read_text(encoding="utf-8").splitlines() == [
            expected_setup_url,
            expected_tarball_url,
        ]
        assert not (tmp_path / "docker-base-image-calls").exists()
        assert not (tmp_path / "docker-calls").exists()
        tarball = tmp_path / "binaries" / f"dd-library-php-{PHP_LATEST_VERSION}-x86_64-linux-gnu.tar.gz"
        assert tarball.read_text(encoding="utf-8").strip() == expected_tarball_url

    @pytest.mark.parametrize("missing_substring", ["missing-branch", ".tar.gz"])
    def test_download_failure_removes_stale_binaries_and_temp(self, tmp_path: Path, missing_substring: str) -> None:
        binaries_dir = tmp_path / "binaries"
        binaries_dir.mkdir()
        (binaries_dir / "datadog-setup.php").write_text("stale setup", encoding="utf-8")
        (binaries_dir / "dd-library-php-stale-x86_64-linux-gnu.tar.gz").write_text("stale tarball", encoding="utf-8")

        result = _run_php_loader(tmp_path, "dev", branch="missing-branch", missing_url_substring=missing_substring)

        assert result.returncode != 0
        assert not (binaries_dir / "datadog-setup.php").exists()
        assert list(binaries_dir.glob("dd-library-php*.tar.gz")) == []
        assert not (binaries_dir / "temp").exists()

    @pytest.mark.parametrize("branch", ["---", "MASTER"])
    def test_invalid_normalized_branch_fails_without_mutating_binaries(self, tmp_path: Path, branch: str) -> None:
        binaries_dir = tmp_path / "binaries"
        binaries_dir.mkdir()
        existing_setup = binaries_dir / "datadog-setup.php"
        existing_setup.write_text("existing setup", encoding="utf-8")

        result = _run_php_loader(tmp_path, "dev", branch=branch)

        assert result.returncode != 0
        assert "Invalid PHP target branch" in result.stderr
        assert not (tmp_path / "curl-calls").exists()
        assert existing_setup.read_text(encoding="utf-8") == "existing setup"
        assert not (binaries_dir / "temp").exists()

    def test_production_uses_ghcr_image(self, tmp_path: Path) -> None:
        result = _run_php_loader(tmp_path, "prod")

        assert result.returncode == 0, result.stderr
        assert not (tmp_path / "curl-calls").exists()
        assert (tmp_path / "docker-base-image-calls").read_text(encoding="utf-8").strip() == (
            "ghcr.io/datadog/dd-trace-php/dd-library-php:latest ./temp"
        )
        assert not (tmp_path / "binaries" / "temp").exists()

    def test_production_rejects_target_branch_without_mutating_binaries(self, tmp_path: Path) -> None:
        binaries_dir = tmp_path / "binaries"
        binaries_dir.mkdir()
        existing_setup = binaries_dir / "datadog-setup.php"
        existing_setup.write_text("existing setup", encoding="utf-8")

        result = _run_php_loader(tmp_path, "prod", branch="feature/php")

        assert result.returncode != 0
        assert "Target branches can only be used with the development php packages" in result.stderr
        assert not (tmp_path / "docker-base-image-calls").exists()
        assert existing_setup.read_text(encoding="utf-8") == "existing setup"
        assert not (binaries_dir / "temp").exists()

    def test_unknown_version_fails_without_mutating_binaries(self, tmp_path: Path) -> None:
        binaries_dir = tmp_path / "binaries"
        binaries_dir.mkdir()
        existing_setup = binaries_dir / "datadog-setup.php"
        existing_setup.write_text("existing setup", encoding="utf-8")

        result = _run_php_loader(tmp_path, "staging", branch="feature/php")

        assert result.returncode != 0
        assert "Don't know how to load version staging for php" in result.stderr
        assert not (tmp_path / "curl-calls").exists()
        assert existing_setup.read_text(encoding="utf-8") == "existing setup"
        assert not (binaries_dir / "temp").exists()

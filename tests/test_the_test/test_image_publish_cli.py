"""Run build_ci_image.py and build_base_images.py as CI does (``python <script>``) against fake docker/ddsign.

Every docker/ddsign call is recorded, so these tests pin the exact registry, build and signing commands of both
pipelines. Nothing touches a real registry. Each test runs under the current interpreter and, when one is found
($SYSTEM_TESTS_PYTHON310 or python3.10 on PATH), under Python 3.10: the image-builder image runs build_ci_image.py
with it.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import yaml

from utils import pytest, scenarios

REPO_ROOT = Path(__file__).resolve().parents[2]
CI_REGISTRY = "registry.ddbuild.io/system-tests"
MIRROR = "registry.ddbuild.io/system-tests/mirror"
DIGEST = "sha256:" + "d" * 64
# distinct per-target Bake metadata digests, so signing one image with the other's digest is caught
CI_DIGESTS = {"image-builder": "sha256:" + "1" * 64, "ci-runner": "sha256:" + "2" * 64}

# Golden values for the fixture repo below: they must only change with the content-hash or lock semantics.
FIXTURE_TAG = "datadog/system-tests:fixture.base-696bb46b88b2"
FIXTURE_ALIAS = "system_tests_base_fixturelib_fixture"

_FAKE_TOOL = textwrap.dedent(
    """\
    import json, os, sys
    from pathlib import Path

    scenario_path = Path(os.environ["FAKE_TOOLS_SCENARIO"])
    scenario = json.loads(scenario_path.read_text())
    argv = [Path(sys.argv[0]).name, *sys.argv[1:]]
    entry = {"argv": argv}
    for name in ("IMAGE_BUILDER_TAG", "CI_RUNNER_TAG"):
        if name in os.environ:
            entry[name] = os.environ[name]
    with open(scenario["log"], "a") as log:
        log.write(json.dumps(entry) + "\\n")

    def done(code=0, out="", err=""):
        sys.stdout.write(out)
        sys.stderr.write(err)
        sys.exit(code)

    for prefix in scenario.get("fail", []):
        if argv[: len(prefix)] == prefix:
            done(1, err="fake failure\\n")

    if argv[:3] == ["docker", "manifest", "inspect"]:
        errors = scenario.get("inspect_errors", {}).get(argv[3], [])
        if errors:
            scenario["inspect_errors"][argv[3]] = errors[1:]
            scenario_path.write_text(json.dumps(scenario))
            done(1, err=errors[0] + "\\n")
        if argv[3] in scenario.get("existing", []):
            done(out="{}\\n")
        done(1, err="manifest unknown\\n")
    if argv[:4] == ["docker", "buildx", "bake", "--print"]:
        done(out=json.dumps(scenario["bake_print"]))
    if argv[:3] == ["docker", "buildx", "bake"] and "--metadata-file" in argv:
        targets = [arg for arg in argv[argv.index("-f") + 2 :]]
        digests = scenario.get("digests", {})
        metadata = {target: {"containerimage.digest": digests.get(target, scenario["digest"])} for target in targets}
        Path(argv[argv.index("--metadata-file") + 1]).write_text(json.dumps(metadata))
        done()
    if argv[:4] == ["docker", "buildx", "imagetools", "inspect"]:
        done(out=json.dumps({"digest": scenario["digest"]}))
    if argv[:2] == ["docker", "login"]:
        sys.stdin.read()
        done()
    if argv[:2] == ["ddsign", "resolve"]:
        repository, _, digest = argv[2].partition("@")
        done(out=f"{repository}:{digest.replace(':', '-')}.sig\\n")
    if argv[:3] in (["docker", "buildx", "bake"], ["docker", "buildx", "imagetools"]) or argv[:2] == ["ddsign", "sign"]:
        done()
    done(2, err=f"fake tool: unexpected command {argv}\\n")
    """
)


def _python310() -> str | None:
    return os.environ.get("SYSTEM_TESTS_PYTHON310") or shutil.which("python3.10")


@pytest.fixture(params=["current", "python3.10"])
def interpreter(request: pytest.FixtureRequest) -> str:
    if request.param == "current":
        return sys.executable
    python310 = _python310()
    if python310 is not None:
        return python310
    pytest.skip("no Python 3.10 interpreter: set SYSTEM_TESTS_PYTHON310 or put python3.10 on PATH")
    raise AssertionError("unreachable")


class _FakeTools:
    def __init__(self, tmp_path: Path, interpreter: str) -> None:
        self.interpreter = interpreter
        self.bin = tmp_path / "fake-bin"
        self.bin.mkdir()
        self.log = tmp_path / "calls.jsonl"
        self.scenario_path = tmp_path / "scenario.json"
        for name in ("docker", "ddsign"):
            tool = self.bin / name
            tool.write_text(f"#!{sys.executable}\n{_FAKE_TOOL}")
            tool.chmod(0o755)

    def run(self, script: Path, *args: str, cwd: Path, env: dict[str, str] | None = None, **scenario: object):
        self.log.write_text("")
        self.scenario_path.write_text(json.dumps({"log": str(self.log), "digest": DIGEST, **scenario}))
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in {"CI_IMAGE", "DOCKER_LOGIN", "DOCKER_LOGIN_PASS", "PYTHONPATH"}
        }
        environment.update(
            {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "FAKE_TOOLS_SCENARIO": str(self.scenario_path)}
        )
        environment.update(env or {})
        result = subprocess.run(
            [self.interpreter, str(script), *args],
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return result, calls


@pytest.fixture
def fake_tools(tmp_path: Path, interpreter: str) -> _FakeTools:
    return _FakeTools(tmp_path, interpreter)


def _argvs(calls: list[dict]) -> list[list[str]]:
    return [call["argv"] for call in calls]


@scenarios.test_the_test
class Test_StdlibScriptsSupportPython310:
    """The image-builder image (jammy) runs build_ci_image.py with Python 3.10."""

    @pytest.mark.parametrize(
        "path",
        [
            "utils/ci/gitlab/build_ci_image.py",
            *sorted(str(path.relative_to(REPO_ROOT)) for path in (REPO_ROOT / "utils/base_images").glob("*.py")),
        ],
    )
    def test_python310_syntax(self, path: str):
        ast.parse((REPO_ROOT / path).read_text(), filename=path, feature_version=(3, 10))


@scenarios.test_the_test
class Test_BuildCiImageCli:
    script = REPO_ROOT / "utils" / "ci" / "gitlab" / "build_ci_image.py"

    @staticmethod
    def committed_ci_image() -> str:
        _, pipeline = yaml.safe_load_all((REPO_ROOT / "utils/ci/gitlab/main.yml").read_text())
        return pipeline["variables"]["CI_IMAGE"]

    @staticmethod
    def committed_image_builder() -> str:
        return yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text())["build_ci_image"]["image"]

    def run(self, fake_tools: _FakeTools, tmp_path: Path, *args: str, ci_image: str | None = None, **scenario: object):
        env = {"CI_IMAGE": self.committed_ci_image() if ci_image is None else ci_image}
        return fake_tools.run(self.script, *args, cwd=tmp_path, env=env, digests=CI_DIGESTS, **scenario)

    def test_check_only_accepts_the_committed_ci_image(self, fake_tools: _FakeTools, tmp_path: Path):
        result, calls = self.run(fake_tools, tmp_path, "--check-only")

        assert result.returncode == 0, result.stdout + result.stderr
        assert calls == []

    def test_check_only_rejects_another_ci_image(self, fake_tools: _FakeTools, tmp_path: Path):
        result, calls = self.run(fake_tools, tmp_path, "--check-only", ci_image=f"{CI_REGISTRY}/ci-runner:000000000000")

        assert result.returncode == 1
        assert "CI_IMAGE mismatch" in result.stdout
        assert calls == []

    def test_existing_images_are_neither_built_nor_signed(self, fake_tools: _FakeTools, tmp_path: Path):
        existing = [self.committed_image_builder(), self.committed_ci_image()]

        result, calls = self.run(fake_tools, tmp_path, existing=existing)

        assert result.returncode == 0, result.stdout + result.stderr
        assert _argvs(calls) == [["docker", "manifest", "inspect", image] for image in existing]

    def test_missing_images_are_built_with_the_committed_tags_and_signed(self, fake_tools: _FakeTools, tmp_path: Path):
        image_builder, ci_runner = self.committed_image_builder(), self.committed_ci_image()

        result, calls = self.run(fake_tools, tmp_path)

        assert result.returncode == 0, result.stdout + result.stderr
        bake = calls[2]
        metadata_file = bake["argv"][bake["argv"].index("--metadata-file") + 1]
        assert _argvs(calls) == [
            ["docker", "manifest", "inspect", image_builder],
            ["docker", "manifest", "inspect", ci_runner],
            [
                "docker",
                "buildx",
                "bake",
                "--push",
                "--metadata-file",
                metadata_file,
                "-f",
                str(REPO_ROOT / "utils/ci/gitlab/docker/docker-bake.hcl"),
                "image-builder",
                "ci-runner",
            ],
            ["ddsign", "sign", f"{CI_REGISTRY}/image-builder@{CI_DIGESTS['image-builder']}"],
            ["ddsign", "sign", f"{CI_REGISTRY}/ci-runner@{CI_DIGESTS['ci-runner']}"],
        ]
        # the tags computed from the Dockerfiles are the ones committed in the CI config
        assert f"{CI_REGISTRY}/image-builder:{bake['IMAGE_BUILDER_TAG']}" == image_builder
        assert f"{CI_REGISTRY}/ci-runner:{bake['CI_RUNNER_TAG']}" == ci_runner

    def test_image_option_builds_only_that_image(self, fake_tools: _FakeTools, tmp_path: Path):
        result, calls = self.run(fake_tools, tmp_path, "--image", "ci-runner")

        assert result.returncode == 0, result.stdout + result.stderr
        assert _argvs(calls)[0] == ["docker", "manifest", "inspect", self.committed_ci_image()]
        assert _argvs(calls)[1][-1] == "ci-runner"
        assert _argvs(calls)[2:] == [["ddsign", "sign", f"{CI_REGISTRY}/ci-runner@{CI_DIGESTS['ci-runner']}"]]

    def test_inconclusive_registry_error_counts_as_missing(self, fake_tools: _FakeTools, tmp_path: Path):
        """Current behavior, kept on purpose: any inspect failure rebuilds the image (no retry)."""
        image_builder, ci_runner = self.committed_image_builder(), self.committed_ci_image()

        result, calls = self.run(
            fake_tools, tmp_path, existing=[image_builder], inspect_errors={ci_runner: ["connection reset"]}
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert _argvs(calls)[1] == ["docker", "manifest", "inspect", ci_runner]
        assert _argvs(calls)[2][-1] == "ci-runner"
        assert _argvs(calls)[3:] == [["ddsign", "sign", f"{CI_REGISTRY}/ci-runner@{CI_DIGESTS['ci-runner']}"]]

    def test_signing_failure_fails_the_job(self, fake_tools: _FakeTools, tmp_path: Path):
        result, calls = self.run(fake_tools, tmp_path, "--image", "ci-runner", fail=[["ddsign", "sign"]])

        assert result.returncode != 0
        assert _argvs(calls)[-1] == ["ddsign", "sign", f"{CI_REGISTRY}/ci-runner@{CI_DIGESTS['ci-runner']}"]


@scenarios.test_the_test
class Test_BuildBaseImagesCli:
    """build_base_images.py, copied with its sibling modules into a fixture repository with one library."""

    mirror_tag = f"{MIRROR}/{FIXTURE_TAG}"
    signature = f"{MIRROR}/datadog/system-tests:{DIGEST.replace(':', '-')}.sig"
    sign = ["ddsign", "sign", f"{MIRROR}/datadog/system-tests@{DIGEST}"]
    login_env = {"DOCKER_LOGIN": "fake-user", "DOCKER_LOGIN_PASS": "fake-password"}
    bake_print = {
        "target": {
            "fixture": {
                "context": ".",
                "dockerfile": "fixture.base.Dockerfile",
                "args": {"FIXTURE_ARG": "1"},
                "tags": ["datadog/system-tests:fixture.base"],
            }
        }
    }

    @pytest.fixture
    def git_env(self, tmp_path: Path) -> dict[str, str]:
        """Hermetic git for the fixture repo and its CLI: no user/system config, hooks, ignores or signing."""
        env = {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            # default location of the global ignore and attributes files, even without any config
            "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        }
        for kind in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{kind}_NAME"] = "test"
            env[f"GIT_{kind}_EMAIL"] = "test@example.com"
        return env

    @staticmethod
    def _git(repo: Path, git_env: dict[str, str], *args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, env={**os.environ, **git_env}, check=True, capture_output=True)

    @pytest.fixture
    def repo(self, tmp_path: Path, git_env: dict[str, str]) -> Path:
        repo = tmp_path / "repo"
        scripts = repo / "utils" / "base_images"
        scripts.mkdir(parents=True)
        for script in (REPO_ROOT / "utils" / "base_images").glob("*.py"):
            shutil.copy(script, scripts / script.name)
        library = repo / "utils" / "build" / "docker" / "fixturelib"
        library.mkdir(parents=True)
        (library / "docker-bake.hcl").write_text("# the fake docker returns the resolved bake config\n")
        (library / "fixture.base.Dockerfile").write_text(
            "FROM alpine:3.20\nCOPY app.txt /app.txt\nCOPY run.sh /run.sh\n"
        )
        (library / "app.txt").write_text("fixture\n")
        (library / "run.sh").write_text("#!/bin/sh\necho fixture\n")
        (library / "run.sh").chmod(0o755)
        self._write_lock(repo, FIXTURE_TAG)
        self._git(repo, git_env, "init", "--quiet")
        self._git(repo, git_env, "add", ".")
        self._git(repo, git_env, "commit", "--quiet", "-m", "fixture")
        self._git(repo, git_env, "update-ref", "refs/remotes/origin/main", "HEAD")
        return repo

    @staticmethod
    def _write_lock(repo: Path, tag: str) -> None:
        lock = {"version": 1, "images": {FIXTURE_ALIAS: tag}}
        (repo / "utils" / "build" / "docker" / "base-images.lock.json").write_text(json.dumps(lock, indent=2) + "\n")

    @pytest.fixture(autouse=True)
    def _hermetic_cli_git(self, git_env: dict[str, str]) -> None:
        self.git_env = git_env

    def run(self, fake_tools: _FakeTools, repo: Path, *args: str, **scenario: object):
        return fake_tools.run(
            repo / "utils" / "base_images" / "build_base_images.py",
            *args,
            cwd=repo,
            env={**self.login_env, **self.git_env},
            bake_print=self.bake_print,
            **scenario,
        )

    def test_update_lock_writes_the_golden_tag(self, fake_tools: _FakeTools, repo: Path):
        lock = repo / "utils" / "build" / "docker" / "base-images.lock.json"
        lock.write_text('{"version": 1, "images": {}}\n')

        result, _ = self.run(fake_tools, repo, "--update-lock")

        assert result.returncode == 0, result.stderr
        assert json.loads(lock.read_text()) == {"version": 1, "images": {FIXTURE_ALIAS: FIXTURE_TAG}}

    def test_platform_builds_the_missing_single_platform_image(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(fake_tools, repo, "--platform", "linux/arm64")

        assert result.returncode == 0, result.stderr
        build_dir = repo / ".base_images_build" / "fixturelib" / "fixture"
        assert _argvs(calls) == [
            ["docker", "buildx", "bake", "--print", "--progress", "quiet", "-f", str(self._bake_file(repo)), "default"],
            ["docker", "login", "--username", "fake-user", "--password-stdin"],
            ["docker", "manifest", "inspect", self.mirror_tag],
            ["docker", "manifest", "inspect", FIXTURE_TAG],
            ["docker", "manifest", "inspect", f"{FIXTURE_TAG}-arm64"],
            [
                "docker",
                "buildx",
                "bake",
                "--push",
                "--progress=plain",
                "--set",
                f"fixture.tags={FIXTURE_TAG}-arm64",
                "--set",
                f"fixture.context={build_dir}",
                "--set",
                "fixture.dockerfile=fixture.base.Dockerfile",
                "--set",
                "fixture.platform=linux/arm64",
                "--set",
                "fixture.args.TARGETARCH=arm64",
                "-f",
                str(self._bake_file(repo)),
                "fixture",
            ],
        ]

    @staticmethod
    def _bake_file(repo: Path) -> Path:
        return repo / "utils" / "build" / "docker" / "fixturelib" / "docker-bake.hcl"

    def test_platform_skips_an_image_already_in_the_mirror(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(fake_tools, repo, "--platform", "linux/amd64", existing=[self.mirror_tag])

        assert result.returncode == 0, result.stderr
        assert _argvs(calls)[2:] == [["docker", "manifest", "inspect", self.mirror_tag]]

    def test_merge_publishes_mirrors_and_signs(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(fake_tools, repo, "--merge", existing=[f"{FIXTURE_TAG}-amd64", f"{FIXTURE_TAG}-arm64"])

        assert result.returncode == 0, result.stderr
        assert _argvs(calls)[2:] == [
            ["docker", "manifest", "inspect", self.mirror_tag],
            ["docker", "manifest", "inspect", FIXTURE_TAG],
            ["docker", "manifest", "inspect", f"{FIXTURE_TAG}-amd64"],
            ["docker", "manifest", "inspect", f"{FIXTURE_TAG}-arm64"],
            [
                "docker",
                "buildx",
                "imagetools",
                "create",
                "--tag",
                FIXTURE_TAG,
                f"{FIXTURE_TAG}-amd64",
                f"{FIXTURE_TAG}-arm64",
            ],
            ["docker", "buildx", "imagetools", "create", "--tag", self.mirror_tag, FIXTURE_TAG],
            ["docker", "buildx", "imagetools", "inspect", self.mirror_tag, "--format", "{{json .Manifest}}"],
            ["ddsign", "resolve", f"{MIRROR}/datadog/system-tests@{DIGEST}"],
            ["docker", "manifest", "inspect", self.signature],
            self.sign,
        ]

    def test_merge_fails_after_publishing_when_the_lock_is_stale(self, fake_tools: _FakeTools, repo: Path):
        self._write_lock(repo, "datadog/system-tests:fixture.base-000000000000")

        result, calls = self.run(fake_tools, repo, "--merge", existing=[self.mirror_tag, self.signature])

        assert result.returncode == 1
        assert "the committed lock is stale" in result.stderr
        assert _argvs(calls)[-1] == ["docker", "manifest", "inspect", self.signature]  # checked before failing

    def test_merge_leaves_a_signed_mirror_copy_alone(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(fake_tools, repo, "--merge", existing=[self.mirror_tag, self.signature])

        assert result.returncode == 0, result.stderr
        assert not [argv for argv in _argvs(calls) if "create" in argv or argv[:2] == ["ddsign", "sign"]]

    def test_rerun_after_a_signing_failure_signs_the_mirror_copy(self, fake_tools: _FakeTools, repo: Path):
        existing = [f"{FIXTURE_TAG}-amd64", f"{FIXTURE_TAG}-arm64"]
        failed, calls = self.run(fake_tools, repo, "--merge", existing=existing, fail=[["ddsign", "sign"]])
        assert failed.returncode == 1
        assert _argvs(calls)[-1] == self.sign

        result, calls = self.run(fake_tools, repo, "--merge", existing=[*existing, FIXTURE_TAG, self.mirror_tag])

        assert result.returncode == 0, result.stderr
        assert _argvs(calls)[-1] == self.sign

    def test_transient_registry_error_is_retried(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(
            fake_tools,
            repo,
            "--platform",
            "linux/amd64",
            existing=[self.mirror_tag],
            inspect_errors={self.mirror_tag: ["connection reset by peer"]},
        )

        assert result.returncode == 0, result.stderr
        assert _argvs(calls)[2:] == [["docker", "manifest", "inspect", self.mirror_tag]] * 2

    def test_persistent_registry_error_fails_after_three_attempts(self, fake_tools: _FakeTools, repo: Path):
        result, calls = self.run(
            fake_tools, repo, "--platform", "linux/amd64", inspect_errors={self.mirror_tag: ["unauthorized"] * 3}
        )

        assert result.returncode == 1
        assert f"Could not determine whether {self.mirror_tag} exists after 3 attempts" in result.stderr
        assert _argvs(calls)[2:] == [["docker", "manifest", "inspect", self.mirror_tag]] * 3

    @pytest.mark.parametrize(
        ("changed", "processed"),
        [
            ("utils/base_images/build_base_images.py", True),
            ("utils/base_images/image_publish.py", True),
            ("utils/build/docker/fixturelib/app.txt", True),
            ("README.md", False),
        ],
    )
    def test_changed_only(self, fake_tools: _FakeTools, repo: Path, changed: str, *, processed: bool):
        path = repo / changed
        path.write_text(path.read_text() + "\n" if path.exists() else "changed\n")
        self._git(repo, self.git_env, "add", ".")
        self._git(repo, self.git_env, "commit", "--quiet", "-m", "change")

        result, calls = self.run(fake_tools, repo, "--changed-only", "--platform", "linux/amd64", existing=[])

        assert result.returncode == 0, result.stderr
        assert bool(calls) is processed

import os
import subprocess
import sys
from pathlib import Path

from utils import pytest
from utils import scenarios
from utils._context import _mirror_builder
from utils._context._image_mirror import _mapping
from utils._context._mirror_builder import BUILDER, BUILDKIT_IMAGE, ensure_mirror_builder, mirrored_buildkit_image

_DIGEST = "sha256:" + "b" * 64
_MIRRORED = f"registry.ddbuild.io/system-tests/mirror/moby/buildkit@{_DIGEST}"
_LOCK = f"""\
version: 1
images:
  mcr.microsoft.com/mssql/server:2022-latest:
    digest: sha256:{"a" * 64}
    target: registry.ddbuild.io/system-tests/mirror/mcr.microsoft.com/mssql/server:2022-latest
    tag: 2022-latest
  {BUILDKIT_IMAGE}:
    digest: {_DIGEST}
    target: registry.ddbuild.io/system-tests/mirror/moby/buildkit:buildx-stable-1
    tag: buildx-stable-1
  mongo:latest:
    digest: sha256:{"c" * 64}
    target: registry.ddbuild.io/system-tests/mirror/mongo:latest
    tag: '8.0'
"""
_LOCK_WITHOUT_BUILDKIT = """\
version: 1
images:
  mongo:latest:
    digest: sha256:mongo
    target: registry.ddbuild.io/system-tests/mirror/mongo:latest
    tag: '8.0'
"""


class _FakeDocker:
    def __init__(self, inspect_output: str | None):
        self.inspect_output = inspect_output  # None: no builder
        self.calls: list[list[str]] = []

    def run(self, cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        if cmd[1:3] == ["buildx", "inspect"]:
            returncode = 1 if self.inspect_output is None else 0
            return subprocess.CompletedProcess(cmd, returncode, stdout=self.inspect_output or "", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lock: str, inspect_output: str | None) -> _FakeDocker:
    lock_path = tmp_path / "mirror_images.lock.yaml"
    lock_path.write_text(lock, encoding="utf-8")
    monkeypatch.setattr(_mirror_builder, "_LOCK_PATH", lock_path)
    docker = _FakeDocker(inspect_output)
    monkeypatch.setattr(_mirror_builder.subprocess, "run", docker.run)
    return docker


@scenarios.test_the_test
class Test_MirrorBuilder:
    def test_buildkit_image_is_mirrored(self):
        """The committed lock file mirrors the buildkit image, and the stdlib parser reads it like _image_mirror"""
        lock = Path("mirror_images.lock.yaml").read_text(encoding="utf-8")
        assert mirrored_buildkit_image(lock) == _mapping()[BUILDKIT_IMAGE]

    def test_mirrored_buildkit_image(self):
        """Pinned by the locked digest, never by the mirror tag that other branches can move"""
        assert mirrored_buildkit_image(_LOCK) == _MIRRORED
        assert mirrored_buildkit_image(_LOCK_WITHOUT_BUILDKIT) is None
        assert mirrored_buildkit_image(_LOCK.replace(_DIGEST, "sha256:buildkit")) is None

    def test_creates_builder_with_mirrored_buildkit(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        docker = _setup(monkeypatch, tmp_path, _LOCK, inspect_output=None)

        assert ensure_mirror_builder() == BUILDER

        create = docker.calls[-1]
        assert create[:5] == ["docker", "buildx", "create", "--name", BUILDER]
        assert create[create.index("--driver-opt") + 1] == f"image={_MIRRORED}"
        assert create[create.index("--config") + 1].endswith("utils/build/docker/buildkitd.toml")

    def test_reuses_existing_builder(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """An existing builder is reused as is, even without the mirrored buildkit image: it is never removed"""
        docker = _setup(monkeypatch, tmp_path, _LOCK, inspect_output="Driver:        docker-container\n")

        assert ensure_mirror_builder() == BUILDER

        assert [call[1:3] for call in docker.calls] == [["buildx", "inspect"]]

    def test_without_mirrored_buildkit(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ):
        """Without the image in the lock file, buildx's default one is used, with a warning"""
        docker = _setup(monkeypatch, tmp_path, _LOCK_WITHOUT_BUILDKIT, inspect_output=None)

        ensure_mirror_builder()

        assert "--driver-opt" not in docker.calls[-1]
        assert f"WARNING: {BUILDKIT_IMAGE} is not in mirror_images.lock.yaml" in capsys.readouterr().err

    def test_script_stdout_is_the_builder_name(self, tmp_path: Path):
        """build.sh reads the builder name from stdout: buildx create's own output must not reach it"""
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        docker = fake_bin / "docker"
        docker.write_text('#!/usr/bin/env bash\n[ "$2" = inspect ] && exit 1\necho "$4"\n')
        docker.chmod(0o755)

        result = subprocess.run(
            [sys.executable, "utils/scripts/ensure-mirror-builder.py"],
            env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=True,
        )

        assert result.stdout == f"{BUILDER}\n"
        assert BUILDER in result.stderr  # buildx create's output went to stderr

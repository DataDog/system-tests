import subprocess
from pathlib import Path

from utils import pytest
from utils import scenarios
from utils._context import _mirror_builder
from utils._context._image_mirror import _mapping
from utils._context._mirror_builder import BUILDER, BUILDKIT_IMAGE, ensure_mirror_builder, mirrored_buildkit_image

_MIRRORED = "registry.ddbuild.io/system-tests/mirror/moby/buildkit:buildx-stable-1"
_LOCK = f"""\
version: 1
images:
  mcr.microsoft.com/mssql/server:2022-latest:
    digest: sha256:mssql
    target: registry.ddbuild.io/system-tests/mirror/mcr.microsoft.com/mssql/server:2022-latest
    tag: 2022-latest
  {BUILDKIT_IMAGE}:
    digest: sha256:buildkit
    target: {_MIRRORED}
    tag: buildx-stable-1
  mongo:latest:
    digest: sha256:mongo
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
        assert mirrored_buildkit_image(_LOCK) == _MIRRORED
        assert mirrored_buildkit_image(_LOCK_WITHOUT_BUILDKIT) is None

    def test_creates_builder_with_mirrored_buildkit(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        docker = _setup(monkeypatch, tmp_path, _LOCK, inspect_output=None)

        assert ensure_mirror_builder() == BUILDER

        create = docker.calls[-1]
        assert create[:5] == ["docker", "buildx", "create", "--name", BUILDER]
        assert create[create.index("--driver-opt") + 1] == f"image={_MIRRORED}"
        assert create[create.index("--config") + 1].endswith("utils/build/docker/buildkitd.toml")

    def test_reuses_builder_with_mirrored_buildkit(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        docker = _setup(monkeypatch, tmp_path, _LOCK, inspect_output=f'Driver Options:        image="{_MIRRORED}"\n')

        assert ensure_mirror_builder() == BUILDER

        assert [call[1:3] for call in docker.calls] == [["buildx", "inspect"]]

    def test_recreates_builder_without_mirrored_buildkit(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """A builder created by an older version pulls buildkit from Docker Hub: it is replaced"""
        docker = _setup(monkeypatch, tmp_path, _LOCK, inspect_output="Driver:        docker-container\n")

        ensure_mirror_builder()

        assert [call[1:3] for call in docker.calls] == [["buildx", "inspect"], ["buildx", "rm"], ["buildx", "create"]]
        assert f"image={_MIRRORED}" in docker.calls[-1]

    def test_without_mirrored_buildkit(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """Without the image in the lock file, buildx's default one is used, and any existing builder is reused"""
        docker = _setup(monkeypatch, tmp_path, _LOCK_WITHOUT_BUILDKIT, inspect_output=None)
        ensure_mirror_builder()
        assert "--driver-opt" not in docker.calls[-1]

        docker = _setup(
            monkeypatch, tmp_path, _LOCK_WITHOUT_BUILDKIT, inspect_output="Driver:        docker-container\n"
        )
        ensure_mirror_builder()
        assert [call[1:3] for call in docker.calls] == [["buildx", "inspect"]]

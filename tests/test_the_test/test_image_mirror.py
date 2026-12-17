# ruff: noqa: SLF001

from collections.abc import Generator
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

from utils import pytest, scenarios
from utils._context import _image_mirror
from utils._context._image_mirror import mirror_build_contexts, mirror_image, repository, unpinned_images
from utils.base_images.base_image import dockerfile_image_list

DIGEST = "sha256:" + "a" * 64
MIRROR = "registry.ddbuild.io/system-tests/mirror"


@pytest.fixture
def fake_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    lock = tmp_path / "mirror_images.lock.yaml"
    lock.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "images": {
                    "rockylinux:9": {"digest": DIGEST, "target": f"{MIRROR}/rockylinux:9", "tag": "9"},
                    "ghcr.io/org/img:v1": {"digest": DIGEST, "target": f"{MIRROR}/ghcr.io/org/img:v1", "tag": "v1"},
                    "no-digest:1": {"target": f"{MIRROR}/no-digest:1", "tag": "1"},
                    "bad-digest:1": {"digest": "sha256:old", "target": f"{MIRROR}/bad-digest:1", "tag": "1"},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(_image_mirror, "_LOCK_PATH", lock)
    _image_mirror._mapping.cache_clear()
    yield
    _image_mirror._mapping.cache_clear()


@scenarios.test_the_test
@pytest.mark.usefixtures("fake_lock")
class Test_MirrorImage:
    def test_disabled_returns_the_reference_unchanged(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("USE_IMAGE_MIRROR", raising=False)
        assert mirror_image("rockylinux:9") == "rockylinux:9"
        assert mirror_build_contexts(["rockylinux:9"]) == {}

    def test_pins_the_locked_digest_not_the_mutable_mirror_tag(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("USE_IMAGE_MIRROR", "1")
        assert mirror_image("rockylinux:9") == f"{MIRROR}/rockylinux@{DIGEST}"
        assert mirror_image("ghcr.io/org/img:v1") == f"{MIRROR}/ghcr.io/org/img@{DIGEST}"

    def test_unmirrored_and_unpinnable_references_are_unchanged(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("USE_IMAGE_MIRROR", "1")
        for name in ("system_tests/weblog", "redis:7", "no-digest:1", "bad-digest:1"):
            assert mirror_image(name) == name

    def test_build_contexts_pin_only_mirrored_from_images(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("USE_IMAGE_MIRROR", "1")
        assert mirror_build_contexts(["rockylinux:9", "redis:7", "rockylinux:9"]) == {
            "rockylinux:9": f"docker-image://{MIRROR}/rockylinux@{DIGEST}"
        }

    def test_unpinnable_from_images_are_reported(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("USE_IMAGE_MIRROR", "1")
        images = [
            "rockylinux:9",
            "docker.io/library/rockylinux:9",  # another form than its lock entry: no named context matches
            "redis:${VERSION}",  # unresolved ARG
            "system_tests/weblog",
            "registry.ddbuild.io/images/base:1",
        ]
        assert unpinned_images(images) == ["docker.io/library/rockylinux:9", "redis:${VERSION}"]

    def test_unpinned_images_is_empty_without_the_mirror(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("USE_IMAGE_MIRROR", raising=False)
        assert unpinned_images(["docker.io/library/rockylinux:9"]) == []


@scenarios.test_the_test
class Test_ResolveMirrorContexts:
    def test_warns_about_unpinned_from_images(self, tmp_path: Path):
        lock = yaml.safe_load(_image_mirror._LOCK_PATH.read_text(encoding="utf-8"))
        mirrored = next(iter(lock["images"]))
        dockerfile = tmp_path / "Dockerfile"
        dockerfile.write_text(f"FROM {mirrored} AS build\nFROM docker.io/library/unmirrored-zz9:1\n")
        script = Path(__file__).resolve().parents[2] / "utils" / "scripts" / "resolve-mirror-contexts.py"

        result = subprocess.run(
            [sys.executable, str(script), str(dockerfile)],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "USE_IMAGE_MIRROR": "1"},
        )

        assert result.stdout.splitlines() == [f"{mirrored}=docker-image://{_image_mirror._mapping()[mirrored]}"]
        assert "FROM docker.io/library/unmirrored-zz9:1 is not pinned" in result.stderr


@scenarios.test_the_test
class Test_WeblogFromImagesArePinned:
    def test_every_weblog_and_parametric_from_image_is_pinned(self, monkeypatch: pytest.MonkeyPatch):
        """Built with the mirror, an unpinned FROM image would silently resolve a mutable tag (possibly on Docker Hub).

        Base images (*.base.Dockerfile) are built by build_base_images.py, outside the mirror.
        """
        monkeypatch.setenv("USE_IMAGE_MIRROR", "1")
        root = Path(__file__).resolve().parents[2] / "utils" / "build" / "docker"
        dockerfiles = [
            *(path for path in root.glob("*/*.Dockerfile") if not path.name.endswith(".base.Dockerfile")),
            *root.glob("*/parametric/Dockerfile"),
        ]
        assert dockerfiles
        unpinned = {
            str(path.relative_to(root)): images
            for path in dockerfiles
            if (images := unpinned_images(dockerfile_image_list(path)))
        }
        assert unpinned == {}


@scenarios.test_the_test
class Test_Repository:
    @pytest.mark.parametrize(
        ("reference", "expected"),
        [
            ("alpine", "alpine"),
            ("alpine:3.22", "alpine"),
            (f"alpine@{DIGEST}", "alpine"),
            (f"alpine:3.22@{DIGEST}", "alpine"),
            ("localhost:5000/org/img:v1", "localhost:5000/org/img"),
            ("localhost:5000/org/img", "localhost:5000/org/img"),
            (f"{MIRROR}/datadog/system-tests:golang_buddy-v2", f"{MIRROR}/datadog/system-tests"),
        ],
    )
    def test_repository(self, reference: str, expected: str):
        assert repository(reference) == expected


@scenarios.test_the_test
class Test_CommittedLock:
    def test_every_locked_image_can_be_pinned(self):
        """mirror_image leaves an image without a valid digest unchanged: it would silently skip the mirror."""
        lock = yaml.safe_load(_image_mirror._LOCK_PATH.read_text(encoding="utf-8"))
        for source, info in lock["images"].items():
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", info["digest"]), source
            assert repository(info["target"]).startswith(f"{MIRROR}/"), source

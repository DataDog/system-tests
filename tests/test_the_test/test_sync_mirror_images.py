import subprocess
from pathlib import Path

import yaml

from utils import pytest, scenarios
from utils._context._image_mirror import repository
from utils.scripts import sync_mirror_images
from utils.scripts.sync_mirror_images import Crane, LockedImage, RegistryError, load_lock, sync

MIRROR = "registry.ddbuild.io/system-tests/mirror"
NEW = "sha256:" + "1" * 64
OLD = "sha256:" + "0" * 64
IMAGE = LockedImage(source="rockylinux:9", target=f"{MIRROR}/rockylinux:9", digest=NEW)
KEEP_ALIVE = f"{MIRROR}/rockylinux:9-111111111111"


class FakeRegistry:
    """crane/ddsign stand-in: `refs` maps every existing reference (tags and digests) to its digest."""

    def __init__(self, refs: dict[str, str], copy_failures: list[str] | None = None):
        self.refs = dict(refs)
        self.copy_failures = list(copy_failures or [])
        self.calls: list[list[str]] = []

    def _resolve(self, ref: str) -> str | None:
        if "@" in ref:
            repo, digest = ref.split("@")
            return digest if any(repository(r) == repo and d == digest for r, d in self.refs.items()) else None
        return self.refs.get(ref)

    def __call__(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        out, err, code = "", "", 0
        match cmd:
            case ["crane", "digest", ref]:
                if not ref.startswith(MIRROR):
                    raise AssertionError(f"upstream registry called: {cmd}")
                digest = self._resolve(ref)
                if digest is None:
                    # what registry.ddbuild.io answers, for a missing tag, digest or repository alike
                    err, code = f"Error: GET https://{ref}: MANIFEST_UNKNOWN: manifest unknown; unknown tag=x", 1
                else:
                    out = digest
            case ["crane", "tag", ref, tag]:
                digest = self._resolve(ref)
                assert digest is not None, ref
                self.refs[f"{ref.split('@')[0]}:{tag}"] = digest
            case ["crane", "copy", "--platform", "all", source, destination]:
                if self.copy_failures:
                    err, code = self.copy_failures.pop(0), 1
                else:
                    self.refs[destination] = source.split("@")[1]
            case ["ddsign", "sign", _]:
                pass
            case _:
                raise AssertionError(f"unexpected command {cmd}")
        return subprocess.CompletedProcess(cmd, code, out, err)

    def upstream_calls(self) -> list[list[str]]:
        """Only copies read from an upstream registry: digest checks to it fail in __call__."""
        return [c for c in self.calls if c[:2] == ["crane", "copy"]]


def _sync(registry: FakeRegistry, *, sign: bool = True) -> int:
    return sync(Crane(run=registry, retry_delays=(0, 0)), [IMAGE], sign=sign, jobs=1, run=registry)


@scenarios.test_the_test
class Test_SyncMirrorImages:
    def test_unchanged_lock_makes_no_upstream_call_and_no_write(self):
        registry = FakeRegistry({KEEP_ALIVE: NEW, IMAGE.target: NEW})
        assert _sync(registry) == 0
        assert registry.calls == [["crane", "digest", KEEP_ALIVE]]

    def test_mutable_tag_moved_by_another_branch_is_ignored(self):
        """The 2026-12-17 incident: a branch with an older lock pointed rockylinux:9 back at an older digest."""
        registry = FakeRegistry({KEEP_ALIVE: NEW, IMAGE.target: OLD})
        assert _sync(registry) == 0
        assert registry.upstream_calls() == []
        assert registry.refs[IMAGE.target] == OLD  # a branch never moves it back

    def test_digest_in_the_mirror_without_keep_alive_tag_is_only_tagged(self):
        registry = FakeRegistry({IMAGE.target: NEW})
        assert _sync(registry) == 0
        assert registry.upstream_calls() == []
        assert registry.refs[KEEP_ALIVE] == NEW
        assert not any(c[0] == "ddsign" for c in registry.calls)

    def test_failed_keep_alive_tag_only_warns(self, capsys: pytest.CaptureFixture[str]):
        """Consumers pull by digest, which is already in the mirror: a failed tag mustn't fail the job."""
        registry = FakeRegistry({IMAGE.target: NEW})

        def tag_denied(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["crane", "tag"]:
                return subprocess.CompletedProcess(cmd, 1, "", "DENIED: requested access to the resource is denied")
            return registry(cmd)

        assert sync(Crane(run=tag_denied), [IMAGE], sign=True, jobs=1, run=tag_denied) == 0
        assert registry.upstream_calls() == []
        assert "[warning] crane tag" in capsys.readouterr().err

    def test_missing_digest_is_copied_from_upstream_by_digest_and_signed(self):
        registry = FakeRegistry({IMAGE.target: OLD})
        assert _sync(registry) == 0
        assert ["crane", "copy", "--platform", "all", f"rockylinux@{NEW}", KEEP_ALIVE] in registry.calls
        assert ["ddsign", "sign", f"{MIRROR}/rockylinux@{NEW}"] in registry.calls
        assert registry.refs[IMAGE.target] == OLD

    def test_rate_limited_copy_is_retried(self):
        registry = FakeRegistry({}, copy_failures=["unexpected status code 403 Forbidden", "429 Too Many Requests"])
        assert _sync(registry) == 0
        assert sum(c[1] == "copy" for c in registry.calls) == 3
        assert registry.refs[KEEP_ALIVE] == NEW

    def test_rate_limited_copy_retries_are_bounded(self):
        registry = FakeRegistry({}, copy_failures=["403 Forbidden"] * 5)
        assert _sync(registry) == 1
        assert sum(c[1] == "copy" for c in registry.calls) == 3

    def test_non_retryable_copy_failure_is_not_retried(self):
        registry = FakeRegistry({}, copy_failures=["UNAUTHORIZED: authentication required"])
        assert _sync(registry) == 1
        assert sum(c[1] == "copy" for c in registry.calls) == 1

    def test_mirror_check_failure_aborts_before_any_copy(self):
        def failing(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            assert cmd[1] == "digest", cmd
            return subprocess.CompletedProcess(cmd, 1, "", "UNAUTHORIZED: authentication required")

        with pytest.raises(RegistryError):
            sync(Crane(run=failing), [IMAGE], sign=True, jobs=1, run=failing)

    def test_head_404_then_get_401_aborts_before_any_copy(self):
        def head_404_then_get_401(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            assert cmd[1] == "digest", cmd
            stderr = (
                f"HEAD request failed, falling back on GET: HEAD https://{cmd[2]}: unexpected status code 404 Not "
                f"Found (HEAD responses have no body, use GET for details)\nError: GET https://{cmd[2]}: "
                "UNAUTHORIZED: authentication required"
            )
            return subprocess.CompletedProcess(cmd, 1, "", stderr)

        with pytest.raises(RegistryError, match="UNAUTHORIZED"):
            sync(Crane(run=head_404_then_get_401), [IMAGE], sign=True, jobs=1, run=head_404_then_get_401)

    @pytest.mark.parametrize(
        "stderr",
        [
            # captured from registry.ddbuild.io on 2026-12-17: never-mirrored repository, missing digest
            "HEAD request failed, falling back on GET: HEAD https://registry.ddbuild.io/v2/system-tests/mirror/"
            "never-mirrored-zz9/manifests/1: unexpected status code 404 Not Found (HEAD responses have no body, "
            "use GET for details)\nError: GET https://registry.ddbuild.io/v2/system-tests/mirror/never-mirrored-zz9/"
            "manifests/1: MANIFEST_UNKNOWN: manifest unknown; unknown tag=1",
            "Error: GET https://registry.ddbuild.io/v2/system-tests/mirror/golang/manifests/sha256:0000: "
            "MANIFEST_UNKNOWN: manifest unknown; unknown manifest name=system-tests/mirror/golang revision=sha256:0000",
        ],
    )
    def test_registry_not_found_answers(self, stderr: str):
        crane = Crane(run=lambda cmd: subprocess.CompletedProcess(cmd, 1, "", stderr))
        assert crane.digest(f"{MIRROR}/never-mirrored-zz9:1") is None

    @pytest.mark.parametrize(
        "stderr",
        [
            "UNAUTHORIZED: authentication required",
            "DENIED: requested access to the resource is denied",
            # crane falls back on GET after a HEAD 404, and the GET fails on auth: not a missing image
            "HEAD request failed, falling back on GET: HEAD https://registry.ddbuild.io/v2/system-tests/mirror/"
            "rockylinux/manifests/9: unexpected status code 404 Not Found (HEAD responses have no body, use GET for "
            "details)\nError: GET https://registry.ddbuild.io/v2/system-tests/mirror/rockylinux/manifests/9: "
            "UNAUTHORIZED: authentication required; [map[Action:pull Class: Name:system-tests/mirror/rockylinux "
            "Type:repository]]",
        ],
    )
    def test_auth_errors_are_not_taken_for_a_missing_image(self, stderr: str):
        crane = Crane(run=lambda cmd: subprocess.CompletedProcess(cmd, 1, "", stderr))
        with pytest.raises(RegistryError):
            crane.digest(f"{MIRROR}/rockylinux:9")

    def test_dry_run_only_reads_the_mirror(self):
        registry = FakeRegistry({IMAGE.target: OLD})
        assert sync(Crane(run=registry), [IMAGE], sign=True, dry_run=True, jobs=1, run=registry) == 0
        assert all(c[:2] == ["crane", "digest"] for c in registry.calls)


@scenarios.test_the_test
class Test_LockedImage:
    def test_references(self):
        image = LockedImage(
            source="ghcr.io/org/img:v1", target=f"{MIRROR}/ghcr.io/org/img:v1", digest="sha256:" + "ab" * 32
        )
        assert image.pinned == f"{MIRROR}/ghcr.io/org/img@sha256:{'ab' * 32}"
        assert image.upstream == f"ghcr.io/org/img@sha256:{'ab' * 32}"
        assert image.keep_alive == f"{MIRROR}/ghcr.io/org/img:v1-abababababab"

    def test_keep_alive_tag_stays_a_valid_tag(self):
        image = LockedImage(source="x:" + "t" * 128, target=f"{MIRROR}/x:" + "t" * 128, digest=NEW)
        assert len(image.keep_alive_tag) == 128
        assert image.keep_alive_tag.endswith("-111111111111")

    def test_load_lock_requires_a_digest(self, tmp_path: Path):
        lock = tmp_path / "lock.yaml"
        lock.write_text(yaml.safe_dump({"images": {"a:1": {"target": f"{MIRROR}/a:1"}}}), encoding="utf-8")
        with pytest.raises(ValueError, match="sha256 digest"):
            load_lock(lock)

    def test_committed_lock_loads(self):
        assert load_lock(sync_mirror_images.LOCK_YAML)

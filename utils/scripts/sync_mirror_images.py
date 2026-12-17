"""Copy into the system-tests mirror every image of mirror_images.lock.yaml whose digest it lacks.

Run by the ``mirror_images`` CI job, on every branch, with crane on PATH and logged in to
both the mirror and the upstream registries:

    python utils/scripts/sync_mirror_images.py --sign [--update-tags]

Consumers pull mirrored images by digest (``<mirror repository>@sha256:...``, see
utils/_context/_image_mirror.py), never by tag, so this script only needs each locked
digest to exist in the mirror repository. It decides that from the mirror alone:

1. ``<repository>:<tag>-<digest12>`` (the *keep-alive tag*) resolves to the locked digest:
   nothing to do. That's one HEAD request to the mirror per image, and no call at all to the
   upstream registries (e.g. Docker Hub) when the lock didn't change.
2. Otherwise, if ``<repository>@<digest>`` is in the mirror, the keep-alive tag is added in the
   mirror (``crane tag``), without any upstream call.
3. Otherwise only, the digest is copied from the upstream registry to the keep-alive tag
   (``crane copy``), and signed with ddsign when ``--sign`` is passed. Rate-limit-shaped
   upstream failures (403/429/5xx) are retried a bounded number of times.

The keep-alive tag is unique to the digest, so pushing it never changes what another branch
pulls, and it keeps the digest tagged, in case the registry garbage-collects untagged manifests.

The mutable mirror tag of the lock target (e.g. ``mirror/rockylinux:9``) is no longer used by
system-tests. With ``--update-tags`` (passed on the default branch only), it is pointed at the
locked digest, in the mirror only, for humans and external users. Branches never move it: a
branch with an older lock would otherwise point it back at an older digest.
"""

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from utils._context._image_mirror import repository  # noqa: E402

LOCK_YAML = REPO_ROOT / "mirror_images.lock.yaml"

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_NOT_FOUND = re.compile(r"MANIFEST_UNKNOWN|NAME_UNKNOWN|NOT_FOUND|\b404\b|not found", re.IGNORECASE)
# Upstream failures worth retrying: Docker Hub's Cloudflare front answers 403 when it throttles, 429 is the
# documented rate limit, and 5xx/network errors are transient.
_RETRYABLE = re.compile(
    r"\b(403|429|50[0234])\b|Forbidden|TOOMANYREQUESTS|too many requests|TLS handshake timeout|i/o timeout"
    r"|connection reset|unexpected EOF",
    re.IGNORECASE,
)
_TAG_MAX_LENGTH = 128

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


class RegistryError(RuntimeError):
    pass


class LockError(ValueError):
    pass


@dataclass(frozen=True)
class LockedImage:
    source: str
    target: str
    digest: str

    @property
    def mirror_repository(self) -> str:
        return repository(self.target)

    @property
    def pinned(self) -> str:
        return f"{self.mirror_repository}@{self.digest}"

    @property
    def upstream(self) -> str:
        return f"{repository(self.source)}@{self.digest}"

    @property
    def target_tag(self) -> str:
        name = self.target.split("@", 1)[0]
        last_component = name.rsplit("/", 1)[-1]
        return last_component.rsplit(":", 1)[1] if ":" in last_component else "latest"

    @property
    def keep_alive_tag(self) -> str:
        suffix = f"-{self.digest.removeprefix('sha256:')[:12]}"
        return self.target_tag[: _TAG_MAX_LENGTH - len(suffix)] + suffix

    @property
    def keep_alive(self) -> str:
        return f"{self.mirror_repository}:{self.keep_alive_tag}"


def load_lock(path: Path = LOCK_YAML) -> list[LockedImage]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    images = data.get("images") if isinstance(data, dict) else None
    if not isinstance(images, dict):
        raise LockError(f"{path}: no 'images' mapping")

    result: list[LockedImage] = []
    for source, info in sorted(images.items()):
        target = info.get("target") if isinstance(info, dict) else None
        digest = info.get("digest") if isinstance(info, dict) else None
        if not isinstance(target, str) or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise LockError(f"{path}: {source} needs a target and a sha256 digest")
        result.append(LockedImage(source=source, target=target, digest=digest))
    return result


class Crane:
    def __init__(self, run: Runner = _run, retry_delays: tuple[float, ...] = (15, 45)):
        self._run = run
        self._retry_delays = retry_delays

    def digest(self, reference: str) -> str | None:
        """Digest `reference` resolves to, None if it doesn't exist. Raises RegistryError on any other failure."""
        result = self._run(["crane", "digest", reference])
        if result.returncode == 0:
            return result.stdout.strip()
        if _NOT_FOUND.search(result.stderr):
            return None
        raise RegistryError(f"crane digest {reference}: {result.stderr.strip() or f'exit {result.returncode}'}")

    def tag(self, reference: str, tag: str) -> None:
        result = self._run(["crane", "tag", reference, tag])
        if result.returncode != 0:
            raise RegistryError(f"crane tag {reference} {tag}: {result.stderr.strip()}")

    def copy(self, source: str, destination: str) -> None:
        """Copy every platform of `source`, retrying rate-limit-shaped and transient failures."""
        cmd = ["crane", "copy", "--platform", "all", source, destination]
        for attempt, delay in enumerate((*self._retry_delays, None), 1):
            result = self._run(cmd)
            if result.returncode == 0:
                return
            error = result.stderr.strip()
            if delay is None or not _RETRYABLE.search(error):
                raise RegistryError(f"crane copy {source} {destination} (attempt {attempt}): {error}")
            print(f"  ! copy of {source} failed (attempt {attempt}), retrying in {delay}s: {error}", flush=True)
            time.sleep(delay)


@dataclass
class Plan:
    present: list[LockedImage]
    to_tag: list[LockedImage]
    to_copy: list[LockedImage]
    to_move: list[LockedImage]


def plan(crane: Crane, images: list[LockedImage], *, update_tags: bool, jobs: int) -> Plan:
    """Decide what to do for each image, from the mirror alone."""

    def check(image: LockedImage) -> tuple[LockedImage, str, bool]:
        if crane.digest(image.keep_alive) == image.digest:
            state = "present"
        elif crane.digest(image.pinned) == image.digest:
            state = "tag"
        else:
            state = "copy"
        move = update_tags and crane.digest(image.target) != image.digest
        return image, state, move

    result = Plan(present=[], to_tag=[], to_copy=[], to_move=[])
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(check, image) for image in images]
        for future in futures:
            try:
                image, state, move = future.result()
            except RegistryError as exc:
                errors.append(str(exc))
                continue
            {"present": result.present, "tag": result.to_tag, "copy": result.to_copy}[state].append(image)
            if move:
                result.to_move.append(image)

    if errors:
        # auth, network or registry failure, not a 404: copying would hide it behind a flood of upstream calls
        raise RegistryError("mirror check failed:\n  " + "\n  ".join(errors))
    return result


def sync(
    crane: Crane,
    images: list[LockedImage],
    *,
    sign: bool,
    update_tags: bool,
    dry_run: bool = False,
    jobs: int = 16,
    run: Runner = _run,
) -> int:
    todo = plan(crane, images, update_tags=update_tags, jobs=jobs)
    print(
        f"{len(images)} locked image(s): {len(todo.present)} in the mirror, {len(todo.to_tag)} to tag in the mirror, "
        f"{len(todo.to_copy)} to copy from upstream, {len(todo.to_move)} mutable tag(s) to update.",
        flush=True,
    )
    for image in todo.to_copy:
        print(f"  + {image.upstream} -> {image.keep_alive}", flush=True)
    if dry_run:
        return 0

    errors: list[str] = []

    def attempt(action: Callable[[], None]) -> bool:
        try:
            action()
        except RegistryError as exc:
            errors.append(str(exc))
            print(f"  [error] {exc}", file=sys.stderr, flush=True)
            return False
        return True

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(lambda i: attempt(lambda: crane.tag(i.pinned, i.keep_alive_tag)), todo.to_tag))
        copied = [
            image
            for image, ok in zip(
                todo.to_copy,
                pool.map(lambda i: attempt(lambda: crane.copy(i.upstream, i.keep_alive)), todo.to_copy),
                strict=True,
            )
            if ok
        ]
        # only once the digest is in the mirror
        movable = [i for i in todo.to_move if i not in todo.to_copy or i in copied]
        list(pool.map(lambda i: attempt(lambda: crane.tag(i.pinned, i.target_tag)), movable))

    if sign:
        for image in copied:
            result = run(["ddsign", "sign", image.pinned])
            if result.returncode != 0:
                errors.append(f"ddsign sign {image.pinned}: {result.stderr.strip()}")

    if errors:
        print(f"\n{len(errors)} error(s):", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("Mirror is up to date.", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lock-yaml", type=Path, default=LOCK_YAML)
    parser.add_argument("--sign", action="store_true", help="Sign the images copied by this run with ddsign")
    parser.add_argument(
        "--update-tags",
        action="store_true",
        help="Also point the mutable mirror tags at the locked digests (default branch only)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Only print what would be done (registry reads only)")
    parser.add_argument("--jobs", type=int, default=16)
    args = parser.parse_args()

    try:
        return sync(
            Crane(),
            load_lock(args.lock_yaml),
            sign=args.sign,
            update_tags=args.update_tags,
            dry_run=args.dry_run,
            jobs=args.jobs,
        )
    except (RegistryError, LockError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

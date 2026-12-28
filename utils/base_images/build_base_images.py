"""Rebuild and push weblog base images when their content-hash tag is missing from Docker Hub or the mirror.

For each library with a `utils/build/docker/<library>/docker-bake.hcl` and each target in its
"default" group, this script:

  1. Resolves the bake config via `docker buildx bake --print`.
  2. Parses `COPY` instructions in the Dockerfile for local dependencies.
  3. Hardlinks those files + the Dockerfile into an isolated build context.
  4. Hashes normalized build arguments, the target platforms + that context.
  5. Appends "-<hash12>" to the base tag (e.g. `datadog/system-tests:express4.base-<hash12>`).
  6. Skips if that tag already exists in the system-tests mirror (``MIRROR_REGISTRY``, where CI
     pulls it from); otherwise publishes it as a multi-arch image: each platform in ``PLATFORMS``
     is built natively and pushed to Docker Hub as ``<tag>-<arch>`` (``--platform``, one CI job
     per architecture), then ``--merge`` combines those into a manifest list under ``<tag>`` on
     Docker Hub, copies it to the mirror, and signs the mirror copy with ddsign. Without either
     flag, both steps run in sequence.

The mirror copy is only written once the Docker Hub copy exists, so a tag in the mirror is on
Docker Hub too: an already published image is detected without any Docker Hub call, which keeps
these jobs working when Docker Hub throttles or challenges the CI egress.

Idempotent: never overwrites an existing tag. The prospective aliases and tags are compared with
``utils/build/docker/base-images.lock.json`` on every run. Use ``--update-lock`` to atomically
regenerate that file after the new images have been published.

Dockerfile constraints (required for dependency detection to work):
  - No `ADD`; use `COPY <source> <dest>` only (one source per instruction, no remote URLs).
  - Sources are paths relative to the Dockerfile's directory; wildcards via `Path.glob()` are OK.
  - No `RUN --mount` (those paths are invisible to this script).
  - `COPY --from=<stage-or-image>` is skipped (not a local path).

The isolated build context ensures any missed dependency causes a loud build failure rather than
a silently incomplete image.
"""

import argparse
import concurrent.futures
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Import the sibling stdlib-only helper without requiring the package form when
# this file is executed directly.
try:
    from .base_image import ALIAS_PREFIX, LOCK_PATH, LOCK_VERSION, load_base_image_lock, mirror_base_image
    from .wait_for_base_image import docker_login
except ImportError:  # pragma: no cover - direct script execution
    from base_image import ALIAS_PREFIX, LOCK_PATH, LOCK_VERSION, load_base_image_lock, mirror_base_image
    from wait_for_base_image import docker_login

BUILD_CONTEXT_ROOT = REPO_ROOT / ".base_images_build"
_LOGGER = logging.getLogger("build_base_images")
_STDERR_HANDLER = logging.StreamHandler(sys.stderr)
_STDERR_HANDLER.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))
_LOGGER.addHandler(_STDERR_HANDLER)
_LOGGER.setLevel(logging.INFO)
logger = _LOGGER

_SOURCE_AND_DEST_TOKEN_COUNT = 2
_CONTENT_HASH_LENGTH = 12
_MANIFEST_INSPECT_ATTEMPTS = 3
_MANIFEST_INSPECT_RETRY_DELAY_SECONDS = 5.0
_MISSING_MANIFEST_ERRORS = ("manifest unknown", "no such manifest")
_SUPPORTED_BAKE_FIELDS = {"args", "context", "dockerfile", "tags"}
_BASE_TAG_PREFIX = "datadog/system-tests:"
_REGULAR_FILE_MODE = 0o644
_EXECUTABLE_FILE_MODE = 0o755

# Every base image is published as a multi-arch manifest list: linux/amd64 for CI, linux/arm64 for
# Apple Silicon machines. Part of the content hash, so changing it publishes new tags instead of
# skipping existing images built for other platforms.
PLATFORMS = ("linux/amd64", "linux/arm64")


def platform_tag(tag: str, platform: str) -> str:
    """Return the intermediate single-platform tag merged into the multi-arch ``tag``."""
    return f"{tag}-{platform.rsplit('/', 1)[-1]}"


def published_tags(tag: str) -> list[str]:
    """Return every reference ``tag`` is published under: the system-tests mirror, then Docker Hub.

    The mirror comes first: it is only written after Docker Hub (see ``_push_missing``), so when it has
    the tag, Docker Hub has it too and is not called.
    """
    return [mirror_base_image(tag), tag]


def _bake_file(library: str) -> Path:
    return REPO_ROOT / "utils" / "build" / "docker" / library / "docker-bake.hcl"


def _base_image_libraries() -> list[str]:
    return sorted(path.parent.name for path in (REPO_ROOT / "utils" / "build" / "docker").glob("*/docker-bake.hcl"))


def _run(cmd: list[str], *, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess:
    """Run a command and print its output if it fails."""
    result = subprocess.run(cmd, cwd=cwd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error("Error: command failed: %s", " ".join(cmd))
        if result.stdout:
            logger.error("%s", result.stdout)
        if result.stderr:
            logger.error("%s", result.stderr)
        result.check_returncode()
    return result


def _run_streaming(cmd: list[str], *, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess:
    """Run a command while streaming its output to the parent process."""
    result = subprocess.run(cmd, cwd=cwd, check=False)
    if result.returncode != 0:
        logger.error("Error: command failed: %s", " ".join(cmd))
        result.check_returncode()
    return result


def _all_bake_configs(bake_file: Path) -> dict[str, dict]:
    """Return the resolved config for each default bake target."""
    result = _run(["docker", "buildx", "bake", "--print", "--progress", "quiet", "-f", str(bake_file), "default"])
    return json.loads(result.stdout)["target"]


def _files_under(context_root: Path, path: Path) -> list[Path]:
    """Return the non-ignored files under a context-relative path."""
    result = _run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", str(path)], cwd=context_root)
    files = sorted(Path(line) for line in result.stdout.splitlines() if line)
    if not files:
        raise ValueError(
            f"{context_root / path}: matched by a COPY source, but every file under it is "
            "gitignored (or it is not inside a git repository at all)"
        )
    return files


def _dockerfile_logical_lines(dockerfile: Path) -> list[str]:
    """Return joined Dockerfile instructions without comments or blank lines."""
    logical_lines: list[str] = []
    buffer = ""
    for raw_line in dockerfile.read_text().splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("#")):
            continue
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        logical_lines.append(buffer.strip())
        buffer = ""
    if buffer:  # pragma: no cover - malformed Dockerfile ending on a continuation
        logical_lines.append(buffer.strip())
    return logical_lines


def parse_copy_dependencies(dockerfile: Path) -> list[str]:
    """Return local COPY sources and validate Dockerfile constraints."""
    dependencies: list[str] = []
    for line in _dockerfile_logical_lines(dockerfile):
        instruction, _, rest = line.partition(" ")
        instruction = instruction.upper()

        if instruction == "ADD":
            raise ValueError(f"{dockerfile}: ADD is not allowed in a base Dockerfile, use COPY instead: {line!r}")

        if instruction == "RUN" and "--mount" in rest:
            raise ValueError(f"{dockerfile}: RUN --mount is not allowed in a base Dockerfile: {line!r}")

        if instruction != "COPY":
            continue

        tokens = rest.split()
        flags = [t for t in tokens if t.startswith("--")]
        paths = [t for t in tokens if not t.startswith("--")]

        if any(flag.startswith("--from=") for flag in flags):
            continue  # copies from another build stage or an external image, not a local path

        if paths and paths[0].startswith("["):
            raise ValueError(
                f"{dockerfile}: exec-form (JSON array) COPY is not supported, use 'COPY <source> <dest>': {line!r}"
            )

        if len(paths) != _SOURCE_AND_DEST_TOKEN_COUNT:
            raise ValueError(
                f"{dockerfile}: COPY must be of the form 'COPY [flags] <source> <dest>' "
                f"(exactly one source), got: {line!r}"
            )

        source, _dest = paths
        dependencies.append(source)

    return dependencies


def _dependency_paths(context_root: Path, dockerfile: Path) -> list[Path]:
    """Return sorted, unique dependency paths within the build context."""
    files: set[Path] = set()
    for source in parse_copy_dependencies(dockerfile):
        matches = sorted(context_root.glob(source))
        if not matches:
            raise ValueError(f"{dockerfile}: COPY source {source!r} matched no files")

        for match in matches:
            resolved = match.resolve()
            try:
                relative = resolved.relative_to(context_root)
            except ValueError:
                raise ValueError(
                    f"{dockerfile}: COPY source {source!r} escapes the Dockerfile's context directory ({context_root})"
                ) from None
            files.update(_files_under(context_root, relative))
    return sorted(files)


def compute_hash(build_dir: Path, bake_config: dict, platforms: tuple[str, ...] = PLATFORMS) -> str:
    """Hash repository-controlled build arguments, target platforms and materialized context."""
    digest = hashlib.sha256()

    unsupported = set(bake_config) - _SUPPORTED_BAKE_FIELDS
    if unsupported:
        raise ValueError(
            "Unsupported Bake target field(s), define their hash semantics before use: "
            + ", ".join(sorted(unsupported))
        )
    args = bake_config.get("args", {})
    if not isinstance(args, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in args.items()
    ):
        raise ValueError("Bake target args must be a string-to-string mapping")
    digest.update(
        json.dumps({"args": args, "platforms": sorted(platforms)}, sort_keys=True, separators=(",", ":")).encode()
    )

    for file in sorted(p for p in build_dir.rglob("*") if p.is_file()):
        digest.update(str(file.relative_to(build_dir)).encode())
        digest.update(_normalized_file_mode(file).to_bytes(4, "big"))
        digest.update(file.read_bytes())

    return digest.hexdigest()[:_CONTENT_HASH_LENGTH]


def alias_for_base_tag(library: str, base_tag: str) -> str:
    """Convert a base tag into its stable BuildKit context alias."""
    if not base_tag.startswith(_BASE_TAG_PREFIX) or not base_tag.endswith(".base"):
        raise ValueError(f"Base target tag must match datadog/system-tests:<name>.base, got {base_tag!r}")
    name = base_tag.removeprefix(_BASE_TAG_PREFIX).removesuffix(".base")
    normalized = "".join(character if character.isalnum() else "_" for character in name.lower())
    normalized = "_".join(part for part in normalized.split("_") if part)
    if not normalized:
        raise ValueError(f"Could not derive an alias from base tag {base_tag!r}")
    normalized_library = "_".join(part for part in library.lower().replace("-", "_").split("_") if part)
    return f"{ALIAS_PREFIX}{normalized_library}_{normalized}"


def lock_images(targets: list[tuple]) -> dict[str, str]:
    """Build a sorted lock mapping, rejecting aliases that normalize to one key."""
    images: dict[str, str] = {}
    sources: dict[str, str] = {}
    for library, _bake_file_path, target, tag, _build_dir, _dockerfile in targets:
        base_tag, separator, content_hash = tag.rpartition("-")
        if not separator or len(content_hash) != _CONTENT_HASH_LENGTH:
            raise ValueError(f"Unexpected content-addressed base tag {tag!r}")
        alias = alias_for_base_tag(library, base_tag)
        source = f"{library}/{target}"
        if alias in images:
            raise ValueError(f"Alias collision for {alias}: {sources[alias]} and {source}")
        images[alias] = tag
        sources[alias] = source
    return dict(sorted(images.items()))


def _write_lock(images: dict[str, str], lock_path: Path = LOCK_PATH) -> None:
    """Atomically write a stable, versioned base-image lock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps({"version": LOCK_VERSION, "images": dict(sorted(images.items()))}, indent=2) + "\n"
    with tempfile.NamedTemporaryFile("w", dir=lock_path.parent, prefix=f".{lock_path.name}.", delete=False) as file:
        temporary_path = Path(file.name)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    temporary_path.replace(lock_path)


def _lock_drift(prospective: dict[str, str], lock_path: Path = LOCK_PATH, *, full: bool = True) -> bool:
    """Report whether the committed lock differs from a prospective mapping."""
    try:
        committed = load_base_image_lock(lock_path)
    except ValueError:
        logger.exception("Base-image lock drift")
        return True

    compared_committed = committed if full else {alias: committed.get(alias) for alias in prospective}
    if compared_committed == prospective:
        logger.info("Base-image lock is up to date")
        return False

    logger.info("Base-image lock is stale:")
    aliases = (set(committed) | set(prospective)) if full else set(prospective)
    for alias in sorted(aliases):
        if committed.get(alias) != prospective.get(alias):
            logger.info("  %s: %s -> %s", alias, committed.get(alias, "(missing)"), prospective.get(alias, "(removed)"))
    return True


def _normalized_file_mode(path: Path) -> int:
    """Return the file mode represented by Git: regular or executable."""
    return _EXECUTABLE_FILE_MODE if path.stat().st_mode & stat.S_IXUSR else _REGULAR_FILE_MODE


def _link_or_copy(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    normalized_mode = _normalized_file_mode(source)
    if stat.S_IMODE(source.stat().st_mode) == normalized_mode:
        try:
            os.link(source, dest)
            return
        except OSError:
            pass  # e.g. source and dest are on different filesystems

    # A hardlink cannot be chmodded without mutating the checkout. Copy when
    # the checkout's umask produced permissions Git does not represent.
    shutil.copy2(source, dest)
    dest.chmod(normalized_mode)


def materialize_build_context(
    library: str, target: str, context_root: Path, dockerfile: Path, dependencies: list[Path]
) -> Path:
    """Create an isolated build context containing the Dockerfile and dependencies."""
    build_dir = BUILD_CONTEXT_ROOT / library / target
    shutil.rmtree(build_dir, ignore_errors=True)
    build_dir.mkdir(parents=True)

    for file in dependencies:
        _link_or_copy(context_root / file, build_dir / file)

    _link_or_copy(dockerfile, build_dir / dockerfile.relative_to(context_root))

    logger.info("Build context for %s/%s (%s):", library, target, build_dir)
    for file in sorted(build_dir.rglob("*")):
        if file.is_file():
            logger.info("  %s", file.relative_to(build_dir))

    return build_dir


def image_exists(
    tag: str,
    *,
    attempts: int = _MANIFEST_INSPECT_ATTEMPTS,
    retry_delay_seconds: float = _MANIFEST_INSPECT_RETRY_DELAY_SECONDS,
) -> bool:
    """Return whether a tag exists, retrying inconclusive registry failures."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")

    for attempt in range(1, attempts + 1):
        result = subprocess.run(
            ["docker", "manifest", "inspect", tag],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return True

        error = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        if any(missing_error in error.lower() for missing_error in _MISSING_MANIFEST_ERRORS):
            if error:
                logger.info("%s", error)
            return False

        if error:
            logger.info("%s", error)
        if attempt < attempts:
            logger.warning("Warning: failed to inspect %s; retrying in %ss", tag, retry_delay_seconds)
            time.sleep(retry_delay_seconds)
            continue

        raise RuntimeError(f"Could not determine whether {tag} exists after {attempts} attempts")

    raise AssertionError("unreachable")


def build_and_push(
    bake_file: Path, target: str, tag: str, build_dir: Path, dockerfile_name: str, platform: str
) -> None:
    # Select architecture-tagged parent images from the same platform as the CI build.
    target_arch = platform.split("/")[1]
    logger.info("Building and pushing %s", tag)
    _run_streaming(
        [
            "docker",
            "buildx",
            "bake",
            "--push",
            "--progress=plain",
            "--set",
            f"{target}.tags={tag}",
            "--set",
            f"{target}.context={build_dir}",
            "--set",
            f"{target}.dockerfile={dockerfile_name}",
            "--set",
            f"{target}.platform={platform}",
            "--set",
            f"{target}.args.TARGETARCH={target_arch}",
            "-f",
            str(bake_file),
            target,
        ]
    )


def create_manifest_list(tags: list[str], sources: list[str]) -> None:
    """Push one manifest list, made of ``sources``, under every tag of ``tags`` (blobs are copied as needed)."""
    logger.info("Creating multi-arch %s from %s", ", ".join(tags), ", ".join(sources))
    tag_args = [arg for tag in tags for arg in ("--tag", tag)]
    _run_streaming(["docker", "buildx", "imagetools", "create", *tag_args, *sources])


def ensure_signed(tag: str) -> None:
    """Sign a pushed image with ddsign (needs the image-integrity DDSIGN_ID_TOKEN), unless already signed.

    Checked on every run, so a mirror copy left unsigned by a failed run (ddsign failure, or a push
    failing after the mirror tag was pushed) gets signed by the next one.
    """
    manifest = _run(["docker", "buildx", "imagetools", "inspect", tag, "--format", "{{json .Manifest}}"])
    repository = tag.rpartition(":")[0]
    reference = f"{repository}@{json.loads(manifest.stdout)['digest']}"

    # `ddsign resolve` prints where the signature of a digest is stored (whether it exists or not)
    signature = _run(["ddsign", "resolve", reference]).stdout.strip()
    if image_exists(signature):
        logger.info("%s is already signed (%s)", reference, signature)
        return

    logger.info("Signing %s", reference)
    _run_streaming(["ddsign", "sign", reference])


def _image_state(tag: str) -> str:
    try:
        return "exists" if image_exists(tag) else "missing"
    except RuntimeError:
        return "unknown"  # e.g. no credentials for the mirror on a developer machine


def report_target(library: str, _bake_file: Path, target: str, tag: str, _build_dir: Path, _dockerfile: str) -> None:
    states = ", ".join(f"{reference}: {_image_state(reference)}" for reference in published_tags(tag))
    logger.info("%s/%s: %s (%s)", library, target, tag, states)


def build_platform(
    _library: str, bake_file: Path, target: str, tag: str, build_dir: Path, dockerfile: str, *, platform: str
) -> None:
    """Build and push the single-platform image that --merge later folds into ``tag``."""
    # Mirror first: when it has the tag, Docker Hub is not called. When only Docker Hub has it,
    # --merge copies it to the mirror.
    for published in published_tags(tag):
        if image_exists(published):
            logger.info("%s already exists, skipping", published)
            return

    single_platform_tag = platform_tag(tag, platform)
    if image_exists(single_platform_tag):
        logger.info("%s already exists, skipping", single_platform_tag)
        return

    build_and_push(bake_file, target, single_platform_tag, build_dir, dockerfile, platform)


def merge_platforms(
    _library: str, _bake_file: Path, _target: str, tag: str, _build_dir: Path, _dockerfile: str
) -> None:
    """Publish ``tag`` on Docker Hub and in the mirror, as a manifest list of its single-platform images."""
    mirror_tag = mirror_base_image(tag)
    if image_exists(mirror_tag):
        # the mirror is written after Docker Hub: no need to check Docker Hub
        logger.info("%s already exists, skipping the push", mirror_tag)
    else:
        _push_missing(tag)

    ensure_signed(mirror_tag)


def _push_missing(tag: str) -> None:
    """Publish ``tag`` on Docker Hub if it is missing there, then copy it to the mirror.

    Never the other way around: a tag in the mirror must be on Docker Hub too (see ``published_tags``).
    """
    if not image_exists(tag):
        sources = [platform_tag(tag, platform) for platform in PLATFORMS]
        missing = [source for source in sources if not image_exists(source)]
        if missing:
            raise RuntimeError(
                f"Cannot create {tag}, single-platform image(s) not published: {', '.join(missing)} "
                "(did every build_base_images_<arch> job succeed?)"
            )
        create_manifest_list([tag], sources)

    # copy the multi-arch image as is, so both registries serve the same digest
    create_manifest_list([mirror_base_image(tag)], [tag])


def _run_for_targets(action: Callable[..., None], targets: list[tuple], **kwargs: str) -> list[str]:
    """Run ``action`` on every target in parallel and return the targets that failed."""
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(action, *t, **kwargs): (t[0], t[2]) for t in targets}
        for future in concurrent.futures.as_completed(futures):
            library, target = futures[future]
            try:
                future.result()
            except Exception:  # surface any target failure as a non-zero exit
                logger.exception("Error: %s/%s failed", library, target)
                failures.append(f"{library}/{target}")
    return sorted(failures)


def process_library(library: str) -> list[tuple]:
    """Prepare each bake target for a library."""
    bake_file = _bake_file(library)
    if not bake_file.exists():
        return []

    targets = []
    for target, bake_config in _all_bake_configs(bake_file).items():
        unsupported = set(bake_config) - _SUPPORTED_BAKE_FIELDS
        if unsupported:
            raise ValueError(
                f"{bake_file} target {target}: unsupported Bake field(s): {', '.join(sorted(unsupported))}"
            )
        # `docker buildx bake --print` may report `context` as absolute or relative.
        context_root = (REPO_ROOT / bake_file.parent / bake_config["context"]).resolve()
        dockerfile = context_root / bake_config["dockerfile"]

        dependencies = _dependency_paths(context_root, dockerfile)

        # Materialize before hashing, so the hash is computed from the exact files the build
        # will see.
        build_dir = materialize_build_context(library, target, context_root, dockerfile, dependencies)

        tags = bake_config.get("tags")
        if not isinstance(tags, list) or len(tags) != 1 or not isinstance(tags[0], str):
            raise ValueError(f"{bake_file} target {target}: exactly one string tag is required")
        base_tag = tags[0]
        alias_for_base_tag(library, base_tag)
        content_hash = compute_hash(build_dir, bake_config)
        tag = f"{base_tag}-{content_hash}"
        targets.append((library, bake_file, target, tag, build_dir, bake_config["dockerfile"]))

    return targets


def _changed_libraries() -> set[str] | None:
    """Return libraries changed from origin/main, or None if unknown."""
    try:
        merge_base = subprocess.run(
            ["git", "merge-base", "HEAD", "origin/main"], cwd=REPO_ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
        diff = subprocess.run(
            ["git", "diff", "--name-only", merge_base, "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except subprocess.CalledProcessError as exc:
        logger.warning("Warning: could not determine changed libraries (%s); processing all libraries", exc)
        return None

    changed_paths = set(diff.splitlines())
    if changed_paths & {"utils/base_images/build_base_images.py", "utils/base_images/base_image.py"}:
        logger.info("--changed-only: base-image tooling changed; processing all libraries")
        return None

    prefix = "utils/build/docker/"
    return {line[len(prefix) :].split("/", 1)[0] for line in changed_paths if line.startswith(prefix)} - {""}


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild and push weblog base images with a content-hash tag")
    parser.add_argument("--library", help="Only process this library (default: all libraries)")
    parser.add_argument(
        "--changed-only",
        action="store_true",
        help="Only process libraries whose files changed vs the merge-base with origin/main "
        "(falls back to all libraries if that cannot be determined)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only print the computed tag and whether it exists on Docker Hub and the mirror; never build or push",
    )
    parser.add_argument(
        "--update-lock",
        action="store_true",
        help="Regenerate utils/build/docker/base-images.lock.json without building or pushing",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--platform",
        choices=PLATFORMS,
        help="Only build and push the single-platform <tag>-<arch> images for this platform",
    )
    mode.add_argument(
        "--merge",
        action="store_true",
        help="Only combine the already pushed single-platform images into the multi-arch <tag>, "
        "on Docker Hub and in the mirror",
    )
    args = parser.parse_args()

    if args.update_lock and (args.library or args.changed_only or args.dry_run or args.platform or args.merge):
        parser.error(
            "--update-lock cannot be combined with --library, --changed-only, --dry-run, --platform or --merge"
        )
    if args.dry_run and (args.platform or args.merge):
        parser.error("--dry-run cannot be combined with --platform or --merge")

    if args.library:
        if not _bake_file(args.library).exists():
            logger.error("Error: unknown library %r: no bake file at %s", args.library, _bake_file(args.library))
            sys.exit(1)
        libraries = [args.library]
    else:
        libraries = _base_image_libraries()
        if args.changed_only:
            changed = _changed_libraries()
            if changed is not None:
                libraries = [lib for lib in libraries if lib in changed]
                logger.info("--changed-only: processing %s", libraries or "(no changed libraries)")

    targets = []
    for library in libraries:
        targets += process_library(library)

    prospective = lock_images(targets)
    if args.update_lock:
        _write_lock(prospective)
        logger.info("Updated %s with %d base images", LOCK_PATH, len(prospective))
        return

    if args.dry_run:
        drift = _lock_drift(prospective, full=not args.library and not args.changed_only)
        failures = _run_for_targets(report_target, targets)
        if drift:
            logger.error("The committed lock is stale. Regenerate and commit it:")
            logger.error("  python utils/scripts/update-base-images-lock.py")
        sys.exit(1 if failures or drift else 0)

    # Only log in when there is something to build: most commits change no base image, and then the
    # job makes no call to Docker Hub at all. The login is retried on transient Docker Hub errors.
    if targets:
        docker_login("DOCKER_LOGIN", "DOCKER_LOGIN_PASS")
    else:
        logger.info("No base image to process: not logging in to Docker Hub")

    steps: list[tuple[Callable[..., None], dict[str, str]]]
    if args.platform:
        # The lock is only checked by the --merge step, once the multi-arch images exist.
        steps = [(build_platform, {"platform": args.platform})]
    elif args.merge:
        steps = [(merge_platforms, {})]
    else:
        steps = [(build_platform, {"platform": platform}) for platform in PLATFORMS] + [(merge_platforms, {})]

    for action, kwargs in steps:
        failures = _run_for_targets(action, targets, **kwargs)
        if failures:
            logger.error("The following targets failed to build/push:")
            for failure in failures:
                logger.error("  %s", failure)
            sys.exit(1)

    if not args.platform and _lock_drift(prospective, full=not args.library and not args.changed_only):
        logger.error("Base images are published, but the committed lock is stale. Regenerate and commit it:")
        logger.error("  python utils/scripts/update-base-images-lock.py")
        sys.exit(1)


if __name__ == "__main__":
    main()

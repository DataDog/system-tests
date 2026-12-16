"""Regenerate the mirror-images manifest and lock file from the CI scenarios.

Run from a system-tests checkout, with the runner venv active:

    python utils/scripts/update_mirror_images.py

It unions every Docker image required by the CI-run ``DockerScenario`` instances
(across the full library x weblog matrix) and by the ``format.sh`` Node.js linters
(declared in ``utils/format/steps.py``), records them in ``mirror_images.yaml`` via the
dd-repo-tools ``mirror_images.py add`` command, then resolves digests into
``mirror_images.lock.yaml`` via ``lock``.

``mirror_images.yaml`` is rebuilt from scratch on every run: images no longer
required by any scenario (e.g. an image whose tag was replaced) are
dropped, and ``lock`` then prunes their entries from ``mirror_images.lock.yaml``.

It never pushes or mirrors anything: commit the updated ``mirror_images.yaml``
and ``mirror_images.lock.yaml`` yourself.

Companion to ``utils/scripts/get-image-list.py`` (which emits a docker-compose
file of images to pull for a *single* scenario/library/weblog); this script is
docker-free for the enumeration step and covers *all* CI scenarios at once.
``lock`` does require a registry tool (crane/skopeo/docker) and network access.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Make `utils` importable and resolve paths regardless of the caller's cwd, so a
# plain `python utils/scripts/update_mirror_images.py` works.
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from utils._context._scenarios import get_all_scenarios, DockerScenario  # noqa: E402
from utils._context._scenarios.parametric import ParametricScenario  # noqa: E402
from utils._context.containers import dockerfile_image_list  # noqa: E402
from utils._context.weblog_metadata import WeblogMetaData  # noqa: E402

# Pinned dd-repo-tools mirror_images.py (override with $MIRROR_IMAGES_URL).
MIRROR_IMAGES_URL = os.environ.get(
    "MIRROR_IMAGES_URL",
    "https://binaries.ddbuild.io/dd-repo-tools/default/ca/457b58d8c5ae7dad8ce0cba3c5d99171a843d678/mirror_images.py",
)

# Destination registry for the mirrored images (override with $MIRROR_DEST_REGISTRY).
DEFAULT_DEST_REGISTRY = "registry.ddbuild.io/system-tests/mirror"

MIRROR_YAML = REPO_ROOT / "mirror_images.yaml"
LOCK_YAML = REPO_ROOT / "mirror_images.lock.yaml"
BUILDKITD_TOML = REPO_ROOT / "utils" / "build" / "docker" / "buildkitd.toml"
FORMAT_SCRIPT = REPO_ROOT / "utils" / "format" / "steps.py"
K8S_CLUSTER_PROVIDER = REPO_ROOT / "utils" / "k8s_lib_injection" / "k8s_cluster_provider.py"

# Canonical header for mirror_images.yaml. The mirror_images.py `add` command
# rewrites the file through a YAML parser and drops comments, so the script
# restores this header after every run.
MIRROR_YAML_HEADER = """\
---
# Docker images mirrored into registry.ddbuild.io/system-tests/mirror.
#
# This file is generated: it lists every image required by the CI scenarios.
# Regenerate after changing scenarios or weblog Dockerfiles with:
#
#   python utils/scripts/update_mirror_images.py
#
# (also refreshes mirror_images.lock.yaml; commit both). The
# `mirror_images_check` CI job fails if this file is out of date.
"""

# Scenarios excluded from the GitLab end-to-end pipeline. Mirrors the
# `excluded_scenarios` input in .gitlab-ci.yml so the mirrored image set matches
# what actually runs in CI. Override with --exclude when the CI list changes.
DEFAULT_EXCLUDED = ("DEBUGGER_EXPRESSION_LANGUAGE",)


def _library_weblog_pairs() -> list[tuple[str, str]]:
    """Every (library, weblog) pair with a weblog Dockerfile, from the libraries' weblog metadata.

    WeblogContainer.get_image_list reads utils/build/docker/<library>/<weblog>.Dockerfile, so
    weblogs without one (e.g. envoy) need no image. Integration-framework weblogs fan out into
    <weblog>@<version>, which all build from <weblog>.Dockerfile. The empty pair captures
    library-independent images (agent, integrations, buddies) that every get_image_list call
    returns regardless of arguments.
    """
    pairs = {("", "")}
    for library_dir in Path("utils/build/docker").iterdir():
        if not library_dir.is_dir():
            continue
        for weblog in WeblogMetaData.load(library_dir.name):
            name = weblog.name.partition("@")[0]
            if (library_dir / f"{name}.Dockerfile").is_file():
                pairs.add((library_dir.name, name))
    return sorted(pairs)


def _is_mirrorable(image: str) -> bool:
    """Keep only images that can be pulled from a public registry and mirrored."""
    if image.startswith("system_tests/"):
        return False  # built locally, never pulled from a registry
    if "$" in image:
        return False  # unresolved Dockerfile/template placeholder (e.g. ${NORMALIZED_BRANCH})
    # already on the destination registry => nothing to mirror
    return not image.startswith("registry.ddbuild.io/")


def _parametric_images() -> set[str]:
    """Images the parametric test clients build FROM.

    Parametric is not a DockerScenario and has no get_image_list: its
    test client is built from utils/build/docker/<library>/parametric/Dockerfile,
    outside the weblog layout enumerated by _library_weblog_pairs. Like weblogs,
    the test client is built with the mirror-configured buildx builder (see
    TestClientFactory.build), so every FROM image is pulled through the mirror.
    """
    images: set[str] = set()
    for path in Path("utils/build/docker").glob("*/parametric/Dockerfile"):
        images.update(dockerfile_image_list(path))
    return images


def _format_images() -> set[str]:
    """Image the format.sh Node.js linters run in.

    No scenario requires it, but format.sh pulls it through mirror_image, like the
    scenarios: it must stay mirrored even once no weblog builds FROM it anymore.
    """
    match = re.search(r'^NODEJS_LINT_IMAGE = "([^"]+)"$', FORMAT_SCRIPT.read_text(encoding="utf-8"), re.MULTILINE)
    if match is None:
        sys.exit(f"error: no literal NODEJS_LINT_IMAGE assignment found in {FORMAT_SCRIPT}")
    return {match.group(1)}


def _kind_node_images() -> set[str]:
    """Node image kind pulls when creating the lib-injection cluster.

    No scenario Dockerfile names it. ensure_cluster pulls it through mirror_image
    in CI, so it has to stay in the mirror manifest.
    """
    match = re.search(
        r'^KINDEST_NODE_IMAGE = "([^"]+)"$',
        K8S_CLUSTER_PROVIDER.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if match is None:
        sys.exit(f"error: no literal KINDEST_NODE_IMAGE assignment found in {K8S_CLUSTER_PROVIDER}")
    return {match.group(1)}


def collect_images(excluded: set[str]) -> list[str]:
    pairs = _library_weblog_pairs()
    images: set[str] = _format_images() | _kind_node_images()
    for scenario in get_all_scenarios():
        if scenario.name in excluded:
            continue
        if isinstance(scenario, ParametricScenario):
            images.update(_parametric_images())
        if not isinstance(scenario, DockerScenario):
            continue
        for library, weblog in pairs:
            images.update(scenario.get_image_list(library, weblog))
    return sorted(image for image in images if _is_mirrorable(image))


def _run_mirror_images(*args: str) -> None:
    """Invoke the pinned dd-repo-tools mirror_images.py via uv."""
    if shutil.which("uv") is None:
        sys.exit("error: 'uv' is required to run mirror_images.py — install it from https://docs.astral.sh/uv/")
    env = dict(os.environ)
    env.setdefault("MIRROR_DEST_REGISTRY", DEFAULT_DEST_REGISTRY)
    cmd = [
        "uv",
        "run",
        "--no-config",
        "--no-project",
        "--script",
        MIRROR_IMAGES_URL,
        "--mirror-yaml",
        str(MIRROR_YAML),
        *args,
    ]
    print(f"+ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, check=True, env=env)


def _refresh_lock_file() -> str | None:
    if not LOCK_YAML.exists():
        print(f"{LOCK_YAML} does not exist; all images will be resolved.", flush=True)
        return None

    original_lock = LOCK_YAML.read_text(encoding="utf-8")
    LOCK_YAML.unlink()
    print(f"Removed {LOCK_YAML} before refresh; all images will be re-resolved.", flush=True)
    return original_lock


def _restore_yaml_header() -> None:
    """Apply the canonical header, replacing whatever preamble the file has.

    ``mirror_images.py add`` rewrites the file through a YAML parser and drops
    comments, but only when it actually adds an image, and its serializer may emit
    a document-start marker of its own. Replacing the whole preamble rather than
    just that marker keeps the file a single YAML document and makes repeated runs
    idempotent, which the mirror_images_check CI job depends on: it runs this
    script and fails if mirror_images.yaml then differs from what is committed.
    """
    lines = MIRROR_YAML.read_text(encoding="utf-8").splitlines(keepends=True)
    body_starts = next(
        (i for i, line in enumerate(lines) if line.strip() and not line.startswith(("---", "#"))),
        len(lines),
    )
    MIRROR_YAML.write_text(MIRROR_YAML_HEADER + "".join(lines[body_starts:]), encoding="utf-8")


def main(excluded: set[str], *, skip_lock: bool, refresh: bool = False) -> None:
    if skip_lock and refresh:
        raise ValueError("refresh cannot be used when skip_lock is true")

    # get_image_list reads Dockerfiles relative to the repo root.
    os.chdir(REPO_ROOT)

    images = collect_images(excluded)
    print(f"Collected {len(images)} mirrorable image(s) from the CI scenarios.", flush=True)
    if not images:
        # The CI scenarios always need images: an empty set means the enumeration
        # is broken, so fail before the manifest below gets reset.
        sys.exit("error: no mirrorable images collected from the CI scenarios; refusing to empty mirror_images.yaml")

    # Replace the list rather than appending to it: `add` only ever adds, so start
    # from an empty manifest to drop images that are no longer required. `lock`
    # keeps only entries still declared in mirror_images.yaml, so stale images
    # are pruned from the lock file too.
    MIRROR_YAML.write_text(MIRROR_YAML_HEADER, encoding="utf-8")

    _run_mirror_images("add", *images)
    _restore_yaml_header()
    if not skip_lock:
        original_lock = _refresh_lock_file() if refresh else None
        try:
            _run_mirror_images("lock")
        except subprocess.CalledProcessError:
            if refresh:
                if original_lock is not None:
                    LOCK_YAML.write_text(original_lock, encoding="utf-8")
                elif LOCK_YAML.exists():
                    LOCK_YAML.unlink()
            raise
        _run_mirror_images("buildkitd", "--output", str(BUILDKITD_TOML))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        prog="update_mirror_images",
        description="Regenerate mirror_images.yaml and mirror_images.lock.yaml from the CI scenarios",
    )
    parser.add_argument(
        "--exclude",
        type=str,
        default=",".join(DEFAULT_EXCLUDED),
        help="Comma-separated scenario names to exclude (default: the CI excluded_scenarios set)",
    )
    parser.add_argument(
        "--skip-lock",
        action="store_true",
        help="Only update mirror_images.yaml; do not resolve digests into the lock file "
        "(used by the CI drift check, which has no registry credentials)",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Delete mirror_images.lock.yaml before locking so every image is re-resolved",
    )
    args = parser.parse_args()
    if args.skip_lock and args.refresh:
        parser.error("--refresh cannot be used with --skip-lock")
    main(
        {name.strip() for name in args.exclude.split(",") if name.strip()},
        skip_lock=args.skip_lock,
        refresh=args.refresh,
    )

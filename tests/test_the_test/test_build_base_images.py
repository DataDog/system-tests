from pathlib import Path
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap

from utils import pytest

from utils import scenarios
from utils.base_images import build_base_images
from utils._context.containers import dockerfile_image_list
from utils.base_images.base_image import (
    BaseImageLockError,
    base_image_contexts,
    base_image_ref,
    base_image_refs,
    load_base_image_lock,
    mirror_base_image,
)
from utils.base_images.build_base_images import (
    _changed_libraries,
    _dependency_paths,
    _files_under,
    _write_lock,
    alias_for_base_tag,
    build_and_push,
    build_platform,
    compute_hash,
    lock_images,
    materialize_build_context,
    merge_platforms,
    parse_copy_dependencies,
)
from utils.base_images import image_publish
from utils.base_images.image_publish import image_exists, platform_tag, publish_multiarch, publish_platform
from utils.base_images import wait_for_base_image
from utils.base_images.wait_for_base_image import _base_image_tags


MIRROR = "registry.ddbuild.io/system-tests/mirror"


def _write_dockerfile(tmp_path: Path, content: str) -> Path:
    dockerfile = tmp_path / "some.base.Dockerfile"
    dockerfile.write_text(textwrap.dedent(content))
    return dockerfile


@scenarios.test_the_test
class Test_ParseCopyDependencies:
    """Unit tests for utils.base_images.build_base_images.parse_copy_dependencies, which derives
    a base image's dependencies from the `COPY` instructions of its Dockerfile.
    """

    def test_single_copy(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_multiple_copy_instructions(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY express /usr/app
            COPY express4/package.json ./
            COPY express4/bun.lock ./
            COPY nft-prune.mjs ./
            """,
        )
        assert parse_copy_dependencies(dockerfile) == [
            "express",
            "express4/package.json",
            "express4/bun.lock",
            "nft-prune.mjs",
        ]

    def test_copy_with_flags_is_parsed(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY --chown=node:node app.js .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_copy_from_external_image_is_skipped(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY --from=oven/bun:1.3.13-alpine /usr/local/bin/bun /usr/local/bin/bun
            COPY app.js .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_copy_from_build_stage_is_skipped(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM golang:1.22 AS build
            RUN echo build

            FROM alpine
            COPY --from=build /app/weblog /app/weblog
            COPY app.sh .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.sh"]

    def test_line_continuation_is_joined(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY \\
                app.js \\
                .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_lowercase_instruction_is_parsed(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            copy app.js .
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_comments_and_blank_lines_are_ignored(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine

            # This is a comment
            COPY app.js .

            # docker build ...
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_run_without_mount_is_allowed(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js .
            RUN node --version
            """,
        )
        assert parse_copy_dependencies(dockerfile) == ["app.js"]

    def test_no_copy_instructions_returns_empty_list(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            RUN node --version
            """,
        )
        assert parse_copy_dependencies(dockerfile) == []

    def test_add_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            ADD app.js .
            """,
        )
        with pytest.raises(ValueError, match="ADD is not allowed"):
            parse_copy_dependencies(dockerfile)

    def test_add_with_glob_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            ADD binaries* /binaries/
            """,
        )
        with pytest.raises(ValueError, match="ADD is not allowed"):
            parse_copy_dependencies(dockerfile)

    def test_run_mount_bind_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM golang:1.22
            RUN --mount=type=bind,source=.,target=/src \\
                go build ./...
            """,
        )
        with pytest.raises(ValueError, match="RUN --mount is not allowed"):
            parse_copy_dependencies(dockerfile)

    def test_run_mount_cache_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM python:3.11
            RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt
            """,
        )
        with pytest.raises(ValueError, match="RUN --mount is not allowed"):
            parse_copy_dependencies(dockerfile)

    def test_multi_source_copy_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js dsm.js rasp.js ./
            """,
        )
        with pytest.raises(ValueError, match="exactly one source"):
            parse_copy_dependencies(dockerfile)

    def test_copy_with_no_destination_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js
            """,
        )
        with pytest.raises(ValueError, match="exactly one source"):
            parse_copy_dependencies(dockerfile)

    def test_exec_form_copy_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY ["app.js", "."]
            """,
        )
        with pytest.raises(ValueError, match="exec-form"):
            parse_copy_dependencies(dockerfile)


@scenarios.test_the_test
class Test_BaseImageRef:
    """Unit tests for utils.base_images.base_image.base_image_ref, the shared helper that detects the
    `datadog/system-tests:<tag>` base image a weblog Dockerfile builds FROM (used by
    wait_for_base_image.py and WeblogMetaData.base_image_tag).
    """

    def test_simple_from(self):
        assert base_image_ref("FROM datadog/system-tests:express4.base-abc123\n") == (
            "datadog/system-tests:express4.base-abc123"
        )

    def test_platform_flag_is_tolerated(self):
        assert base_image_ref("FROM --platform=linux/amd64 datadog/system-tests:x\n") == "datadog/system-tests:x"

    def test_datadog_base_in_a_later_stage(self):
        dockerfile = textwrap.dedent(
            """\
            FROM golang:1.22 AS build
            RUN echo build

            FROM datadog/system-tests:weblog.base-deadbeef
            COPY app.sh .
            """
        )
        assert base_image_ref(dockerfile) == "datadog/system-tests:weblog.base-deadbeef"

    def test_lowercase_from(self):
        assert base_image_ref("from datadog/system-tests:x\n") == "datadog/system-tests:x"

    def test_from_with_as_stage_name(self):
        assert base_image_ref("FROM datadog/system-tests:x AS weblog\n") == "datadog/system-tests:x"

    def test_no_datadog_base_returns_none(self):
        assert base_image_ref("FROM node:18-alpine\nCOPY app.js .\n") is None

    def test_symbolic_alias_resolves_through_lock(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        _write_lock(
            {"system_tests_base_express4": "datadog/system-tests:express4.base-123456789abc"},
            lock_path,
        )
        assert base_image_ref("FROM system_tests_base_express4\n", lock_path) == (
            "datadog/system-tests:express4.base-123456789abc"
        )

    def test_flagged_lowercase_and_multistage_aliases_resolve(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        _write_lock(
            {
                "system_tests_base_express4": "datadog/system-tests:express4.base-123456789abc",
                "system_tests_base_fastify": "datadog/system-tests:fastify.base-abcdef123456",
            },
            lock_path,
        )
        dockerfile = textwrap.dedent(
            """\
            from --platform=linux/amd64 system_tests_base_express4 AS build
            FROM system_tests_base_fastify
            """
        )
        assert base_image_contexts(dockerfile, lock_path) == {
            "system_tests_base_express4": "datadog/system-tests:express4.base-123456789abc",
            "system_tests_base_fastify": "datadog/system-tests:fastify.base-abcdef123456",
        }

    def test_refs_returns_every_aliased_image_in_from_order(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        _write_lock(
            {
                "system_tests_base_build": "datadog/system-tests:build.base-123456789abc",
                "system_tests_base_runtime": "datadog/system-tests:runtime.base-abcdef123456",
            },
            lock_path,
        )
        dockerfile = textwrap.dedent(
            """\
            FROM system_tests_base_build AS build
            FROM system_tests_base_build AS tool
            FROM system_tests_base_runtime
            """
        )
        assert base_image_refs(dockerfile, lock_path) == [
            "datadog/system-tests:build.base-123456789abc",
            "datadog/system-tests:runtime.base-abcdef123456",
        ]
        assert base_image_ref(dockerfile, lock_path) == "datadog/system-tests:build.base-123456789abc"

    def test_refs_without_datadog_base_is_empty(self):
        assert base_image_refs("FROM node:18-alpine\n") == []

    def test_missing_alias_fails_clearly(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        _write_lock({}, lock_path)
        with pytest.raises(BaseImageLockError, match="missing base-image lock entry"):
            base_image_ref("FROM system_tests_base_missing\n", lock_path)


@scenarios.test_the_test
class Test_BaseImageLock:
    def test_load_rejects_malformed_lock(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        lock_path.write_text('{"version": 2, "images": {}}')
        with pytest.raises(BaseImageLockError, match="unsupported version"):
            load_base_image_lock(lock_path)

    def test_load_rejects_malformed_image(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        lock_path.write_text(
            json.dumps({"version": 1, "images": {"system_tests_base_x": "datadog/system-tests:x.base-latest"}})
        )
        with pytest.raises(BaseImageLockError, match="invalid locked image"):
            load_base_image_lock(lock_path)

    def test_atomic_write_is_sorted(self, tmp_path: Path):
        lock_path = tmp_path / "lock.json"
        _write_lock(
            {
                "system_tests_base_z": "datadog/system-tests:z.base-abcdef123456",
                "system_tests_base_a": "datadog/system-tests:a.base-123456789abc",
            },
            lock_path,
        )
        assert list(json.loads(lock_path.read_text())["images"]) == [
            "system_tests_base_a",
            "system_tests_base_z",
        ]
        assert list(tmp_path.iterdir()) == [lock_path]

    def test_alias_normalization(self):
        assert alias_for_base_tag("php", "datadog/system-tests:apache-mod-8.2-zts.base") == (
            "system_tests_base_php_apache_mod_8_2_zts"
        )

    def test_alias_collision_is_rejected(self, tmp_path: Path):
        targets = [
            ("a", tmp_path, "one", "datadog/system-tests:foo-bar.base-123456789abc", tmp_path, "one"),
            ("a", tmp_path, "two", "datadog/system-tests:foo.bar.base-abcdef123456", tmp_path, "two"),
        ]
        with pytest.raises(ValueError, match="Alias collision"):
            lock_images(targets)


@scenarios.test_the_test
class Test_DependencyPaths:
    """Unit tests for utils.base_images.build_base_images._dependency_paths, which resolves each
    COPY source parsed by parse_copy_dependencies() against `context_root` (the Dockerfile's own
    directory), expanding glob wildcards along the way (see the module docstring, "Wildcard
    sources"), then flattens each match to its constituent non-gitignored files via
    `_files_under` (see Test_FilesUnder). Every returned path is relative to `context_root`,
    which is also the only boundary a COPY source is allowed to stay within (see the "escapes"
    test below) — REPO_ROOT plays no part in this resolution, so these tests don't need to touch
    it at all.
    """

    @pytest.fixture(autouse=True)
    def _git_repo(self, tmp_path: Path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def test_literal_source_resolves_to_itself(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("")
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js .
            """,
        )
        assert _dependency_paths(tmp_path, dockerfile) == [Path("app.js")]

    def test_literal_directory_source_flattens_to_its_files(self, tmp_path: Path):
        (tmp_path / "express").mkdir()
        (tmp_path / "express" / "app.js").write_text("")
        (tmp_path / "express" / "auth.js").write_text("")
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY express /usr/app
            """,
        )
        assert _dependency_paths(tmp_path, dockerfile) == [
            Path("express/app.js"),
            Path("express/auth.js"),
        ]

    def test_wildcard_source_expands_to_every_match(self, tmp_path: Path):
        (tmp_path / "package.json").write_text("")
        (tmp_path / "package-lock.json").write_text("")
        (tmp_path / "app.js").write_text("")
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY *.json .
            """,
        )
        assert _dependency_paths(tmp_path, dockerfile) == [
            Path("package-lock.json"),
            Path("package.json"),
        ]

    def test_overlapping_sources_are_deduplicated(self, tmp_path: Path):
        # A directory dependency and one of its own files listed separately (as in
        # `COPY express4-typescript /usr/app` + `COPY express4-typescript/package.json ./` in a
        # real base Dockerfile) overlap: the file must only appear once in the final list.
        (tmp_path / "express").mkdir()
        (tmp_path / "express" / "app.js").write_text("")
        (tmp_path / "express" / "package.json").write_text("")
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY express /usr/app
            COPY express/package.json ./
            """,
        )
        assert _dependency_paths(tmp_path, dockerfile) == [
            Path("express/app.js"),
            Path("express/package.json"),
        ]

    def test_wildcard_source_matching_nothing_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY *.json .
            """,
        )
        with pytest.raises(ValueError, match="matched no files"):
            _dependency_paths(tmp_path, dockerfile)

    def test_literal_source_matching_nothing_is_rejected(self, tmp_path: Path):
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY does-not-exist.txt .
            """,
        )
        with pytest.raises(ValueError, match="matched no files"):
            _dependency_paths(tmp_path, dockerfile)

    def test_source_escaping_context_root_is_rejected(self, tmp_path: Path):
        # A COPY source that reaches into a sibling library's directory (e.g. a nodejs base
        # Dockerfile depending on something under utils/build/docker/python/) must be rejected,
        # regardless of whether the resolved path stays inside the repository or not.
        context_root = tmp_path / "nodejs"
        sibling_dir = tmp_path / "python"
        context_root.mkdir()
        sibling_dir.mkdir()
        (sibling_dir / "weblog_metadata.yml").write_text("")

        dockerfile = _write_dockerfile(
            context_root,
            """\
            FROM node:18-alpine
            COPY ../python/weblog_metadata.yml .
            """,
        )
        with pytest.raises(ValueError, match="escapes the Dockerfile's context directory"):
            _dependency_paths(context_root, dockerfile)


@scenarios.test_the_test
class Test_FilesUnder:
    """Unit tests for utils.base_images.build_base_images._files_under, which lists the files under
    a dependency path that should actually be hashed/hardlinked: every git-tracked file, plus
    every untracked-but-not-gitignored file, but never anything gitignored (e.g. a locally
    installed, never-committed node_modules/ sitting under a dependency directory). Filtering is
    based purely on .gitignore rules, not on whether a file is committed or staged.
    """

    @pytest.fixture(autouse=True)
    def _git_repo(self, tmp_path: Path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def test_tracked_file_is_included(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("")
        subprocess.run(["git", "add", "app.js"], cwd=tmp_path, check=True)

        assert _files_under(tmp_path, Path("app.js")) == [Path("app.js")]

    def test_untracked_but_not_gitignored_file_is_included(self, tmp_path: Path):
        # Never `git add`-ed, and not covered by any .gitignore rule: this script must not
        # require content to be committed, or even staged, to be picked up.
        (tmp_path / "app.js").write_text("")

        assert _files_under(tmp_path, Path("app.js")) == [Path("app.js")]

    def test_gitignored_file_under_a_directory_dependency_is_excluded(self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text("node_modules/\n")
        (tmp_path / "express").mkdir()
        (tmp_path / "express" / "app.js").write_text("")
        (tmp_path / "express" / "node_modules").mkdir()
        (tmp_path / "express" / "node_modules" / "some_dep.js").write_text("")
        subprocess.run(["git", "add", "express/app.js", ".gitignore"], cwd=tmp_path, check=True)

        assert _files_under(tmp_path, Path("express")) == [Path("express/app.js")]

    def test_dependency_entirely_gitignored_raises_with_an_explicit_message(self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text("secret.txt\n")
        (tmp_path / "secret.txt").write_text("")

        with pytest.raises(ValueError, match="every file under it is gitignored"):
            _files_under(tmp_path, Path("secret.txt"))

    def test_directory_dependency_entirely_gitignored_raises_with_an_explicit_message(self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text("ignored_dir/\n")
        (tmp_path / "ignored_dir").mkdir()
        (tmp_path / "ignored_dir" / "x.txt").write_text("")

        with pytest.raises(ValueError, match="every file under it is gitignored"):
            _files_under(tmp_path, Path("ignored_dir"))

    def test_outside_a_git_repository_raises(self):
        # This test needs a directory that is guaranteed not to be inside any git repository
        # (unlike tmp_path, which _git_repo's autouse fixture always `git init`s), so it uses a
        # fully independent temporary directory instead.
        with tempfile.TemporaryDirectory() as outside_any_repo_str:
            outside_any_repo = Path(outside_any_repo_str)
            (outside_any_repo / "app.js").write_text("")

            with pytest.raises(subprocess.CalledProcessError):
                _files_under(outside_any_repo, Path("app.js"))


@scenarios.test_the_test
class Test_MaterializeBuildContext:
    """Unit tests for utils.base_images.build_base_images.materialize_build_context, which
    hardlinks every dependency (plus the Dockerfile itself) into an isolated build directory.
    """

    @pytest.fixture(autouse=True)
    def _git_repo(self, tmp_path: Path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def test_overlapping_dependencies_are_deduplicated(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        # Regression test: a directory dependency and one of its own files listed separately as
        # a second dependency (as in `COPY express4-typescript /usr/app` +
        # `COPY express4-typescript/package.json ./` in a real base Dockerfile) overlap, so the
        # same source file would otherwise be hardlinked into the same destination twice.
        monkeypatch.setattr(build_base_images, "BUILD_CONTEXT_ROOT", tmp_path / "build")

        (tmp_path / "express4-typescript").mkdir()
        (tmp_path / "express4-typescript" / "package.json").write_text("{}")
        (tmp_path / "express4-typescript" / "app.ts").write_text("")
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY express4-typescript /usr/app
            COPY express4-typescript/package.json ./
            """,
        )
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

        dependencies = _dependency_paths(tmp_path, dockerfile)
        build_dir = materialize_build_context("somelib", "sometarget", tmp_path, dockerfile, dependencies)

        materialized = sorted(p.relative_to(build_dir) for p in build_dir.rglob("*") if p.is_file())
        assert materialized == [
            Path("express4-typescript/app.ts"),
            Path("express4-typescript/package.json"),
            Path(dockerfile.name),
        ]

    def test_permissions_are_normalized_without_mutating_source(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(build_base_images, "BUILD_CONTEXT_ROOT", tmp_path / "build")
        source = tmp_path / "app.js"
        source.write_text("")
        source.chmod(0o664)
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM node:18-alpine
            COPY app.js .
            """,
        )

        build_dir = materialize_build_context("somelib", "sometarget", tmp_path, dockerfile, [Path("app.js")])

        assert stat.S_IMODE(source.stat().st_mode) == 0o664
        assert stat.S_IMODE((build_dir / "app.js").stat().st_mode) == 0o644


@scenarios.test_the_test
class Test_ComputeHash:
    """Unit tests for utils.base_images.build_base_images.compute_hash, which hashes the resolved
    bake config (minus tags) together with the path and content of every file in an already
    materialized build directory (see materialize_build_context) — not a separate read of the
    dependency paths, so there is nothing git- or context_root-related to set up here.
    """

    def test_same_directory_and_config_produce_the_same_hash(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")
        bake_config = {"context": ".", "dockerfile": "x.base.Dockerfile", "tags": ["x"]}

        assert compute_hash(tmp_path, bake_config) == compute_hash(tmp_path, bake_config)

    def test_different_file_content_changes_the_hash(self, tmp_path_factory: pytest.TempPathFactory):
        dir_a = tmp_path_factory.mktemp("a")
        dir_b = tmp_path_factory.mktemp("b")
        (dir_a / "app.js").write_text("console.log(1);")
        (dir_b / "app.js").write_text("console.log(2);")
        bake_config = {"tags": ["x"]}

        assert compute_hash(dir_a, bake_config) != compute_hash(dir_b, bake_config)

    def test_different_file_name_changes_the_hash(self, tmp_path_factory: pytest.TempPathFactory):
        dir_a = tmp_path_factory.mktemp("a")
        dir_b = tmp_path_factory.mktemp("b")
        (dir_a / "app.js").write_text("same content")
        (dir_b / "index.js").write_text("same content")
        bake_config = {"tags": ["x"]}

        assert compute_hash(dir_a, bake_config) != compute_hash(dir_b, bake_config)

    def test_different_bake_config_changes_the_hash(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")

        assert compute_hash(tmp_path, {"args": {"PHP_VERSION": "8.0"}, "tags": ["x"]}) != compute_hash(
            tmp_path, {"args": {"PHP_VERSION": "8.1"}, "tags": ["x"]}
        )

    def test_tags_are_excluded_from_the_hash(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")

        assert compute_hash(tmp_path, {"tags": ["x"]}) == compute_hash(tmp_path, {"tags": ["y"]})

    def test_resolved_paths_are_excluded_from_the_hash(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")
        relative = {"context": ".", "dockerfile": "x.base.Dockerfile", "tags": ["x"]}
        absolute = {"context": "/checkout/on/another/runner", "dockerfile": "/tmp/x.base.Dockerfile", "tags": ["x"]}
        assert compute_hash(tmp_path, relative) == compute_hash(tmp_path, absolute)

    def test_build_arg_order_is_irrelevant(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")
        assert compute_hash(tmp_path, {"args": {"A": "1", "B": "2"}}) == compute_hash(
            tmp_path, {"args": {"B": "2", "A": "1"}}
        )

    def test_different_platforms_change_the_hash(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")

        assert compute_hash(tmp_path, {"tags": ["x"]}, ("linux/amd64",)) != compute_hash(
            tmp_path, {"tags": ["x"]}, ("linux/amd64", "linux/arm64")
        )

    def test_platform_order_is_irrelevant(self, tmp_path: Path):
        (tmp_path / "app.js").write_text("console.log(1);")

        assert compute_hash(tmp_path, {"tags": ["x"]}, ("linux/amd64", "linux/arm64")) == compute_hash(
            tmp_path, {"tags": ["x"]}, ("linux/arm64", "linux/amd64")
        )

    def test_unsupported_bake_field_is_rejected(self, tmp_path: Path):
        with pytest.raises(ValueError, match="Unsupported Bake target field"):
            compute_hash(tmp_path, {"network": "host"})

    def test_different_file_mode_changes_the_hash(self, tmp_path: Path):
        script = tmp_path / "script.sh"
        script.write_text("#!/bin/sh\n")

        script.chmod(0o644)
        regular_hash = compute_hash(tmp_path, {"tags": ["x"]})

        script.chmod(0o755)
        executable_hash = compute_hash(tmp_path, {"tags": ["x"]})

        assert regular_hash != executable_hash

    def test_umask_permissions_do_not_change_the_hash(self, tmp_path: Path):
        script = tmp_path / "script.sh"
        script.write_text("#!/bin/sh\n")

        script.chmod(0o644)
        owner_writable_hash = compute_hash(tmp_path, {"tags": ["x"]})

        script.chmod(0o664)
        group_writable_hash = compute_hash(tmp_path, {"tags": ["x"]})

        assert owner_writable_hash == group_writable_hash


@scenarios.test_the_test
class Test_BuildAndPush:
    @pytest.mark.parametrize(("platform", "arch"), [("linux/amd64", "amd64"), ("linux/arm64", "arm64")])
    def test_build_and_push_streams_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, arch: str
    ) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(build_base_images.subprocess, "run", fake_run)

        build_and_push(
            tmp_path / "docker-bake.hcl",
            "target",
            "datadog/system-tests:test.base-123456789abc",
            tmp_path / "build",
            "Dockerfile",
            platform,
        )

        assert calls == [
            (
                [
                    "docker",
                    "buildx",
                    "bake",
                    "--push",
                    "--progress=plain",
                    "--set",
                    "target.tags=datadog/system-tests:test.base-123456789abc",
                    "--set",
                    f"target.context={tmp_path / 'build'}",
                    "--set",
                    "target.dockerfile=Dockerfile",
                    "--set",
                    f"target.platform={platform}",
                    "--set",
                    f"target.args.TARGETARCH={arch}",
                    "-f",
                    str(tmp_path / "docker-bake.hcl"),
                    "target",
                ],
                {"cwd": build_base_images.REPO_ROOT, "check": False},
            )
        ]


@scenarios.test_the_test
class Test_ImageExists:
    def test_existing_manifest_returns_true(self, monkeypatch: pytest.MonkeyPatch):
        result = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
        monkeypatch.setattr(build_base_images.subprocess, "run", lambda *_a, **_k: result)

        assert image_exists("datadog/system-tests:test") is True

    def test_missing_manifest_returns_false_without_retry(self, monkeypatch: pytest.MonkeyPatch):
        calls = 0

        def missing(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
            nonlocal calls
            calls += 1
            return subprocess.CompletedProcess([], 1, stdout="", stderr="no such manifest")

        monkeypatch.setattr(build_base_images.subprocess, "run", missing)

        assert image_exists("datadog/system-tests:test") is False
        assert calls == 1

    def test_transient_failure_is_retried(self, monkeypatch: pytest.MonkeyPatch):
        results = iter(
            [
                subprocess.CompletedProcess([], 1, stdout="", stderr="connection reset"),
                subprocess.CompletedProcess([], 0, stdout="{}", stderr=""),
            ]
        )
        monkeypatch.setattr(build_base_images.subprocess, "run", lambda *_a, **_k: next(results))

        assert image_exists("datadog/system-tests:test", retry_delay_seconds=0) is True

    def test_persistent_failure_raises(self, monkeypatch: pytest.MonkeyPatch):
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="unauthorized")
        monkeypatch.setattr(build_base_images.subprocess, "run", lambda *_a, **_k: result)

        with pytest.raises(RuntimeError, match="after 3 attempts"):
            image_exists("datadog/system-tests:test", retry_delay_seconds=0)


@scenarios.test_the_test
class Test_BaseImageTag:
    """Unit tests for utils.base_images.wait_for_base_image._base_image_tags, which returns the base images
    a weblog must wait for, or an empty list if there is nothing to wait for.
    """

    def test_weblog_with_base_image(self):
        lock = load_base_image_lock()
        assert _base_image_tags("python", "flask-poc") == [lock["system_tests_base_python_flask_poc"]]

    def test_weblog_without_base_image(self):
        assert _base_image_tags("golang", "net-http") == []

    def test_framework_weblog_with_base_image(self):
        lock = load_base_image_lock()
        assert _base_image_tags("python", "openai-py@2.0.0") == [lock["system_tests_base_python_openai_py"]]

    def test_framework_weblog_without_base_image(self):
        assert _base_image_tags("python", "anthropic-py@0.75.0") == []

    def test_weblog_without_dockerfile(self):
        assert _base_image_tags("golang", "envoy") == []

    def test_parametric_with_base_image(self):
        lock = load_base_image_lock()
        assert _base_image_tags("python", "parametric") == [lock["system_tests_base_python_python_parametric"]]

    def test_parametric_with_several_base_images(self):
        lock = load_base_image_lock()
        assert _base_image_tags("dotnet", "parametric") == [
            lock["system_tests_base_dotnet_dotnet_parametric_build"],
            lock["system_tests_base_dotnet_dotnet_parametric_runtime"],
        ]

    def test_parametric_without_base_image(self):
        assert _base_image_tags("golang", "parametric") == []

    def test_unknown_weblog_fails(self):
        with pytest.raises(SystemExit):
            _base_image_tags("golang", "unknown")

    def test_unknown_framework_version_fails(self):
        with pytest.raises(SystemExit):
            _base_image_tags("python", "openai-py@bad")

    def test_unknown_library_fails(self):
        with pytest.raises(SystemExit):
            _base_image_tags("bogus", "bogus")


@scenarios.test_the_test
class Test_WaitForBaseImage:
    @pytest.fixture(autouse=True)
    def _no_docker_hub_credentials(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("DOCKERHUB_USERNAME", raising=False)
        monkeypatch.delenv("DOCKERHUB_TOKEN", raising=False)

    @pytest.mark.parametrize("missing", ["DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"])
    def test_no_login_without_credentials(self, missing: str, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("DOCKERHUB_USERNAME", "user")
        monkeypatch.setenv("DOCKERHUB_TOKEN", "token")
        monkeypatch.delenv(missing)
        monkeypatch.setattr(wait_for_base_image.subprocess, "run", lambda *_a, **_k: pytest.fail("must not login"))

        wait_for_base_image.docker_login()

    def test_login_with_credentials(self, monkeypatch: pytest.MonkeyPatch):
        calls: list[tuple[list[str], object]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(cmd, 0, stdout="Login Succeeded", stderr="")

        monkeypatch.setenv("DOCKERHUB_USERNAME", "user")
        monkeypatch.setenv("DOCKERHUB_TOKEN", "token")
        monkeypatch.setattr(wait_for_base_image.subprocess, "run", fake_run)

        wait_for_base_image.docker_login()

        # the token goes through stdin, never on the command line
        assert calls == [(["docker", "login", "--username", "user", "--password-stdin"], "token")]

    def test_login_with_other_credential_env_vars(self, monkeypatch: pytest.MonkeyPatch):
        """build_base_images.py reuses the login with the GitLab variable names."""
        calls: list[tuple[list[str], object]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            calls.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(cmd, 0, stdout="Login Succeeded", stderr="")

        monkeypatch.setenv("DOCKER_LOGIN", "user")
        monkeypatch.setenv("DOCKER_LOGIN_PASS", "token")
        monkeypatch.setattr(wait_for_base_image.subprocess, "run", fake_run)

        wait_for_base_image.docker_login("DOCKER_LOGIN", "DOCKER_LOGIN_PASS")

        assert calls == [(["docker", "login", "--username", "user", "--password-stdin"], "token")]

    def test_login_with_wrong_credentials_fails_fast(self, monkeypatch: pytest.MonkeyPatch):
        calls = 0

        def wrong_credentials(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
            nonlocal calls
            calls += 1
            return subprocess.CompletedProcess([], 1, stdout="", stderr="incorrect username or password")

        monkeypatch.setenv("DOCKERHUB_USERNAME", "user")
        monkeypatch.setenv("DOCKERHUB_TOKEN", "token")
        monkeypatch.setattr(wait_for_base_image.subprocess, "run", wrong_credentials)
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.docker_login()

        assert exit_info.value.code == 1
        assert calls == 1

    def test_login_transient_error_is_retried(self, monkeypatch: pytest.MonkeyPatch):
        results = iter(
            [
                subprocess.CompletedProcess([], 1, stdout="", stderr="net/http: TLS handshake timeout"),
                subprocess.CompletedProcess([], 0, stdout="Login Succeeded", stderr=""),
            ]
        )

        monkeypatch.setenv("DOCKERHUB_USERNAME", "user")
        monkeypatch.setenv("DOCKERHUB_TOKEN", "token")
        monkeypatch.setattr(wait_for_base_image.subprocess, "run", lambda *_a, **_k: next(results))
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)

        wait_for_base_image.docker_login()

    def test_script_invocation_uses_repository_as_import_root(self, tmp_path: Path):
        wrapper = Path(__file__).resolve().parents[2] / "utils" / "scripts" / "wait-for-base-images.py"
        result = subprocess.run(
            [sys.executable, str(wrapper), "bogus", "bogus", "--timeout", "0", "--poll-interval", "0"],
            check=False,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": ""},
        )

        assert result.returncode == 1
        assert "No module named 'utils'" not in result.stderr
        assert "no library found at utils/build/docker/bogus" in result.stderr

    def test_weblog_without_dockerfile_has_nothing_to_wait_for(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "golang", "envoy", "--timeout", "0", "--poll-interval", "0"],
        )

        wait_for_base_image.main()

    def test_unknown_weblog_without_dockerfile_fails(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "golang", "unknown", "--timeout", "0", "--poll-interval", "0"],
        )

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.main()

        assert exit_info.value.code == 1

    def test_framework_version_weblog_has_nothing_to_wait_for(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "nodejs", "openai-js@6.0.0", "--timeout", "0", "--poll-interval", "0"],
        )

        wait_for_base_image.main()

    def test_unknown_framework_version_fails(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "nodejs", "openai-js@bad", "--timeout", "0", "--poll-interval", "0"],
        )

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.main()

        assert exit_info.value.code == 1

    def test_missing_manifest_retries_until_timeout(self, monkeypatch: pytest.MonkeyPatch):
        calls = 0

        def missing(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
            nonlocal calls
            calls += 1
            return subprocess.CompletedProcess([], 1, stdout="", stderr="no such manifest")

        monkeypatch.setattr(wait_for_base_image.subprocess, "run", missing)
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "nodejs", "express4", "--timeout", "0", "--poll-interval", "0"],
        )

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.main()

        assert exit_info.value.code == 1
        assert calls == 1

    def test_non_missing_error_fails_after_a_few_attempts(self, monkeypatch: pytest.MonkeyPatch):
        calls = 0

        def unauthorized(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
            nonlocal calls
            calls += 1
            return subprocess.CompletedProcess([], 1, stdout="", stderr="unauthorized")

        monkeypatch.setattr(wait_for_base_image.subprocess, "run", unauthorized)
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "nodejs", "express4", "--timeout", "900", "--poll-interval", "30"],
        )

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.main()

        assert exit_info.value.code == 1
        # well before the timeout: it's not a missing image
        assert calls == wait_for_base_image._UNEXPECTED_ERROR_ATTEMPTS  # noqa: SLF001

    def test_waits_for_every_base_image(self, monkeypatch: pytest.MonkeyPatch):
        lock = load_base_image_lock()
        build = lock["system_tests_base_dotnet_dotnet_parametric_build"]
        runtime = lock["system_tests_base_dotnet_dotnet_parametric_runtime"]
        inspected: list[str] = []
        results = iter(
            [
                subprocess.CompletedProcess([], 0, stdout="{}", stderr=""),  # build: published
                subprocess.CompletedProcess([], 1, stdout="", stderr="no such manifest"),  # runtime: not yet
                subprocess.CompletedProcess([], 0, stdout="{}", stderr=""),  # runtime: published
            ]
        )

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
            inspected.append(cmd[-1])
            return next(results)

        monkeypatch.setattr(wait_for_base_image.subprocess, "run", fake_run)
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "dotnet", "parametric", "--timeout", "900", "--poll-interval", "30"],
        )

        wait_for_base_image.main()

        assert inspected == [build, runtime, runtime]

    def test_timeout_on_a_later_base_image_fails(self, monkeypatch: pytest.MonkeyPatch):
        lock = load_base_image_lock()
        runtime = lock["system_tests_base_dotnet_dotnet_parametric_runtime"]
        inspected: list[str] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
            inspected.append(cmd[-1])
            if cmd[-1] == runtime:
                return subprocess.CompletedProcess([], 1, stdout="", stderr="no such manifest")
            return subprocess.CompletedProcess([], 0, stdout="{}", stderr="")

        monkeypatch.setattr(wait_for_base_image.subprocess, "run", fake_run)
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "dotnet", "parametric", "--timeout", "0", "--poll-interval", "0"],
        )

        with pytest.raises(SystemExit) as exit_info:
            wait_for_base_image.main()

        assert exit_info.value.code == 1
        assert inspected[-1] == runtime

    def test_transient_error_is_retried(self, monkeypatch: pytest.MonkeyPatch):
        results = iter(
            [
                subprocess.CompletedProcess(
                    [], 1, stdout="", stderr='Get "https://production.cloudfront.docker.com/...'
                ),
                subprocess.CompletedProcess([], 0, stdout="{}", stderr=""),
            ]
        )

        monkeypatch.setattr(wait_for_base_image.subprocess, "run", lambda *_args, **_kwargs: next(results))
        monkeypatch.setattr(wait_for_base_image.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(
            sys,
            "argv",
            ["wait_for_base_image.py", "nodejs", "express4", "--timeout", "900", "--poll-interval", "30"],
        )

        wait_for_base_image.main()


@scenarios.test_the_test
class Test_MultiArch:
    """The per-platform build step and the manifest-list merge step. Registry and docker calls are mocked."""

    tag = "datadog/system-tests:test.base-123456789abc"
    mirror_tag = f"{MIRROR}/{tag}"

    def _target(self, tmp_path: Path) -> tuple:
        return ("nodejs", tmp_path / "docker-bake.hcl", "t", self.tag, tmp_path / "build", "df")

    def test_platform_tag(self):
        assert platform_tag(self.tag, "linux/amd64") == f"{self.tag}-amd64"
        assert platform_tag(self.tag, "linux/arm64") == f"{self.tag}-arm64"

    def test_build_platform_pushes_the_single_platform_tag(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        builds: list[tuple] = []
        monkeypatch.setattr(image_publish, "image_exists", lambda _tag: False)
        monkeypatch.setattr(build_base_images, "build_and_push", lambda *args: builds.append(args))

        build_platform(*self._target(tmp_path), platform="linux/arm64")

        assert builds == [
            (tmp_path / "docker-bake.hcl", "t", f"{self.tag}-arm64", tmp_path / "build", "df", "linux/arm64")
        ]

    @pytest.mark.parametrize("existing", [tag, f"{tag}-arm64", f"{MIRROR}/{tag}"])
    def test_build_platform_skips_published_images(
        self, existing: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The multi-arch image in either registry is enough: --merge copies it to the other one."""
        monkeypatch.setattr(image_publish, "image_exists", lambda tag: tag == existing)
        monkeypatch.setattr(build_base_images, "build_and_push", lambda *_a: pytest.fail("must not build"))

        build_platform(*self._target(tmp_path), platform="linux/arm64")

    def test_build_platform_checks_the_mirror_first(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """A tag in the mirror is on Docker Hub too: Docker Hub is not called (it may challenge CI's egress)."""
        checked: list[str] = []

        def image_exists(tag: str) -> bool:
            checked.append(tag)
            return tag == self.mirror_tag

        monkeypatch.setattr(image_publish, "image_exists", image_exists)
        monkeypatch.setattr(build_base_images, "build_and_push", lambda *_a: pytest.fail("must not build"))

        build_platform(*self._target(tmp_path), platform="linux/arm64")

        assert checked == [self.mirror_tag]

    def _mock_merge(
        self, monkeypatch: pytest.MonkeyPatch, existing: set[str], checked: list[str] | None = None
    ) -> tuple[list[tuple], list[str]]:
        merges: list[tuple] = []
        signed: list[str] = []

        def image_exists(tag: str) -> bool:
            if checked is not None:
                checked.append(tag)
            return tag in existing

        monkeypatch.setattr(image_publish, "image_exists", image_exists)
        monkeypatch.setattr(image_publish, "create_manifest_list", lambda *args: merges.append(args))
        monkeypatch.setattr(image_publish, "ensure_signed", signed.append)
        return merges, signed

    def test_merge_pushes_to_docker_hub_then_copies_to_the_mirror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        merges, signed = self._mock_merge(monkeypatch, {f"{self.tag}-amd64", f"{self.tag}-arm64"})

        merge_platforms(*self._target(tmp_path))

        assert merges == [
            ([self.tag], [f"{self.tag}-amd64", f"{self.tag}-arm64"]),
            ([self.mirror_tag], [self.tag]),
        ]
        assert signed == [self.mirror_tag]

    def test_merge_leaves_the_mirror_alone_when_the_docker_hub_push_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Otherwise the mirror could have a tag Docker Hub lacks, which no later run would notice."""
        merges, signed = self._mock_merge(monkeypatch, {f"{self.tag}-amd64", f"{self.tag}-arm64"})

        def failing_push(tags: list[str], sources: list[str]) -> None:
            merges.append((tags, sources))
            raise subprocess.CalledProcessError(1, ["docker", "buildx", "imagetools", "create"])

        monkeypatch.setattr(image_publish, "create_manifest_list", failing_push)

        with pytest.raises(subprocess.CalledProcessError):
            merge_platforms(*self._target(tmp_path))

        assert merges == [([self.tag], [f"{self.tag}-amd64", f"{self.tag}-arm64"])]
        assert signed == []

    def test_merge_copies_docker_hub_image_to_the_mirror(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        merges, signed = self._mock_merge(monkeypatch, {self.tag})

        merge_platforms(*self._target(tmp_path))

        assert merges == [([self.mirror_tag], [self.tag])]
        assert signed == [self.mirror_tag]

    @pytest.mark.parametrize("existing", [{f"{MIRROR}/{tag}"}, {tag, f"{MIRROR}/{tag}"}])
    def test_merge_skips_the_push_of_published_image_but_checks_its_signature(
        self, existing: set[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """The mirror is written after Docker Hub: when it has the tag, Docker Hub is not called."""
        checked: list[str] = []
        merges, signed = self._mock_merge(monkeypatch, existing, checked)

        merge_platforms(*self._target(tmp_path))

        assert checked == [self.mirror_tag]
        assert merges == []
        assert signed == [self.mirror_tag]  # the mirror copy may have been left unsigned by a failed run

    def test_merge_fails_when_a_platform_is_missing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        merges, signed = self._mock_merge(monkeypatch, {f"{self.tag}-amd64"})

        with pytest.raises(RuntimeError, match=r"-arm64"):
            merge_platforms(*self._target(tmp_path))

        assert merges == []
        assert signed == []

    digest = "sha256:" + "a" * 64
    signature = f"{MIRROR}/datadog/system-tests:sha256-{'a' * 64}.sig"

    def _fake_registry(self, monkeypatch: pytest.MonkeyPatch, existing: set[str]) -> list[list[str]]:
        """Fake docker/ddsign: ``existing`` holds the published references, mutating commands are recorded."""
        mutations: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
            if cmd[:3] == ["docker", "manifest", "inspect"]:
                if cmd[3] in existing:
                    return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="manifest unknown")
            if cmd[:4] == ["docker", "buildx", "imagetools", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"digest": self.digest}), stderr="")
            if cmd[:2] == ["ddsign", "resolve"]:
                assert cmd[2] == f"{MIRROR}/datadog/system-tests@{self.digest}"
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.signature}\n", stderr="")
            if cmd[:2] == ["ddsign", "sign"] or cmd[:4] == ["docker", "buildx", "imagetools", "create"]:
                mutations.append(cmd)
                return subprocess.CompletedProcess(cmd, 0)
            raise AssertionError(f"unexpected command {cmd}")

        monkeypatch.setattr(build_base_images.subprocess, "run", fake_run)
        return mutations

    def test_rerun_after_a_sign_failure_signs_the_mirror_copy(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        mutations = self._fake_registry(monkeypatch, {self.tag, self.mirror_tag})

        merge_platforms(*self._target(tmp_path))

        assert mutations == [["ddsign", "sign", f"{MIRROR}/datadog/system-tests@{self.digest}"]]

    def test_rerun_after_a_partial_push_completes_it_and_signs_the_mirror_copy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A run that pushed to Docker Hub but failed before the mirror copy."""
        mutations = self._fake_registry(monkeypatch, {self.tag})

        merge_platforms(*self._target(tmp_path))

        assert mutations == [
            ["docker", "buildx", "imagetools", "create", "--tag", self.mirror_tag, self.tag],
            ["ddsign", "sign", f"{MIRROR}/datadog/system-tests@{self.digest}"],
        ]

    def test_already_signed_mirror_copy_is_not_signed_again(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        mutations = self._fake_registry(monkeypatch, {self.tag, self.mirror_tag, self.signature})

        merge_platforms(*self._target(tmp_path))

        assert mutations == []

    def test_create_manifest_list_command(self, monkeypatch: pytest.MonkeyPatch):
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(build_base_images.subprocess, "run", fake_run)

        image_publish.create_manifest_list([self.tag, self.mirror_tag], [f"{self.tag}-amd64", f"{self.tag}-arm64"])

        assert calls == [
            [
                "docker",
                "buildx",
                "imagetools",
                "create",
                "--tag",
                self.tag,
                "--tag",
                self.mirror_tag,
                f"{self.tag}-amd64",
                f"{self.tag}-arm64",
            ]
        ]

    def test_report_target_tolerates_an_unreachable_registry(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        def image_exists(tag: str) -> bool:
            if tag == self.mirror_tag:
                raise RuntimeError("unauthorized")
            return True

        messages: list[str] = []
        monkeypatch.setattr(build_base_images, "image_exists", image_exists)
        monkeypatch.setattr(build_base_images.logger, "info", lambda message, *args: messages.append(message % args))

        build_base_images.report_target(*self._target(tmp_path))

        assert messages == [f"nodejs/t: {self.tag} ({self.mirror_tag}: unknown, {self.tag}: exists)"]


@scenarios.test_the_test
class Test_MultiArchInfrastructureExample:
    """A future infrastructure image (not a weblog base image: no library, bake tuple or lock) reuses the
    multi-arch flow of the build_base_images jobs. Registry and docker calls are faked; nothing is published.
    """

    tag = "datadog/system-tests:infra-example-0123456789ab"
    mirror_tag = f"{MIRROR}/{tag}"
    digest = "sha256:" + "b" * 64

    def test_native_builds_then_merge_mirror_and_sign(self, monkeypatch: pytest.MonkeyPatch):
        published: set[str] = set()
        commands: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
            if cmd[:3] == ["docker", "manifest", "inspect"]:
                if cmd[3] in published:
                    return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="manifest unknown")
            commands.append(cmd)
            if cmd[:4] == ["docker", "buildx", "imagetools", "create"]:
                published.add(cmd[5])
            if cmd[:4] == ["docker", "buildx", "imagetools", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"digest": self.digest}), stderr="")
            if cmd[:2] == ["ddsign", "resolve"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{MIRROR}/unsigned.sig\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def build(single_platform_tag: str, platform: str) -> None:
            commands.append(["build", single_platform_tag, platform])
            published.add(single_platform_tag)

        monkeypatch.setattr(image_publish.subprocess, "run", fake_run)

        for platform in build_base_images.PLATFORMS:  # one native CI job per architecture
            publish_platform(self.tag, [self.mirror_tag, self.tag], platform, build)
        publish_multiarch(self.tag, self.mirror_tag, build_base_images.PLATFORMS)

        assert commands == [
            ["build", f"{self.tag}-amd64", "linux/amd64"],
            ["build", f"{self.tag}-arm64", "linux/arm64"],
            ["docker", "buildx", "imagetools", "create", "--tag", self.tag, f"{self.tag}-amd64", f"{self.tag}-arm64"],
            ["docker", "buildx", "imagetools", "create", "--tag", self.mirror_tag, self.tag],
            ["docker", "buildx", "imagetools", "inspect", self.mirror_tag, "--format", "{{json .Manifest}}"],
            ["ddsign", "resolve", f"{MIRROR}/datadog/system-tests@{self.digest}"],
            ["ddsign", "sign", f"{MIRROR}/datadog/system-tests@{self.digest}"],
        ]


@scenarios.test_the_test
class Test_MirrorBaseImage:
    """Base images are pushed to the mirror where BuildKit's docker.io mirror (buildkitd.toml) resolves them."""

    tag = "datadog/system-tests:test.base-123456789abc"

    def test_mirror_path_matches_the_buildkit_docker_io_mirror(self):
        buildkitd = Path("utils/build/docker/buildkitd.toml").read_text()
        docker_io_mirror = re.search(r'\[registry\."docker\.io"\]\s*mirrors = \["([^"]+)"\]', buildkitd)
        assert docker_io_mirror is not None

        assert mirror_base_image(self.tag) == f"{docker_io_mirror.group(1)}/{self.tag}"

    def test_dockerfile_image_list_skips_base_image_aliases(self, tmp_path: Path):
        """They are named build contexts, not pulled by the Dockerfile: the mirror list never sees them."""
        dockerfile = _write_dockerfile(
            tmp_path,
            """\
            FROM system_tests_base_nodejs_express4 AS base
            ARG VERSION=22
            FROM node:$VERSION
            """,
        )

        assert dockerfile_image_list(dockerfile) == ["node:22"]

    def test_mirror_lock_has_no_base_image(self):
        """build_base_images.py pushes them to the mirror, mirror_images must not copy them again."""
        mirrored = Path("mirror_images.yaml").read_text() + Path("mirror_images.lock.yaml").read_text()
        assert ".base-" not in mirrored


@scenarios.test_the_test
class Test_Main:
    """Orchestration-layer tests for utils.base_images.build_base_images: the main() fail-propagation
    path, the explicit --library check, and the --changed-only library mapping. All docker/git
    calls are mocked; no real image is built.
    """

    @pytest.fixture(autouse=True)
    def _no_docker_hub_credentials(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("DOCKER_LOGIN", raising=False)
        monkeypatch.delenv("DOCKER_LOGIN_PASS", raising=False)

    def test_no_docker_hub_login_without_targets(self, monkeypatch: pytest.MonkeyPatch):
        """--changed-only on a commit changing no base image: no call to Docker Hub at all."""
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--changed-only", "--platform", "linux/arm64"])
        monkeypatch.setattr(build_base_images, "_changed_libraries", set)
        monkeypatch.setattr(build_base_images, "docker_login", lambda *_a: pytest.fail("must not log in"))
        monkeypatch.setattr(image_publish, "image_exists", lambda _tag: pytest.fail("must not call a registry"))

        build_base_images.main()

    def test_no_docker_hub_login_on_merge_without_targets(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--changed-only", "--merge"])
        monkeypatch.setattr(build_base_images, "_changed_libraries", set)
        monkeypatch.setattr(build_base_images, "docker_login", lambda *_a: pytest.fail("must not log in"))
        monkeypatch.setattr(image_publish, "image_exists", lambda _tag: pytest.fail("must not call a registry"))
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: False)

        build_base_images.main()

    def test_script_runs_directly(self, tmp_path: Path):
        """CI runs the file as a script: covers the fallback imports (base_image, wait_for_base_image)."""
        script = Path(__file__).resolve().parents[2] / "utils" / "base_images" / "build_base_images.py"
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            check=False,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": ""},
        )

        assert result.returncode == 0, result.stderr
        assert "--merge" in result.stdout

    def test_docker_hub_login_before_building_targets(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        calls: list[object] = []
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs", "--platform", "linux/amd64"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(build_base_images, "docker_login", lambda *env: calls.append(env))
        monkeypatch.setattr(build_base_images, "build_platform", lambda *_a, **_k: calls.append("build"))

        build_base_images.main()

        # the GitLab job exports the Docker Hub credentials as DOCKER_LOGIN / DOCKER_LOGIN_PASS
        assert calls == [("DOCKER_LOGIN", "DOCKER_LOGIN_PASS"), "build"]

    def test_failed_target_causes_nonzero_exit(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )

        def boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("buildx bake --push failed")

        monkeypatch.setattr(build_base_images, "build_platform", boom)
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: False)

        with pytest.raises(SystemExit) as exc:
            build_base_images.main()
        assert exc.value.code == 1

    def test_all_targets_succeed_exits_zero(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(build_base_images, "build_platform", lambda *_a, **_k: None)
        monkeypatch.setattr(build_base_images, "merge_platforms", lambda *_a, **_k: None)
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: False)

        build_base_images.main()  # must not raise SystemExit

    def test_platform_mode_only_builds_that_platform_and_skips_lock_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        calls: list[tuple[str, str | None]] = []
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs", "--platform", "linux/arm64"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(
            build_base_images, "build_platform", lambda *_a, platform: calls.append(("build", platform))
        )
        monkeypatch.setattr(build_base_images, "merge_platforms", lambda *_a: calls.append(("merge", None)))
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: True)

        build_base_images.main()  # a stale lock must not fail the per-platform job

        assert calls == [("build", "linux/arm64")]

    def test_merge_mode_fails_on_stale_lock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        calls: list[str] = []
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs", "--merge"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(build_base_images, "build_platform", lambda *_a, **_k: calls.append("build"))
        monkeypatch.setattr(build_base_images, "merge_platforms", lambda *_a: calls.append("merge"))
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: True)

        with pytest.raises(SystemExit) as exc:
            build_base_images.main()

        assert exc.value.code == 1
        assert calls == ["merge"]

    def test_default_mode_builds_every_platform_then_merges(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        calls: list[str] = []
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(build_base_images, "build_platform", lambda *_a, platform: calls.append(platform))
        monkeypatch.setattr(build_base_images, "merge_platforms", lambda *_a: calls.append("merge"))
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: False)

        build_base_images.main()

        assert calls == ["linux/amd64", "linux/arm64", "merge"]

    @pytest.mark.parametrize(("drift", "expected_code"), [(True, 1), (False, 0)])
    def test_dry_run_exit_code_reflects_lock_drift(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, drift: bool, expected_code: int
    ):
        reported: list[str] = []
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "nodejs", "--dry-run"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path)
        monkeypatch.setattr(
            build_base_images,
            "process_library",
            lambda library: [(library, tmp_path, "t", "datadog/system-tests:test.base-123456789abc", tmp_path, "df")],
        )
        monkeypatch.setattr(build_base_images, "report_target", lambda *a: reported.append(a[2]))
        monkeypatch.setattr(build_base_images, "_lock_drift", lambda *_a, **_k: drift)

        with pytest.raises(SystemExit) as exc:
            build_base_images.main()

        assert exc.value.code == expected_code
        assert reported == ["t"]  # every target is still reported when the lock is stale

    def test_unknown_explicit_library_exits_nonzero(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(sys, "argv", ["build_base_images.py", "--library", "bogus"])
        monkeypatch.setattr(build_base_images, "_bake_file", lambda _library: tmp_path / "nope" / "docker-bake.hcl")

        with pytest.raises(SystemExit) as exc:
            build_base_images.main()
        assert exc.value.code == 1

    def test_changed_libraries_maps_paths_to_library_names(self, monkeypatch: pytest.MonkeyPatch):
        outputs = iter(
            [
                subprocess.CompletedProcess([], 0, stdout="abc123\n"),
                subprocess.CompletedProcess(
                    [],
                    0,
                    stdout="utils/build/docker/nodejs/x.base.Dockerfile\nutils/build/docker/python/app.py\nREADME.md\n",
                ),
            ]
        )
        monkeypatch.setattr(build_base_images.subprocess, "run", lambda *_a, **_k: next(outputs))

        assert _changed_libraries() == {"nodejs", "python"}

    def test_changed_libraries_fails_open_when_merge_base_unavailable(self, monkeypatch: pytest.MonkeyPatch):
        def raise_cpe(*_args: object, **_kwargs: object) -> None:
            raise subprocess.CalledProcessError(1, "git")

        monkeypatch.setattr(build_base_images.subprocess, "run", raise_cpe)

        assert _changed_libraries() is None

    def test_changed_libraries_processes_all_when_hash_tooling_changes(self, monkeypatch: pytest.MonkeyPatch):
        outputs = iter(
            [
                subprocess.CompletedProcess([], 0, stdout="abc123\n"),
                subprocess.CompletedProcess([], 0, stdout="utils/base_images/build_base_images.py\n"),
            ]
        )
        monkeypatch.setattr(build_base_images.subprocess, "run", lambda *_a, **_k: next(outputs))
        assert _changed_libraries() is None


@scenarios.test_the_test
class Test_RepositoryBaseImageAliases:
    def test_every_consumer_alias_is_locked(self):
        lock = load_base_image_lock()
        consumers: set[str] = set()
        for dockerfile in Path("utils/build/docker").glob("*/*.Dockerfile"):
            consumers.update(base_image_contexts(dockerfile.read_text()))
        assert consumers
        assert consumers <= lock.keys()

    def test_every_bake_target_has_exactly_one_lock_entry(self):
        expected: set[str] = set()
        for bake_file in Path("utils/build/docker").glob("*/docker-bake.hcl"):
            for match in re.finditer(
                r'tags\s*=\s*\["(datadog/system-tests:[^"]+\.base)"\]',
                bake_file.read_text(),
            ):
                expected.add(alias_for_base_tag(bake_file.parent.name, match.group(1)))
        assert expected == load_base_image_lock().keys()


@scenarios.test_the_test
class Test_BuildScriptBaseImageContexts:
    def test_weblog_build_preserves_arguments_and_injects_locked_context(self, tmp_path: Path):
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        capture = tmp_path / "docker-args"
        docker = fake_bin / "docker"
        # records the build command: build.sh then runs the image to read its tracer version, and labels it with another
        # build reading its Dockerfile from stdin, they are not recorded
        docker.write_text(
            '#!/usr/bin/env bash\n[ "$1" = run ] && echo 1.2.3 && exit 0\n[ "${*: -1}" = - ] && exit 0\n'
            'printf "%s\\n" "$@" > "$CAPTURE"\n'
        )
        docker.chmod(0o755)
        token = tmp_path / "github-token"
        token.write_text("secret")

        env = dict(os.environ)
        env.update(
            {
                "CAPTURE": str(capture),
                "CI": "true",
                "PATH": f"{fake_bin}:{env['PATH']}",
                "USE_IMAGE_MIRROR": "true",
            }
        )
        subprocess.run(
            [
                "bash",
                "utils/build/build.sh",
                "--images",
                "weblog",
                "--library",
                "nodejs",
                "--weblog-variant",
                "express4",
                "--cache-mode",
                "RW",
                "--docker-platform",
                "linux/amd64",
                "--github-token-file",
                str(token),
                "--extra-docker-args",
                "--pull",
            ],
            check=True,
            env=env,
            capture_output=True,
            text=True,
        )

        args = capture.read_text().splitlines()
        locked = load_base_image_lock()["system_tests_base_nodejs_express4"]
        assert ["--build-context", f"system_tests_base_nodejs_express4=docker-image://{locked}"] == args[
            args.index("--build-context") : args.index("--build-context") + 2
        ]
        assert "--platform" in args
        assert "linux/amd64" in args
        assert "--secret" in args
        assert f"id=github_token,src={token}" in args
        assert "--cache-from" in args
        assert "--cache-to" in args
        assert "--builder" in args
        assert "system-tests-mirror" in args
        assert "--pull" in args
        assert "--load" in args

"""Tests for the dev mode of the GitLab end-to-end pipeline (build_pipeline.py): the dev leg, alone
(SYSTEM_TESTS_E2E_DEV_MODE) or alongside the prod leg (SYSTEM_TESTS_E2E_DEV_LEG).
"""

import hashlib
import json
from pathlib import Path

import yaml

from utils import pytest, scenarios
from utils.ci.gitlab import build_pipeline
from utils.ci.gitlab.build_pipeline import (
    DEV_BINARIES_PATH,
    DEV_MODE_LIBRARIES,
    DEV_MODE_UNSUPPORTED_LIBRARIES,
    TARGET_BRANCH_PATTERN,
    build,
    main,
)
from utils.ci.gitlab import validate_param_env
from utils.const import COMPONENT_GROUPS

DEV_VARIABLES = {"SYSTEM_TESTS_DEV_MODE": "true", "SYSTEM_TESTS_REPORT_ENVIRONMENT": "dev"}


def _params(library_weblogs: dict[str, str], *, parametric: bool = True) -> dict:
    """Params with a prebuilt weblog (build_mode: prebuild, in parallel_weblogs) and a local one, per weblog name."""
    return {
        "endtoend_defs": {
            "parallel_weblogs": [{"name": weblog} for weblog, mode in library_weblogs.items() if mode == "prebuild"],
            "parallel_jobs": [
                {"weblog": weblog, "scenarios": ["DEFAULT"], "weblog_build_required": True}
                for weblog in library_weblogs
            ],
        },
        "miscs": {"binaries_artifact": "", "ci_environment": "prod"},
        "parametric": {"enable": parametric, "job_count": 2, "job_matrix": [1, 2], "workers": 4},
    }


def _write_params(params_dir: Path, libraries: list[str], params: dict) -> None:
    """The same params for both legs (params of the dev leg are in the dev sub-folder)."""
    for folder in (params_dir, params_dir / "dev"):
        folder.mkdir(parents=True, exist_ok=True)
        for library in libraries:
            (folder / f"params_{library}.json").write_text(json.dumps(params))


def _build(tmp_path: Path, library: str, *, prod: bool = False) -> dict:
    """Dev leg of one library, alone unless prod."""
    _write_params(tmp_path, [library], _params({"flask": "prebuild", "uwsgi": "local"}))
    out = tmp_path / "out"
    build([library], tmp_path, out, stage="e2e", ci_image="img", chunks=1, prod=prod, dev_libraries=[library])
    return yaml.safe_load((out / "generated-pipeline-chunk-0.yml").read_text())


def _main(tmp_path: Path, *args: str, environ: dict[str, str]) -> int:
    return main(
        ["--stage", "e2e", "--ci-image", "img", "--output-dir", str(tmp_path / "out"), "--parametric-job-count", "2"]
        + list(args),
        environ={"CI_PIPELINE_ID": "42", **environ},
    )


def _main_with_params(tmp_path: Path, environ: dict[str, str], library: str = "python") -> int:
    """main() with pre-computed params: only the checks and the generation are tested."""
    libraries = environ.get("LIBRARIES", library).split()
    _write_params(tmp_path, libraries, _params({"flask": "prebuild"}))
    return _main(tmp_path, "--params-dir", str(tmp_path), environ={"LIBRARIES": library, **environ})


def _chunk(tmp_path: Path, index: int = 0) -> dict:
    return yaml.safe_load((tmp_path / "out" / f"generated-pipeline-chunk-{index}.yml").read_text())


def _jobs(pipeline: dict) -> set[str]:
    return {name for name in pipeline if name.startswith("system_tests_")}


@scenarios.test_the_test
class Test_GitlabDevMode:
    def test_off_by_default(self, tmp_path: Path) -> None:
        """Without dev mode: no dev binaries job, no dev mode variable, no needs (no upstream binaries)."""
        assert _main_with_params(tmp_path, {}) == 0
        pipeline = _chunk(tmp_path)

        assert not [name for name in pipeline if "dev" in name]
        assert "SYSTEM_TESTS_DEV_MODE" not in str(pipeline)
        environments = {pipeline[name]["variables"].get("SYSTEM_TESTS_REPORT_ENVIRONMENT") for name in _jobs(pipeline)}
        assert environments == {"prod", None}  # None: build jobs
        assert "needs" not in pipeline["system_tests_build_python_flask"]

    @pytest.mark.parametrize("variable", ["SYSTEM_TESTS_E2E_DEV_MODE", "SYSTEM_TESTS_E2E_DEV_LEG"])
    @pytest.mark.parametrize("value", ["false", "False", ""])
    def test_off_values(self, tmp_path: Path, variable: str, value: str) -> None:
        assert _main_with_params(tmp_path, {variable: value}) == 0
        assert "system_tests_dev_binaries_python" not in _chunk(tmp_path)

    def test_dev_binaries_job_feeds_all_jobs_of_the_library(self, tmp_path: Path) -> None:
        pipeline = _build(tmp_path, "python")
        dev_job = "system_tests_dev_binaries_python"
        dev_needs = [{"job": dev_job, "artifacts": True}]

        # once per library, listed first, without needs (same pipeline, nothing upstream)
        assert next(name for name in pipeline if name.startswith("system_tests_")) == dev_job
        assert pipeline[dev_job] == {
            "extends": ".system_tests_dev_binaries",
            "variables": {"TEST_LIBRARY": "python"},
        }
        # jobs downloading the dev binaries copy them into binaries/: build jobs, run jobs of local weblogs and
        # parametric jobs. Run jobs of prebuilt weblogs get them from the artifacts of their build job
        for name in (
            "system_tests_build_python_flask_dev",
            "system_tests_run_python_DEFAULT_uwsgi_dev",
            "system_tests_run_python_PARAMETRIC_1_dev",
            "system_tests_run_python_PARAMETRIC_2_dev",
        ):
            assert pipeline[name]["needs"] == dev_needs, name
            assert pipeline[name]["variables"]["SYSTEM_TESTS_BINARIES_ARTIFACT_PATH"] == DEV_BINARIES_PATH, name
        run_prebuilt = pipeline["system_tests_run_python_DEFAULT_flask_dev"]
        assert run_prebuilt["needs"] == [{"job": "system_tests_build_python_flask_dev", "artifacts": True}]
        assert "SYSTEM_TESTS_BINARIES_ARTIFACT_PATH" not in run_prebuilt["variables"]
        # no cross-pipeline needs: there is no upstream job
        assert not [job for job in pipeline.values() if isinstance(job, dict) and "pipeline" in str(job.get("needs"))]

    def test_dev_variables_only_on_jobs_running_tests(self, tmp_path: Path) -> None:
        """SYSTEM_TESTS_DEV_MODE (read by conftest.py) is set on the jobs of the dev leg, not pipeline-wide: both
        legs can share a pipeline. Like in the GitHub workflows, the jobs running tests of both legs get their CI
        environment (SYSTEM_TESTS_REPORT_ENVIRONMENT, used to tag their results in Test Optimization).
        """
        pipeline = _build(tmp_path, "python", prod=True)

        assert "SYSTEM_TESTS_DEV_MODE" not in pipeline["variables"]
        assert "SYSTEM_TESTS_REPORT_ENVIRONMENT" not in pipeline["variables"]
        for name in _jobs(pipeline):
            variables = pipeline[name]["variables"]
            if not name.startswith("system_tests_run_"):
                assert not DEV_VARIABLES.keys() & variables.keys(), name
            elif name.endswith("_dev"):
                assert variables.items() >= DEV_VARIABLES.items(), name
            else:
                assert variables["SYSTEM_TESTS_REPORT_ENVIRONMENT"] == "prod", name
                assert "SYSTEM_TESTS_DEV_MODE" not in variables, name

    @pytest.mark.parametrize("ci_environment", ["prod", "custom"])
    def test_ci_environment_comes_from_the_params(self, tmp_path: Path, ci_environment: str) -> None:
        """The CI environment of the prod leg is the one compute-workflow-parameters.py wrote in the params."""
        params = _params({"flask": "prebuild"})
        params["miscs"]["ci_environment"] = ci_environment
        _write_params(tmp_path, ["python"], params)
        assert _main(tmp_path, "--params-dir", str(tmp_path), environ={"LIBRARIES": "python"}) == 0
        pipeline = _chunk(tmp_path)

        for name in ("system_tests_run_python_DEFAULT_flask", "system_tests_run_python_PARAMETRIC_1"):
            assert pipeline[name]["variables"]["SYSTEM_TESTS_REPORT_ENVIRONMENT"] == ci_environment, name

    @pytest.mark.parametrize(("binaries_artifacts", "ci_environment"), [("", "prod"), ("build_python", "custom")])
    def test_ci_environment_of_compute_workflow_parameters(
        self, tmp_path: Path, binaries_artifacts: str, ci_environment: str
    ) -> None:
        """With the real compute-workflow-parameters.py: custom with the binaries of upstream jobs, prod otherwise."""
        mapping = '{"python": {"flask-poc": ["DEFAULT"]}}'
        environ = {"BINARIES_ARTIFACTS": binaries_artifacts} if binaries_artifacts else {}
        assert _main(tmp_path, "--library-weblog-scenarios", mapping, environ=environ) == 0

        variables = _chunk(tmp_path)["system_tests_run_python_DEFAULT_flask-poc"]["variables"]
        assert variables["SYSTEM_TESTS_REPORT_ENVIRONMENT"] == ci_environment

    def test_no_dev_binaries_job_without_other_jobs(self, tmp_path: Path) -> None:
        _write_params(tmp_path, ["python"], _params({}, parametric=False))
        build(["python"], tmp_path, tmp_path / "out", stage="e2e", ci_image="img", chunks=1, dev_libraries=["python"])
        assert "system_tests_dev_binaries_python" not in _chunk(tmp_path)

    def test_dev_mode_alone(self, tmp_path: Path) -> None:
        assert _main_with_params(tmp_path, {"SYSTEM_TESTS_E2E_DEV_MODE": "true"}) == 0
        assert _jobs(_chunk(tmp_path)) == {
            "system_tests_dev_binaries_python",
            "system_tests_build_python_flask_dev",
            "system_tests_run_python_DEFAULT_flask_dev",
            "system_tests_run_python_PARAMETRIC_1_dev",
            "system_tests_run_python_PARAMETRIC_2_dev",
        }

    @pytest.mark.parametrize("tag", ["master-py3", "my-name-my-branch-py3", "7.70.x", "nightly-main-92824ec3-py3"])
    def test_agent_tags(self, tmp_path: Path, tag: str) -> None:
        environ = {
            "SYSTEM_TESTS_E2E_DEV_MODE": "true",
            "SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": json.dumps({"agent": tag}),
        }
        assert _main_with_params(tmp_path, environ) == 0
        assert _chunk(tmp_path)["system_tests_dev_binaries_python"]["variables"]["AGENT_TARGET_BRANCH"] == tag

    @pytest.mark.parametrize("variable", ["SYSTEM_TESTS_E2E_DEV_MODE", "SYSTEM_TESTS_E2E_DEV_LEG"])
    def test_target_branch_map(self, tmp_path: Path, variable: str) -> None:
        environ = {
            variable: "true",
            # the branches of other libraries are ignored, like in the GitHub workflows
            "SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"python": "user/my-branch", "agent": "7.70.x", "java": "other"}',
        }
        assert _main_with_params(tmp_path, environ) == 0

        assert _chunk(tmp_path)["system_tests_dev_binaries_python"]["variables"] == {
            "TEST_LIBRARY": "python",
            "LIBRARY_TARGET_BRANCH": "user/my-branch",
            "AGENT_TARGET_BRANCH": "7.70.x",
        }

    @pytest.mark.parametrize(
        ("environ", "error"),
        [
            ({"BINARIES_ARTIFACTS": "build_python"}, "can't be used with binaries_artifacts"),
            ({"BINARIES_ARTIFACT_PATH": "out"}, "can't be used with binaries_artifacts"),
            ({"LIBRARIES": "cpp_nginx"}, "cpp_nginx: load-binary.sh downloads GitHub Actions artifacts"),
            ({"LIBRARIES": "python_otel"}, "python_otel: no dev version"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": "{"}, "invalid JSON"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '["python"]'}, "expected a JSON object"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"pyhton": "x"}'}, "unknown library 'pyhton'"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"python": "$CI_JOB_TOKEN"}'}, "invalid branch"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"python": 1}'}, "invalid branch"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"c": "x"}'}, "c can't have a target branch"),
            ({"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"auto_inject": "x"}'}, "auto_inject can't have"),
            # the agent entry is a datadog/agent-dev tag: agent-dev:a/b would be an invalid image reference
            (
                {"SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"agent": "my.name/my-branch"}'},
                "not a datadog/agent-dev image tag",
            ),
        ],
    )
    def test_rejected(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], environ: dict[str, str], error: str
    ) -> None:
        environ = {"LIBRARIES": "python", "SYSTEM_TESTS_E2E_DEV_MODE": "true", **environ}
        assert _main(tmp_path, environ=environ) == 1
        assert error in capsys.readouterr().err
        assert not (tmp_path / "out" / "generated-pipeline-chunk-0.yml").exists()

    def test_target_branch_map_needs_dev_mode(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        environ = {"LIBRARIES": "python", "SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": '{"python": "x"}'}
        assert _main(tmp_path, environ=environ) == 1
        assert "target_branch_map can only be used in dev mode" in capsys.readouterr().err

    def test_compute_workflow_parameters_in_dev_mode(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """compute-workflow-parameters.py gets --system-tests-dev-mode for the dev leg only, nothing else changes."""
        commands: list[list[str]] = []

        class _Result:
            returncode = 0

        def record(command: list[str], **_: object) -> _Result:
            commands.append(command)
            Path(command[command.index("--output") + 1]).write_text(json.dumps(_params({"flask": "prebuild"})))
            return _Result()

        monkeypatch.setattr(build_pipeline.subprocess, "run", record)
        assert _main(tmp_path, environ={"LIBRARIES": "python", "SYSTEM_TESTS_E2E_DEV_LEG": "true"}) == 0

        out = tmp_path / "out"
        outputs = [command[command.index("--output") + 1] for command in commands]
        assert outputs == [str(out / "params_python.json"), str(out / "dev" / "params_python.json")]
        # the output is the only other difference
        prod, dev = ([arg for arg in command if not arg.startswith(str(tmp_path))] for command in commands)
        assert "--system-tests-dev-mode" not in prod
        assert [arg for arg in dev if arg not in ("--system-tests-dev-mode", "true")] == prod
        assert dev[dev.index("--system-tests-dev-mode") + 1] == "true"

    def test_weblogs_of_the_dev_environment(self, tmp_path: Path) -> None:
        """With the real compute-workflow-parameters.py: the dev leg gets the weblogs of the dev environment."""
        mapping = '{"golang": {"net-http-span-pool": ["DEFAULT"]}}'
        assert _main(tmp_path, "--library-weblog-scenarios", mapping, environ={"SYSTEM_TESTS_E2E_DEV_LEG": "true"}) == 0
        # its tracer support is not released yet: not run in prod
        assert _jobs(_chunk(tmp_path)) == {
            "system_tests_dev_binaries_golang",
            "system_tests_build_golang_net-http-span-pool_dev",
            "system_tests_run_golang_DEFAULT_net-http-span-pool_dev",
        }

    def test_dev_mode_libraries_are_up_to_date(self) -> None:
        """Each library is either supported in dev mode, or has a reason not to be."""
        assert set(DEV_MODE_LIBRARIES) | set(DEV_MODE_UNSUPPORTED_LIBRARIES) == set(COMPONENT_GROUPS.all)
        assert not set(DEV_MODE_LIBRARIES) & set(DEV_MODE_UNSUPPORTED_LIBRARIES)

    def test_dev_binaries_hidden_job(self) -> None:
        child_pipeline = yaml.safe_load(Path("utils/ci/gitlab/child-pipeline.yml").read_text())
        job = child_pipeline[".system_tests_dev_binaries"]

        assert job["extends"] == ".system_tests_base"
        # like the "Get dev artifacts" step of the GitHub workflow, each fetch bounded
        assert job["script"][1:4] == [
            "timeout --kill-after=10s 300 ./utils/scripts/load-binary.sh agent",
            'timeout --kill-after=10s 300 ./utils/scripts/load-binary.sh "$TEST_LIBRARY"',
            f'mv binaries "$CI_PROJECT_DIR/{DEV_BINARIES_PATH}"',
        ]
        # the path the other jobs copy the binaries from
        assert job["artifacts"]["paths"] == [f"{DEV_BINARIES_PATH}/"]
        # no GitHub credentials
        assert "id_tokens" not in job
        # both fetches, killed at their timeout, leave at least 4 minutes of the job timeout for the setup of the job
        fetch_time = sum(300 + 10 for line in job["script"] if line.startswith("timeout --kill-after=10s 300 "))
        assert fetch_time == 620
        assert int(job["timeout"].split()[0]) * 60 - fetch_time >= 240
        # retried once, also when the fetch fails or times out ("timeout" exits with 124: a script failure), or when
        # the job times out (e.g. a stalled clone of system-tests): unlike the default retry
        assert job["retry"]["max"] == 1
        assert {"script_failure", "job_execution_timeout"} <= set(job["retry"]["when"])
        assert not {"script_failure", "job_execution_timeout"} & set(child_pipeline["default"]["retry"]["when"])


@scenarios.test_the_test
class Test_GitlabDevLeg:
    """The dev leg alongside the prod leg (SYSTEM_TESTS_E2E_DEV_LEG), e.g. on the PR pipelines of system-tests."""

    def test_prod_leg_is_unchanged(self, tmp_path: Path) -> None:
        assert _main_with_params(tmp_path / "prod", {"LIBRARIES": "python php"}) == 0
        assert (
            _main_with_params(tmp_path / "both", {"LIBRARIES": "python php", "SYSTEM_TESTS_E2E_DEV_LEG": "true"}) == 0
        )
        prod, both = _chunk(tmp_path / "prod"), _chunk(tmp_path / "both")

        dev_jobs = {name for name in _jobs(both) if name.endswith("_dev") or name.startswith("system_tests_dev_")}
        assert {name: job for name, job in both.items() if name not in dev_jobs} == prod
        assert {name.removesuffix("_dev") for name in dev_jobs if name.endswith("_dev")} == _jobs(prod)
        assert {name for name in dev_jobs if not name.endswith("_dev")} == {
            "system_tests_dev_binaries_python",
            "system_tests_dev_binaries_php",
        }

    @pytest.mark.parametrize(
        ("libraries", "target_branch_map", "without_dev_leg"),
        [
            ("python cpp_nginx", "", "cpp_nginx"),
            ("python python_otel", "", "python_otel"),
            ("python python_lambda", "", "python_lambda"),
            # resolved in internal repositories
            ("python c", '{"c": "my-branch"}', "c"),
            ("python c", '{"auto_inject": "my-branch"}', "c"),
        ],
    )
    def test_libraries_without_dev_leg(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        libraries: str,
        target_branch_map: str,
        without_dev_leg: str,
    ) -> None:
        """They are rejected by the dev mode alone, but only get no dev leg: their prod leg still runs."""
        environ = {
            "LIBRARIES": libraries,
            "SYSTEM_TESTS_E2E_DEV_LEG": "true",
            "SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": target_branch_map,
        }
        assert _main_with_params(tmp_path, environ) == 0
        jobs = _jobs(_chunk(tmp_path))

        assert f"⚠️ {without_dev_leg}: no dev leg" in capsys.readouterr().out
        assert f"system_tests_build_{without_dev_leg}_flask" in jobs
        assert not [job for job in jobs if without_dev_leg in job and job.endswith("_dev")]
        assert f"system_tests_dev_binaries_{without_dev_leg}" not in jobs
        assert "system_tests_build_python_flask_dev" in jobs

    def test_c_keeps_its_dev_leg_without_target_branch(self, tmp_path: Path) -> None:
        environ = {"LIBRARIES": "c", "SYSTEM_TESTS_E2E_DEV_LEG": "true", "SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP": ""}
        assert _main_with_params(tmp_path, environ) == 0
        assert "system_tests_dev_binaries_c" in _chunk(tmp_path)

    def test_dev_mode_takes_precedence(self, tmp_path: Path) -> None:
        environ = {"SYSTEM_TESTS_E2E_DEV_MODE": "true", "SYSTEM_TESTS_E2E_DEV_LEG": "true"}
        assert _main_with_params(tmp_path, environ) == 0
        assert all(name.endswith("_dev") or "dev_binaries" in name for name in _jobs(_chunk(tmp_path)))

    def test_rejected_with_upstream_binaries(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        environ = {"SYSTEM_TESTS_E2E_DEV_LEG": "true", "BINARIES_ARTIFACTS": "build_python"}
        assert _main_with_params(tmp_path, environ) == 1
        assert "dev_leg can't be used with binaries_artifacts" in capsys.readouterr().err

    def test_both_legs_of_a_library_in_the_same_chunk(self, tmp_path: Path) -> None:
        environ = {"LIBRARIES": "python php golang", "SYSTEM_TESTS_E2E_DEV_LEG": "true"}
        assert _main_with_params(tmp_path, {**environ, "SYSTEM_TESTS_SPLIT_PIPELINE": "true"}) == 0

        for index, library in enumerate(("python", "php", "golang")):
            jobs = _jobs(_chunk(tmp_path, index))
            assert all(f"_{library}_" in f"{job}_" for job in jobs), (index, jobs)
            assert f"system_tests_dev_binaries_{library}" in jobs
            assert f"system_tests_build_{library}_flask" in jobs

    def test_both_legs_are_split_separately(self, tmp_path: Path) -> None:
        """With endtoend_job_count, each leg gets the same split: the prod leg is split as without dev leg."""
        params = _params({"flask": "prebuild"})
        params["endtoend_defs"]["parallel_jobs"][0]["scenarios"] = ["DEFAULT", "SAMPLING", "IPV6"]
        _write_params(tmp_path, ["python"], params)
        environ = {"LIBRARIES": "python", "SYSTEM_TESTS_ENDTOEND_JOB_COUNT": "2"}
        assert _main(tmp_path / "prod", "--params-dir", str(tmp_path), environ=environ) == 0
        environ["SYSTEM_TESTS_E2E_DEV_LEG"] = "true"
        assert _main(tmp_path / "both", "--params-dir", str(tmp_path), environ=environ) == 0

        prod_runs = {job for job in _jobs(_chunk(tmp_path / "prod")) if job.startswith("system_tests_run_")}
        both_runs = {job for job in _jobs(_chunk(tmp_path / "both")) if job.startswith("system_tests_run_")}
        assert len(prod_runs) == 4  # 2 end-to-end jobs and 2 parametric jobs
        assert both_runs == prod_runs | {f"{job}_dev" for job in prod_runs}


BRANCHES = ["main", "user/my-branch", "7.70.x", "v1.2+build", "$CI_JOB_TOKEN", "-x", "a b", "", "a;b"]


@scenarios.test_the_test
class Test_GitlabDevModeParamEnv:
    """The dev mode variables set in the before_script of system_tests_param reach build_pipeline.py through
    param.env, written by validate_param_env.py.
    """

    @pytest.mark.parametrize("name", ["SYSTEM_TESTS_E2E_DEV_MODE", "SYSTEM_TESTS_E2E_DEV_LEG"])
    @pytest.mark.parametrize(
        ("value", "is_valid"),
        [("true", True), ("false", True), ("TRUE", False), ("yes", False), ("1", False)],
    )
    def test_validate_booleans(self, name: str, value: str, *, is_valid: bool) -> None:
        validator = dict(validate_param_env.CHECKS)[name]
        assert (validator(name, value) == []) is is_valid  # type: ignore[operator]

    def test_param_env_fits_in_a_dotenv_report(self) -> None:
        """GitLab ignores the dotenv reports with more than 20 variables: param.env must fit, all variables set."""
        assert len(validate_param_env.CHECKS) <= 20

    def test_dev_leg_written_to_param_env_and_read_by_build_pipeline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, _ in validate_param_env.CHECKS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("LIBRARIES", "python")
        monkeypatch.setenv("SYSTEM_TESTS_E2E_DEV_LEG", "true")
        monkeypatch.chdir(tmp_path)

        validate_param_env.main()

        param_env = (tmp_path / "param.env").read_text().splitlines()
        assert param_env == ["LIBRARIES=python", "SYSTEM_TESTS_E2E_DEV_LEG=true"]
        environ = dict(line.split("=", 1) for line in param_env)
        assert _main_with_params(tmp_path, environ) == 0
        jobs = _jobs(_chunk(tmp_path))
        assert {"system_tests_build_python_flask", "system_tests_build_python_flask_dev"} <= jobs

    @pytest.mark.parametrize(
        ("value", "error"),
        [
            ('{"python": "my-branch", "agent": "7.70.x"}', None),
            ("{}", None),
            ("{", "invalid JSON"),
            ('["python"]', "expected a JSON object"),
            ('{"Python": "x"}', "invalid library name"),
            ('{"python": 1}', "invalid branch name for python"),
            ('{"python": "$CI_JOB_TOKEN"}', "invalid branch name for python"),
        ],
    )
    def test_validate_target_branch_map(self, value: str, error: str | None) -> None:
        errors = validate_param_env.validate_target_branch_map("SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP", value)
        if error is None:
            assert errors == []
        else:
            assert len(errors) == 1
            assert error in errors[0]
            assert errors[0].startswith("❌ SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP:")

    @pytest.mark.parametrize("branch", BRANCHES)
    def test_same_branch_names_as_build_pipeline(self, branch: str) -> None:
        """validate_param_env.py is standalone (copied in the CI image): its pattern must match build_pipeline.py's."""
        errors = validate_param_env.validate_target_branch_map("MAP", json.dumps({"python": branch}))
        assert (errors == []) is bool(TARGET_BRANCH_PATTERN.fullmatch(branch))

    def test_written_to_param_env_and_read_by_build_pipeline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, _ in validate_param_env.CHECKS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("LIBRARIES", "python")
        monkeypatch.setenv("SYSTEM_TESTS_E2E_DEV_MODE", "true")
        # multiline, as a YAML block scalar would give
        monkeypatch.setenv("SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP", '{\n  "python": "my-branch"\n}\n')
        monkeypatch.chdir(tmp_path)

        validate_param_env.main()

        param_env = (tmp_path / "param.env").read_text().splitlines()
        assert param_env == [
            "LIBRARIES=python",
            "SYSTEM_TESTS_E2E_DEV_MODE=true",
            'SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP={"python":"my-branch"}',
        ]
        # what system_tests_build_pipeline gets from the dotenv report
        environ = dict(line.split("=", 1) for line in param_env)
        assert _main_with_params(tmp_path, environ) == 0
        assert _chunk(tmp_path)["system_tests_dev_binaries_python"]["variables"]["LIBRARY_TARGET_BRANCH"] == "my-branch"

    @pytest.mark.parametrize(
        ("name", "value"),
        [("SYSTEM_TESTS_E2E_DEV_MODE", "yes"), ("SYSTEM_TESTS_E2E_TARGET_BRANCH_MAP", '{"python": "$X"}')],
    )
    def test_invalid_value_fails_the_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, value: str
    ) -> None:
        for check, _ in validate_param_env.CHECKS:
            monkeypatch.delenv(check, raising=False)
        monkeypatch.setenv(name, value)
        monkeypatch.chdir(tmp_path)

        with pytest.raises(SystemExit) as exc:
            validate_param_env.main()

        assert exc.value.code == 1
        assert f"❌ {name}:" in capsys.readouterr().err
        assert not (tmp_path / "param.env").exists()

    def test_ci_image_tag_matches_validate_param_env(self) -> None:
        """validate_param_env.py is copied in the CI image: CI_IMAGE must be bumped when it changes (build_ci_image
        fails otherwise, but only in GitLab).
        """
        digest = hashlib.sha256()
        for path in ("utils/ci/gitlab/docker/system-tests.Dockerfile", "requirements.txt", validate_param_env.__file__):
            digest.update(Path(path).read_bytes())
        _, pipeline = yaml.safe_load_all(Path("utils/ci/gitlab/main.yml").read_text())
        assert (
            pipeline["variables"]["CI_IMAGE"] == f"registry.ddbuild.io/system-tests/ci-runner:{digest.hexdigest()[:12]}"
        )

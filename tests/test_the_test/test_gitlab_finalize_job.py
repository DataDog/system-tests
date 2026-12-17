"""Tests for utils/scripts/gitlab_finalize_job.py and for the GitLab jobs that call it."""

import os
from pathlib import Path
import subprocess

import yaml

from utils import pytest, scenarios
from utils.scripts import gitlab_finalize_job as finalizer
from utils.scripts.ci_orchestrators.gitlab_exporter import build_ssi_gitlab_pipeline

BASE_JOBS_PROFILES = {
    ".base_docker_ssi_job": "docker",
    ".base_job_onboarding_system_tests": "aws",
    ".k8s_lib_injection_base": "k8s",
}


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the commands run by the steps instead of running them."""
    recorded: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> None:
        recorded.append(command)

    monkeypatch.setattr(finalizer, "run", run)
    monkeypatch.setattr(finalizer, "read_secret", lambda *path: "/".join(path))
    return recorded


def _job(profile: str, tmp_path: Path, **env: str) -> finalizer.Job:
    return finalizer.Job(
        profile=finalizer.PROFILES[profile],
        env=env,
        project_dir=tmp_path / "project",
        system_tests_dir=tmp_path / "system-tests",
    )


def _write(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


@scenarios.test_the_test
def test_docker_profile_uploads_the_junit_report(tmp_path: Path, commands: list[list[str]]):
    logs = tmp_path / "system-tests" / "logs_docker_ssi"
    _write(logs / "reportJunit.xml", "<testsuites/>")
    job = _job("docker", tmp_path, SCENARIO="DOCKER_SSI", CI_PROJECT_NAME="system-tests", CI_COMMIT_BRANCH="main")

    assert finalizer.finalize(job) == 0

    reports = tmp_path / "project" / "reports" / "logs_docker_ssi"
    assert (reports / "reportJunit.xml").is_file()
    assert [command[:3] for command in commands] == [
        ["datadog-ci", "tag", "--level"],
        ["datadog-ci", "junit", "upload"],
        ["bash", str(tmp_path / "system-tests" / "utils" / "scripts" / "gitlab_print_logs.sh")],
    ]


@scenarios.test_the_test
def test_aws_profile_uploads_to_s3_and_keeps_large_files_out_of_the_artifacts(
    tmp_path: Path, commands: list[list[str]], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    logs = tmp_path / "system-tests" / "logs_simple_installer_auto_injection"
    logs.mkdir(parents=True)
    with (logs / "large.log").open("wb") as large_file:
        large_file.truncate(finalizer.MAX_ARTIFACT_FILE_SIZE + 1)
    job = _job(
        "aws",
        tmp_path,
        SCENARIO="SIMPLE_INSTALLER_AUTO_INJECTION",
        VM="Ubuntu_22_amd64",
        WEBLOG="test-app-java",
        CI_PIPELINE_ID="42",
        CI_PROJECT_NAME="system-tests",
        CI_COMMIT_BRANCH="main",
    )

    assert finalizer.finalize(job) == 0

    prefix = "42/logs_simple_installer_auto_injection/Ubuntu_22_amd64_test-app-java/"
    assert commands[1][:5] == ["aws", "s3", "cp", str(logs), f"s3://system-tests-aws-ssi-apm/{prefix}"]
    assert job.aws_console_url.endswith(f"prefix={prefix}")
    assert (tmp_path / "home" / ".aws" / "config").read_text() == "apm-ecosystems-reliability-profile/config\n"
    reports = tmp_path / "project" / "reports" / "logs_simple_installer_auto_injection"
    assert not (reports / "large.log").exists()


@scenarios.test_the_test
def test_k8s_profile_deletes_clusters_and_collects_every_log_folder(tmp_path: Path, commands: list[list[str]]):
    _write(tmp_path / "system-tests" / "logs_k8s_lib_injection" / "tests.log")
    _write(tmp_path / "system-tests" / "logs_other" / "tests.log")
    job = _job("k8s", tmp_path, K8S_SCENARIO="K8S_LIB_INJECTION", CI_PROJECT_NAME="dd-trace-php")

    assert finalizer.finalize(job) == 0

    assert commands[1] == ["kind", "delete", "clusters", "--all"]
    reports = tmp_path / "project" / "reports"
    assert sorted(path.name for path in reports.iterdir()) == ["logs_k8s_lib_injection", "logs_other"]


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("profile", "env"),
    [
        ("aws", {"SCENARIO": "SIMPLE_INSTALLER_AUTO_INJECTION", "VM": "Ubuntu_22_amd64", "WEBLOG": "test-app-java"}),
        ("k8s", {"K8S_SCENARIO": "K8S_LIB_INJECTION"}),
    ],
)
def test_ssi_profiles_upload_junit_reports_from_any_repository(
    tmp_path: Path, commands: list[list[str]], monkeypatch: pytest.MonkeyPatch, profile: str, env: dict[str, str]
):
    """Test failures must reach Test Optimization, else Green CI counts them as infra failures."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = f"logs_{(env.get('SCENARIO') or env['K8S_SCENARIO']).lower()}"
    _write(tmp_path / "system-tests" / folder / "reportJunit.xml", "<testsuites/>")
    job = _job(
        profile, tmp_path, CI_PIPELINE_ID="42", CI_PROJECT_NAME="dd-trace-java", CI_COMMIT_BRANCH="master", **env
    )

    assert finalizer.finalize(job) == 0

    uploads = [command for command in commands if command[:3] == ["datadog-ci", "junit", "upload"]]
    assert len(uploads) == 1
    assert str(tmp_path / "project" / "reports" / folder / "reportJunit.xml") in uploads[0]


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("profile", "variable"),
    [("docker", "ONBOARDING_FILTER_ENV"), ("aws", "ONBOARDING_FILTER_ENV"), ("k8s", "REPORT_ENVIRONMENT")],
)
def test_junit_reports_are_labelled_with_the_generated_job_environment(
    tmp_path: Path, profile: str, variable: str
) -> None:
    assert _job(profile, tmp_path, **{variable: "dev"}).ci_environment == "dev"
    assert _job(profile, tmp_path, CI_ENVIRONMENT="custom").ci_environment == "custom"
    assert _job(profile, tmp_path, CI_ENVIRONMENT="prod", SYSTEM_TESTS_CI_ENVIRONMENT="dev").ci_environment == "dev"
    assert _job(profile, tmp_path, SYSTEM_TESTS_CI_ENVIRONMENT="prod", **{variable: "dev"}).ci_environment == "dev"
    assert _job(profile, tmp_path).ci_environment == "prod"


@scenarios.test_the_test
def test_canceled_jobs_do_not_upload_junit_reports(tmp_path: Path, commands: list[list[str]]):
    _write(tmp_path / "system-tests" / "logs_docker_ssi" / "reportJunit.xml", "<testsuites/>")
    job = _job("docker", tmp_path, SCENARIO="DOCKER_SSI", CI_JOB_STATUS="canceled")

    assert finalizer.finalize(job) == 0
    assert not [command for command in commands if command[:3] == ["datadog-ci", "junit", "upload"]]


@scenarios.test_the_test
def test_log_folders_with_sockets_are_collected(tmp_path: Path, commands: list[list[str]]):
    logs = tmp_path / "system-tests" / "logs_docker_ssi"
    _write(logs / "interfaces" / "library" / "00001.json", "{}")
    os.mkfifo(logs / "interfaces" / "agent.fifo")
    job = _job("docker", tmp_path, SCENARIO="DOCKER_SSI")

    assert finalizer.finalize(job) == 0

    reports = tmp_path / "project" / "reports" / "logs_docker_ssi" / "interfaces"
    assert (reports / "library" / "00001.json").is_file()
    assert not (reports / "agent.fifo").exists()
    assert commands[-1][0] == "bash"


@scenarios.test_the_test
def test_a_failing_step_does_not_stop_the_next_ones(
    tmp_path: Path, commands: list[list[str]], monkeypatch: pytest.MonkeyPatch
):
    def run(command: list[str], **_kwargs: object) -> None:
        if command[0] == "datadog-ci":
            raise subprocess.CalledProcessError(1, command)
        commands.append(command)

    monkeypatch.setattr(finalizer, "run", run)
    job = _job("docker", tmp_path, SCENARIO="DOCKER_SSI")

    assert finalizer.finalize(job) == 1

    assert [command[0] for command in commands] == ["bash"]


@scenarios.test_the_test
def test_logs_are_printed_even_without_log_folder(tmp_path: Path, commands: list[list[str]]):
    job = _job("docker", tmp_path, SCENARIO="DOCKER_SSI")

    assert finalizer.finalize(job) == 1

    assert commands[-1][0] == "bash"
    assert (tmp_path / "project" / "reports").is_dir()


@scenarios.test_the_test
def test_entry_point_runs_the_finalizer():
    result = subprocess.run(
        ["bash", "utils/scripts/gitlab_finalize_job.sh", "--help"], check=True, capture_output=True, text=True
    )
    assert "--profile {aws,docker,k8s}" in result.stdout


@scenarios.test_the_test
def test_base_jobs_call_the_finalizer_from_the_system_tests_checkout():
    pipeline = yaml.safe_load(Path(".gitlab/ssi_gitlab-ci.yml").read_text())

    for base_job, profile in BASE_JOBS_PROFILES.items():
        assert pipeline[base_job]["variables"]["SYSTEM_TESTS_DIR"] == "$CI_PROJECT_DIR"
        assert pipeline[base_job]["after_script"] == [
            f'bash "${{SYSTEM_TESTS_DIR}}/utils/scripts/gitlab_finalize_job.sh" --profile {profile}'
        ]


@pytest.mark.parametrize(
    ("project", "expected_dirs"),
    [
        ("system-tests", dict.fromkeys(BASE_JOBS_PROFILES, "$CI_PROJECT_DIR")),
        (
            "dd-trace-php",
            {
                ".base_docker_ssi_job": "/system-tests",
                ".base_job_onboarding_system_tests": "$CI_PROJECT_DIR/system-tests",
                ".k8s_lib_injection_base": "/system-tests",
            },
        ),
    ],
)
@scenarios.test_the_test
def test_generated_jobs_point_to_the_checkout_they_run_in(
    project: str, expected_dirs: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CI_PROJECT_NAME", project)
    for name in ("SYSTEM_TESTS_REF", "K8S_INJECTOR_IMG", "K8S_LIB_INIT_IMG", "K8S_WEBLOG_IMG"):
        monkeypatch.delenv(name, raising=False)
    matrix_data: dict[str, dict] = {
        "aws_ssi_scenario_defs": {"SIMPLE_INSTALLER_AUTO_INJECTION": {"test-app-php": ["Ubuntu_22_amd64"]}},
        "dockerssi_scenario_defs": {"DOCKER_SSI": {"php-app": [{"ubuntu:22.04": ["8.3"], "arch": "linux/amd64"}]}},
        "libinjection_scenario_defs": {"K8S_LIB_INJECTION": ["dd-lib-php-init-test-app"]},
    }

    pipeline = build_ssi_gitlab_pipeline("php", matrix_data, "dev")

    assert {job: pipeline[job]["variables"]["SYSTEM_TESTS_DIR"] for job in expected_dirs} == expected_dirs


def _run_print_logs(tmp_path: Path, **env: str) -> str:
    """Run gitlab_print_logs.sh from a working directory that has a reports/ folder."""
    script = Path("utils/scripts/gitlab_print_logs.sh").resolve()
    process_env = {key: value for key, value in os.environ.items() if not key.startswith(("CI_", "PRINT_LOGS_"))}
    result = subprocess.run(
        ["bash", str(script)],
        check=True,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**process_env, **env},
    )
    return result.stdout


@scenarios.test_the_test
@pytest.mark.parametrize("status", ["success", "canceled"])
def test_print_logs_does_not_dump_files_unless_the_job_failed(tmp_path: Path, status: str):
    _write(tmp_path / "reports" / "logs_docker_ssi" / "docker.log", "some content\n")
    _write(tmp_path / "run_output.log", "run summary\n")

    output = _run_print_logs(tmp_path, CI_JOB_STATUS=status, CI_PROJECT_DIR=str(tmp_path))

    assert "some content" not in output
    assert "run summary" not in output
    assert "section_start" not in output
    assert "skipping log dump" in output


@scenarios.test_the_test
def test_print_logs_dumps_only_the_configured_tail_on_failure(tmp_path: Path):
    _write(tmp_path / "reports" / "logs_docker_ssi" / "long.log", "".join(f"long {i}\n" for i in range(1, 11)))
    _write(tmp_path / "reports" / "logs_docker_ssi" / "short.log", "short 1\nshort 2\n")

    _write(tmp_path / "run_output.log", "".join(f"run {i}\n" for i in range(1, 11)))

    output = _run_print_logs(tmp_path, CI_JOB_STATUS="failed", PRINT_LOGS_TAIL_LINES="3", CI_PROJECT_DIR=str(tmp_path))

    assert "[... showing last 3 of 10 lines" in output
    assert "long 7\n" not in output
    assert all(f"long {i}\n" in output for i in (8, 9, 10))
    assert "short 1\nshort 2\n" in output
    assert output.count("showing last") == 1
    assert [line for line in output.splitlines() if line.startswith("run ")] == ["run 8", "run 9", "run 10"]


@scenarios.test_the_test
def test_collapsible_logs_never_dump_the_whole_file(tmp_path: Path):
    log = _write(tmp_path / "big.log", "".join(f"row {i}\n" for i in range(1, 501)))

    result = subprocess.run(
        ["bash", "utils/scripts/gitlab_collapsible_logs.sh", str(log), "section", "header"],
        check=True,
        capture_output=True,
        text=True,
    )

    rows = [line for line in result.stdout.splitlines() if line.startswith("row ")]
    assert rows == [f"row {i}" for i in range(301, 501)]


@pytest.mark.parametrize("build_status", [0, 3])
@scenarios.test_the_test
def test_docker_ssi_build_output_is_collapsed_and_keeps_the_exit_code(
    tmp_path: Path, build_status: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CI_PROJECT_NAME", "system-tests")
    matrix_data: dict[str, dict] = {
        "aws_ssi_scenario_defs": {},
        "dockerssi_scenario_defs": {"DOCKER_SSI": {"php-app": [{"ubuntu:22.04": ["8.3"], "arch": "linux/amd64"}]}},
        "libinjection_scenario_defs": {},
    }
    pipeline = build_ssi_gitlab_pipeline("php", matrix_data, "dev")
    job = next(
        job for job in pipeline.values() if isinstance(job, dict) and job.get("extends") == ".base_docker_ssi_job"
    )
    build_step = job["script"][1]
    _write(tmp_path / "utils" / "scripts" / "use_prebuilt_runner_venv.sh", f"echo building\nexit {build_status}\n")

    result = subprocess.run(["bash", "-c", build_step], cwd=tmp_path, capture_output=True, text=True, check=False)

    assert result.returncode == build_status
    assert result.stdout.index("section_start") < result.stdout.index("building") < result.stdout.index("section_end")
    assert "[collapsed=true]" in result.stdout

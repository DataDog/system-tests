"""Tests for forcing modified/added AWS SSI VMs to run automatically in PR CI."""

from utils import pytest, scenarios
from utils.scripts.ci_orchestrators.gitlab_exporter import (
    get_modified_vms,
    print_aws_gitlab_pipeline,
)


@scenarios.test_the_test
def test_get_modified_vms_detects_added_and_changed() -> None:
    base = [
        {"name": "Ubuntu_22_amd64", "default_vm": True, "ami_id": "ami-1"},
        {"name": "Debian_11_amd64", "default_vm": False, "ami_id": "ami-2"},
        {"name": "Old_VM", "default_vm": False, "ami_id": "ami-old"},
    ]
    head = [
        {"name": "Ubuntu_22_amd64", "default_vm": True, "ami_id": "ami-1"},
        {"name": "Debian_11_amd64", "default_vm": False, "ami_id": "ami-2-updated"},
        {"name": "Debian_10_amd64", "default_vm": False, "ami_id": "ami-new"},
    ]
    assert get_modified_vms(base, head) == ["Debian_11_amd64", "Debian_10_amd64"]


@scenarios.test_the_test
def test_forced_non_default_vm_runs_automatically(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_PROJECT_NAME", "system-tests")
    monkeypatch.setenv("CI_COMMIT_BRANCH", "feature/add-vm")
    monkeypatch.delenv("CI_COMMIT_TAG", raising=False)
    monkeypatch.delenv("CI_PIPELINE_SOURCE", raising=False)
    monkeypatch.delenv("SYSTEM_TESTS_RUN_ALL_VMS", raising=False)
    monkeypatch.setenv("SYSTEM_TESTS_FORCE_VMS", "Ubuntu_22_amd64")

    pipeline: dict = {"stages": []}
    aws_matrix = {
        "HOST_AUTO_INJECTION_INSTALL_SCRIPT": {
            "test-app-python": ["Ubuntu_22_amd64", "Debian_11_arm64"],
        }
    }
    print_aws_gitlab_pipeline("python", aws_matrix, "dev", pipeline)

    forced_job = pipeline["Ubuntu_22_amd64.HOS"]
    other_job = pipeline["Debian_11_arm64.HOS"]

    assert "when" not in forced_job
    assert "allow_failure" not in forced_job
    assert other_job["when"] == "manual"
    assert other_job["allow_failure"] is True

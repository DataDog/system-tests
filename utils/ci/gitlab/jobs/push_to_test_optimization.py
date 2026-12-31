"""after_script of run jobs: upload the JUnit reports to Datadog Test Optimization.

Runs from the system-tests clone. after_script does not inherit the environment of the job script, so the API
key is fetched again: dd-sts exchanges the OIDC token of the job (DD_STS_OIDC_TOKEN) and passes DD_API_KEY to
the upload command only, the key is never written to disk.

Like the GitHub workflows (.github/actions/datadog_ci), the results are tagged with the CI environment of the job
(SYSTEM_TESTS_REPORT_ENVIRONMENT: prod, dev or custom, see build_pipeline.py), so that Test Optimization does not
take a dev failure next to a prod pass of the same test for a flaky test.
"""

import os
from pathlib import Path

from . import _common as ci

DD_STS_POLICY = "system-tests-gitlab"
# The upload sends files: a longer timeout than for the other datadog-ci calls, but fewer attempts, as GitLab
# kills after_script after 5 minutes: at most 2 * (90s + 10s to kill it) + 5s between them, plus the 15s (+10s)
# of dd-sts debug.
UPLOAD_TIMEOUT = 90
UPLOAD_ATTEMPTS = 2


def ci_environment_tags() -> list[str]:
    """`env DD_TAGS=...` prefix of the upload command, tagging the results with the CI environment, if known.

    Only for the upload command: as a job variable, DD_TAGS would apply to all the datadog-ci calls of the job.
    """
    ci_environment = os.environ.get("SYSTEM_TESTS_REPORT_ENVIRONMENT", "")
    if not ci_environment:
        return []
    tags = [tag for tag in os.environ.get("DD_TAGS", "").split(",") if tag]
    return ["env", f"DD_TAGS={','.join([*tags, f'test.configuration.ci_environment:{ci_environment}'])}"]


def main() -> None:
    with ci.section("test_optim", "Push to tests optimization"):
        reports = sorted(str(path) for path in Path().glob("logs*/reportJunit.xml"))
        if not reports:
            ci.log("No JUnit report found, nothing to upload")
            return

        ci.run(["dd-sts", "debug"], timeout=15)
        ci.run(
            [
                *ci_environment_tags(),
                *("dd-sts", "exchange", "--policy", DD_STS_POLICY, "--"),
                *("datadog-ci", "junit", "upload", *reports),
                *("--service", "system-tests", "--env", "ci"),
                "--xpath-tag",
                "test.codeowners=/testcase/properties/property[@name='test.codeowners']",
            ],
            timeout=UPLOAD_TIMEOUT,
            attempts=UPLOAD_ATTEMPTS,
        )


if __name__ == "__main__":
    main()

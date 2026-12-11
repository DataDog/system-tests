import pytest

from utils._context.constants import WeblogCategory
from ._core import EndToEndScenario, scenario_groups


class ProfilingScenario(EndToEndScenario):
    """Test profiling feature. Not included in default scenario because is quite slow"""

    ci_commands_before_run = (
        "cat /proc/sys/kernel/perf_event_paranoid",
        "sudo sysctl kernel.perf_event_paranoid=1",
        "sudo sysctl -p",
    )

    def __init__(self) -> None:
        super().__init__(
            "PROFILING",
            library_interface_timeout=160,
            weblog_env={
                "DD_PROFILING_ENABLED": "true",
                "DD_PROFILING_UPLOAD_PERIOD": "10",
                "DD_PROFILING_START_DELAY": "1",
                # Used within Spring Boot native tests to test profiling without affecting tracing scenarios
                "USE_NATIVE_PROFILING": "presence",
                # Reduce noise
                "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false",
                "DD_EXPERIMENTAL_PROPAGATE_PROCESS_TAGS_ENABLED": "true",
            },
            scenario_groups=[scenario_groups.profiling],
            weblog_categories=[WeblogCategory.dd_trace],
        )

    def configure(self, config: pytest.Config):
        super().configure(config)

        library = self.weblog_infra.library_name

        if library == "nodejs":
            self.library_interface_timeout = 10
            self.weblog_container.environment["DD_PROFILING_UPLOAD_PERIOD"] = "5"

        if library == "dotnet":
            # https://docs.datadoghq.com/profiler/enabling/dotnet/?tab=linux#enabling-the-profiler
            self.weblog_container.environment["LD_PRELOAD"] = (
                "/opt/datadog/continuousprofiler/Datadog.Linux.ApiWrapper.x64.so"
            )
        elif library == "python":
            # https://ddtrace.readthedocs.io/en/stable/configuration.html#DD_PROFILING_STACK_V2_ENABLED
            # profiling is known to be unstable on python3.11, and this value is here to fix that
            # it's not yet the default behaviour, but it will be in the future
            self.weblog_container.environment["DD_PROFILING_STACK_V2_ENABLED"] = "true"

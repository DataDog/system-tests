import json
from pathlib import Path

from utils import scenarios
from utils.scripts.extract_tracer_scenario_map import (
    build_coverage_map,
    build_java_repo_index,
    extract_run,
    parse_applied_instrumentations,
    parse_classes_log,
    query_changed_files,
)


def _create_fake_java_repo(root: Path) -> Path:
    """Create a minimal dd-trace-java layout with product and instrumentation modules."""
    files = {
        "build.gradle.kts": "",
        "dd-java-agent/agent-debugger/build.gradle.kts": "",
        "dd-java-agent/agent-debugger/src/main/java/com/datadog/debugger/DebuggerStartup.java": (
            "package com.datadog.debugger;\npublic class DebuggerStartup {}\n"
        ),
        "dd-java-agent/agent-debugger/src/main/java/com/datadog/debugger/probe/LogProbe.java": (
            "package com.datadog.debugger.probe;\npublic class LogProbe {}\n"
        ),
        "dd-java-agent/appsec/build.gradle.kts": "",
        "dd-java-agent/appsec/src/main/java/com/datadog/appsec/AppSecSystem.java": (
            "package com.datadog.appsec;\npublic class AppSecSystem {}\n"
        ),
        "dd-java-agent/instrumentation/vertx/vertx-web/vertx-web-4.0/build.gradle.kts": "",
        "dd-java-agent/instrumentation/vertx/vertx-web/vertx-web-4.0/src/main/java/"
        "datadog/trace/instrumentation/vertx/VertxInstrumentation.java": (
            "package datadog.trace.instrumentation.vertx;\npublic class VertxInstrumentation {}\n"
        ),
        "dd-java-agent/instrumentation/spring/spring-web/spring-web-3.1/build.gradle.kts": "",
        "dd-java-agent/instrumentation/spring/spring-web/spring-web-3.1/src/main/java/"
        "datadog/trace/instrumentation/spring/SpringWebInstrumentation.java": (
            "package datadog.trace.instrumentation.spring;\npublic class SpringWebInstrumentation {}\n"
        ),
    }
    for rel_path, content in files.items():
        path = root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _create_fake_log_dir(
    root: Path,
    *,
    scenario: str,
    weblog: str,
    loaded_classes: list[str],
    enabled_integrations: list[str],
) -> Path:
    log_dir = root / f"logs_{scenario.lower()}_{weblog}"
    weblog_logs = log_dir / "docker" / "weblog" / "logs"
    weblog_logs.mkdir(parents=True)
    classes_lines = [f"[0.100s][info][class,load] {cls} source: /dd-java-agent.jar" for cls in loaded_classes]
    (weblog_logs / "classes.log").write_text("\n".join(classes_lines) + "\n", encoding="utf-8")

    junit_xml = (
        '<testsuites><testsuite name="system_tests_suite"><properties>'
        f'<property name="dd_tags[systest.suite.context.scenario]" value="{scenario}" />'
        f'<property name="dd_tags[systest.suite.context.weblog_variant]" value="{weblog}" />'
        '<property name="dd_tags[systest.suite.context.library.name]" value="java" />'
        '<property name="dd_tags[systest.suite.context.library.version]" value="1.70.0" />'
        "</properties></testsuite></testsuites>"
    )
    (log_dir / "reportJunit.xml").write_text(junit_xml, encoding="utf-8")

    lib_dir = log_dir / "interfaces" / "library"
    lib_dir.mkdir(parents=True)
    telemetry_payload = {
        "request": {
            "content": {
                "request_type": "message-batch",
                "payload": [
                    {
                        "request_type": "app-integrations-change",
                        "payload": {
                            "integrations": [
                                *[{"name": name, "enabled": True} for name in enabled_integrations],
                                {"name": "disabled-integration", "enabled": False},
                            ]
                        },
                    }
                ],
            }
        }
    }
    (lib_dir / "00001__telemetry_proxy_api_v2_apmtelemetry.json").write_text(
        json.dumps(telemetry_payload), encoding="utf-8"
    )
    return log_dir


@scenarios.test_the_test
class TestExtractTracerScenarioMap:
    def test_parse_classes_log_filters_tracer_prefixes(self, tmp_path: Path) -> None:
        classes_log = tmp_path / "classes.log"
        classes_log.write_text(
            "[0.1s][info][class,load] java.lang.Object source: jrt:/java.base\n"
            "[0.2s][info][class,load] org.springframework.boot.SpringApplication source: file:/app.jar\n"
            "[0.3s][info][class,load] datadog.trace.core.CoreTracer source: file:/agent.jar\n"
            "[0.4s][info][class,load] com.datadog.debugger.probe.LogProbe$Builder source: file:/agent.jar\n"
            "[Loaded com.datadog.appsec.AppSecSystem from file:/agent.jar]\n",
            encoding="utf-8",
        )

        classes = parse_classes_log(classes_log)
        assert classes == {
            "datadog.trace.core.CoreTracer",
            "com.datadog.debugger.probe.LogProbe$Builder",
            "com.datadog.appsec.AppSecSystem",
        }

    def test_parse_applied_instrumentations_reads_enabled_only(self, tmp_path: Path) -> None:
        log_dir = _create_fake_log_dir(
            tmp_path,
            scenario="SAMPLING",
            weblog="vertx4",
            loaded_classes=[],
            enabled_integrations=["vertx-web-4.0", "netty"],
        )
        assert parse_applied_instrumentations(log_dir) == {"vertx-web-4.0", "netty"}

    def test_two_channel_map_and_query(self, tmp_path: Path) -> None:
        repo = _create_fake_java_repo(tmp_path / "dd-trace-java")
        index = build_java_repo_index(repo)

        # Simulate eager startup classloading: spring-boot loads VertxInstrumentation
        # descriptor at startup, and SAMPLING loads DebuggerStartup even with debugger off.
        sampling_spring = _create_fake_log_dir(
            tmp_path,
            scenario="SAMPLING",
            weblog="spring-boot",
            loaded_classes=[
                "com.datadog.debugger.DebuggerStartup",
                "datadog.trace.instrumentation.vertx.VertxInstrumentation",
                "datadog.trace.instrumentation.spring.SpringWebInstrumentation",
            ],
            enabled_integrations=["spring-web-3.1"],
        )
        debugger_spring = _create_fake_log_dir(
            tmp_path,
            scenario="DEBUGGER_PROBES_SNAPSHOT",
            weblog="spring-boot",
            loaded_classes=[
                "com.datadog.debugger.DebuggerStartup",
                "com.datadog.debugger.probe.LogProbe$Snapshot",
                "com.datadog.appsec.AppSecSystem",
                "datadog.trace.instrumentation.spring.SpringWebInstrumentation",
            ],
            enabled_integrations=["spring-web-3.1"],
        )
        sampling_vertx = _create_fake_log_dir(
            tmp_path,
            scenario="SAMPLING",
            weblog="vertx4",
            loaded_classes=[
                "com.datadog.debugger.DebuggerStartup",
                "datadog.trace.instrumentation.vertx.VertxInstrumentation",
            ],
            enabled_integrations=["vertx-web-4.0"],
        )

        runs = [
            extract_run(sampling_spring, index),
            extract_run(debugger_spring, index),
            extract_run(sampling_vertx, index),
        ]
        coverage_map = build_coverage_map(runs, repo)

        # Channel 1: instrumentation -> weblog uses telemetry only (no eager classload noise)
        assert coverage_map["instrumentation_module_to_weblogs"] == {
            "dd-java-agent/instrumentation/spring/spring-web/spring-web-3.1": ["spring-boot"],
            "dd-java-agent/instrumentation/vertx/vertx-web/vertx-web-4.0": ["vertx4"],
        }

        # Channel 2a: file-level product map separates LogProbe.java from DebuggerStartup.java
        log_probe_path = "dd-java-agent/agent-debugger/src/main/java/com/datadog/debugger/probe/LogProbe.java"
        assert coverage_map["file_to_targets"][log_probe_path] == [
            {"scenario": "DEBUGGER_PROBES_SNAPSHOT", "weblog": "spring-boot"}
        ]

        # Query 1: instrumentation change selects only vertx4
        vertx_query = query_changed_files(
            coverage_map,
            ["dd-java-agent/instrumentation/vertx/vertx-web/vertx-web-4.0/src/main/java/Foo.java"],
        )
        assert vertx_query["selected_weblogs"] == ["vertx4"]
        assert vertx_query["unmapped_files"] == []

        # Query 2: LogProbe.java change selects only DEBUGGER_PROBES_SNAPSHOT
        debugger_query = query_changed_files(coverage_map, [log_probe_path])
        assert debugger_query["selected_targets"] == [{"scenario": "DEBUGGER_PROBES_SNAPSHOT", "weblog": "spring-boot"}]
        assert debugger_query["unmapped_files"] == []

        # Query 3: non-Java resource in appsec falls back to product_module_to_targets
        appsec_resource_query = query_changed_files(
            coverage_map,
            ["dd-java-agent/appsec/src/main/resources/default_config.json"],
        )
        assert appsec_resource_query["selected_targets"] == [
            {"scenario": "DEBUGGER_PROBES_SNAPSHOT", "weblog": "spring-boot"}
        ]
        assert appsec_resource_query["unmapped_files"] == []

        # Query 4: unknown file is reported as unmapped (fail-open)
        unknown_query = query_changed_files(coverage_map, ["gradle.lockfile"])
        assert unknown_query["unmapped_files"] == ["gradle.lockfile"]

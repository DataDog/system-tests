from datetime import date
import json
from pathlib import Path
from typing import Any

from utils import pytest, scenarios
from utils.scripts.ssi_watch.detect import (
    DEFAULT_LIMITS,
    DEFAULT_RUNTIMES,
    Report,
    detect,
    load_limits,
    load_runtimes,
    main,
    parse_cycle,
    render_report,
    validate_limits,
)

TODAY = date(2026, 12, 3)


def _limits(**languages: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": 1, "checked_at": "2026-12-03", "languages": languages}


def _language(
    max_supported: str | None,
    latest_release: str | None = None,
    latest_preview: str | None = None,
    above_max: str = "abort",
) -> dict[str, Any]:
    return {
        "max_supported": max_supported,
        "latest_release": latest_release,
        "latest_preview": latest_preview,
        "above_max": above_max,
    }


def _runtime(version_id: str, version: str, expected_ssi_result: str | None = None) -> dict[str, str]:
    runtime = {"version_id": version_id, "version": version}
    if expected_ssi_result:
        runtime["expected_ssi_result"] = expected_ssi_result
    return runtime


def _ids(report: Report) -> list[str]:
    return [gap.id for gap in report.gaps]


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("language", "version", "cycle"),
    [
        ("python", "3.16.0a2", (3, 16)),
        ("python", "3.15.2", (3, 15)),
        ("nodejs", "27.0.0-alpha.0.2.0", (27,)),
        ("nodejs", "26.13", (26,)),
        ("dotnet", "10.0.403", (10,)),
        ("php", "8.6", (8, 6)),
        ("ruby", "4.1.0-preview1", (4, 1)),
        ("java", "21.0.7-zulu", (21,)),
        ("java", "1.8.0_0", (8,)),
        ("java", "28-ea", (28,)),
    ],
)
def test_ssi_watch_parse_cycle(language: str, version: str, cycle: tuple[int, ...]) -> None:
    assert parse_cycle(language, version) == cycle


@scenarios.test_the_test
def test_ssi_watch_parse_cycle_errors() -> None:
    with pytest.raises(ValueError, match="Unknown language"):
        parse_cycle("cobol", "1.0")
    with pytest.raises(ValueError, match="Cannot read the version"):
        parse_cycle("python", "latest")
    with pytest.raises(ValueError, match="needs 2 numeric components"):
        parse_cycle("python", "3")


@scenarios.test_the_test
def test_ssi_watch_reports_a_runtime_newer_than_the_tracer() -> None:
    limits = _limits(nodejs=_language("26", "26.14.0", "27.0.0-alpha.0.2.0"))
    runtimes = {"nodejs": [_runtime("JS2613", "26.13")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-guardrail/nodejs/27"]
    gap = report.gaps[0]
    assert gap.situation == "A"
    assert gap.action == "add_runtime_abort"
    assert gap.candidate_version == "27.0.0-alpha.0.2.0"


@scenarios.test_the_test
def test_ssi_watch_reports_a_supported_release_not_tested() -> None:
    limits = _limits(dotnet=_language("11", "11.0.0"))
    runtimes = {"dotnet": [_runtime("DOTNET10", "10.0.403"), _runtime("DOTNET9", "9.0.320")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-coverage/dotnet/11"]
    assert report.gaps[0].situation == "B"
    assert report.gaps[0].action == "add_runtime"
    assert report.gaps[0].candidate_version == "11.0.0"


@scenarios.test_the_test
def test_ssi_watch_reports_an_abort_runtime_that_the_tracer_supports_now() -> None:
    limits = _limits(nodejs=_language("27", "27.0.0", None))
    runtimes = {"nodejs": [_runtime("JS2613", "26.13"), _runtime("JS27A", "27.0.0-alpha.0.2.0", "abort")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["abort-to-instrumented/nodejs/27"]
    gap = report.gaps[0]
    assert gap.situation == "A_to_B"
    assert gap.action == "flip_to_instrumented"
    assert gap.version_id == "JS27A"
    assert gap.candidate_version == "27.0.0"  # the final release replaces the alpha


@scenarios.test_the_test
def test_ssi_watch_keeps_the_alpha_when_there_is_no_final_release() -> None:
    limits = _limits(nodejs=_language("27", "26.14.0", "27.0.0-alpha.0.2.0"))
    runtimes = {"nodejs": [_runtime("JS2613", "26.13"), _runtime("JS27A", "27.0.0-alpha.0.2.0", "abort")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["abort-to-instrumented/nodejs/27"]
    assert report.gaps[0].candidate_version is None


@scenarios.test_the_test
def test_ssi_watch_no_gap_when_the_guardrail_exists() -> None:
    limits = _limits(python=_language("3.15", "3.15.2", "3.16.0a2"))
    runtimes = {"python": [_runtime("PY315", "3.15.2"), _runtime("PY316A2", "3.16.0a2", "abort")]}

    report = detect(limits, runtimes, TODAY)

    assert report.gaps == []
    assert report.notices == []
    assert report.warnings == []


@scenarios.test_the_test
def test_ssi_watch_notices_a_newer_preview_without_a_gap() -> None:
    limits = _limits(python=_language("3.15", "3.15.2", "3.16.0b1"))
    runtimes = {"python": [_runtime("PY315", "3.15.2"), _runtime("PY316A2", "3.16.0a2", "abort")]}

    report = detect(limits, runtimes, TODAY)

    assert report.gaps == []
    assert any("3.16.0b1 is available" in notice for notice in report.notices)


@scenarios.test_the_test
def test_ssi_watch_a_new_final_release_above_the_limit_is_a_guardrail() -> None:
    limits = _limits(python=_language("3.15", "3.16.0", None))
    runtimes = {"python": [_runtime("PY315", "3.15.2")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-guardrail/python/3.16"]
    assert report.gaps[0].candidate_version == "3.16.0"


@scenarios.test_the_test
def test_ssi_watch_reports_only_the_newest_cycle_above_the_limit() -> None:
    limits = _limits(python=_language("3.15", "3.16.0", "3.17.0a1"))
    runtimes = {"python": [_runtime("PY315", "3.15.2")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-guardrail/python/3.17"]


@scenarios.test_the_test
def test_ssi_watch_does_nothing_when_the_limit_is_undecided() -> None:
    limits = _limits(java=_language(None, "27", "28-ea", above_max="undecided"))
    runtimes = {"java": [_runtime("JAVA_21", "21.0.7-zulu")]}

    report = detect(limits, runtimes, TODAY)

    assert report.gaps == []
    assert any("java: the behaviour above the maximum" in notice for notice in report.notices)


@scenarios.test_the_test
def test_ssi_watch_reports_a_preview_when_the_tracer_has_no_limit() -> None:
    limits = _limits(java=_language(None, "27", "28-ea", above_max="instrumented"))
    runtimes = {"java": [_runtime("JAVA27", "27.0.1.0+9-zulu")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-coverage/java/28"]
    gap = report.gaps[0]
    assert (gap.situation, gap.action, gap.candidate_version, gap.preview) == ("B", "add_runtime", "28-ea", True)
    assert "(preview)" in render_report(report)


@scenarios.test_the_test
def test_ssi_watch_reports_the_release_and_the_preview_when_the_tracer_has_no_limit() -> None:
    limits = _limits(ruby=_language(None, "4.0.10", "4.1.0-preview1", above_max="instrumented"))
    runtimes = {"ruby": [_runtime("RB33", "3.3.9")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["runtime-coverage/ruby/4.0", "runtime-coverage/ruby/4.1"]
    assert [gap.preview for gap in report.gaps] == [False, True]


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("release", "preview", "tested"),
    [
        ("27", "28-ea", "28"),  # the cycle of the preview is already tested
        ("28", "28-ea", "27"),  # the preview is the same cycle as the release: only the release can be reported
        ("27", None, "27"),  # no preview
    ],
)
def test_ssi_watch_reports_no_preview_when_it_is_covered(release: str, preview: str | None, tested: str) -> None:
    limits = _limits(java=_language(None, release, preview, above_max="instrumented"))
    runtimes = {"java": [_runtime("JAVA_TESTED", tested)]}

    report = detect(limits, runtimes, TODAY)

    assert not [gap for gap in report.gaps if gap.preview]


@scenarios.test_the_test
def test_ssi_watch_flips_an_abort_runtime_when_the_tracer_has_no_limit() -> None:
    limits = _limits(java=_language(None, "27", None, above_max="instrumented"))
    runtimes = {"java": [_runtime("JAVA27", "27.0.1", "abort")]}

    report = detect(limits, runtimes, TODAY)

    assert _ids(report) == ["abort-to-instrumented/java/27"]
    assert "supports any version" in report.gaps[0].summary


@scenarios.test_the_test
def test_ssi_watch_warns_about_an_instrumented_runtime_above_the_limit() -> None:
    limits = _limits(python=_language("3.15", "3.15.2", None))
    runtimes = {"python": [_runtime("PY315", "3.15.2"), _runtime("PY316", "3.16.0")]}

    report = detect(limits, runtimes, TODAY)

    assert any("3.16 is tested as instrumented" in warning for warning in report.warnings)


@scenarios.test_the_test
def test_ssi_watch_warns_about_languages_missing_on_one_side() -> None:
    limits = _limits(python=_language("3.15", "3.15.2", None))
    runtimes = {"ruby": [_runtime("RB40", "4.0.5")]}

    report = detect(limits, runtimes, TODAY)

    assert any("python: it has limits, but no runtimes" in warning for warning in report.warnings)
    assert any("ruby: it has runtimes in docker_ssi_runtimes.json, but no limits" in w for w in report.warnings)


@scenarios.test_the_test
def test_ssi_watch_flags_old_limits_as_stale() -> None:
    limits = _limits(python=_language("3.15", "3.15.2", None))
    runtimes = {"python": [_runtime("PY315", "3.15.2")]}

    assert not detect(limits, runtimes, date(2026, 12, 17)).stale
    stale_report = detect(limits, runtimes, date(2026, 12, 18))
    assert stale_report.stale
    assert "15 days old" in stale_report.warnings[0]


@scenarios.test_the_test
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schema_version": 2}, "schema_version must be 1"),
        ({"checked_at": "yesterday"}, "checked_at must be an ISO date"),
        ({"languages": {}}, "languages must be a non-empty object"),
        ({"languages": {"python": {"max_supported": "3.15"}}}, "the keys must be exactly"),
        ({"languages": {"python": _language("3.15", above_max="sometimes")}}, "above_max must be one of"),
        ({"languages": {"python": _language(None, above_max="abort")}}, "max_supported cannot be null"),
        ({"languages": {"python": _language("latest")}}, "Cannot read the version"),
        ({"languages": {"cobol": _language("1.0")}}, "Unknown language"),
    ],
)
def test_ssi_watch_rejects_invalid_limits(change: dict[str, Any], message: str) -> None:
    data = {**_limits(python=_language("3.15")), **change}

    with pytest.raises((ValueError, TypeError), match=message):
        validate_limits(data)


@scenarios.test_the_test
def test_ssi_watch_limits_cover_every_docker_ssi_language() -> None:
    """The real limits file is valid, and a new language in Docker SSI forces a decision about its limits"""
    limits = load_limits(DEFAULT_LIMITS)
    runtimes = load_runtimes(DEFAULT_RUNTIMES)

    assert set(runtimes) == set(limits["languages"])

    report = detect(limits, runtimes, date.fromisoformat(limits["checked_at"]))
    assert report.warnings == []


@scenarios.test_the_test
def test_ssi_watch_command_line(tmp_path: Path) -> None:
    limits = tmp_path / "limits.json"
    runtimes = tmp_path / "runtimes.json"
    output = tmp_path / "gaps.json"
    report_file = tmp_path / "report.md"

    limits.write_text(json.dumps(_limits(dotnet=_language("11", "11.0.0"))))
    runtimes.write_text(json.dumps({"docker_ssi_runtimes": {"dotnet": [_runtime("DOTNET10", "10.0.403")]}}))

    arguments = [
        f"--limits={limits}",
        f"--runtimes={runtimes}",
        f"--output={output}",
        f"--report={report_file}",
        "--today=2026-12-03",
    ]
    assert main(arguments) == 0

    gaps = json.loads(output.read_text())
    assert [gap["id"] for gap in gaps["gaps"]] == ["runtime-coverage/dotnet/11"]
    assert gaps["stale"] is False
    assert "`runtime-coverage/dotnet/11`" in report_file.read_text()


@scenarios.test_the_test
def test_ssi_watch_command_line_rejects_invalid_input(tmp_path: Path) -> None:
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps({"schema_version": 3}))

    assert main([f"--limits={limits}", "--today=2026-12-03"]) == 2


@scenarios.test_the_test
def test_ssi_watch_report_without_gaps() -> None:
    report = Report(checked_at="2026-12-03", stale=False, gaps=[], notices=[], warnings=[])

    assert "No gaps." in render_report(report)

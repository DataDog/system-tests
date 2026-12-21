"""Shared plumbing of the Ephyra properties.

A property is a test_<name>.py file with one test, which calls run_property(name, test_library, check). By default
the test evaluates the cases checked in for the property in <name>_cases.json, next to the test (seed cases and
shrunk counterexamples, each with an optional "note"), and fails on the first case that breaks the property. Two
variables change the cases:
- EPHYRA_PARAMETRIC_CASES='[case, ...]': evaluate these cases instead.
- EPHYRA_PARAMETRIC_PIPE=<dir>: serve utils/formal_verification/ephyra, which generates and shrinks cases: one JSON
  case per line read from <dir>/cases, one JSON verdict per line written to <dir>/verdicts until EOF. A verdict is
  {"ok": true}, {"discard": reason}, {"ok": false, "kind", "message"} (kind is a short constant naming the failure)
  or {"error"}.
EPHYRA_PARAMETRIC_LIBRARY_ENV='{...}' adds variables to the library environment (see library_env).
"""

from collections.abc import Callable
import json
import os
from pathlib import Path
from typing import Any

from tests.parametric.conftest import APMLibrary

CASES_VAR = "EPHYRA_PARAMETRIC_CASES"
PIPE_VAR = "EPHYRA_PARAMETRIC_PIPE"
HERE = Path(__file__).parent


class Discard(Exception):  # noqa: N818
    """The case does not apply."""


class Failure(Exception):  # noqa: N818
    """The property failed: `kind` names the failure (shrink signature), the message describes it."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def load_json(stem: str) -> Any:  # noqa: ANN401
    """The content of <stem>.json, next to the tests."""
    return json.loads((HERE / f"{stem}.json").read_text(encoding="utf-8"))


def library_env(extra: dict[str, str]) -> dict[str, str]:
    """The library environment of a property: `extra` updated with EPHYRA_PARAMETRIC_LIBRARY_ENV."""
    return extra | json.loads(os.environ.get("EPHYRA_PARAMETRIC_LIBRARY_ENV", "{}"))


def verdict(check: Callable[[dict], None], case: dict) -> dict:
    try:
        check(case)
    except Discard as e:
        return {"discard": str(e)}
    except Failure as e:
        return {"ok": False, "kind": e.kind, "message": str(e)}
    return {"ok": True}


def run_property(name: str, test_library: APMLibrary, check: Callable[[dict], None]) -> None:
    """Evaluate the cases of property `name`: EPHYRA_PARAMETRIC_PIPE or EPHYRA_PARAMETRIC_CASES if set, else the
    checked-in ones. Both variables apply to every selected test: select the single test of the property.
    """
    with test_library:
        if PIPE_VAR not in os.environ:
            cases = json.loads(os.environ[CASES_VAR]) if CASES_VAR in os.environ else load_json(f"{name}_cases")
            for case in cases:
                result = verdict(check, case)
                assert "discard" not in result, f"case {case} discarded: {result['discard']}"
                assert result["ok"], f"{result['kind']}: {result['message']} (case {case})"
            return

        pipe = os.environ[PIPE_VAR]
        with (
            open(f"{pipe}/cases", encoding="utf-8") as lines,
            open(f"{pipe}/verdicts", "w", encoding="utf-8") as out,
        ):
            for line in lines:
                try:
                    result = verdict(check, json.loads(line))
                except Exception as e:
                    out.write(json.dumps({"error": repr(e)}) + "\n")
                    out.flush()
                    raise
                out.write(json.dumps(result) + "\n")
                out.flush()


def tracestate_members(header: str) -> list[tuple[str, str]]:
    """The (key, value) members of a tracestate header, in order."""
    members = []
    for member in header.split(","):
        key, _, value = member.strip(" \t").partition("=")
        members.append((key, value))
    return members

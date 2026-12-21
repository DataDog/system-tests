"""Ephyra property dm: `_dd.p.dm` survives Datadog extract -> inject.

case {"trace_id", "parent_id", "priority", "dm", "tags": [[key, value], ...], "origin"} (nullable fields may be null)
"""

from functools import partial

from tests.parametric.conftest import APMLibrary
from tests.parametric.ephyra.utils import Discard, Failure, library_env, run_property
from utils import features, pytest, scenarios
from utils.docker_fixtures.spec.trace import SAMPLING_DECISION_MAKER_KEY


def check_dm(test_library: APMLibrary, case: dict) -> None:
    # without an inbound priority the sampler runs and sets its own decision maker
    if case["priority"] is None or case["dm"] is None:
        raise Discard("needs a priority and a dm")
    headers = [("x-datadog-trace-id", str(case["trace_id"])), ("x-datadog-parent-id", str(case["parent_id"]))]
    headers.append(("x-datadog-sampling-priority", str(case["priority"])))
    if case["origin"] is not None:
        headers.append(("x-datadog-origin", case["origin"]))
    tags = [f"{SAMPLING_DECISION_MAKER_KEY}=-{case['dm']}"] + [f"_dd.p.{key}={value}" for key, value in case["tags"]]
    headers.append(("x-datadog-tags", ",".join(tags)))

    outbound = test_library.dd_make_child_span_and_get_headers(headers)

    expected = f"{SAMPLING_DECISION_MAKER_KEY}=-{case['dm']}"
    if expected not in outbound.get("x-datadog-tags", "").split(","):
        raise Failure(
            "_dd.p.dm not propagated",
            f"{expected} missing from outbound x-datadog-tags={outbound.get('x-datadog-tags')!r} (inbound {headers})",
        )


@features.not_reported
@scenarios.parametric
class Test_Ephyra_Dm:
    @features.datadog_headers_propagation
    @pytest.mark.parametrize("library_env", [library_env({})])
    def test_dm(self, test_library: APMLibrary) -> None:
        run_property("dm", test_library, partial(check_dm, test_library))

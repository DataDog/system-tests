"""It's easy to forget to attach a test inside this folder to the right scenario"""

from utils import pytest, scenarios
from utils._context._scenarios import get_all_scenarios
from utils._context._scenarios.test_the_test import _TestTheTestScenario


@scenarios.test_the_test
def test_the_test_coherence(session: pytest.Session, deselected_items: list[pytest.Item]) -> None:
    """Directory filtering is safe only if every declared scenario is a test-the-test scenario."""
    allowed = {scenario.name for scenario in get_all_scenarios() if isinstance(scenario, _TestTheTestScenario)}
    offenders: list[str] = []
    for item in session.items + deselected_items:
        if not item.nodeid.startswith("tests/test_the_test/"):
            continue
        own_markers = [marker for marker in item.own_markers if marker.name == "scenario"]
        scenario_markers = own_markers if own_markers else list(item.iter_markers("scenario"))
        declared = [marker.args[0] for marker in scenario_markers] if scenario_markers else ["DEFAULT"]
        if not all(name in allowed for name in declared):
            offenders.append(f"{item.nodeid} -> {declared}")

    assert not offenders, (
        "All tests under tests/test_the_test/ must belong exclusively to test-the-test scenarios "
        f"(allowed={sorted(allowed)}): {offenders}"
    )

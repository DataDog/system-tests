from utils import pytest, scenarios
from utils._context._scenarios._core import Scenario
from utils.scripts.ci_orchestrators import generate_end_to_end_workflow


class _DummyScenario(Scenario):
    def __init__(
        self,
        name: str,
        *,
        ci_commands_before_run: tuple[str, ...] = (),
        ci_timeout_minutes: int = 20,
    ) -> None:
        super().__init__(name, ci_workflow="endtoend")
        self.ci_commands_before_run = ci_commands_before_run
        self.ci_timeout_minutes = ci_timeout_minutes


@scenarios.test_the_test
def test_render_step_includes_timeout_minutes() -> None:
    scenario = _DummyScenario("SAMPLE", ci_timeout_minutes=20)
    rendered = "".join(generate_end_to_end_workflow.render_step(scenario, "    "))
    assert rendered == (
        "    - name: Run SAMPLE scenario\n"
        "      if: steps.build.outcome == 'success' && !cancelled() && contains(inputs.scenarios, '\"SAMPLE\"')\n"
        "      timeout-minutes: 20\n"
        "      run: ./run.sh SAMPLE\n"
    )


@scenarios.test_the_test
def test_render_step_includes_timeout_minutes_with_before_commands() -> None:
    scenario = _DummyScenario(
        "SAMPLE_MULTI",
        ci_commands_before_run=("echo setup",),
        ci_timeout_minutes=35,
    )
    rendered = "".join(generate_end_to_end_workflow.render_step(scenario, "    "))
    assert rendered == (
        "    - name: Run SAMPLE_MULTI scenario\n"
        "      if: steps.build.outcome == 'success' && !cancelled() && contains(inputs.scenarios, '\"SAMPLE_MULTI\"')\n"
        "      timeout-minutes: 35\n"
        "      run: |\n"
        "        echo setup\n"
        "        ./run.sh SAMPLE_MULTI\n"
    )


@scenarios.test_the_test
def test_render_step_rejects_non_positive_timeout() -> None:
    scenario = _DummyScenario("INVALID_TIMEOUT", ci_timeout_minutes=0)
    with pytest.raises(ValueError, match="ci_timeout_minutes must be positive"):
        generate_end_to_end_workflow.render_step(scenario, "    ")


@scenarios.test_the_test
def test_end_to_end_scenarios_have_bounded_ci_timeouts() -> None:
    end_to_end_scenarios = generate_end_to_end_workflow.get_scenarios()
    assert end_to_end_scenarios
    for scenario in end_to_end_scenarios:
        assert 0 < scenario.ci_timeout_minutes < 45, (
            f"{scenario.name} ci_timeout_minutes={scenario.ci_timeout_minutes} must be between 1 and 44"
        )

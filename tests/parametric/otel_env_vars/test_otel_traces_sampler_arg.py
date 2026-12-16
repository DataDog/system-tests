import uuid

from utils import pytest

from tests.parametric.conftest import APMLibrary, nodejs_telemetry_value
from tests.parametric.otel_env_vars.utils import (
    assert_probability_recorded,
    otlp_traces_environment,
    wait_for_otlp_span,
)
from utils import features, scenarios
from utils.docker_fixtures import TestAgentAPI


def _trace_sample_rate(test_agent: TestAgentAPI, test_library: APMLibrary) -> float:
    with test_library as library:
        if library.lang == "nodejs":
            value = nodejs_telemetry_value(test_agent, "dd_trace_sample_rate")
        else:
            value = library.config()["dd_trace_sample_rate"]

    assert isinstance(value, (float, int, str))
    return float(value)


# Arguments that keep every trace or none
BOUNDARY_RATIO_ARGUMENTS = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "0",
        },
        0.0,
        id="lower-boundary",
    ),
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "1",
        },
        1.0,
        id="upper-boundary",
    ),
]

# Arguments that keep a share of the traces
FRACTIONAL_RATIO_ARGUMENTS = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "0.1",
        },
        0.1,
        id="0.1",
    ),
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "0.25",
        },
        0.25,
        id="representative",
    ),
]

BELOW_RANGE_ARGUMENT = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "-0.1",
        },
        id="below-range",
    ),
]

ABOVE_RANGE_ARGUMENT = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "1.1",
        },
        id="above-range",
    ),
]

NONNUMERIC_ARGUMENT = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "not-a-number",
        },
        id="not-a-number",
    ),
]

UNSET_VALUE = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": None,
        },
        id="unset",
    )
]

EMPTY_VALUE = [
    pytest.param(
        {
            "DD_TRACE_SAMPLE_RATE": None,
            "DD_TRACE_SAMPLING_RULES": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "",
        },
        id="empty",
    )
]


@scenarios.parametric
@features.otel_traces_sampler_arg
class Test_OTEL_TRACES_SAMPLER_ARG:
    @pytest.mark.parametrize(("library_env", "expected"), BOUNDARY_RATIO_ARGUMENTS)
    def test_stable_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: float,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == expected

    @pytest.mark.parametrize(("library_env", "expected"), FRACTIONAL_RATIO_ARGUMENTS)
    def test_fractional_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: float,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == expected

    @pytest.mark.parametrize("library_env", BELOW_RANGE_ARGUMENT)
    def test_below_range_is_ignored(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == 1.0

    @pytest.mark.parametrize("library_env", ABOVE_RANGE_ARGUMENT)
    def test_above_range_is_ignored(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == 1.0

    @pytest.mark.parametrize("library_env", NONNUMERIC_ARGUMENT)
    def test_nonnumeric_is_ignored(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == 1.0

    @pytest.mark.parametrize("library_env", UNSET_VALUE)
    def test_default_matches_specification(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == 1.0

    @pytest.mark.parametrize("library_env", EMPTY_VALUE)
    def test_empty_is_treated_as_unset(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        assert _trace_sample_rate(test_agent, test_library) == 1.0


SAMPLED_FLAG = 0x01
ROOT_SPAN_NAME = "otel-traces-sampler-arg-root"
CHILD_SPAN_NAME = "otel-traces-sampler-arg-child"


def _assert_sampling_decision(test_agent: TestAgentAPI, test_library: APMLibrary, *, sampled: bool) -> None:
    """Check the decision for a root span and its local child, both created with the OpenTelemetry API.

    The built-in samplers only drop, or record and sample, so a span carries the sampled trace flag exactly when it is
    exported. is_recording() is not checked: Datadog libraries record every span, sampled or not.
    """
    # A pooled test agent clears its OTLP requests on a best-effort basis: unique names skip earlier tests' spans.
    suffix = uuid.uuid4().hex
    names = {"root": f"{ROOT_SPAN_NAME}.{suffix}", "child": f"{CHILD_SPAN_NAME}.{suffix}"}
    with test_library as library:
        with (
            library.otel_start_span(names["root"]) as root,
            library.otel_start_span(names["child"], parent_id=root.span_id) as child,
        ):
            pass
        # Some Datadog libraries only decide when the local root ends: read the flags after it ended.
        contexts = {"root": root.span_context(), "child": child.span_context()}
        library.otel_flush(5)

    assert contexts["child"]["trace_id"] == contexts["root"]["trace_id"], "Not a local child"
    root_export = wait_for_otlp_span(test_agent, names["root"])
    # Both spans were flushed together, so a missing root already waited for the child.
    child_export = wait_for_otlp_span(test_agent, names["child"], timeout=5 if root_export is not None else 0)
    exports = {"root": root_export, "child": child_export}

    observed = {
        role: {
            "sampled": bool(int(context["trace_flags"], 16) & SAMPLED_FLAG),
            "exported": exports[role] is not None,
        }
        for role, context in contexts.items()
    }
    assert observed == {role: {"sampled": sampled, "exported": sampled} for role in contexts}


@scenarios.parametric
@features.otel_traces_sampler_arg
class Test_OTEL_TRACES_SAMPLER_ARG_Otel_API:
    """OTEL_TRACES_SAMPLER_ARG applied to spans created with the OpenTelemetry API.

    Test_OTEL_TRACES_SAMPLER_ARG reads the resulting Datadog sample rate. This class checks the sampling decision
    itself: the sampled trace flag of a root span and of its local child, and their OTLP export.
    """

    @pytest.fixture
    def library_env(
        self, request: pytest.FixtureRequest, test_agent: TestAgentAPI, test_agent_otlp_http_port: int
    ) -> dict[str, str | None]:
        # The tests parametrize this fixture indirectly with the environments of Test_OTEL_TRACES_SAMPLER_ARG.
        # Each test gets a new environment, so the OTLP export does not leak into those shared parameters.
        return {**request.param, **otlp_traces_environment(test_agent, test_agent_otlp_http_port)}

    @pytest.mark.parametrize(("library_env", "expected"), BOUNDARY_RATIO_ARGUMENTS, indirect=["library_env"])
    def test_stable_values(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: float) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=expected == 1.0)

    # An ignored argument behaves as if it was unset: the ratio defaults to 1.0, which samples every trace.
    @pytest.mark.parametrize("library_env", BELOW_RANGE_ARGUMENT, indirect=True)
    def test_below_range_is_ignored(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        # Clamping the argument to 0 would drop the trace.
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", ABOVE_RANGE_ARGUMENT, indirect=True)
    def test_above_range_is_ignored(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", NONNUMERIC_ARGUMENT, indirect=True)
    def test_nonnumeric_is_ignored(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", UNSET_VALUE, indirect=True)
    def test_default_matches_specification(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", EMPTY_VALUE, indirect=True)
    def test_empty_is_treated_as_unset(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize(("library_env", "expected"), FRACTIONAL_RATIO_ARGUMENTS, indirect=["library_env"])
    def test_ratio_recorded_in_tracestate(self, test_library: APMLibrary, *, expected: float) -> None:
        """The ratio is recorded as ot.th (OTEP 235), so the exact ratio is checked, not only 0 and 1.

        The specification requires ProbabilitySampler to record th. It deprecates TraceIdRatioBased, which this value
        selects, and lets SDKs silently replace it with ProbabilitySampler: until they do, they don't record th.
        """
        with test_library as library:
            assert_probability_recorded(library, "otel-traces-sampler-arg-ratio", expected)

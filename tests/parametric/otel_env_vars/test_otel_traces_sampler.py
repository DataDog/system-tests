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


SAMPLER_ENV = {
    "DD_TRACE_OTEL_ENABLED": "true",
    "DD_TRACE_SAMPLE_RATE": None,
    "DD_TRACE_SAMPLING_RULES": None,
}

JAEGER_REMOTE_ARGUMENT = "endpoint=http://localhost:14250,pollingIntervalMs=5000,initialSamplingRate=0.25"

# Samplers that keep every trace or none
RATE_VALUES = [
    pytest.param(
        {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "always_on"},
        1.0,
        id="always_on",
    ),
    pytest.param(
        {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "always_off"},
        0.0,
        id="always_off",
    ),
    pytest.param(
        {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "parentbased_always_on"},
        1.0,
        id="parentbased_always_on",
    ),
    pytest.param(
        {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "parentbased_always_off"},
        0.0,
        id="parentbased_always_off",
    ),
]

# Ratio samplers, which keep a share of the traces
RATIO_VALUES = [
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "0.25",
        },
        0.25,
        id="traceidratio",
    ),
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "0.25",
        },
        0.25,
        id="parentbased_traceidratio",
    ),
]

JAEGER_REMOTE_VALUES = [
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "jaeger_remote",
            "OTEL_TRACES_SAMPLER_ARG": JAEGER_REMOTE_ARGUMENT,
        },
        0.25,
        id="jaeger_remote",
    ),
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "parentbased_jaeger_remote",
            "OTEL_TRACES_SAMPLER_ARG": JAEGER_REMOTE_ARGUMENT,
        },
        0.25,
        id="parentbased_jaeger_remote",
    ),
]

UNSET_VALUE = [
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": None,
            "OTEL_TRACES_SAMPLER_ARG": None,
        },
        id="unset",
    )
]

EMPTY_VALUE = [
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "",
            "OTEL_TRACES_SAMPLER_ARG": None,
        },
        id="empty",
    )
]

INVALID_VALUE = [
    pytest.param(
        {
            **SAMPLER_ENV,
            "OTEL_TRACES_SAMPLER": "invalid",
            "OTEL_TRACES_SAMPLER_ARG": None,
        },
        id="invalid",
    )
]

THIRD_PARTY_VALUES = [
    pytest.param(
        {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "xray"},
        id="xray",
    )
]

XRAY_DECISION_COUNT = 32


def _sample_rate(test_agent: TestAgentAPI, library: APMLibrary) -> float:
    if library.lang == "nodejs":
        value = nodejs_telemetry_value(test_agent, "dd_trace_sample_rate")
    else:
        value = library.config()["dd_trace_sample_rate"]

    assert isinstance(value, (float, str, bool, int))
    return float(value)


@scenarios.parametric
@features.otel_traces_sampler
class Test_OTEL_TRACES_SAMPLER:
    @pytest.mark.parametrize(("library_env", "expected"), RATE_VALUES)
    def test_rate_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: float,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == expected

    @pytest.mark.parametrize(("library_env", "expected"), RATIO_VALUES)
    def test_ratio_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: float,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == expected

    @pytest.mark.parametrize(("library_env", "expected"), JAEGER_REMOTE_VALUES)
    def test_jaeger_remote_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: float,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == expected

    @pytest.mark.parametrize(
        "library_env",
        [pytest.param({**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "always_on"}, id="always_on")],
    )
    def test_dd_trace_sample_ignore_parent_true(self, test_library: APMLibrary) -> None:
        with test_library as library:
            config = library.config()
        assert config["dd_trace_sample_ignore_parent"] == "true"

    @pytest.mark.parametrize(
        "library_env",
        [
            pytest.param(
                {**SAMPLER_ENV, "OTEL_TRACES_SAMPLER": "parentbased_always_off"},
                id="parentbased_always_off",
            )
        ],
    )
    def test_dd_trace_sample_ignore_parent_false(self, test_library: APMLibrary) -> None:
        with test_library as library:
            config = library.config()
        assert config["dd_trace_sample_ignore_parent"] == "false"

    @pytest.mark.parametrize("library_env", UNSET_VALUE)
    def test_default_matches_specification(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == 1.0

    @pytest.mark.parametrize("library_env", EMPTY_VALUE)
    def test_empty_is_treated_as_unset(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == 1.0

    @pytest.mark.parametrize("library_env", INVALID_VALUE)
    def test_invalid_value_is_ignored(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            assert _sample_rate(test_agent, library) == 1.0

    @pytest.mark.parametrize("library_env", THIRD_PARTY_VALUES)
    def test_third_party_values(self, test_library: APMLibrary) -> None:
        decisions = []
        with test_library as library:
            for index in range(XRAY_DECISION_COUNT):
                with library.otel_start_span(f"xray-{index}") as span:
                    decisions.append(span.is_recording())

        assert any(decisions)
        assert not all(decisions)


SAMPLED_FLAG = 0x01
ROOT_SPAN_NAME = "otel-traces-sampler-root"
CHILD_SPAN_NAME = "otel-traces-sampler-child"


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
@features.otel_traces_sampler
class Test_OTEL_TRACES_SAMPLER_Otel_API:
    """OTEL_TRACES_SAMPLER applied to spans created with the OpenTelemetry API.

    Test_OTEL_TRACES_SAMPLER reads the resulting Datadog sample rate. This class checks the sampling decision itself:
    the sampled trace flag of a root span and of its local child, and their OTLP export.
    """

    @pytest.fixture
    def library_env(
        self, request: pytest.FixtureRequest, test_agent: TestAgentAPI, test_agent_otlp_http_port: int
    ) -> dict[str, str | None]:
        # The tests parametrize this fixture indirectly with the environments of Test_OTEL_TRACES_SAMPLER.
        # Each test gets a new environment, so the OTLP export does not leak into those shared parameters.
        return {**request.param, **otlp_traces_environment(test_agent, test_agent_otlp_http_port)}

    @pytest.mark.parametrize(("library_env", "expected"), RATE_VALUES, indirect=["library_env"])
    def test_rate_values(self, test_agent: TestAgentAPI, test_library: APMLibrary, *, expected: float) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=expected == 1.0)

    @pytest.mark.parametrize("library_env", UNSET_VALUE, indirect=True)
    def test_default_matches_specification(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        # The default sampler, parentbased_always_on, samples a root span and its local child.
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", EMPTY_VALUE, indirect=True)
    def test_empty_is_treated_as_unset(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize("library_env", INVALID_VALUE, indirect=True)
    def test_invalid_value_is_ignored(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        _assert_sampling_decision(test_agent, test_library, sampled=True)

    @pytest.mark.parametrize(("library_env", "expected"), RATIO_VALUES, indirect=["library_env"])
    def test_ratio_recorded_in_tracestate(self, test_library: APMLibrary, *, expected: float) -> None:
        """The ratio is recorded as ot.th (OTEP 235), so the exact ratio is checked, not only 0 and 1.

        The specification requires ProbabilitySampler to record th. It deprecates TraceIdRatioBased, which this value
        selects, and lets SDKs silently replace it with ProbabilitySampler: until they do, they don't record th.
        """
        with test_library as library:
            assert_probability_recorded(library, "otel-traces-sampler-ratio", expected)

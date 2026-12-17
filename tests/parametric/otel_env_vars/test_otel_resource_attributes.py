from typing import Any
import uuid

from utils import pytest

from ddapm_test_agent.trace import Span
from tests.parametric.conftest import APMLibrary, assert_nodejs_telemetry_config
from tests.parametric.otel_env_vars.conftest import APMLibraryFactory
from tests.parametric.otel_env_vars.utils import otlp_exported_spans, otlp_traces_environment, wait_for_otlp_span
from utils import features, scenario_crash, scenarios
from utils.docker_fixtures import TestAgentAPI
from utils.docker_fixtures.spec.trace import find_only_span


type ResourceAttributes = str | list[str] | dict[str, str]

SPAN_NAME = "otel_resource_attributes"


def _finished_span(test_agent: TestAgentAPI, library: APMLibrary) -> Span:
    with library.dd_start_span(name=SPAN_NAME):
        pass
    assert library.dd_flush()
    return find_only_span(test_agent.wait_for_num_traces(1))


def _resource_attributes(test_agent: TestAgentAPI, library: APMLibrary) -> ResourceAttributes:
    if library.lang in ("nodejs", "rust"):
        span = _finished_span(test_agent, library)
        attributes = span["meta"]
        assert isinstance(attributes, dict)
        return attributes

    attributes = library.config()["dd_tags"]
    assert isinstance(attributes, (str, list))
    return attributes


def _assert_resource_attributes(attributes: ResourceAttributes, expected: dict[str, str]) -> None:
    for key, value in expected.items():
        if isinstance(attributes, dict):
            assert attributes.get(key) == value
        else:
            assert f"{key}:{value}" in attributes


def _assert_resource_attribute_absent(attributes: ResourceAttributes, key: str) -> None:
    if isinstance(attributes, dict):
        assert key not in attributes
    elif isinstance(attributes, list):
        assert not any(attribute.startswith(f"{key}:") for attribute in attributes)
    else:
        assert f"{key}:" not in attributes


def _otlp_resource_attributes(test_agent: TestAgentAPI, library: APMLibrary) -> dict[str, Any]:
    """The attributes of the OTLP resource of a span created with the OpenTelemetry API"""
    # A pooled test agent clears its OTLP requests on a best-effort basis: a unique name skips earlier tests' spans.
    name = f"{SPAN_NAME}.{uuid.uuid4().hex}"
    with library.otel_start_span(name):
        pass
    assert library.otel_flush(5)
    exported = wait_for_otlp_span(test_agent, name)
    assert exported is not None, f"No OTLP span named {name}, got {otlp_exported_spans(test_agent)}"
    resource, _ = exported
    return resource


def _assert_otlp_resource_attributes_applied(
    test_agent: TestAgentAPI, test_library_factory: APMLibraryFactory, library_env: dict[str, str | None]
) -> None:
    # Control run: a valid value reaches the OTLP resource, so an absent attribute in the tested run can't come
    # from a library that ignores OTEL_RESOURCE_ATTRIBUTES.
    with test_library_factory({**library_env, "OTEL_RESOURCE_ATTRIBUTES": "resource.test=control"}) as library:
        attributes = _otlp_resource_attributes(test_agent, library)
    _assert_resource_attributes(attributes, {"resource.test": "control"})


STABLE_VALUES = [
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": "resource.test=single",
        },
        {"resource.test": "single"},
        id="single-pair",
    ),
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": "resource.test=first,resource.extra=second",
        },
        {"resource.test": "first", "resource.extra": "second"},
        id="multiple-pairs",
    ),
]

UNSET_AND_EMPTY_VALUES = [
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": None,
        },
        id="unset",
    ),
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": "",
        },
        id="empty",
    ),
]

PERCENT_ENCODED_SEPARATORS = [
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": "resource.test=comma%2Cequals%3Dvalue",
        },
        id="percent-encoded-separators",
    )
]

MALFORMED_PAIR = [
    pytest.param(
        {
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "OTEL_RESOURCE_ATTRIBUTES": "resource.test=discarded,invalid",
        },
        id="malformed-pair",
    )
]

RESERVED_ATTRIBUTES = [
    pytest.param(
        {
            "DD_ENV": None,
            "DD_SERVICE": None,
            "DD_TAGS": None,
            "DD_TRACE_OTEL_ENABLED": "true",
            "DD_VERSION": None,
            "OTEL_RESOURCE_ATTRIBUTES": (
                "deployment.environment.name=test1,service.name=test2,service.version=5,foo=bar1,baz=qux1"
            ),
            "OTEL_SERVICE_NAME": None,
        },
        id="reserved-attributes",
    )
]


@scenarios.parametric
@features.otel_resource_attributes
class Test_OTEL_RESOURCE_ATTRIBUTES:
    @pytest.mark.parametrize(("library_env", "expected"), STABLE_VALUES)
    def test_stable_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: dict[str, str],
    ) -> None:
        with test_library as library:
            attributes = _resource_attributes(test_agent, library)

        _assert_resource_attributes(attributes, expected)

    @pytest.mark.parametrize("library_env", PERCENT_ENCODED_SEPARATORS)
    def test_percent_encoded_separators(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            attributes = _resource_attributes(test_agent, library)

        _assert_resource_attributes(
            attributes,
            {"resource.test": "comma,equals=value"},
        )

    @pytest.mark.parametrize("library_env", UNSET_AND_EMPTY_VALUES)
    def test_default_matches_specification(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            attributes = _resource_attributes(test_agent, library)

        _assert_resource_attribute_absent(attributes, "resource.test")

    @pytest.mark.parametrize("library_env", MALFORMED_PAIR)
    @scenario_crash
    def test_invalid_value_is_discarded(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            attributes = _resource_attributes(test_agent, library)

        _assert_resource_attribute_absent(attributes, "resource.test")

    @pytest.mark.parametrize("library_env", RESERVED_ATTRIBUTES)
    def test_reserved_attributes_are_mapped(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            if library.lang in ("nodejs", "rust"):
                if library.lang == "nodejs":
                    assert_nodejs_telemetry_config(
                        test_agent,
                        {"dd_service": "test2", "dd_env": "test1", "dd_version": "5"},
                    )
                span = _finished_span(test_agent, library)
                assert span["service"] == "test2"
                _assert_resource_attributes(
                    span["meta"],
                    {"env": "test1", "version": "5", "foo": "bar1", "baz": "qux1"},
                )
                return

            config = library.config()

        assert config["dd_service"] == "test2"
        assert config["dd_env"] == "test1"
        assert config["dd_version"] == "5"
        tags = config["dd_tags"]
        assert isinstance(tags, (str, list))
        _assert_resource_attributes(tags, {"foo": "bar1", "baz": "qux1"})


@scenarios.parametric
@features.otel_resource_attributes
class Test_OTEL_RESOURCE_ATTRIBUTES_Otel_API:
    """OTEL_RESOURCE_ATTRIBUTES on the OTLP resource of the spans created with the OpenTelemetry API.

    Test_OTEL_RESOURCE_ATTRIBUTES covers the same values through the Datadog configuration and spans.
    """

    @pytest.fixture
    def library_env(
        self, request: pytest.FixtureRequest, test_agent: TestAgentAPI, test_agent_otlp_http_port: int
    ) -> dict[str, str | None]:
        # The tests parametrize this fixture indirectly with the environments of Test_OTEL_RESOURCE_ATTRIBUTES.
        # Each test gets a new environment, so the OTLP export does not leak into those shared parameters.
        return {**request.param, **otlp_traces_environment(test_agent, test_agent_otlp_http_port)}

    @pytest.mark.parametrize(("library_env", "expected"), STABLE_VALUES, indirect=["library_env"])
    def test_stable_values(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
        *,
        expected: dict[str, str],
    ) -> None:
        with test_library as library:
            attributes = _otlp_resource_attributes(test_agent, library)

        _assert_resource_attributes(attributes, expected)

    @pytest.mark.parametrize("library_env", PERCENT_ENCODED_SEPARATORS, indirect=True)
    def test_percent_encoded_separators(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        with test_library as library:
            attributes = _otlp_resource_attributes(test_agent, library)

        _assert_resource_attributes(attributes, {"resource.test": "comma,equals=value"})

    @pytest.mark.parametrize("library_env", UNSET_AND_EMPTY_VALUES, indirect=True)
    def test_default_matches_specification(
        self,
        test_agent: TestAgentAPI,
        test_library_factory: APMLibraryFactory,
        library_env: dict[str, str | None],
    ) -> None:
        _assert_otlp_resource_attributes_applied(test_agent, test_library_factory, library_env)
        with test_library_factory(library_env) as library:
            attributes = _otlp_resource_attributes(test_agent, library)

        _assert_resource_attribute_absent(attributes, "resource.test")

    @pytest.mark.parametrize("library_env", MALFORMED_PAIR, indirect=True)
    @scenario_crash
    def test_invalid_value_is_discarded(
        self,
        test_agent: TestAgentAPI,
        test_library_factory: APMLibraryFactory,
        library_env: dict[str, str | None],
    ) -> None:
        # On a malformed pair, the specification discards the whole value, so the valid pair before it is absent too.
        _assert_otlp_resource_attributes_applied(test_agent, test_library_factory, library_env)
        with test_library_factory(library_env) as library:
            attributes = _otlp_resource_attributes(test_agent, library)

        _assert_resource_attribute_absent(attributes, "resource.test")

    @pytest.mark.parametrize("library_env", RESERVED_ATTRIBUTES, indirect=True)
    def test_reserved_attributes_are_mapped(
        self,
        test_agent: TestAgentAPI,
        test_library: APMLibrary,
    ) -> None:
        # The resource keeps the OpenTelemetry names of the reserved attributes, which Datadog maps to its
        # service, env and version.
        with test_library as library:
            attributes = _otlp_resource_attributes(test_agent, library)

        _assert_resource_attributes(
            attributes,
            {
                "service.name": "test2",
                "deployment.environment.name": "test1",
                "service.version": "5",
                "foo": "bar1",
                "baz": "qux1",
            },
        )

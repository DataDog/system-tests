# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Test API root.

Component handles are in `utils.components` (`from utils.components import weblog`). This root holds the
metadata API (decorators, features, scenarios), the runtime info shared by all components (`context`),
`ValidationError`, and the constants and helpers that several components use. `from utils import pytest`
gives the approved pytest facade.
"""

# metadata API
from utils._context._scenarios import scenarios, scenario_groups
from utils._decorators import (
    bug,
    irrelevant,
    missing_feature,
    rfc,
    flaky,
    incomplete_test_app,
    slow,
    scenario_crash,
    auxiliary_test,
)
from utils._features import features

# runtime info
from utils._context.core import context

# shared by several components
from utils._logger import logger
from utils.interfaces._core import ValidationError
from utils.dd_constants import (
    SAMPLING_PRIORITY_KEY,
    SINGLE_SPAN_SAMPLING_MAX_PER_SEC,
    SINGLE_SPAN_SAMPLING_MECHANISM,
    SINGLE_SPAN_SAMPLING_MECHANISM_VALUE,
    SINGLE_SPAN_SAMPLING_RATE,
    TRACE_SOURCE_PROPAGATION_KEY,
    Capabilities,
    RemoteConfigApplyState,
    SamplingMechanism,
    SamplingPriority,
    SpanKind,
    StatusCode,
    TraceSource,
)
from utils.dd_types import is_same_boolean
from utils.interfaces._library.miscs import validate_process_tags, validate_process_tags_svc
from utils._remote_config import (
    APM_TRACING_CAPABILITIES,
    APM_TRACING_ENV_VAR_NAMES,
    LEGACY_APM_TRACING_CAPABILITIES,
    resolve_sdk_configuration_contract,
    resolve_sdk_configuration_support,
    to_sdk_config_payload,
)

__all__ = [
    "APM_TRACING_CAPABILITIES",
    "APM_TRACING_ENV_VAR_NAMES",
    "LEGACY_APM_TRACING_CAPABILITIES",
    "SAMPLING_PRIORITY_KEY",
    "SINGLE_SPAN_SAMPLING_MAX_PER_SEC",
    "SINGLE_SPAN_SAMPLING_MECHANISM",
    "SINGLE_SPAN_SAMPLING_MECHANISM_VALUE",
    "SINGLE_SPAN_SAMPLING_RATE",
    "TRACE_SOURCE_PROPAGATION_KEY",
    "Capabilities",
    "RemoteConfigApplyState",
    "SamplingMechanism",
    "SamplingPriority",
    "SpanKind",
    "StatusCode",
    "TraceSource",
    "ValidationError",
    "auxiliary_test",
    "bug",
    "context",
    "features",
    "flaky",
    "incomplete_test_app",
    "irrelevant",
    "is_same_boolean",
    "logger",
    "missing_feature",
    "resolve_sdk_configuration_contract",
    "resolve_sdk_configuration_support",
    "rfc",
    "scenario_crash",
    "scenario_groups",
    "scenarios",
    "slow",
    "to_sdk_config_payload",
    "validate_process_tags",
    "validate_process_tags_svc",
]

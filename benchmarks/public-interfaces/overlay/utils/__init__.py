# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Test API root, kept minimal.

Component handles, and the helpers, constants and types that go with them, are in `utils.components`
(`from utils.components import weblog`). This root holds the metadata API (decorators, features, scenarios),
the runtime info shared by all components (`context`) and `ValidationError`. `from utils import pytest` gives the
approved pytest facade. `logger` is a case-by-case exception: tests and their helpers use it.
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

from utils.interfaces._core import ValidationError

# case-by-case exception to the minimal root: tests and their helpers use it
from utils._logger import logger

__all__ = [
    "ValidationError",
    "auxiliary_test",
    "bug",
    "context",
    "features",
    "flaky",
    "incomplete_test_app",
    "irrelevant",
    "logger",
    "missing_feature",
    "rfc",
    "scenario_crash",
    "scenario_groups",
    "scenarios",
    "slow",
]

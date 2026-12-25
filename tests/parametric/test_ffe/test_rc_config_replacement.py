"""Flags must survive Remote Config replacing the active FFE_FLAGS configuration path.

A client is assigned one complete configuration at a time, but the path of that
configuration can change. The old path then disappears in the same response that
delivers the new one, and only the new configuration may take effect.
"""

import time
from typing import Any

from tests.parametric.conftest import APMLibrary
from tests.parametric.test_ffe.utils import RC_PRODUCT, deliver
from utils import TestAgentAPI, features, pytest, scenarios

BASE = "ufc-base"
SEMVER = "ufc-base-v2-semver"
DEPENDENT = "ufc-base-v3-dependent-flags"
DEPENDENT_SEMVER = "ufc-base-v3-dependent-flags-semver"
DEFAULT = "caller-default"
SWAPS = 11  # Odd, so the final removal applies to the replacement and not to the first configuration.

ENV = {
    "DD_EXPERIMENTAL_FLAGGING_PROVIDER_ENABLED": "true",
    "DD_FEATURE_FLAGS_CONFIGURATION_SOURCE": "remote_config",
    "DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS": "0.2",
}


def _flag(key: str, value: str) -> dict[str, Any]:
    return {
        "key": key,
        "enabled": True,
        "variationType": "STRING",
        "variations": {"on": {"key": "on", "value": value}},
        "allocations": [
            {
                "key": "default",
                "rules": [],
                "splits": [{"variationKey": "on", "shards": []}],
                "doLog": False,
            }
        ],
    }


def _shared_value(config_id: str, version: int) -> str:
    return f"{config_id}@{version}"


def _config(config_id: str, version: int) -> dict[str, Any]:
    # The value of the shared flag names the configuration and its version, so an evaluation proves which one is
    # in use, and that a path used before does not bring back its old content.
    # The other flag exists only in this configuration, so it must disappear with it.
    flags = {"shared": _flag("shared", _shared_value(config_id, version)), config_id: _flag(config_id, "on")}
    return {
        "createdAt": "2026-01-01T00:00:00Z",
        "format": "SERVER",
        "environment": {"name": "system-tests"},
        "flags": flags,
    }


def _start(test_agent: TestAgentAPI, test_library: APMLibrary, config_id: str) -> None:
    deliver(test_agent, config_id=config_id, payload=_config(config_id, 1), version=1)
    assert test_library.ffe_start()
    assert _evaluate(test_library) == _shared_value(config_id, 1)


def _remove_all(test_agent: TestAgentAPI, *, version: int) -> None:
    """Deliver an empty configuration set, then wait until the SDK reports that it processed it."""
    previous_requests = len(test_agent.rc_requests())
    test_agent.remove_remote_configs(version=version)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        for request in test_agent.rc_requests()[previous_requests:]:
            state = request["body"]["client"]["state"]
            # A removal has no acknowledgement of its own. The SDK reports the version of
            # the empty set, and no longer reports any configuration for the product.
            if state.get("targets_version") == version and not any(
                config["product"] == RC_PRODUCT for config in state.get("config_states") or []
            ):
                return
        time.sleep(0.05)
    raise AssertionError("The SDK did not report the removal of its configuration")


def _evaluate(test_library: APMLibrary, flag: str = "shared") -> str:
    return test_library.ffe_evaluate(
        flag=flag, variation_type="STRING", default_value=DEFAULT, targeting_key="user", attributes={}
    )["value"]


@scenarios.parametric
@features.feature_flags_dynamic_evaluation
class Test_FFE_RC_Config_Replacement:
    @pytest.mark.parametrize("library_env", [ENV])
    @pytest.mark.parametrize(
        ("first", "second"),
        [(BASE, SEMVER), (BASE, DEPENDENT), (BASE, DEPENDENT_SEMVER), (SEMVER, DEPENDENT_SEMVER)],
    )
    def test_flags_survive_path_replacement(
        self, first: str, second: str, test_agent: TestAgentAPI, test_library: APMLibrary
    ) -> None:
        _start(test_agent, test_library, first)

        failures = []
        for swap in range(1, SWAPS + 1):
            current, previous = (second, first) if swap % 2 else (first, second)
            test_agent.clear()  # Each wait logs every recorded request again.
            version = swap + 1
            deliver(test_agent, config_id=current, payload=_config(current, version), version=version)
            actual = [_evaluate(test_library, flag) for flag in ("shared", current, previous)]
            expected = [_shared_value(current, version), "on", DEFAULT]
            if actual != expected:
                failures.append(f"replacement {swap}, {previous} by {current}: expected {expected}, got {actual}")
        assert not failures, f"{len(failures)}/{SWAPS} replacements gave wrong values:\n" + "\n".join(failures)

        # Only the replacement is assigned now, so removing it must clear the flags.
        _remove_all(test_agent, version=SWAPS + 2)
        assert _evaluate(test_library) == DEFAULT, f"{second} is still in use after its removal"

    @pytest.mark.parametrize("library_env", [ENV])
    def test_removing_the_only_path_clears_flags(self, test_agent: TestAgentAPI, test_library: APMLibrary) -> None:
        """An SDK must not survive replacements by ignoring removals."""
        _start(test_agent, test_library, BASE)
        _remove_all(test_agent, version=2)
        assert _evaluate(test_library) == DEFAULT

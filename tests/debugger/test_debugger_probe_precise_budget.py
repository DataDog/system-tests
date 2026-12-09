# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

import time
from typing import Any

import tests.debugger.utils as debugger

from utils import context, features, scenarios, slow


@features.debugger_probe_budgets
@scenarios.debugger_probes_snapshot
@slow
class Test_Debugger_Probe_Precise_Budget(debugger.BaseDebuggerTest):
    """A log probe stops emitting once it has spent the event budget set by its `budget` attribute.

    The budget is the last gate before an event is sent, after the condition and the sampling, and is
    enforced by the tracer per probe: `limit` events per `unit`, which is HOUR, DAY (both rolling windows)
    or TOTAL (never reset). See the "Logpoint precise budget in Datadog SDK" RFC.

    Plain log probes are hit in a loop of a single request, with a sampling rate high enough to let every
    hit through: the budget is then the only limit, and the probe must emit exactly `limit` events. A
    rolling window of an hour or a day can't give capacity back during a test, so HOUR and DAY behave
    like TOTAL here.

    Snapshot and Capture Expressions probes are also sampled per trace and at one event per second, so
    they are hit by several requests spread over a few seconds, each of which would emit an event
    without the budget.
    """

    _LOOPS = 150
    _LIMIT = 5
    # Highest rate allowed for a probe that does not capture a snapshot: every hit of the loop goes through.
    _UNCAPPED_SAMPLING = {"snapshotsPerSecond": 5000}

    _SPREAD_LIMIT = 2
    _SPREAD_REQUESTS = 6
    # Over one second, so that the one-per-second sampling lets one event through per request.
    _SECONDS_BETWEEN_SPREAD_REQUESTS = 1.5

    # Tracers may send the current status of a probe again periodically, but must not send BUDGET_EXCEEDED
    # for each dropped event: well over a hundred events are dropped here.
    _MAX_BUDGET_EXCEEDED_REPORTS = 3

    def _budgets_lines(self) -> list[int]:
        return self.method_and_language_to_line_number("Budgets", context.library.name)

    def _install(self, probes: list[dict[str, Any]], *, reset: bool = True) -> bool:
        self.set_probes(probes)
        previous_diagnostics = self.get_probe_diagnostics_files()
        self.send_rc_probes(reset=reset)
        if not self.wait_for_all_probes_installed(
            ignored_files=previous_diagnostics, probe_version=probes[0].get("version") or None, timeout=60
        ):
            self.setup_failures.append("Probes did not reach INSTALLED status")
            return False
        return True

    def _log_probe(self, budget: dict[str, Any] | None) -> dict[str, Any]:
        probe = debugger.read_probes("probe_log_line_precise_budget")[0]
        probe["id"] = debugger.generate_probe_id("log")
        probe["sampling"] = dict(self._UNCAPPED_SAMPLING)
        if budget is not None:
            probe["budget"] = budget
        self._rewrite_where_for_lines([probe], self._budgets_lines())
        return probe

    def _hit_in_loop(self, *, requests: int = 1) -> None:
        for i in range(requests):
            self.send_weblog_request(f"/debugger/budgets/{self._LOOPS}", reset=(i == 0))

    def _wait_for_events(self, expected: int) -> None:
        self.wait_for_snapshot_count(expected, timeout=30)
        # Returns as soon as an extra event lands; a tracer honoring the budget emits none, so it times out.
        self.wait_for_snapshot_count(expected + 1, timeout=5)

    def _setup_loop(self, budget: dict[str, Any] | None, *, requests: int = 1) -> None:
        self.initialize_weblog_remote_config()
        if not self._install([self._log_probe(budget)]):
            return

        self._hit_in_loop(requests=requests)
        self._wait_for_events(self._LIMIT)

    def _setup_spread(self, probe: dict[str, Any], *, with_budget: bool = True) -> None:
        self.initialize_weblog_remote_config()
        probe["id"] = debugger.generate_probe_id("log")
        if with_budget:
            probe["budget"] = {"limit": self._SPREAD_LIMIT, "unit": "TOTAL"}
        self._rewrite_where_for_lines([probe], self._budgets_lines())
        if not self._install([probe]):
            return

        for i in range(self._SPREAD_REQUESTS):
            self.send_weblog_request("/debugger/budgets/1", reset=(i == 0))
            if i < self._SPREAD_REQUESTS - 1:
                time.sleep(self._SECONDS_BETWEEN_SPREAD_REQUESTS)

        self._wait_for_events(self._SPREAD_LIMIT if with_budget else self._SPREAD_REQUESTS)

    def _event_count(self, probe_id: str) -> int:
        return len(self.probe_snapshots.get(probe_id, []))

    def _assert_setup(self) -> None:
        self.collect()
        self.assert_setup_ok()
        self.assert_rc_state_not_error()
        self.assert_all_weblog_responses_ok()

    def _assert_event_count(self, expected: int, hits: str) -> None:
        self._assert_setup()
        for probe_id in self.probe_ids:
            count = self._event_count(probe_id)
            assert count == expected, f"probe {probe_id} emitted {count} events for {hits}, expected exactly {expected}"

    def _assert_more_events_than(self, limit: int, hits: str) -> None:
        self._assert_setup()
        for probe_id in self.probe_ids:
            count = self._event_count(probe_id)
            assert count > limit, (
                f"probe {probe_id} emitted {count} events for {hits} without budget, expected more than {limit}"
            )

    ### TOTAL, HOUR and DAY units ###

    def setup_total_budget(self) -> None:
        self._setup_loop({"limit": self._LIMIT, "unit": "TOTAL"}, requests=2)

    def test_total_budget(self) -> None:
        """A TOTAL budget caps the events for the lifetime of the probe, across requests."""
        self._assert_event_count(self._LIMIT, f"2 requests of {self._LOOPS} hits")

    def setup_hour_budget(self) -> None:
        self._setup_loop({"limit": self._LIMIT, "unit": "HOUR"})

    def test_hour_budget(self) -> None:
        """An HOUR budget caps the events emitted in the last 60 minutes."""
        self._assert_event_count(self._LIMIT, f"{self._LOOPS} hits")

    def setup_day_budget(self) -> None:
        self._setup_loop({"limit": self._LIMIT, "unit": "DAY"})

    def test_day_budget(self) -> None:
        """A DAY budget caps the events emitted in the last 24 hours."""
        self._assert_event_count(self._LIMIT, f"{self._LOOPS} hits")

    def setup_default_unit(self) -> None:
        self._setup_loop({"limit": self._LIMIT})

    def test_default_unit(self) -> None:
        """A budget without unit applies its limit per HOUR."""
        self._assert_event_count(self._LIMIT, f"{self._LOOPS} hits")

    def setup_without_budget(self) -> None:
        self._setup_loop(None)

    def test_without_budget(self) -> None:
        """Without budget, the probe emits more events than the limit of the other tests.

        The default budget is 10,000 events per hour, so it does not apply here. This shows that the
        other tests see the effect of their budget, and not of another limit of the tracer.
        """
        self._assert_more_events_than(self._LIMIT, f"{self._LOOPS} hits")

    ### budget exhausted ###

    def setup_budget_exceeded_status(self) -> None:
        self._setup_loop({"limit": self._LIMIT, "unit": "TOTAL"}, requests=2)
        self.wait_for_probe_status("BUDGET_EXCEEDED", timeout=30)

    def test_budget_exceeded_status(self) -> None:
        """An exhausted budget is reported once with BUDGET_EXCEEDED, and the probe stays installed."""
        self._assert_setup()

        for probe_id, statuses in self.get_probe_status_history().items():
            assert "BUDGET_EXCEEDED" in statuses, f"probe {probe_id} did not report BUDGET_EXCEEDED: {statuses}"
            assert "ERROR" not in statuses, f"probe {probe_id} reported ERROR: {statuses}"
            assert "EMITTING" in statuses[: statuses.index("BUDGET_EXCEEDED")], (
                f"probe {probe_id} reported BUDGET_EXCEEDED before EMITTING: {statuses}"
            )

            reports = statuses.count("BUDGET_EXCEEDED")
            assert reports <= self._MAX_BUDGET_EXCEEDED_REPORTS, (
                f"probe {probe_id} reported BUDGET_EXCEEDED {reports} times, it must be reported when the budget "
                f"becomes exhausted, not for each dropped event: {statuses}"
            )

    ### new probe version ###

    def setup_new_version_resets_budget(self) -> None:
        self.initialize_weblog_remote_config()
        probe = self._log_probe({"limit": self._LIMIT, "unit": "TOTAL"})
        probe["version"] = 1
        if not self._install([probe]):
            return

        self._hit_in_loop()
        self._wait_for_events(self._LIMIT)
        self._collect_snapshots()
        self.events_before_new_version = self._event_count(probe["id"])

        probe["version"] = 2
        if not self._install([probe], reset=False):
            return

        self.send_weblog_request(f"/debugger/budgets/{self._LOOPS}", reset=False)
        self._wait_for_events(2 * self._LIMIT)

    def test_new_version_resets_budget(self) -> None:
        """A new version of the probe starts with a whole budget."""
        self._assert_setup()

        assert self.events_before_new_version == self._LIMIT, (
            f"version 1 emitted {self.events_before_new_version} events, expected exactly {self._LIMIT}"
        )
        for probe_id in self.probe_ids:
            count = self._event_count(probe_id)
            assert count == 2 * self._LIMIT, (
                f"probe {probe_id} emitted {count} events over versions 1 and 2, expected exactly "
                f"{self._LIMIT} per version"
            )

    ### probes capturing data ###

    def setup_snapshot_budget(self) -> None:
        self._setup_spread(debugger.read_probes("probe_snapshot_log_line_budgets")[0])

    def test_snapshot_budget(self) -> None:
        """The budget applies to a log probe capturing a snapshot."""
        self._assert_event_count(self._SPREAD_LIMIT, f"{self._SPREAD_REQUESTS} requests")

    def setup_snapshot_without_budget(self) -> None:
        self._setup_spread(debugger.read_probes("probe_snapshot_log_line_budgets")[0], with_budget=False)

    def test_snapshot_without_budget(self) -> None:
        """Without budget, a snapshot probe emits more events than the limit of test_snapshot_budget."""
        self._assert_more_events_than(self._SPREAD_LIMIT, f"{self._SPREAD_REQUESTS} requests")

    def setup_capture_expressions_budget(self) -> None:
        self._setup_spread(debugger.read_probes("probe_capture_expressions_budgets")[0])

    def test_capture_expressions_budget(self) -> None:
        """The budget applies to a log probe using Capture Expressions."""
        self._assert_event_count(self._SPREAD_LIMIT, f"{self._SPREAD_REQUESTS} requests")

    def setup_capture_expressions_without_budget(self) -> None:
        self._setup_spread(debugger.read_probes("probe_capture_expressions_budgets")[0], with_budget=False)

    def test_capture_expressions_without_budget(self) -> None:
        """Without budget, a Capture Expressions probe emits more events than the limit of its budget test."""
        self._assert_more_events_than(self._SPREAD_LIMIT, f"{self._SPREAD_REQUESTS} requests")

    ### validation ###

    def setup_invalid_budget(self) -> None:
        self.initialize_weblog_remote_config()
        probes = [
            self._log_probe({"limit": 0, "unit": "HOUR"}),
            self._log_probe({"limit": self._LIMIT, "unit": "MINUTE"}),
        ]
        self.set_probes(probes)
        self.send_rc_probes()
        self.wait_for_all_probes(statuses=["ERROR"], timeout=60)

        self.send_weblog_request(f"/debugger/budgets/{self._LOOPS}")
        self.wait_for_snapshot_count(1, timeout=5)

    def test_invalid_budget(self) -> None:
        """A probe with a limit below 1 or an unknown unit is rejected, reports ERROR and is not installed.

        The budget schema does not allow such a probe, so the tracer rejects its Remote Config: the apply
        state of the config is ERROR.
        """
        self.collect()
        self.assert_setup_ok()
        self.assert_all_weblog_responses_ok()
        self.assert_rc_state_error()

        for probe_id, statuses in self.get_probe_status_history().items():
            assert "ERROR" in statuses, f"probe {probe_id} did not report ERROR: {statuses}"
            assert not {"INSTALLED", "EMITTING"} & set(statuses), f"probe {probe_id} was installed: {statuses}"
            assert self._event_count(probe_id) == 0, f"probe {probe_id} emitted events"

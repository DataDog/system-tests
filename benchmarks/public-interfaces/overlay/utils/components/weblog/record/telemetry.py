# mypy: disable-error-code="empty-body"
"""Telemetry the weblog's library sent to the agent."""

from collections.abc import Callable, Iterator
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)

LIFECYCLE_EVENTS: list[str]


def get_telemetry_data(*, flatten_message_batches: bool = True) -> Iterator[dict]: ...


def get_lifecycle_events() -> Iterator[dict]: ...


def get_telemetry_configurations() -> list[dict]:
    """Extract and sort configuration entries from telemetry events."""


def get_telemetry_metric_series(namespace: str, metric: str) -> list[dict]: ...


def validate_telemetry(validator: Callable[[dict], None]) -> None: ...


def assert_seq_ids_are_roughly_sequential() -> None: ...


def assert_no_skipped_seq_ids() -> None: ...


__all__ = [
    "LIFECYCLE_EVENTS",
    "assert_no_skipped_seq_ids",
    "assert_seq_ids_are_roughly_sequential",
    "get_lifecycle_events",
    "get_telemetry_configurations",
    "get_telemetry_data",
    "get_telemetry_metric_series",
    "validate_process_tags",
    "validate_process_tags_svc",
    "validate_telemetry",
]

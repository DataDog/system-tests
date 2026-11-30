# mypy: disable-error-code="empty-body"
"""Profiles the weblog's library sent to the agent."""

from collections.abc import Iterator
from utils.interfaces._library.miscs import (
    validate_process_tags,
    validate_process_tags_svc,
)


def get_profiling_data() -> Iterator[dict]: ...


__all__ = [
    "get_profiling_data",
    "validate_process_tags",
    "validate_process_tags_svc",
]

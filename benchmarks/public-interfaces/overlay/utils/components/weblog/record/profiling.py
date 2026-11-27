# mypy: disable-error-code="empty-body"
"""Profiles the weblog's library sent to the agent."""

from collections.abc import Iterator


def get_profiling_data() -> Iterator[dict]: ...


__all__ = ["get_profiling_data"]

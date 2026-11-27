# mypy: disable-error-code="empty-body"
"""Live handle of the agent: needs it running. Use it in setup methods only."""

from collections.abc import Callable


def wait_for(wait_for_function: Callable[[dict], bool], timeout: int) -> bool: ...


__all__ = ["wait_for"]

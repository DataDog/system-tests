"""The parametric app: the target component of the PARAMETRIC scenario, an HTTP server that drives the
tested library through its API. Tests get a running instance through the `test_library` fixture.
"""

from utils.components.parametric_app import info, live

__all__ = ["info", "live"]

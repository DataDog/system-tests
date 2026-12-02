"""The test agent (ddapm-test-agent): an agent that records what the library sends and answers queries.

Parametric tests get a running instance through the `test_agent` fixture.
"""

from utils.components.test_agent import live, record

__all__ = ["live", "record"]

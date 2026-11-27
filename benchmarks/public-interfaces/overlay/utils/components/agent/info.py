"""Facts about the agent, fixed for the whole run. Usable everywhere, decorators included."""

from utils._context.component_version import Version

version: Version
"""Version of the agent."""

__all__ = ["Version", "version"]

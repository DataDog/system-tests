"""Facts about the parametric app, fixed for the whole run. Usable everywhere, decorators included."""

from utils._context.component_version import ComponentVersion

library: ComponentVersion
"""The tested library: name and version (`library.name`, `library.version`).

Supports comparisons such as `library < "java@1.2.0"` or `library == "python"`.
"""

__all__ = ["ComponentVersion", "library"]

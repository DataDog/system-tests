"""Facts about the weblog, fixed for the whole run. Usable everywhere, decorators included."""

from utils._context.component_version import ComponentVersion

library: ComponentVersion
"""The library embedded in the weblog: name and version (`library.name`, `library.version`).

Supports comparisons such as `library < "java@1.2.0"` or `library == "python"`.
"""

weblog_variant: str
"""The weblog variant, e.g. `flask-poc` or `spring-boot`."""

__all__ = ["ComponentVersion", "library", "weblog_variant"]

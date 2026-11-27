"""Test handles of the components that scenarios start.

Each component has up to three parts:

* `live`: needs the component running (requests, remote config, mocked responses, waits). Setup methods only.
* `record`: reads what the component captured. Test methods, setup methods, replay mode.
* `info`: facts fixed for the run (versions, credentials). Usable everywhere, decorators included.

Results of live actions (`HttpResponse`...) are exported by the component root.
"""

from utils.components import (
    agent,
    buddies,
    mocked_backend,
    parametric_app,
    postgresql,
    proxy,
    test_agent,
    weblog,
)

__all__ = [
    "agent",
    "buddies",
    "mocked_backend",
    "parametric_app",
    "postgresql",
    "proxy",
    "test_agent",
    "weblog",
]

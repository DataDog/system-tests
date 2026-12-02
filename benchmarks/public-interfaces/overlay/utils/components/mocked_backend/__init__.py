"""The mocked backend: it receives what the agent (or an agentless library) sends to Datadog.

Results of its live actions (remote config applied through the agent) are exported here.
"""

from utils._remote_config import RemoteConfigStateResults
from utils.components.mocked_backend import live, record

__all__ = ["RemoteConfigStateResults", "live", "record"]

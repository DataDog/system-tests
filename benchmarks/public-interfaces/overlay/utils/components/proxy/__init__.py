"""The proxy of end-to-end scenarios: it answers the library in the agent's place.

Results of its live actions (remote config applied to the library) are exported here.
"""

from utils._remote_config import RemoteConfigStateResults
from utils.components.proxy import live

__all__ = ["RemoteConfigStateResults", "live"]

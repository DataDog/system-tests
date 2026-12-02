"""The weblog: the target component of end-to-end scenarios, the app that embeds the tested library.

Results of its live actions are exported here: they can be kept from a setup method to its test
method, and used as selectors by the records of every component.
"""

from utils._weblog import GrpcResponse, HttpRequest, HttpResponse
from utils.components.weblog import info, live, record

__all__ = ["GrpcResponse", "HttpRequest", "HttpResponse", "info", "live", "record"]

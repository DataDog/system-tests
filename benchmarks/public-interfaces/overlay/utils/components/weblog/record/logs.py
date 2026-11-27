"""Logs of the weblog. Complete only once the weblog stopped: reading them before raises an error."""

from utils.components._logs import LogsRecord

stdout: LogsRecord
"""Standard output of the weblog."""

java_tracer: LogsRecord
"""Java tracer logs, written to a dedicated file so that the weblog's other loggers can't interleave with them"""

dotnet_managed: LogsRecord
""".NET tracer managed logs."""

__all__ = ["LogsRecord", "dotnet_managed", "java_tracer", "stdout"]

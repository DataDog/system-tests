"""Record of the PostgreSQL database."""

from utils.components._logs import LogsRecord

stdout: LogsRecord
"""Standard output of the database. Complete only once it stopped: reading it before raises an error."""

__all__ = ["LogsRecord", "stdout"]

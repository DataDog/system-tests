"""Facts about the PostgreSQL database, fixed for the whole run. Usable everywhere, decorators included."""

db_user: str
db_password: str | None
db_host: str | None
db_instance: str | None
"""Database name."""

dd_integration_service: str | None
"""Name of the Datadog integration that instruments it (`postgresql`)."""

__all__ = ["db_host", "db_instance", "db_password", "db_user", "dd_integration_service"]

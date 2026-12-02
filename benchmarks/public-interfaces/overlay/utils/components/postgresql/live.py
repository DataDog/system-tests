# mypy: disable-error-code="empty-body"
"""Live handle of the PostgreSQL database: needs it running. Use it in setup methods only."""


def execute(sql: str) -> tuple[int, str]:
    """Run a SQL statement with psql, as the test user on the test database. Returns the exit code and output."""


__all__ = ["execute"]

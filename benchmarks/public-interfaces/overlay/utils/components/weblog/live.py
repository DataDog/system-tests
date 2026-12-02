# mypy: disable-error-code="empty-body"
"""Live handle of the weblog: needs it running. Use it in setup methods only."""

from collections.abc import Callable, Generator
from contextlib import contextmanager

from utils._weblog import GrpcResponse, HttpResponse


def get(
    path: str = "/",
    params: dict | None = None,
    headers: dict | None = None,
    cookies: dict | None = None,
    *,
    timeout: int | None = None,
    allow_redirects: bool = True,
    rid_in_user_agent: bool = True,
) -> HttpResponse: ...


def post(
    path: str = "/",
    params: dict | None = None,
    data: dict | str | bytes | None = None,
    headers: dict | None = None,
    *,
    json: dict | list | None = None,
    files: dict | None = None,
    cookies: dict | None = None,
    timeout: int | None = None,
) -> HttpResponse: ...


def trace(
    path: str = "/",
    params: dict | None = None,
    data: dict | str | None = None,
    headers: dict | None = None,
    *,
    timeout: int | None = None,
) -> HttpResponse: ...


def request(
    method: str,
    path: str = "/",
    *,
    params: dict | None = None,
    data: dict | str | bytes | None = None,
    json: dict | list | None = None,
    files: dict | None = None,
    headers: dict[str, str] | None = None,
    cookies: dict | None = None,
    stream: bool | None = None,
    domain: str | None = None,
    port: int | None = None,
    allow_redirects: bool = True,
    rid_in_user_agent: bool = True,
    timeout: int | None = None,
) -> HttpResponse: ...


def grpc(string_value: str, *, streaming: bool = False) -> GrpcResponse: ...


class Session:
    """Requests sharing one HTTP session (cookies, connection). Same methods as the module."""

    def get(
        self,
        path: str = "/",
        params: dict | None = None,
        headers: dict | None = None,
        cookies: dict | None = None,
        *,
        timeout: int | None = None,
        allow_redirects: bool = True,
        rid_in_user_agent: bool = True,
    ) -> HttpResponse: ...

    def post(
        self,
        path: str = "/",
        params: dict | None = None,
        data: dict | str | bytes | None = None,
        headers: dict | None = None,
        *,
        json: dict | list | None = None,
        files: dict | None = None,
        cookies: dict | None = None,
        timeout: int | None = None,
    ) -> HttpResponse: ...

    def trace(
        self,
        path: str = "/",
        params: dict | None = None,
        data: dict | str | None = None,
        headers: dict | None = None,
        *,
        timeout: int | None = None,
    ) -> HttpResponse: ...

    def request(
        self,
        method: str,
        path: str = "/",
        *,
        params: dict | None = None,
        data: dict | str | bytes | None = None,
        json: dict | list | None = None,
        files: dict | None = None,
        headers: dict[str, str] | None = None,
        cookies: dict | None = None,
        stream: bool | None = None,
        domain: str | None = None,
        port: int | None = None,
        allow_redirects: bool = True,
        rid_in_user_agent: bool = True,
        timeout: int | None = None,
    ) -> HttpResponse: ...


@contextmanager
def get_session() -> Generator[Session, None, None]: ...


def set_default_timeout(value: int) -> None:
    """Set the default read timeout, in seconds, for requests that don't pass one."""


def wait_for(wait_for_function: Callable[[dict], bool], timeout: int) -> bool: ...


def wait_for_remote_config_request(timeout: int = 30) -> None:
    """Used in setup functions, wait for a request oremote config endpoint with a non-empty client_config"""


def wait_for_client_side_stats_payload(timeout: int = 30) -> None:
    """Used in setup functions, wait for a stats payload to be sent to the agent to make sure client-side stats
    has been enabled.
    """


__all__ = [
    "Session",
    "get",
    "get_session",
    "grpc",
    "post",
    "request",
    "set_default_timeout",
    "trace",
    "wait_for",
    "wait_for_client_side_stats_payload",
    "wait_for_remote_config_request",
]

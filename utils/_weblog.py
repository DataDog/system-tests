# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

from contextlib import contextmanager
import urllib3.exceptions
import json
from http import HTTPStatus
import os
import random
import string
import time
import urllib
import re
from typing import Any, ClassVar
from collections.abc import Generator

import requests
from requests.structures import CaseInsensitiveDict
import grpc
import google.protobuf.struct_pb2 as pb

from utils._logger import logger
import utils.grpc.weblog_pb2_grpc as grpcapi

# Request header with the nodeid of the setup method that sent the request
SETUP_NAME_HEADER = "system-tests-setup-name"

# monkey patching header validation in requests module, as we want to be able to send anything to weblog
requests.utils._validate_header_part = lambda *args, **kwargs: None  # type: ignore[attr-defined]  # noqa: ARG005, SLF001


class ResponseEncoder(json.JSONEncoder):
    def default(self, o: Any) -> Any:  # noqa: ANN401
        if isinstance(o, CaseInsensitiveDict):
            return dict(o.items())
        # Let the base class default method raise the TypeError
        return json.JSONEncoder.default(self, o)


# some GRPC request wrapper to fit into validator model
class GrpcRequest:
    def __init__(self, data: dict):
        # self.content = request
        # fake the HTTP header model
        self.headers = {"user-agent": f"rid/{data['rid']}"}


class GrpcResponse:
    def __init__(self, data: dict):
        self._data = data
        self.request = GrpcRequest(data["request"])
        self.response = data["response"]

    def to_json(self) -> dict:
        return self._data

    @staticmethod
    def from_json(data: dict) -> "GrpcResponse":
        return GrpcResponse(data)

    def get_rid(self) -> str:
        user_agent = next(v for k, v in self.request.headers.items() if k.lower() == "user-agent")
        return user_agent[-36:]


class HttpRequest:
    def __init__(self, data: dict):
        self.headers: CaseInsensitiveDict = CaseInsensitiveDict(data.get("headers", {}))
        self.method: str = data["method"]
        self.url: str = data["url"]
        self.params = data["params"]

    def __repr__(self) -> str:
        return f"HttpRequest(method:{self.method}, url:{self.url}, headers:{self.headers})"


class HttpResponse:
    def __init__(self, data: dict):
        self._data = data
        self.request = HttpRequest(data["request"])
        self.status_code: int | None = data["status_code"]
        self.headers: CaseInsensitiveDict = CaseInsensitiveDict(data.get("headers", {}))
        self.text = data["text"]
        self.cookies = data["cookies"]

    def to_json(self) -> dict:
        return self._data

    @staticmethod
    def from_json(data: dict) -> "HttpResponse":
        return HttpResponse(data)

    def __repr__(self) -> str:
        return f"HttpResponse(status_code:{self.status_code}, headers:{self.headers}, text:{self.text})"

    def get_rid(self) -> str:
        user_agent = next(v for k, v in self.request.headers.items() if k.lower() == "user-agent")
        return user_agent[-36:]


# TODO : this should be build by weblog container
class _Weblog:
    # nodeid of the setup method being run, sent in the SETUP_NAME_HEADER header of each request. Stored on the class
    # so that the instances created by get_session send it too.
    _setup_name: ClassVar[str | None] = None

    def __init__(self, session: requests.Session | None = None, default_timeout: int = 5):
        if "SYSTEM_TESTS_WEBLOG_PORT" in os.environ:
            self.port = int(os.environ["SYSTEM_TESTS_WEBLOG_PORT"])
        else:
            self.port = 7777

        if "SYSTEM_TESTS_WEBLOG_GRPC_PORT" in os.environ:
            self.grpc_port = int(os.environ["SYSTEM_TESTS_WEBLOG_GRPC_PORT"])
        else:
            self.grpc_port = 7778

        if "SYSTEM_TESTS_WEBLOG_HOST" in os.environ:
            self.domain = os.environ["SYSTEM_TESTS_WEBLOG_HOST"]
        elif "DOCKER_HOST" in os.environ:
            m = re.match(r"(?:ssh:|tcp:|fd:|)//(?:[^@]+@|)([^:]+)", os.environ["DOCKER_HOST"])
            if m is not None:
                self.domain = m.group(1)
            else:
                self.domain = "localhost"
        else:
            self.domain = "localhost"

        # this is used by the get_session method to create a new session
        # it helps to write tests that requires several requests to be sent
        # to the same thread in the weblog webserver
        self._session = session

        self._default_retries = 1

        # Read timeout in seconds, applied when a request does not pass one explicitly.
        # Configurable per weblog, see set_default_timeout.
        self._default_timeout = default_timeout

    @staticmethod
    @contextmanager
    def setup_name(nodeid: str) -> Generator[None, None, None]:
        """Send the nodeid of the setup method being run in a header of every request, to find which test sent it"""
        # header values must be latin-1, and a parametrized nodeid can hold any character
        _Weblog._setup_name = nodeid.encode("ascii", "backslashreplace").decode()
        try:
            yield
        finally:
            _Weblog._setup_name = None

    def set_request_default_retry(self, value: int) -> None:
        self._retries = value

    def set_default_timeout(self, value: int) -> None:
        """Set the default read timeout, in seconds, for requests that don't pass one."""
        self._default_timeout = value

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
    ):
        return self.request(
            "GET",
            path,
            params=params,
            headers=headers,
            cookies=cookies,
            allow_redirects=allow_redirects,
            timeout=timeout,
            rid_in_user_agent=rid_in_user_agent,
        )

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
    ):
        return self.request(
            "POST",
            path,
            params=params,
            data=data,
            json=json,
            files=files,
            headers=headers,
            cookies=cookies,
            timeout=timeout,
        )

    def trace(
        self,
        path: str = "/",
        params: dict | None = None,
        data: dict | str | None = None,
        headers: dict | None = None,
        *,
        timeout: int | None = None,
    ):
        return self.request("TRACE", path, params=params, data=data, headers=headers, timeout=timeout)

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
    ):
        if timeout is None:
            timeout = self._default_timeout

        rid = "".join(random.choices(string.ascii_uppercase, k=36))
        headers = {**headers} if headers else {}  # get our own copy of headers, as we'll modify them

        user_agent_key = "User-Agent"
        for k in headers:
            if k.lower() == "user-agent":
                user_agent_key = k
                break

        user_agent = headers.get(user_agent_key, "system_tests")
        # Inject a request id (rid) to be able to correlate traces generated from this request.
        # This behavior can be disabled with rid_in_user_agent=False, which should be rarely needed.
        if rid_in_user_agent:
            headers[user_agent_key] = f"{user_agent} rid/{rid}"

        if self._setup_name is not None:
            headers.setdefault(SETUP_NAME_HEADER, self._setup_name)

        if method == "GET" and params:
            url = self._get_url(path, domain, port, params)
        else:
            url = self._get_url(path, domain, port)

        status_code = None
        response_headers: CaseInsensitiveDict = CaseInsensitiveDict()
        text = None

        for retry in range(self._default_retries):
            try:
                req = requests.Request(
                    method,
                    url,
                    params=params,
                    data=data,
                    json=json,
                    files=files,
                    headers=headers,
                    cookies=cookies,
                )
                r = req.prepare()
                r.url = url
                logger.debug(f"Sending request {rid}: {method} {url}")

                s = requests.Session() if self._session is None else self._session
                response = s.send(r, timeout=timeout, stream=stream, allow_redirects=allow_redirects)
                status_code = response.status_code
                response_headers = response.headers
                text = response.text
            except requests.exceptions.ConnectionError as e:
                logger.error(f"Request {rid} raise an error: {e}")
                if (
                    isinstance(e.args[0], urllib3.exceptions.ProtocolError)
                    and e.args[0].args[0] == "Connection aborted."
                    and retry < self._default_retries - 1
                ):
                    logger.warning("Remote disconnected, retrying...")
                    time.sleep(0.25)  # wait before retrying
                    continue
            except Exception as e:
                logger.error(f"Request {rid} raise an error: {e}")
            else:
                logger.debug(f"Request {rid}: {response.status_code}")
                if response.status_code == HTTPStatus.NOT_FOUND:
                    logger.error(
                        "💡 if your test is failing, you may need to add"
                        " missing_feature for this weblog in manifest file."
                    )
            break

        return HttpResponse(
            {
                "request": {"method": method, "url": url, "headers": headers, "params": params},
                "status_code": status_code,
                "headers": response_headers,
                "text": text,
                "cookies": requests.utils.dict_from_cookiejar(s.cookies),
            }
        )

    def _get_url(self, path: str, domain: str | None = None, port: int | None = None, query: dict | None = None):
        """Return a query with the passed host"""
        # Make all absolute paths to be relative
        path = path.removeprefix("/")

        if domain is None:
            domain = self.domain
        if port is None:
            port = self.port

        res = f"http://{domain}:{port}/{path}"

        if query:
            res += "?" + urllib.parse.urlencode(query)

        return res

    def grpc(
        self,
        string_value: str,
        *,
        streaming: bool = False,
        metadata: dict[str, str] | list[tuple[str, str]] | None = None,
        timeout: float | None = None,
    ):
        rid = "".join(random.choices(string.ascii_uppercase, k=36))

        grpc_metadata: list[tuple[str, str]] | None = None
        if metadata is not None:
            items = metadata.items() if isinstance(metadata, dict) else metadata
            grpc_metadata = [(str(k).lower(), str(v)) for k, v in items]

        # We cannot set the user agent for each request. For now, start a new channel for each query
        _grpc_client = grpcapi.WeblogStub(
            grpc.insecure_channel(
                f"{self.domain}:{self.grpc_port}",
                options=(("grpc.enable_http_proxy", 0), ("grpc.primary_user_agent", f"system_tests rid/{rid}")),
            )
        )

        call_metadata = grpc_metadata
        if self._setup_name is not None:
            call_metadata = [*(grpc_metadata or []), (SETUP_NAME_HEADER, self._setup_name)]

        logger.debug(f"Sending grpc request {rid}")

        request = pb.Value(string_value=string_value)
        response_data = None

        try:
            if streaming:
                for response in _grpc_client.ServerStream(request, metadata=call_metadata, timeout=timeout):
                    response_data = response.string_value
            else:
                response = _grpc_client.Unary(request, metadata=call_metadata, timeout=timeout)
                response_data = response.string_value

        except Exception as e:
            logger.error(f"Request {rid} raise an error: {e}")

        request_data: dict[str, Any] = {"rid": rid, "string_value": string_value}
        if grpc_metadata is not None:
            request_data["metadata"] = grpc_metadata
        return GrpcResponse({"request": request_data, "response": response_data})

    @contextmanager
    def get_session(self) -> Generator["_Weblog", None, None]:
        with requests.Session() as session:
            yield _Weblog(session, default_timeout=self._default_timeout)


weblog = _Weblog()

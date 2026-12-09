# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Contains base class used to validate interfaces"""

from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
import json
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Protocol, cast

import pytest

from utils._logger import logger


@lru_cache(maxsize=256)
def _compile_path_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


class _Span(Protocol):
    def get_rid(self) -> str | None: ...


class _Trace(Protocol):
    @property
    def spans(self) -> Sequence[_Span]: ...


class _RidStore[TraceT: _Trace, SpanT: _Span]:
    """Traces and spans of an interface, grouped by the request id (rid) of their spans.

    The index is built on first use, and dropped by reset() each time the interface receives new data.
    """

    def __init__(self, lock: threading.RLock, get_traces: Callable[[], Iterable[tuple[dict, TraceT]]]):
        self._lock = lock  # the interface lock: the index is never built while data is appended
        self._get_traces = get_traces
        self._traces: dict[str, list[tuple[dict, TraceT]]] | None = None
        self._spans: dict[str, list[tuple[dict, TraceT, SpanT]]] | None = None

    def reset(self) -> None:
        with self._lock:
            self._traces = None
            self._spans = None

    def get_traces(self, rid: str) -> list[tuple[dict, TraceT]]:
        """Traces having at least one span with this rid"""
        return self._build()[0].get(rid, [])

    def get_spans(self, rid: str) -> list[tuple[dict, TraceT, SpanT]]:
        """Spans with this rid, and their trace"""
        return self._build()[1].get(rid, [])

    def _build(self) -> tuple[dict[str, list[tuple[dict, TraceT]]], dict[str, list[tuple[dict, TraceT, SpanT]]]]:
        with self._lock:
            if self._traces is None or self._spans is None:
                traces: dict[str, list[tuple[dict, TraceT]]] = {}
                spans: dict[str, list[tuple[dict, TraceT, SpanT]]] = {}

                for data, trace in self._get_traces():
                    trace_rids: set[str] = set()
                    for span in trace.spans:
                        try:
                            rid = span.get_rid()
                        except (AssertionError, KeyError, TypeError):
                            continue

                        if rid is not None:
                            spans.setdefault(rid, []).append((data, trace, cast("SpanT", span)))
                            trace_rids.add(rid)

                    for rid in trace_rids:
                        traces.setdefault(rid, []).append((data, trace))

                self._traces, self._spans = traces, spans

            return self._traces, self._spans


class InterfaceValidator:
    """Validate an interface

    One instance of this list handle only one interface
    """

    replay: bool
    """ True if the process is in replay mode """

    log_folder: str
    """ Folder where interfaces' logs are stored """

    host_log_folder: str
    """ Folder where all logs are stored """

    def __init__(self, name: str):
        self.name = name
        self._configured: bool = False
        """ Useful to prevent using an interface that has not been configured """

    def configure(self, host_log_folder: str, *, replay: bool):
        self.replay = replay
        self.log_folder = f"{host_log_folder}/interfaces/{self.name}"
        self.host_log_folder = host_log_folder

        self._configured = True

    def __repr__(self):
        return f"{self.__class__.__name__}('{self.name}')"

    def __str__(self):
        return f"{self.name} interface"


class _Waiter:
    """A pending wait_for call: its function, and the event that only this function can set"""

    def __init__(self, function: Callable[[dict], bool]):
        self.function = function
        self.event = threading.Event()


class ProxyBasedInterfaceValidator(InterfaceValidator):
    """Interfaces based on proxy container"""

    def __init__(self, name: str):
        super().__init__(name)

        # Each wait_for call has its own event: a new data can be checked by the function of a wait_for call
        # that has just finished, and it must not wake up the following wait_for call
        self._waiter: _Waiter | None = None

        self._lock = threading.RLock()
        self._data_list: list[dict] = []
        self._ingested_files: set[str] = set()

    def configure(self, host_log_folder: str, *, replay: bool):
        super().configure(host_log_folder, replay=replay)

        if not replay:
            shutil.rmtree(self.log_folder, ignore_errors=True)
            Path(self.log_folder).mkdir(parents=True, exist_ok=True)
            Path(self.log_folder + "/files").mkdir(parents=True, exist_ok=True)

    def ingest_file(self, src_path: str):
        with self._lock:
            if src_path in self._ingested_files:
                return

            logger.debug(f"Ingesting {src_path}")

            with open(src_path, encoding="utf-8") as f:
                try:
                    data = json.load(f)
                except json.decoder.JSONDecodeError:
                    # the file may not be finished
                    return

            need_sort = bool(self._data_list) and data["log_filename"] < self._data_list[-1]["log_filename"]
            self._append_data(data)
            self._ingested_files.add(src_path)

            # Ensure the list is completely sorted
            if need_sort:
                self._data_list.sort(key=lambda item: item["log_filename"])

        self._notify_waiter(data)

    def _notify_waiter(self, data: dict) -> None:
        """Check a newly appended data against the current wait_for function, and wake up its wait_for call"""
        with self._lock:
            waiter = self._waiter

        if waiter is not None and waiter.function(data):
            waiter.event.set()

    def wait(self, timeout: int):
        time.sleep(timeout)

    def check_deserialization_errors(self):
        """Verify that all proxy deserialization are successful"""

        for data in self._data_list:
            filename = data["log_filename"]
            if "content" not in data["request"]:
                traceback = data["request"].get("traceback", "no traceback")
                pytest.exit(reason=f"Unexpected error while deserialize {filename}:\n {traceback}", returncode=1)

            if data["response"] and "content" not in data["response"]:
                traceback = data["response"].get("traceback", "no traceback")
                pytest.exit(reason=f"Unexpected error while deserialize {filename}:\n {traceback}", returncode=1)

    def load_data_from_logs(self):
        for file in sorted(Path(self.log_folder).iterdir()):
            if file.is_file():
                with file.open(encoding="utf-8") as f:
                    data = json.load(f)

                self._append_data(data)
                logger.info(f"{self.name} interface gets {file}")

    def _append_data(self, data: dict):
        self._data_list.append(data)

    def get_data(self, path_filters: Iterable[str] | str | None = None):
        if not self._configured:
            raise RuntimeError(f"{self} hasn't been configured; you can't use it")

        if path_filters is not None:
            if isinstance(path_filters, str):
                path_filters = (path_filters,)

            path_regexes = [_compile_path_regex(path) for path in path_filters]
        else:
            path_regexes = None

        # snapshot under the lock: the watchdog thread appends to and re-sorts
        # _data_list, which would make an in-place walk skip or repeat entries
        with self._lock:
            data_list = list(self._data_list)

        for data in data_list:
            if path_regexes is not None and all(path.fullmatch(data["path"]) is None for path in path_regexes):
                continue

            yield data

    def validate_one(
        self,
        validator: Callable[[dict], bool],
        path_filters: Iterable[str] | str | None = None,
    ) -> None:
        """Will call validator() on all data sent on path_filters. validator() returns a boolean :
        * True : the payload satisfies the condition, validate_one returns in success
        * False : the payload is ignored
        * If validator() raise an exception. the validate_one will fail

        If no payload satisfies validator(), then validate_one will fail
        """
        n_iters = 0
        for data in self.get_data(path_filters=path_filters):
            n_iters += 1
            try:
                if validator(data) is True:
                    return
            except Exception as e:
                logger.error(f"{data['log_filename']} did not validate this test")

                if isinstance(e, ValidationError):
                    if isinstance(e.extra_info, (dict, list)):
                        logger.info(json.dumps(e.extra_info, indent=2))
                    elif isinstance(e.extra_info, (str, int, float)):
                        logger.info(e.extra_info)

                raise

        if n_iters:
            raise ValueError(f"{n_iters} observed on path filter {path_filters} but none matched the validator")
        raise ValueError(f"No data observed on path filter {path_filters}")

    def validate_all(
        self,
        validator: Callable[[dict], None],
        path_filters: Iterable[str] | str | None = None,
        *,
        allow_no_data: bool = False,
    ) -> None:
        """Will call validator() on all data sent on path_filters
        If ever a validator raise an exception, the validation will fail
        """

        data_is_missing = True

        for data in self.get_data(path_filters=path_filters):
            data_is_missing = False
            try:
                validator(data)
            except Exception as e:
                logger.error(f"{data['log_filename']} did not validate this test")

                if isinstance(e, ValidationError):
                    if isinstance(e.extra_info, (dict, list)):
                        logger.info(json.dumps(e.extra_info, indent=2))
                    elif isinstance(e.extra_info, (str, int, float)):
                        logger.info(e.extra_info)

                raise

        if not allow_no_data and data_is_missing:
            raise ValueError(f"No data has been observed on {path_filters}")

    def wait_for(self, wait_for_function: Callable[[dict], bool], timeout: int) -> bool:
        if self.replay:
            # We actually don't know if the wait succeeded originally
            return True

        # first, try existing data
        with self._lock:
            for data in self._data_list:
                if wait_for_function(data):
                    logger.info(f"wait for {wait_for_function} finished in success with existing data")
                    return True

            # then register the waiter, and wait for a new data to release it
            waiter = _Waiter(wait_for_function)
            self._waiter = waiter

        # release the main lock, and sleep !
        if waiter.event.wait(timeout):
            logger.info(f"wait for {wait_for_function} finished in success")
            rv = True
        else:
            logger.error(f"Wait for {wait_for_function} finished in error")
            rv = False

        with self._lock:
            if self._waiter is waiter:
                self._waiter = None

        return rv

    def assert_response_header(
        self, path_filters: list[str] | str, header_name_pattern: str, header_value_pattern: str
    ) -> None:
        """Assert that a header, and its value are present in all requests for a given path
        header_name_pattern: a regular expression to match the header name (lower case)
        header_value_pattern: a regular expression to match the header value
        """

        self._assert_header(path_filters, "response", header_name_pattern, header_value_pattern)

    def assert_request_header(
        self, path_filters: list[str] | str, header_name_pattern: str, header_value_pattern: str
    ) -> None:
        """Assert that a header, and its value are present in all requests for a given path
        header_name_pattern: a regular expression to match the header name (lower case)
        header_value_pattern: a regular expression to match the header value
        """

        self._assert_header(path_filters, "request", header_name_pattern, header_value_pattern)

    def _assert_header(
        self,
        path_filters: list[str] | str,
        request_or_response: str,
        header_name_pattern: str,
        header_value_pattern: str,
    ) -> None:
        data = list(self.get_data(path_filters))

        logger.info(
            f"Check that {request_or_response} headers on {path_filters} "
            f"match {header_name_pattern}={header_value_pattern}"
        )

        if len(data) == 0:
            raise ValueError(f"No data found for {path_filters}")

        error_message = ""
        for item in data:
            log_prefix = f"{item['log_filename']} - {request_or_response}'s header {header_name_pattern}"
            header_values = [
                header[1]
                for header in item[request_or_response]["headers"]
                if re.fullmatch(header_name_pattern, header[0].lower())
            ]

            if len(header_values) == 0:
                error_message = f"{log_prefix}: not found"
                logger.error(error_message)

            for value in header_values:
                if not re.fullmatch(header_value_pattern, value):
                    error_message = f"{log_prefix}: {value} (expecting {header_value_pattern})"
                    logger.error(error_message)
                else:
                    logger.debug(f"{log_prefix}: {value}")

        if error_message:
            raise AssertionError(error_message)


class ValidationError(Exception):
    def __init__(self, *args: object, extra_info: Any = None) -> None:  # noqa: ANN401
        super().__init__(*args)
        self.extra_info = extra_info

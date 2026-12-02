# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Shared decoding for trace payload bytes (v0 msgpack meta_struct vs ASCII, v1 bytes_value attributes).

Also tracks invalid UTF-8: strings sent by a tracer must be valid UTF-8. Decoding never fails
because of an invalid string (it is replaced by U+FFFD, like the agent does), but invalid strings
seen inside a ``collect_invalid_utf8()`` block are recorded, so that tests can assert on them
(for a msgpack payload, only the first invalid string is described). Opaque binary content
(``meta_struct``, v1 bytes attributes) is not checked.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import msgpack

_CONTEXT_SIZE = 32

_invalid_utf8: ContextVar[list[str] | None] = ContextVar("_invalid_utf8", default=None)


@contextmanager
def collect_invalid_utf8() -> Iterator[list[str]]:
    """Collect descriptions of the invalid UTF-8 decoded inside the block"""
    errors: list[str] = []
    token = _invalid_utf8.set(errors)
    try:
        yield errors
    finally:
        _invalid_utf8.reset(token)


def _record_invalid_utf8(description: str) -> None:
    errors = _invalid_utf8.get()
    if errors is not None:
        errors.append(description)


def _describe_decode_error(source: str, error: UnicodeDecodeError) -> str:
    raw = error.object[max(0, error.start - _CONTEXT_SIZE) : error.end + _CONTEXT_SIZE]
    return f"{source}: {error.reason} at byte {error.start}, around {bytes(raw)!r}"


def unpackb(payload: bytes) -> Any:  # noqa: ANN401
    """Unpack MessagePack, recording str values that are not valid UTF-8 and replacing them"""
    try:
        return msgpack.unpackb(payload, unicode_errors="strict", strict_map_key=False)
    except UnicodeDecodeError as e:
        # decode first: if the payload is not msgpack at all, nothing is recorded
        result = msgpack.unpackb(payload, unicode_errors="replace", strict_map_key=False)
        _record_invalid_utf8(_describe_decode_error("msgpack str", e))
        return result


def decode_utf8(payload: bytes, source: str) -> str:
    """Decode UTF-8 text, recording and replacing invalid sequences"""
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as e:
        _record_invalid_utf8(_describe_decode_error(source, e))
        return payload.decode("utf-8", errors="replace")


def check_lone_surrogates(item: Any, source: str, path: str = "") -> None:  # noqa: ANN401
    r"""Record strings holding lone surrogates (e.g. a JSON "\ud800" escape): they can't be encoded as UTF-8"""
    if isinstance(item, str):
        try:
            item.encode("utf-8")
        except UnicodeEncodeError:
            _record_invalid_utf8(f"{source} at {path or '<root>'}: lone surrogate in {item[: _CONTEXT_SIZE * 2]!r}")
    elif isinstance(item, dict):
        for key, value in item.items():
            check_lone_surrogates(key, source, path)
            check_lone_surrogates(value, source, f"{path}.{key}")
    elif isinstance(item, (list, tuple)):
        for i, value in enumerate(item):
            check_lone_surrogates(value, source, f"{path}[{i}]")


def unpack_trace_bytes_msgpack(payload: bytes) -> object:
    """Unpack opaque bytes holding MessagePack (``meta_struct``, v1 bytes attributes).

    Their content is opaque to the tracer transport, so invalid UTF-8 inside is not recorded.
    """
    return msgpack.unpackb(payload, unicode_errors="replace", strict_map_key=False)


def decode_trace_bytes_ascii(payload: bytes) -> str:
    """Decode bytes as ASCII (fallback for v1 bytes attributes that are not MessagePack)."""
    return payload.decode("ascii")


def decode_v1_bytes_value_attribute(payload: bytes) -> object:
    """v1 attribute ``bytes_value``: try MessagePack like ``meta_struct``; else ASCII like other v0 bytes.

    Binary content is opaque, so invalid UTF-8 is not recorded here (it could also parse as msgpack holding
    invalid UTF-8 by chance, e.g. the two bytes 0xA1 0xFF).
    """
    try:
        return unpack_trace_bytes_msgpack(payload)
    except BaseException:
        try:
            return decode_trace_bytes_ascii(payload)
        except UnicodeDecodeError as e:
            raise ValueError("Error decoding v1 bytes attribute") from e

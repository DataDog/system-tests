"""Lazy proxy around the ``kubernetes`` SDK.

Importing ``kubernetes`` eagerly loads ~650 OpenAPI client modules (~200-600 ms)
even for non-Kubernetes scenarios. Importing ``client``, ``config``, ``watch``,
or ``stream`` from this module defers importing the real ``kubernetes`` package
until first runtime attribute access or call.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from types import ModuleType
    from kubernetes import client as _k8s_client
    from kubernetes import config as _k8s_config
    from kubernetes import watch as _k8s_watch


class _LazyModuleProxy:
    """Defer importing a ``kubernetes`` submodule until its first attribute access."""

    def __init__(self, module_name: str) -> None:
        self._module_name = module_name
        self._module: ModuleType | None = None

    def _load(self) -> ModuleType:
        if self._module is None:
            self._module = importlib.import_module(self._module_name)
        return self._module

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self._load(), name)

    def __dir__(self) -> list[str]:
        return dir(self._load())


if TYPE_CHECKING:
    client = _k8s_client
    config = _k8s_config
    watch = _k8s_watch
else:
    client: Any = _LazyModuleProxy("kubernetes.client")
    config: Any = _LazyModuleProxy("kubernetes.config")
    watch: Any = _LazyModuleProxy("kubernetes.watch")


def stream(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
    """Lazy wrapper around ``kubernetes.stream.stream``."""
    # Deferred to avoid eagerly importing the kubernetes SDK on non-K8s runs.
    from kubernetes.stream import stream as _k8s_stream  # noqa: PLC0415

    return _k8s_stream(*args, **kwargs)

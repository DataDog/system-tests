"""Lazy aliases of third-party packages.

``install_lazy_alias("utils.kubernetes", "kubernetes")`` turns the module ``utils.kubernetes``, and every
``utils.kubernetes.<sub.module>``, into an alias of the matching ``kubernetes`` module. The real module is
imported only on the first attribute access (or call), so importing an alias module is almost free.

Module-level names stay lazy (``from utils.kubernetes import client``). Importing a non-module name
(``from utils.kubernetes.client import V1Pod``) needs the real object, so it imports the real package.
"""

from __future__ import annotations

import functools
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence


@functools.cache
def _find_real_spec(name: str) -> importlib.machinery.ModuleSpec | None:
    """Find the spec of a real module without executing it, or any of its parents."""
    if name in sys.modules:
        return sys.modules[name].__spec__

    parent_name, _, _ = name.rpartition(".")
    if not parent_name:
        return importlib.util.find_spec(name)

    parent_spec = _find_real_spec(parent_name)
    if parent_spec is None or parent_spec.submodule_search_locations is None:
        return None

    return importlib.machinery.PathFinder.find_spec(name, parent_spec.submodule_search_locations)


class _LazyAliasModule(ModuleType):
    """Alias of a real module, imported on first attribute access or call."""

    __lazy_real_name__: str

    def _lazy_target(self) -> Any:  # noqa: ANN401
        target = self.__dict__.get("__lazy_target__")
        if target is None:
            real_name = self.__lazy_real_name__
            target = importlib.import_module(real_name)
            parent_name, _, child = real_name.rpartition(".")
            if parent_name:
                # a package may shadow a submodule with another object: kubernetes.stream.stream is a function
                target = getattr(sys.modules[parent_name], child, target)
            self.__dict__["__lazy_target__"] = target
        return target

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        if name == "__path__":
            # only package aliases have one, the import system checks it on any new module
            raise AttributeError(name)

        # submodules are returned as aliases, so `from alias import submodule` does not import the real package
        if "__path__" in self.__dict__ and _find_real_spec(f"{self.__lazy_real_name__}.{name}") is not None:
            return importlib.import_module(f"{self.__name__}.{name}")

        return getattr(self._lazy_target(), name)

    def __dir__(self) -> list[str]:
        return dir(self._lazy_target())

    def __call__(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        return self._lazy_target()(*args, **kwargs)

    def __repr__(self) -> str:
        return f"<lazy alias {self.__name__!r} of {self.__lazy_real_name__!r}>"


def _make_alias(module: ModuleType, real_spec: importlib.machinery.ModuleSpec) -> None:
    module.__class__ = _LazyAliasModule
    module.__dict__["__lazy_real_name__"] = real_spec.name
    if real_spec.submodule_search_locations is not None:
        module.__dict__["__path__"] = []  # makes the alias a package, real submodules are found by the finder


class _LazyAliasLoader(importlib.abc.Loader):
    def __init__(self, real_spec: importlib.machinery.ModuleSpec) -> None:
        self._real_spec = real_spec

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType:
        module = _LazyAliasModule(spec.name)
        _make_alias(module, self._real_spec)
        return module

    def exec_module(self, module: ModuleType) -> None:
        pass


class _LazyAliasFinder(importlib.abc.MetaPathFinder):
    def __init__(self, alias_name: str, real_name: str) -> None:
        self._alias_prefix = f"{alias_name}."
        self._real_name = real_name

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,  # noqa: ARG002
        target: ModuleType | None = None,  # noqa: ARG002
    ) -> importlib.machinery.ModuleSpec | None:
        if not fullname.startswith(self._alias_prefix):
            return None

        real_spec = _find_real_spec(f"{self._real_name}.{fullname.removeprefix(self._alias_prefix)}")
        if real_spec is None:
            return None

        return importlib.machinery.ModuleSpec(
            fullname, _LazyAliasLoader(real_spec), is_package=real_spec.submodule_search_locations is not None
        )


def install_lazy_alias(alias_name: str, real_name: str) -> None:
    """Turn the already imported module ``alias_name``, and its submodules, into lazy aliases of ``real_name``"""

    real_spec = _find_real_spec(real_name)
    if real_spec is None:
        raise ModuleNotFoundError(f"No module named {real_name!r}", name=real_name)

    _make_alias(sys.modules[alias_name], real_spec)
    sys.meta_path.insert(0, _LazyAliasFinder(alias_name, real_name))

"""Lazy drop-in replacement of the ``kubernetes`` SDK.

Importing ``kubernetes`` eagerly loads ~650 OpenAPI client modules (~200-600 ms), even for non-Kubernetes
scenarios. Replace any ``kubernetes`` by ``utils.kubernetes`` in an import, and the real SDK is imported only
when one of its objects is used:

    from utils.kubernetes import client, watch          # lazy
    from utils.kubernetes.stream import stream          # lazy
    from utils.kubernetes.client import V1Pod           # imports the SDK: V1Pod must be the real class

Type checkers and IDEs only see the names imported below, not the submodules, so prefer attribute access
(``client.rest.ApiException``) over submodule imports (``from utils.kubernetes.client.rest import ...``).

See utils/_lazy_import.py for details.
"""

from typing import TYPE_CHECKING

from utils._lazy_import import install_lazy_alias

if TYPE_CHECKING:
    # static analysis and auto-completion see the real SDK
    from kubernetes import client, config, dynamic, leaderelection, stream, utils, watch  # noqa: TID251, F401


install_lazy_alias(__name__, "kubernetes")

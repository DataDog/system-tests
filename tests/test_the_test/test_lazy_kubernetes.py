import subprocess
import sys

from utils import pytest, scenarios
from utils.k8s import _kubernetes as k8s


@scenarios.test_the_test
def test_non_k8s_imports_do_not_load_kubernetes() -> None:
    """Importing core utils and K8s scenario modules must not eagerly import the kubernetes SDK."""
    code = (
        "import sys\n"
        "import utils\n"
        "import utils._context._scenarios\n"
        "import utils.k8s_lib_injection.k8s_cluster_provider\n"
        "import utils.k8s_lib_injection.k8s_weblog\n"
        "import utils.k8s_lib_injection.k8s_datadog_kubernetes\n"
        "import utils.injector_dev.harness\n"
        "assert 'kubernetes' not in sys.modules, 'kubernetes was eagerly imported'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"


@scenarios.test_the_test
def test_lazy_kubernetes_proxy_resolves_real_objects() -> None:
    """Accessing attributes on the lazy proxy loads and exposes the real kubernetes SDK objects."""
    meta = k8s.client.V1ObjectMeta(name="test-pod")
    assert meta.name == "test-pod"
    assert callable(k8s.config.load_kube_config)
    assert callable(k8s.watch.Watch)
    assert callable(k8s.stream)

    with pytest.raises(k8s.client.rest.ApiException) as exc_info:
        raise k8s.client.rest.ApiException(status=404, reason="Not Found")
    assert exc_info.value.status == 404

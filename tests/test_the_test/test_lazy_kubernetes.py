import subprocess
import sys

from utils import scenarios


def _run(code: str) -> None:
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"


@scenarios.test_the_test
def test_non_k8s_imports_do_not_load_kubernetes() -> None:
    """Importing core utils and K8s scenario modules must not eagerly import the kubernetes SDK."""
    _run(
        "import sys\n"
        "import utils\n"
        "import utils._context._scenarios\n"
        "import utils.k8s_lib_injection.k8s_cluster_provider\n"
        "import utils.k8s_lib_injection.k8s_weblog\n"
        "import utils.k8s_lib_injection.k8s_datadog_kubernetes\n"
        "import utils.injector_dev.harness\n"
        "from utils.kubernetes import client, config, watch\n"
        "from utils.kubernetes.client import rest\n"
        "from utils.kubernetes.stream import stream\n"
        "import utils.kubernetes.client.rest\n"
        "assert 'kubernetes' not in sys.modules, 'kubernetes was eagerly imported'\n"
    )


@scenarios.test_the_test
def test_lazy_kubernetes_is_a_drop_in_replacement() -> None:
    """Objects reached through utils.kubernetes are the real kubernetes SDK objects."""
    _run(
        "import utils.kubernetes\n"
        "from utils import kubernetes as k8s\n"
        "from utils.kubernetes import client, stream as stream_module\n"
        "from utils.kubernetes.client.rest import ApiException\n"
        "from utils.kubernetes.client import V1ObjectMeta\n"
        "from utils.kubernetes.stream import stream\n"
        "import kubernetes, kubernetes.stream\n"
        "from kubernetes.client.rest import ApiException as RealApiException\n"
        "assert ApiException is RealApiException\n"
        "assert client.rest.ApiException is RealApiException\n"
        "assert utils.kubernetes.client.rest.ApiException is RealApiException\n"
        "assert V1ObjectMeta is kubernetes.client.V1ObjectMeta\n"
        "assert client.V1ObjectMeta(name='test-pod').name == 'test-pod'\n"
        "assert k8s.config.load_kube_config is kubernetes.config.load_kube_config\n"
        "assert k8s.watch.Watch is kubernetes.watch.Watch\n"
        "assert k8s.__version__ == kubernetes.__version__\n"
        "assert stream_module.portforward is kubernetes.stream.portforward\n"
        # kubernetes.stream.stream is a function shadowing the submodule of the same name
        "assert callable(stream)\n"
        "try:\n"
        "    import utils.kubernetes.does_not_exist\n"
        "except ModuleNotFoundError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('missing submodule was imported')\n"
    )

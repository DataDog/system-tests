from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import json
import base64
import time
from pathlib import Path
from utils._context._image_mirror import mirror_image
from utils._logger import logger
from utils.kubernetes import client, config
from utils.k8s_lib_injection.k8s_command_utils import K8sLibInjectionError, execute_command

# Docker Hub moved the kindest/node:v1.25.3 tag. The K8s scenarios keep this digest.
# The mirror lock copies this digest, not whatever the tag points at now.
KINDEST_NODE_IMAGE = "kindest/node:v1.25.3"
KINDEST_NODE_DIGEST = "sha256:f52781bc0d7a19fb6c405c2af83abfeb311f130707a0e219175677e366cc45d1"


class PrivateRegistryConfig:
    """Configuration for private Docker registry access"""

    # Cache environment variables as class attributes
    _private_docker_registry = os.getenv("PRIVATE_DOCKER_REGISTRY", "")
    _private_docker_registry_user = os.getenv("PRIVATE_DOCKER_REGISTRY_USER", "")
    _private_registry_token = os.getenv("PRIVATE_DOCKER_REGISTRY_TOKEN", "")

    @classmethod
    def get_private_docker_registry(cls) -> str:
        """Get the private Docker registry URL"""
        return cls._private_docker_registry

    @classmethod
    def get_private_docker_registry_user(cls) -> str:
        """Get the private Docker registry user"""
        return cls._private_docker_registry_user

    @classmethod
    def get_private_registry_token(cls) -> str:
        """Get the private registry token"""
        return cls._private_registry_token

    @classmethod
    def is_configured(cls) -> bool:
        """Check if all required fields are configured"""
        return bool(cls._private_docker_registry and cls._private_docker_registry_user and cls._private_registry_token)


class K8sProviderFactory:
    """Use the correct provider specified by Id"""

    def get_provider(self, provider_id: str) -> K8sClusterProvider:
        logger.info(f"Using {provider_id} provider")
        if provider_id == "kind":
            return K8sKindClusterProvider()
        if provider_id == "minikube":
            return K8sMiniKubeClusterProvider()
        if provider_id == "eksremote":
            return K8sEKSRemoteClusterProvider()
        raise ValueError("Not supported provided", provider_id)


class K8sClusterProvider:
    """Common interface for all the providers that will be used to create the k8s cluster."""

    def __init__(self, *, is_local_managed: bool = False) -> None:
        self.is_local_managed = is_local_managed
        self._cluster_info: K8sClusterInfo | None = None

    def configure(self) -> None:
        self.configure_cluster()
        self.configure_networking()
        # self.configure_cluster_api_connection()

    def configure_cluster(self) -> None:
        """Configure the cluster properties"""
        raise NotImplementedError

    def get_cluster_info(self) -> K8sClusterInfo:
        """It should return a K8sClusterInfo object with the cluster information"""
        if self._cluster_info is None:
            raise ValueError("Cluster not configured")
        return self._cluster_info

    def configure_networking(self) -> None:
        """Configure the networking properties for the cluster"""

        if self._cluster_info is None:
            raise ValueError("Cluster not configured")

        self._cluster_info.docker_in_docker = "GITLAB_CI" in os.environ
        self._cluster_info.agent_port = 8126
        self._cluster_info.weblog_port = 18080
        self._cluster_info.internal_agent_port = 8126
        self._cluster_info.internal_weblog_port = 18080
        self._cluster_info.cluster_host_name = "localhost"

    def expose_mocked_backend(self, port: int) -> str:
        """Make the mocked backend, listening on port in the pytest process, reachable from the pods. Returns the host
        (name or IP) they reach it through. To call once the cluster exists
        """
        raise NotImplementedError(f"{type(self).__name__} doesn't support the mocked backend")

    def configure_cluster_api_connection(self) -> None:
        """Configure the k8s cluster api connection"""
        try:
            config.load_kube_config()
        except Exception as e:
            logger.error(f"Error loading kube config: {e}")
            raise

    def ensure_cluster(self) -> None:
        """All local managed clusters should be created here"""
        if self.is_local_managed:
            raise NotImplementedError
        logger.info(
            "Using an external K8s cluster. It should be already running. We are configuring the connection to it."
        )
        self.configure_cluster_api_connection()

    def destroy_cluster(self) -> None:
        # TODO RMM review sleep mode failures on get cluter logs
        if self.is_local_managed:
            raise NotImplementedError
        logger.info("Using an external K8s cluster: Remember to clean up the resources!!")

    def create_spak_service_account(self) -> None:
        """Create service account for launching spark application in k8s"""
        execute_command("kubectl create serviceaccount spark --namespace=default")
        execute_command(
            "kubectl create clusterrolebinding spark-role --clusterrole=edit "
            "--serviceaccount=default:spark --namespace=default"
        )
        if PrivateRegistryConfig.is_configured():
            execute_command(
                'kubectl patch serviceaccount spark -p \'{"imagePullSecrets": [{"name": "private-registry-secret"}]}\' '
                "--namespace=default"
            )

    def _create_secret_to_access_to_internal_registry(self):
        # Create a kubernetes secret to access to the internal registry
        logger.info("Creating ECR secret")
        if not PrivateRegistryConfig.is_configured():
            logger.info("Skipping creation of ECR secret because private registry configuration is not complete")
            return
        try:
            # Create a temporary file with the docker config
            with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp_file:
                docker_config = {
                    "auths": {
                        PrivateRegistryConfig.get_private_docker_registry(): {
                            "auth": base64.b64encode(
                                f"{PrivateRegistryConfig.get_private_docker_registry_user()}:{PrivateRegistryConfig.get_private_registry_token()}".encode()
                            ).decode()
                        }
                    }
                }
                json.dump(docker_config, temp_file)
                temp_file.flush()
                temp_file_path = temp_file.name

            try:
                # Create the secret using the config file in the default namespace
                execute_command(
                    f"kubectl create secret generic private-registry-secret "
                    f"--from-file=.dockerconfigjson={temp_file_path} "
                    f"--type=kubernetes.io/dockerconfigjson "
                    f"--namespace=default",
                    quiet=True,
                )
                logger.info("Successfully created ECR secret")

                # Patch the default service account to use the secret
                execute_command(
                    "kubectl patch serviceaccount default "
                    '-p \'{"imagePullSecrets": [{"name": "private-registry-secret"}]}\' '
                    "--namespace=default"
                )
                logger.info("Successfully patched default service account")
            finally:
                # Clean up the temporary file
                Path(temp_file_path).unlink()
        except Exception as e:
            logger.error(f"Error creating ECR secret: {e!s}")
            raise


class K8sClusterInfo:
    def __init__(
        self, cluster_name: str | None = None, context_name: str | None = None, cluster_template: str | None = None
    ) -> None:
        self.cluster_name = cluster_name
        self.context_name = context_name
        self.cluster_host_name = None
        self.agent_port = None
        self.weblog_port = None
        self.internal_agent_port = None
        self.internal_weblog_port = None
        self.docker_in_docker = False
        self.cluster_template = cluster_template

    def get_agent_port(self) -> int | None:
        if self.docker_in_docker:
            return self.internal_agent_port
        return self.agent_port

    def get_weblog_port(self) -> int | None:
        if self.docker_in_docker:
            return self.internal_weblog_port
        return self.weblog_port

    def core_v1_api(self) -> client.CoreV1Api:
        """Provides de CoreV1Api object (from kubernetes python api) to interact with the k8s cluster"""
        # return client.CoreV1Api(api_client=config.new_client_from_config(context=self.context_name))
        return client.CoreV1Api()

    def apps_api(self) -> client.AppsV1Api:
        """Provides de AppsV1Api object (from kubernetes python api) to interact with the k8s cluster"""
        # return client.AppsV1Api(api_client=config.new_client_from_config(context=self.context_name))
        return client.AppsV1Api()


class K8sMiniKubeClusterProvider(K8sClusterProvider):
    """Provider for Minikube k8s clusters"""

    def __init__(self):
        super().__init__(is_local_managed=True)

    def configure_cluster(self) -> None:
        self._cluster_info = K8sClusterInfo(cluster_name="minikube", context_name="minikube")

    def ensure_cluster(self) -> None:
        logger.info("Ensuring MiniKube cluster")
        execute_command("minikube start --driver docker --ports 18080:18080 --ports 8126:8126")
        execute_command("minikube status")

        # We need to configure the api after create the cluster
        self.configure_cluster_api_connection()

        # Wait for the cluster to be ready
        time.sleep(10)
        logs = execute_command("kubectl get serviceaccounts ", logfile="serviceaccounts.log")
        logger.info(f"Service accounts logs: {logs}")
        # Method to create a kubernetes secret to access to the internal registry
        if PrivateRegistryConfig.is_configured():
            self._create_secret_to_access_to_internal_registry()

    def expose_mocked_backend(self, port: int) -> str:  # noqa: ARG002
        # minikube resolves it to the docker host, in the node and in CoreDNS. It only redirects the DNS port of the
        # docker host to the docker DNS, unlike kind
        return "host.minikube.internal"

    def destroy_cluster(self) -> None:
        logger.info("Destroying MiniKube cluster")
        execute_command("minikube delete")


class K8sEKSRemoteClusterProvider(K8sClusterProvider):
    """Provider for remote EKS k8s clusters. The remote cluster should be already running
    and the kubeconfig should be available in the environment and the context should be set
    Remember to execute the scenario using aws-vault
    https://datadoghq.atlassian.net/wiki/spaces/TS/pages/2295038121/Creating+EKS+Cluster+Sandboxes
    """

    def __init__(self):
        super().__init__(is_local_managed=False)

    def configure_cluster(self) -> None:
        self._cluster_info = K8sClusterInfo(
            cluster_name="montero2Sandbox.us-east-1.eksctl.io",
            context_name="roberto.montero@datadoghq.com@montero2Sandbox.us-east-1.eksctl.io",
        )

    def configure_networking(self) -> None:
        """Configure the networking properties for the cluster"""

        if self._cluster_info is None:
            raise ValueError("Cluster not configured")

        self._cluster_info.docker_in_docker = "GITLAB_CI" in os.environ
        self._cluster_info.agent_port = 8126
        self._cluster_info.weblog_port = 18080
        self._cluster_info.internal_agent_port = 8126
        self._cluster_info.internal_weblog_port = 18080
        self._cluster_info.cluster_host_name = None

    def configure_cluster_api_connection(self) -> None:
        """Configure the k8s cluster api connection"""
        try:
            # Update context name
            # Current context name is like:
            # "arn:aws:eks:us-east-1:601427279990:cluster/lib-injection-testing-eks-sandbox"
            # I only take "lib-injection-testing-eks-sandbox"
            _arn, cluster_context = execute_command("kubectl config current-context").split("/")
            current_context_name = cluster_context.strip()

            ##weird: There is other context like: user@email.com@lib-injection-testing-eks-sandbox.us-east-1.eksctl.io
            self._cluster_info.context_name = self.execute_piped_command(
                "kubectl config get-contexts |  awk '{if ($1 ~ \"@" + current_context_name + "\") print $1}'"
            )
            logger.info("Configuring k8s cluster api connection, for context: " + self._cluster_info.context_name)

            # Update cluster name. Like: "lib-injection-testing-eks-sandbox.us-east-1.eksctl.io"
            self._cluster_info.cluster_name = execute_command(
                "kubectl config view -o jsonpath=\"{.contexts[?(@.name=='"
                + self._cluster_info.context_name
                + "')].context.cluster}\""
            ).strip()
            logger.info("Configuring k8s cluster api connection, for cluster: " + self._cluster_info.cluster_name)

            # We need to external IP to access to the test agent and the weblog
            # (You should open manually the ports 8126 and 18080 in the aws security group before)
            self._cluster_info.cluster_host_name = execute_command(
                "kubectl get nodes --output jsonpath=\"{.items[0].status.addresses[?(@.type=='ExternalIP')].address}\""
            )
            logger.info(
                "Configuring k8s cluster api connection, for cluster host name: " + self._cluster_info.cluster_host_name
            )

            token = self.get_token(self._cluster_info.cluster_name)

            configuration = client.Configuration()

            # Set Cluster endpoint
            cluster_server_endpoint = execute_command(
                'kubectl config view --minify --output jsonpath="{.clusters[*].cluster.server}"'
            )
            logger.info(f"Cluster server endpoint: {cluster_server_endpoint}")

            configuration.host = cluster_server_endpoint
            configuration.verify_ssl = False
            configuration.debug = False  # Set true if you need more info (related with connection to the k8s cluster)
            configuration.api_key["authorization"] = "Bearer " + token
            configuration.assert_hostname = True
            configuration.verify_ssl = False
            client.Configuration.set_default(configuration)
            logger.info("kube config loaded")

        except Exception as e:
            logger.error(f"Error loading kube config: {e}")
            raise

    def execute_piped_command(self, command: str) -> str:
        # awk_comm = 'kubectl config get-contexts |  awk \'{if ($1 ~ "@lib-injection-testing-eks-sandbox") print $1}\''
        p2 = subprocess.Popen(command, stdout=subprocess.PIPE, shell=True)  # noqa: S602
        res, _err = p2.communicate()
        return res.decode("utf-8").strip()

    def get_token(self, cluster_name: str) -> str:
        # From cluster name like: "lib-injection-testing-eks-sandbox.us-east-1.eksctl.io"
        # I only take "lib-injection-testing-eks-sandbox"
        cluster_min_name = cluster_name.split(".")[0]
        token = execute_command(f"aws-iam-authenticator token -i {cluster_min_name} --token-only")
        return token.strip()


class K8sKindClusterProvider(K8sClusterProvider):
    """Provider for kind k8s clusters"""

    def __init__(self):
        super().__init__(is_local_managed=True)

    def configure_cluster(self) -> None:
        self._cluster_info = K8sClusterInfo(
            cluster_name="lib-injection-testing",
            context_name="kind-lib-injection-testing",
            cluster_template="utils/k8s_lib_injection/resources/kind-config-template.yaml",
        )

    def configure_networking(self) -> None:
        """Configure the networking properties for the cluster"""

        if self._cluster_info is None:
            raise ValueError("Cluster not configured")

        self._cluster_info.docker_in_docker = "GITLAB_CI" in os.environ
        self._cluster_info.agent_port = 8127
        self._cluster_info.weblog_port = 18081
        self._cluster_info.internal_agent_port = 8126
        self._cluster_info.internal_weblog_port = 18080
        self._cluster_info.cluster_host_name = "localhost"

    def ensure_cluster(self) -> None:
        logger.info("Ensuring kind cluster")
        node_image = mirror_image(KINDEST_NODE_IMAGE)
        if node_image == KINDEST_NODE_IMAGE:
            node_image = f"{KINDEST_NODE_IMAGE}@{KINDEST_NODE_DIGEST}"
        kind_command = (
            "kind create cluster "
            f"--image={node_image} "
            f"--name {self.get_cluster_info().cluster_name} "
            f"--config {self.get_cluster_info().cluster_template} --wait 1m"
        )

        if "GITLAB_CI" in os.environ:
            # Kind needs to run in bridge network to communicate with the internet: https://github.com/DataDog/buildenv/blob/master/cookbooks/dd_firewall/templates/rules.erb#L96
            new_env = os.environ.copy()
            new_env["KIND_EXPERIMENTAL_DOCKER_NETWORK"] = "bridge"
            execute_command(kind_command, subprocess_env=new_env)

            self._setup_kind_in_gitlab()
        else:
            execute_command(kind_command)
        # Method to create a kubernetes secret to access to the internal registry
        if PrivateRegistryConfig.is_configured():
            self._create_secret_to_access_to_internal_registry()

        # We need to configure the api after create the cluster
        self.configure_cluster_api_connection()

    def expose_mocked_backend(self, port: int) -> str:
        cluster_info = self.get_cluster_info()
        if cluster_info.docker_in_docker:
            # In GitLab, the kind node is a sibling of the build container on the default bridge network (see
            # _setup_kind_in_gitlab), where network aliases don't work: use the IP of the build container on the
            # route to the node. No packet is sent, connecting an UDP socket only selects the source address
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((cluster_info.cluster_host_name, 6443))
                host = sock.getsockname()[0]
            logger.info(f"Pods reach the mocked backend through {host}")
            return host

        # Locally, the docker host is host.docker.internal (Docker Desktop, colima), else the gateway of the node
        # (Linux). The kind node picks it the same way to serve the docker DNS to the pods: it redirects all the TCP and
        # UDP traffic sent to it to the docker DNS. Exclude the port of the mocked backend from this redirection
        node = f"{cluster_info.cluster_name}-control-plane"
        candidates = execute_command(
            f"docker exec {node} sh -c "
            '\'getent ahostsv4 host.docker.internal | head -n1 | cut -d" " -f1; '
            'ip -4 route show default | cut -d" " -f3\''
        )
        if not candidates or not candidates.split():
            raise K8sLibInjectionError(f"Unable to find the docker host from the kind node {node}")
        host = candidates.split()[0]
        execute_command(
            f"docker exec {node} sh -c "
            f"'iptables -t nat -n -L DOCKER_OUTPUT > /dev/null 2>&1 || exit 0; "
            f"iptables -t nat -I DOCKER_OUTPUT -d {host} -p tcp --dport {port} -j RETURN'"
        )
        logger.info(f"Pods reach the mocked backend through {host}")
        return host

    def destroy_cluster(self) -> None:
        logger.info("Destroying kind cluster")
        try:
            execute_command(f"kind delete cluster --name {self.get_cluster_info().cluster_name}")
            execute_command(f"docker rm -f {self.get_cluster_info().cluster_name}-control-plane")
        except Exception as e:
            logger.error(f"Error destroying the cluster: {e}")

    def _setup_kind_in_gitlab(self) -> None:
        # The build runs in a docker container:
        #    - Docker commands are forwarded to the host.
        #    - The kind container is a sibling to the build container
        # Three things need to happen
        # 1) The kind container needs to be in the bridge network to communicate with the internet:
        #    done in _ensure_cluster()
        # 2) Kube config needs to be altered to use the correct IP of the control plane server
        # 3) The internal ports needs to be used rather than external ports:
        #    handled in get_agent_port() and get_weblog_port()
        control_plane_container = f"{self.get_cluster_info().cluster_name}-control-plane"
        correct_control_plane_ip = execute_command(
            f"docker container inspect {control_plane_container} "
            "--format '{{.NetworkSettings.Networks.bridge.IPAddress}}'"
        ).strip()
        if not correct_control_plane_ip:
            raise K8sLibInjectionError("Unable to find correct control plane IP")
        logger.debug(f"[setup_kind_in_gitlab] correct_control_plane_ip: {correct_control_plane_ip}")

        control_plane_address_in_config = execute_command(
            f"docker container inspect {control_plane_container} "
            '--format \'{{index .NetworkSettings.Ports "6443/tcp" 0 "HostIp"}}'
            ':{{index .NetworkSettings.Ports "6443/tcp" 0 "HostPort"}}\''
        ).strip()
        if not control_plane_address_in_config:
            raise K8sLibInjectionError("Unable to find control plane address from config")
        logger.debug(f"[setup_kind_in_gitlab] control_plane_address_in_config: {control_plane_address_in_config}")

        # Replace server config with dns name + internal port
        kube_config_path = f"{os.environ['HOME']}/.kube/config"
        execute_command(
            f"sed -i -e 's/{control_plane_address_in_config}/{correct_control_plane_ip}:6443/g' {kube_config_path}"
        )

        self.get_cluster_info().cluster_host_name = correct_control_plane_ip

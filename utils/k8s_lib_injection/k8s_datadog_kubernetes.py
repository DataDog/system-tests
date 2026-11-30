from __future__ import annotations

import os
import time
import yaml
from http import HTTPStatus
from pathlib import Path
from utils.k8s._kubernetes import client, watch
from utils._logger import logger
from utils.k8s_lib_injection.k8s_command_utils import (
    K8sLibInjectionError,
    helm_add_repo,
    helm_install_chart,
    execute_command,
)
from utils.k8s_lib_injection.k8s_logger import k8s_logger
from retry import retry
from utils.k8s_lib_injection.k8s_cluster_provider import PrivateRegistryConfig, K8sClusterInfo

# Constant for the private registry secret name used across namespaces
# This is the name of a Kubernetes secret resource, not a password
PRIVATE_REGISTRY_SECRET_NAME = "private-registry-secret"  # noqa: S105


class K8sDatadog:
    def __init__(self, output_folder: str) -> None:
        self.output_folder = output_folder

    def configure(
        self,
        k8s_cluster_info: K8sClusterInfo,
        dd_cluster_feature: dict[str, str] | None = None,
        *,
        dd_cluster_uds: bool | None = None,
        dd_cluster_img: str | None = None,
        api_key: str | None = None,
        app_key: str | None = None,
        helm_chart_version: str | None = None,
        helm_chart_operator_version: str | None = None,
    ) -> None:
        """api_key and app_key: credentials of the agents deployed by the operator"""
        self.k8s_cluster_info = k8s_cluster_info
        self.dd_cluster_feature = dd_cluster_feature or {}
        self.dd_cluster_uds = dd_cluster_uds
        self.dd_cluster_img = dd_cluster_img
        self.api_key = api_key
        self.app_key = app_key
        self.helm_chart_version = helm_chart_version
        self.helm_chart_operator_version = helm_chart_operator_version
        # URL of the mocked backend, as seen from the pods: the agents deployed by the operator send their payloads
        # to it. Set once the mocked backend runs
        self.backend_url: str | None = None
        logger.info(f"K8sDatadog configured with cluster: {self.k8s_cluster_info.cluster_name}")

    def _ensure_namespace_exists(self, namespace: str) -> None:
        """Creates the namespace if it doesn't exist."""
        try:
            self.k8s_cluster_info.core_v1_api().read_namespace(name=namespace)
            logger.info(f"Namespace '{namespace}' already exists")
        except client.rest.ApiException as e:
            if e.status == HTTPStatus.NOT_FOUND:
                logger.info(f"Creating namespace '{namespace}'")
                ns = client.V1Namespace(metadata=client.V1ObjectMeta(name=namespace))
                self.k8s_cluster_info.core_v1_api().create_namespace(body=ns)
                logger.info(f"Namespace '{namespace}' created successfully")
            else:
                raise

    def _copy_ecr_secret_to_namespace(self, namespace: str) -> None:
        """Copies the private-registry-secret from default namespace to target namespace.

        The ECR secret is initially created in the default namespace by the cluster provider.
        When using a private registry for cluster-agent images, we need the secret to be
        available in the target namespace (e.g., datadog) for pods to pull images.
        """
        secret_name = PRIVATE_REGISTRY_SECRET_NAME
        try:
            # Check if secret already exists in target namespace
            self.k8s_cluster_info.core_v1_api().read_namespaced_secret(name=secret_name, namespace=namespace)
            logger.info(f"Secret '{secret_name}' already exists in namespace '{namespace}'")
        except client.rest.ApiException as e:
            if e.status == HTTPStatus.NOT_FOUND:
                # Secret doesn't exist in target namespace, copy it from default
                logger.info(f"Copying secret '{secret_name}' from 'default' to '{namespace}' namespace")
                try:
                    source_secret = self.k8s_cluster_info.core_v1_api().read_namespaced_secret(
                        name=secret_name, namespace="default"
                    )
                    # Create a new secret with the same data in the target namespace
                    new_secret = client.V1Secret(
                        metadata=client.V1ObjectMeta(name=secret_name, namespace=namespace),
                        data=source_secret.data,
                        type=source_secret.type,
                    )
                    self.k8s_cluster_info.core_v1_api().create_namespaced_secret(namespace=namespace, body=new_secret)
                    logger.info(f"Successfully copied secret '{secret_name}' to namespace '{namespace}'")
                except client.rest.ApiException as copy_error:
                    logger.error(f"Failed to copy secret: {copy_error}")
                    raise
            else:
                raise

    def deploy_test_agent(self, namespace: str = "datadog") -> None:
        """Installs the test agent pod."""

        logger.info(f"[Test agent] Deploying Datadog test agent on the cluster: {self.k8s_cluster_info.cluster_name}")

        self._ensure_namespace_exists(namespace)

        container = client.V1Container(
            name="trace-agent",
            image="ghcr.io/datadog/dd-apm-test-agent/ddapm-test-agent:v1.67.0",
            image_pull_policy="Always",
            ports=[client.V1ContainerPort(container_port=8126, host_port=8126, name="traceport", protocol="TCP")],
            command=["ddapm-test-agent"],
            env=[
                client.V1EnvVar(name="SNAPSHOT_CI", value="0"),
                client.V1EnvVar(name="PORT", value="8126"),
                client.V1EnvVar(name="DD_APM_RECEIVER_SOCKET", value="/var/run/datadog/apm.socket"),
                client.V1EnvVar(name="LOG_LEVEL", value="DEBUG"),
                client.V1EnvVar(
                    name="ENABLED_CHECKS", value="trace_count_header,meta_tracer_version_header,trace_content_length"
                ),
            ],
            volume_mounts=[client.V1VolumeMount(mount_path="/var/run/datadog", name="datadog")],
            readiness_probe=client.V1Probe(
                initial_delay_seconds=1,
                period_seconds=2,
                timeout_seconds=10,
                success_threshold=1,
                tcp_socket=client.V1TCPSocketAction(port=8126),
            ),
            liveness_probe=client.V1Probe(
                initial_delay_seconds=15,
                period_seconds=15,
                timeout_seconds=10,
                success_threshold=1,
                failure_threshold=12,
                tcp_socket=client.V1TCPSocketAction(port=8126),
            ),
        )
        # Template
        template = client.V1PodTemplateSpec(
            metadata=client.V1ObjectMeta(labels={"app": "datadog"}),
            spec=client.V1PodSpec(
                containers=[container],
                dns_policy="ClusterFirst",
                node_selector={"kubernetes.io/os": "linux"},
                restart_policy="Always",
                scheduler_name="default-scheduler",
                security_context=client.V1PodSecurityContext(run_as_user=0),
                termination_grace_period_seconds=30,
                volumes=[
                    client.V1Volume(
                        name="datadog",
                        host_path=client.V1HostPathVolumeSource(path="/var/run/datadog", type="DirectoryOrCreate"),
                    )
                ],
            ),
        )
        # Spec
        spec = client.V1DaemonSetSpec(
            selector=client.V1LabelSelector(match_labels={"app": "datadog"}), template=template
        )
        # DaemonSet
        daemonset = client.V1DaemonSet(
            api_version="apps/v1", kind="DaemonSet", metadata=client.V1ObjectMeta(name="datadog"), spec=spec
        )
        self.k8s_cluster_info.apps_api().create_namespaced_daemon_set(namespace=namespace, body=daemonset)

        self.wait_for_test_agent(namespace)
        logger.info("[Test agent] Daemonset created")

    def deploy_datadog_cluster_agent(self, host_log_folder: str, namespace: str = "datadog") -> None:
        """Installs the Datadog Cluster Agent via helm for manual library injection testing.
        We enable the admission controller and wait for the datdog cluster to be ready.
        The Datadog Admission Controller is an important piece of the Datadog Cluster Agent.
        The main benefit of the Datadog Admission Controller is to simplify your life when it comes to
        configure your application Pods.
        Datadog Admission Controller is a Mutating Admission Controller type because it mutates,
        or changes, the pods configurations.
        """

        logger.info("[Deploy datadog cluster] Deploying Datadog Cluster Agent with Admission Controler")

        # Ensure namespace exists and copy ECR secret if using private registry
        self._ensure_namespace_exists(namespace)
        if PrivateRegistryConfig.is_configured():
            self._copy_ecr_secret_to_namespace(namespace)

        operator_file = "utils/k8s_lib_injection/resources/helm/datadog-helm-chart-values.yaml"
        if self.dd_cluster_uds:
            logger.info("[Deploy datadog cluster] Using UDS")
            operator_file = "utils/k8s_lib_injection/resources/helm/datadog-helm-chart-values-uds.yaml"

        logger.info("[Deploy datadog cluster] Configuring helm repository")
        helm_add_repo("datadog", "https://helm.datadoghq.com", self.k8s_cluster_info, update=True)

        logger.info(f"[Deploy datadog cluster]helm install datadog with config file [{operator_file}]")

        # Add the cluster agent tag version
        image_ref, tag = split_docker_image(self.dd_cluster_img)
        self.dd_cluster_feature["clusterAgent.image.tag"] = tag
        self.dd_cluster_feature["clusterAgent.image.repository"] = image_ref
        if PrivateRegistryConfig.is_configured():
            self.dd_cluster_feature["clusterAgent.image.pullSecrets[0].name"] = "private-registry-secret"
        self.dd_cluster_feature["datadog.operator.enabled"] = "false"  # Disable the operator
        helm_install_chart(
            host_log_folder,
            self.k8s_cluster_info,
            "datadog",
            "datadog/datadog",
            value_file=operator_file,
            set_dict=self.dd_cluster_feature,
            namespace=namespace,
            chart_version=self.helm_chart_version,  # Use configured helm chart version
        )

        logger.info("[Deploy datadog cluster] Waiting for the cluster to be ready")
        self._wait_for_cluster_agent_ready(namespace)
        self._wait_for_daemonset_ready("datadog-csi-driver-node-server", namespace)

    def deploy_datadog_operator(self, host_log_folder: str, namespace: str = "datadog") -> None:
        """Datadog Operator is a Kubernetes Operator that enables you to deploy and configure the Datadog
        Agent in a Kubernetes environment.
        By using the Datadog Operator, you can use a single Custom Resource Definition (CRD) to deploy
        the node-based Agent, the Datadog Cluster Agent, and Cluster check runners.
        """
        logger.info("[Deploy datadog operator] Configuring helm repository")

        # Ensure namespace exists and copy ECR secret if using private registry
        self._ensure_namespace_exists(namespace)
        if PrivateRegistryConfig.is_configured():
            self._copy_ecr_secret_to_namespace(namespace)
        helm_add_repo("datadog", "https://helm.datadoghq.com", self.k8s_cluster_info, update=True)
        helm_install_chart(
            host_log_folder,
            self.k8s_cluster_info,
            "my-datadog-operator",
            "datadog/datadog-operator",
            value_file=None,
            set_dict={},
            timeout=None,
            namespace=namespace,
            chart_version=self.helm_chart_operator_version,  # Use configured helm chart operator version
        )
        logger.info("[Deploy datadog operator] the operator is ready")
        logger.info("[Deploy datadog operator] Create the operator secrets")
        execute_command(
            "kubectl create secret generic datadog-secret "
            f"--from-literal api-key={self.api_key} "
            f"--from-literal app-key={self.app_key} "
            f"--namespace={namespace}"
        )
        # Configure cluster agent image on the operator file
        assert self.backend_url, "The mocked backend URL is not set: the agents would send to the real backend"
        operator_config_file = add_cluster_agent_img_operator_yaml(
            self.dd_cluster_img, self.output_folder, backend_url=self.backend_url
        )

        # helm doesn't wait for the CRD that the operator chart installs: it may not be served yet
        execute_command("kubectl wait --for condition=established --timeout=60s crd/datadogagents.datadoghq.com")
        logger.info(f"[Deploy datadog operator] Create the operator custom resource from file {operator_config_file}")
        execute_command(f"kubectl apply -f {operator_config_file} --namespace={namespace}")
        logger.info("[Deploy datadog operator] Waiting for the cluster to be ready")
        self._wait_for_cluster_agent_ready(namespace, label_selector="agent.datadoghq.com/component=cluster-agent")
        self._wait_for_daemonset_ready("datadog-csi-driver-node-server", namespace)

    def _wait_for_daemonset_ready(self, name: str, namespace: str) -> None:
        daemonset_status = None
        for _ in range(20):
            daemonsets = self.k8s_cluster_info.apps_api().list_namespaced_daemon_set(
                namespace=namespace, field_selector=f"metadata.name={name}"
            )
            daemonset_status = next(iter(daemonsets.items), None)
            if (
                daemonset_status is not None
                and daemonset_status.status.number_ready == daemonset_status.status.desired_number_scheduled > 0
            ):
                logger.info(f"DaemonSet {name} is ready")
                return
            time.sleep(5)

        raise K8sLibInjectionError(f"DaemonSet {name} not ready. Last status: {daemonset_status}")

    def wait_for_test_agent(self, namespace: str) -> None:
        """Waits for the test agent to be ready."""
        self._wait_for_daemonset_ready("datadog", namespace)
        w = watch.Watch()
        for event in w.stream(
            func=self.list_namespaced_pod,
            namespace=namespace,
            label_selector="app=datadog",
            timeout_seconds=60,
        ):
            if "status" in event["object"] and event["object"]["status"]["phase"] == "Running":
                w.stop()
                logger.info("Datadog test agent started!")
                break

    @retry(delay=1, tries=5)
    def list_namespaced_pod(self, namespace: str, **kwargs: object) -> client.V1PodList:
        """Necessary to retry the list_namespaced_pod call in case of error (used by watch stream)"""
        return self.k8s_cluster_info.core_v1_api().list_namespaced_pod(namespace, **kwargs)

    def _wait_for_cluster_agent_ready(self, namespace: str, label_selector: str = "app=datadog-cluster-agent") -> None:
        cluster_agent_status = None
        datadog_cluster_name = None

        for _ in range(20):
            try:
                pods = self.k8s_cluster_info.core_v1_api().list_namespaced_pod(namespace, label_selector=label_selector)
                datadog_cluster_name = pods.items[0].metadata.name if pods.items else None
                cluster_agent_status = None
                if datadog_cluster_name:
                    cluster_agent_status = self.k8s_cluster_info.core_v1_api().read_namespaced_pod_status(
                        name=datadog_cluster_name, namespace=namespace
                    )
                if (
                    cluster_agent_status
                    and cluster_agent_status.status.phase == "Running"
                    and cluster_agent_status.status.container_statuses[0].ready is True
                ):
                    logger.info("[status cluster agent] Cluster agent datadog running!")
                    time.sleep(5)
                    return
            except Exception as e:
                logger.info(f"Error waiting for cluster agent: {e}")
            time.sleep(5)

        logger.error(f"Cluster agent not created. Last status: {cluster_agent_status}")
        if datadog_cluster_name:
            cluster_agent_logs = self.k8s_cluster_info.core_v1_api().read_namespaced_pod_log(
                name=datadog_cluster_name, namespace=namespace
            )
            logger.error(f"Cluster agent logs: {cluster_agent_logs}")
        raise K8sLibInjectionError("Cluster agent not created")

    def export_debug_info(self, namespace: str) -> None:
        """Exports debug information for the test agent and the cluster_agent.
        We shouldn't raise any exception here, we just log the errors.
        """
        # Export all kind cluster logs
        try:
            if "kind" in self.k8s_cluster_info.context_name:
                execute_command(f"kind export logs {self.output_folder}/ --name {self.k8s_cluster_info.cluster_name}")
        except Exception as e:
            logger.error(f"Error exporting kind logs: {e}")

        # Get all pods
        ret = self.k8s_cluster_info.core_v1_api().list_namespaced_pod(namespace, watch=False)
        if ret is not None:
            for i in ret.items:
                k8s_logger(self.output_folder, "get.pods").info(
                    f"{i.status.pod_ip}\t{i.metadata.namespace}\t{i.metadata.name}"
                )
                execute_command(
                    f"kubectl get event --field-selector involvedObject.name={i.metadata.name}",
                    logfile=f"{self.output_folder}/{i.metadata.name}_events.log",
                )

        # Get all deployments
        deployments = self.k8s_cluster_info.apps_api().list_deployment_for_all_namespaces()
        if deployments is not None:
            for deployment in deployments.items:
                k8s_logger(self.output_folder, "get.deployments").info(deployment)

        # Cluster logs, admission controller
        try:
            # Daemonset describe
            api_response = self.k8s_cluster_info.apps_api().read_namespaced_daemon_set(
                name="datadog", namespace=namespace
            )
            k8s_logger(self.output_folder, "daemon.set.describe").info(api_response)

            pods = self.k8s_cluster_info.core_v1_api().list_namespaced_pod(
                namespace, label_selector="app=datadog-cluster-agent"
            )
            assert len(pods.items) > 0, "No pods found for app datadog-cluster-agent"
            api_response = self.k8s_cluster_info.core_v1_api().read_namespaced_pod_log(
                name=pods.items[0].metadata.name, namespace=namespace
            )
            k8s_logger(self.output_folder, "datadog-cluster-agent").info(api_response)

            # Export: Telemetry datadog-cluster-agent
            execute_command(
                f"kubectl exec -it {pods.items[0].metadata.name} -- agent telemetry ",
                logfile=f"{self.output_folder}/{pods.items[0].metadata.name}_telemetry.log",
            )

            # Export: Status datadog-cluster-agent
            # Sometimes this command fails. Ignore this error
            execute_command(
                f"kubectl exec -it {pods.items[0].metadata.name} -- agent status || true ",
                logfile=f"{self.output_folder}/{pods.items[0].metadata.name}_status.log",
            )
        except Exception as e:
            logger.error(f"Error exporting datadog-cluster-agent logs: {e}")


def split_docker_image(image_reference: str) -> tuple[str, str]:
    if ":" in image_reference:
        reference, tag = image_reference.rsplit(":", 1)
    else:
        reference, tag = image_reference, None
    return reference, tag


def add_cluster_agent_img_operator_yaml(image_tag: str, output_directory: str, backend_url: str) -> str:
    """backend_url: URL of the mocked backend the agents send their payloads to"""
    operator_template = "utils/k8s_lib_injection/resources/operator/datadog-operator.yaml"
    # Read the input YAML file
    with open(operator_template) as file:
        yaml_data = yaml.safe_load(file)

    # Override the operator spec for cluster image
    yaml_data["spec"]["override"] = {}
    yaml_data["spec"]["override"]["clusterAgent"] = {}
    cluster_agent_image_spec = {"name": image_tag}
    if PrivateRegistryConfig.is_configured():
        cluster_agent_image_spec["pullSecrets"] = [{"name": "private-registry-secret"}]

    yaml_data["spec"]["override"]["clusterAgent"]["image"] = cluster_agent_image_spec

    # The operator sets DD_DD_URL on every agent from global.endpoint.url, but the trace agent doesn't derive its
    # intake from it. Same variables as the AWS SSI provisions use for the mocked backend
    yaml_data["spec"]["global"]["endpoint"] = {"url": backend_url}
    yaml_data["spec"]["override"]["nodeAgent"] = {
        "env": [
            {"name": "DD_APM_DD_URL", "value": backend_url},
            {"name": "DD_APM_PROFILING_DD_URL", "value": f"{backend_url}/api/v2/profile"},
        ]
    }

    # Construct the output file path (the folder should already exist)
    output_file = os.path.join(output_directory, Path(operator_template).name)

    # Write the modified YAML to the new file
    with open(output_file, "w") as file:
        yaml.dump(yaml_data, file, default_flow_style=False, encoding="utf-8")

    return output_file

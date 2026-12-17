import random
import string

import pytest

from utils._context.containers import (
    ElasticMQContainer,
    LocalstackContainer,
    LocalstackKinesisContainer,
    KafkaContainer,
    RabbitMqContainer,
    PostgresContainer,
    CassandraContainer,
    MongoContainer,
    MsSqlServerContainer,
    MySqlContainer,
)
from utils._context.constants import WeblogCategory

from ._core import EndToEndScenario, scenario_groups


def _get_unique_id(host_log_folder: str, *, replay: bool) -> str:
    # as this Id will be used to get data published in AWS, it must be unique
    # and to be able to be used in replay mode, it must be saved in a file

    replay_file = f"{host_log_folder}/unique_id.txt"

    if replay:
        with open(replay_file, encoding="utf-8") as f:
            unique_id = f.read()
    else:
        # pick a statistically unique id for the scenario
        unique_id = "".join(random.choices(string.hexdigits, k=16))
        with open(replay_file, "w", encoding="utf-8") as f:
            f.write(unique_id)

    return unique_id


class Integrations(EndToEndScenario):
    """Spawns tracer, agent, and a full set of database. Test the integrations of those databases with tracers"""

    def __init__(self) -> None:
        super().__init__(
            "INTEGRATIONS",
            weblog_env={
                "DD_DATA_STREAMS_ENABLED": "true",
                "DD_DBM_PROPAGATION_MODE": "full",
                "DD_EXPERIMENTAL_PROPAGATE_PROCESS_TAGS_ENABLED": "false",
                "AWS_ACCESS_KEY_ID": "my-access-key",
                "AWS_SECRET_ACCESS_KEY": "my-access-key",
                "DD_TRACE_INFERRED_PROXY_SERVICES_ENABLED": "true",
                "SYSTEM_TESTS_AWS_URL": "http://localstack-main:4566",
                "DD_IAST_CONTEXT_MODE": "GLOBAL",
                "INCLUDE_OTEL_DROP_IN": "true",
                "DD_TRACE_OTEL_ENABLED": "1",
            },
            other_weblog_containers=(
                ElasticMQContainer,
                LocalstackContainer,
                PostgresContainer,
                CassandraContainer,
                MongoContainer,
                KafkaContainer,
                RabbitMqContainer,
                MsSqlServerContainer,
                MySqlContainer,
            ),
            scenario_groups=[scenario_groups.integrations, scenario_groups.appsec, scenario_groups.essentials],
            weblog_categories=[WeblogCategory.dd_trace],
        )

    def configure(self, config: pytest.Config):
        super().configure(config)
        self.unique_id = _get_unique_id(self.host_log_folder, replay=self.replay)


class DbmDynamicServiceScenario(EndToEndScenario):
    """Verifies DD_DBM_PROPAGATION_MODE=dynamic_service injects ddsh into SQL comments and sets _dd.propagated_hash
    on SQL spans with the same value.
    """

    def __init__(self) -> None:
        super().__init__(
            "DBM_DYNAMIC_SERVICE",
            weblog_env={
                "DD_DBM_PROPAGATION_MODE": "dynamic_service",
            },
            other_weblog_containers=(PostgresContainer,),
            scenario_groups=[scenario_groups.integrations],
            weblog_categories=[WeblogCategory.dd_trace],
        )


class AWSIntegrationsScenario(EndToEndScenario):
    """Spawns tracer, and agent. Test AWS integrations."""

    unique_id: str = ""

    def __init__(self) -> None:
        super().__init__(
            "INTEGRATIONS_AWS",
            weblog_env={
                "DD_TRACE_API_VERSION": "v0.4",
                "AWS_ACCESS_KEY_ID": "my-access-key",
                "AWS_SECRET_ACCESS_KEY": "my-access-key",
                "SYSTEM_TESTS_AWS_URL": "http://localstack-main:4566",
                "DD_EXPERIMENTAL_PROPAGATE_PROCESS_TAGS_ENABLED": "false",
            },
            other_weblog_containers=(ElasticMQContainer, LocalstackKinesisContainer),
            scenario_groups=[scenario_groups.integrations, scenario_groups.essentials],
            weblog_categories=[WeblogCategory.dd_trace],
        )

    def configure(self, config: pytest.Config):
        super().configure(config)
        self.unique_id = _get_unique_id(self.host_log_folder, replay=self.replay)


class CrossedTracingLibraryScenario(EndToEndScenario):
    """Spawns a buddy for each supported language of APM, requires AWS authentication."""

    unique_id: str = ""

    def __init__(self) -> None:
        super().__init__(
            "CROSSED_TRACING_LIBRARIES",
            include_buddies=True,
            weblog_env={
                "SYSTEM_TESTS_AWS_URL": "http://localstack-main:4566",
                "SYSTEM_TESTS_AWS_SQS_URL": "http://elasticmq:9324",
            },
            other_weblog_containers=(
                ElasticMQContainer,
                LocalstackKinesisContainer,
                RabbitMqContainer,
                KafkaContainer,
            ),
            scenario_groups=[scenario_groups.integrations, scenario_groups.essentials],
            weblog_categories=[WeblogCategory.dd_trace],
        )

    def configure(self, config: pytest.Config):
        super().configure(config)
        self.unique_id = _get_unique_id(self.host_log_folder, replay=self.replay)

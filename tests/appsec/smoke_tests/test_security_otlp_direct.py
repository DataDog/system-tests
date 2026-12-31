# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

"""Run the native AAP smoke contracts with OTLP exported directly to Datadog OTLP intake."""

from tests.appsec.smoke_tests.utils import (
    BaseAiGuardSmokeTests,
    BaseApiSecuritySmokeTests,
    BaseIastSmokeTests,
    BaseRaspSmokeTests,
    BaseThreatsSmokeTests,
    BaseUserEventsSmokeTests,
    assert_direct_otlp_export,
)
from utils import features, pytest, scenarios


@pytest.fixture(autouse=True)
def _require_direct_otlp_export(request: pytest.FixtureRequest) -> None:
    assert_direct_otlp_export(request.instance.r)


@features.security_events_metadata
@features.support_in_app_waf_metrics_report
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_Threats(BaseThreatsSmokeTests):
    pass


@features.rasp_local_file_inclusion
@features.rasp_server_side_request_forgery
@features.rasp_sql_injection
@features.rasp_shell_injection
@features.rasp_stack_trace
@features.rasp_span_tags
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_Rasp(BaseRaspSmokeTests):
    pass


@features.api_security_schemas
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_ApiSecurity(BaseApiSecuritySmokeTests):
    pass


@features.iast_sink_path_traversal
@features.iast_stack_trace
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_Iast(BaseIastSmokeTests):
    pass


@features.user_monitoring
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_UserEvents(BaseUserEventsSmokeTests):
    pass


@features.ai_guard
@scenarios.security_smoke_otlp_direct
class Test_SecuritySmokeOtlpDirect_AiGuard(BaseAiGuardSmokeTests):
    pass

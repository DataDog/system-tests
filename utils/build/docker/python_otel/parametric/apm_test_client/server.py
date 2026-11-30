"""PARAMETRIC test server for the upstream OpenTelemetry Python SDK.

No Datadog library is installed. Like the zero-code setup of customers, the server is started with
opentelemetry-instrument (opentelemetry-distro), which sets up the SDK from the standard OTEL_* environment variables
(OTEL_TRACES_EXPORTER, OTEL_EXPORTER_OTLP_*, OTEL_SERVICE_NAME...). This code must only use the OpenTelemetry API.

The HTTP interface is described in docs/understand/weblogs/parametric_weblog.md, and the reference implementation is
utils/build/docker/python/parametric/apm_test_client/server.py.
"""

# Starlette's synchronous endpoints access this public submodule through anyio.
# Recent AnyIO releases no longer populate it on importing the parent package.
import anyio.to_thread  # noqa: F401
from fastapi import FastAPI


app = FastAPI(
    title="OpenTelemetry Python SDK test server",
    description="PARAMETRIC test server using only the upstream OpenTelemetry Python SDK, without any Datadog library.",
)

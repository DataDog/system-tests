FROM python:3.11-slim

WORKDIR /app

# curl reads the Prometheus endpoint in tests/parametric/otel_env_vars/test_otel_metrics_exporter.py, and downloads the
# sources of the dev version of the SDK in install_opentelemetry.sh
RUN apt-get update && apt-get -y install --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

# The latest release of the SDK, or the dev version given by binaries/ (see docs/execute/binaries.md)
COPY utils/build/docker/python_otel/parametric/install_opentelemetry.sh utils/build/docker/python_otel/parametric/requirements.txt utils/build/docker/python_otel/parametric/opentelemetry.txt binaries* /binaries/
RUN /binaries/install_opentelemetry.sh

# read by the PARAMETRIC scenario to know the tested version
RUN python3.11 -c "from importlib.metadata import version; print(version('opentelemetry-sdk'))" > SYSTEM_TESTS_LIBRARY_VERSION

COPY utils/build/docker/python_otel/parametric/apm_test_client apm_test_client

# The logging instrumentation would attach its OpenTelemetry handler to the root logger, which also exports the logs of
# the SDK itself: when an export fails, its warnings are exported too, and a logs force_flush never returns. The server
# attaches the handler to the loggers it creates instead.
ENV OTEL_PYTHON_LOG_AUTO_INSTRUMENTATION=false

# Like a containerized customer, expose the Prometheus endpoint (OTEL_METRICS_EXPORTER=prometheus) to scrapers. The
# default host, localhost, resolves to ::1 only in this image, so 127.0.0.1 would not reach it.
ENV OTEL_EXPORTER_PROMETHEUS_HOST=0.0.0.0

# opentelemetry-instrument configures the SDK from the OTEL_* environment variables, like the zero-code setup of
# customers. opentelemetry-bootstrap is not run on purpose: instrumenting the server itself would add spans to tests.
CMD ["opentelemetry-instrument", "python3.11", "-m", "apm_test_client"]

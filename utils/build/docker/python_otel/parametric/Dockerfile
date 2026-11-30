FROM python:3.11-slim

WORKDIR /app

COPY utils/build/docker/python_otel/parametric/requirements.txt requirements.txt
RUN python3.11 -m pip install --no-cache-dir -r requirements.txt

# read by the PARAMETRIC scenario to know the tested version
RUN python3.11 -c "from importlib.metadata import version; print(version('opentelemetry-sdk'))" > SYSTEM_TESTS_LIBRARY_VERSION

COPY utils/build/docker/python_otel/parametric/apm_test_client apm_test_client

# opentelemetry-instrument configures the SDK from the OTEL_* environment variables, like the zero-code setup of
# customers. opentelemetry-bootstrap is not run on purpose: instrumenting the server itself would add spans to tests.
CMD ["opentelemetry-instrument", "python3.11", "-m", "apm_test_client"]

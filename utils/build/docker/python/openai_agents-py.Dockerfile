FROM system_tests_base_python_openai_agents_py

# BuildKit's docker-container driver (used in GitLab CI) injects OTEL_TRACES_EXPORTER=otlp and a unix:// gRPC
# endpoint into RUN steps. Tracers honoring it can fail at build time. ARG only applies at build time.
ARG OTEL_TRACES_EXPORTER=none

ARG FRAMEWORK_VERSION

WORKDIR /app

RUN if [ "$FRAMEWORK_VERSION" = "latest" ]; then \
        python -m pip install --retries 10 --timeout 120 openai-agents; \
    else \
        python -m pip install --retries 10 --timeout 120 openai-agents==$FRAMEWORK_VERSION; \
    fi

COPY utils/build/docker/python/openai_agents_app/system_tests_library_version.sh system_tests_library_version.sh
COPY utils/build/docker/python/install_ddtrace.sh binaries* /binaries/

RUN /binaries/install_ddtrace.sh
RUN mkdir /integration-framework-tracer-logs

CMD ["ddtrace-run", "python", "-m", "integration_frameworks", "openai_agents"]

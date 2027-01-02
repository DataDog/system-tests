FROM system_tests_base_python_tornado

# BuildKit's docker-container driver (used in GitLab CI) injects OTEL_TRACES_EXPORTER=otlp and a unix:// gRPC
# endpoint into RUN steps. Tracers honoring it can fail at build time. ARG only applies at build time.
ARG OTEL_TRACES_EXPORTER=none

WORKDIR /app

ENV DD_TRACE_TORNADO_ENABLED=true
ENV DD_REMOTECONFIG_POLL_SECONDS=1

COPY utils/build/docker/python/install_ddtrace.sh binaries* /binaries/
RUN /binaries/install_ddtrace.sh

# Install OTel OTLP exporter for FFE metrics
RUN pip install opentelemetry-exporter-otlp-proto-http==1.40.0

COPY utils/build/docker/python/tornado/app.sh /app/app.sh
COPY utils/build/docker/python/tornado/main.py /app/main.py
COPY utils/build/docker/python/iast.py /app/iast.py

# docker startup
CMD ["./app.sh"]

# docker build -f utils/build/docker/python/tornado.Dockerfile -t test .
# docker run -ti -p 7777:7777 test

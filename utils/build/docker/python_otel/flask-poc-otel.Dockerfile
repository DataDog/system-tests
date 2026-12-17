FROM system_tests_base_python_flask_poc

#TODO RMM: Change docker flask-poc base to fix psycopg2 ( psycopg2-binary is not supported by open telemetry)
RUN apt update
RUN apt install -y libpq-dev python3-dev
RUN pip uninstall -y psycopg2-binary
RUN pip install psycopg2
#############

RUN pip install opentelemetry-distro[otlp]==0.49b0

WORKDIR /app
COPY binaries* /binaries/
# read by build.sh, to label the image with it, like the healthcheck reports it
RUN python -c "from opentelemetry.distro.version import __version__; open('/binaries/SYSTEM_TESTS_LIBRARY_VERSION', 'w').write(__version__)"

COPY utils/build/docker/python/flask /app
COPY utils/build/docker/python_otel/flask-poc-otel/app.py /app
COPY utils/build/docker/python_otel/flask-poc-otel/app.sh /app

RUN opentelemetry-bootstrap -a install
RUN pip freeze | grep opentelemetry

ENV OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
ENV FLASK_APP=app.py
CMD ["./app.sh"]


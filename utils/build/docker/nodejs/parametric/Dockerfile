# The base image holds the OS packages, bun, and the node_modules installed from parametric/package.json
FROM system_tests_base_nodejs_nodejs_parametric

WORKDIR /usr/app
COPY utils/build/docker/nodejs/parametric/*.js /usr/app/
COPY utils/build/docker/nodejs/parametric/*.sh /usr/app/

COPY utils/build/docker/nodejs/install_ddtrace.sh binaries* /binaries/
RUN /binaries/install_ddtrace.sh
RUN mkdir /parametric-tracer-logs

CMD ["./app.sh"]

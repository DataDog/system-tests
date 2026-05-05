FROM node:18.20.8-bookworm-slim

COPY --from=oven/bun:1.4.0 /usr/local/bin/bun /usr/local/bin/bun

RUN apt-get update && apt-get -y install bash curl git jq dumb-init \
  || sleep 60 && apt-get update && apt-get -y install bash curl git jq dumb-init

RUN node --version && npm --version && bun --version && curl --version
WORKDIR /usr/app
COPY utils/build/docker/nodejs/parametric/package.json utils/build/docker/nodejs/parametric/bun.lock /usr/app/
COPY utils/build/docker/nodejs/parametric/*.js /usr/app/
COPY utils/build/docker/nodejs/parametric/*.sh /usr/app/
COPY utils/build/docker/nodejs/parametric/npm/* /usr/app/

RUN bun install --frozen-lockfile --network-concurrency 8 --linker=hoisted

COPY utils/build/docker/nodejs/parametric/../install_ddtrace.sh binaries* /binaries/
RUN /binaries/install_ddtrace.sh
RUN mkdir /parametric-tracer-logs

CMD ["./app.sh"]

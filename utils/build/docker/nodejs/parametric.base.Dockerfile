FROM node:18.20.8-bookworm-slim

COPY --from=oven/bun:1.4.0 /usr/local/bin/bun /usr/local/bin/bun

RUN apt-get update && apt-get -y install bash curl git jq dumb-init \
  && rm -rf /var/lib/apt/lists/*

RUN node --version && npm --version && bun --version && curl --version

WORKDIR /usr/app

# Only the dependency files are inputs, so that editing the parametric app sources does not require a new base image.
COPY parametric/package.json ./
COPY parametric/bun.lock ./
RUN bun install --frozen-lockfile --network-concurrency 8 --linker=hoisted \
 && rm -rf /root/.bun

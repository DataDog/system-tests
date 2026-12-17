FROM system_tests_base_nodejs_nextjs

EXPOSE 7777

# Refresh the application route and dependencies baked into the base image.
COPY utils/build/docker/nodejs/nextjs/package.json utils/build/docker/nodejs/nextjs/bun.lock ./
COPY utils/build/docker/nodejs/nextjs/src/app/ffe ./src/app/ffe
COPY utils/build/docker/nodejs/nextjs/src/app/make_distant_call ./src/app/make_distant_call
COPY utils/build/docker/nodejs/nextjs/src/app/security ./src/app/security
COPY utils/build/docker/nodejs/nextjs/src/instrumentation.js ./src/instrumentation.js
RUN rm -rf node_modules \
 && bun install --frozen-lockfile --network-concurrency 8 --linker=hoisted

COPY utils/build/docker/nodejs/install_ddtrace.sh binaries* /binaries/
RUN /binaries/install_ddtrace.sh && rm -rf /root/.bun
RUN bun run build && rm -rf .next/cache
ENV DD_TRACE_HEADER_TAGS=user-agent

# docker startup
ENV DD_DATA_STREAMS_ENABLED=true
# Let src/instrumentation.js handle Next.js shutdown signals manually, as documented in:
# https://nextjs.org/docs/pages/guides/self-hosting#manual-graceful-shutdowns
# Support was added in https://github.com/vercel/next.js/pull/59117; this
# weblog is pinned to Next.js >=14.0.4 to support NEXT_MANUAL_SIG_HANDLE.
ENV NEXT_MANUAL_SIG_HANDLE=true
ENV PORT=7777
ENV HOSTNAME=0.0.0.0
COPY utils/build/docker/nodejs/app.sh app.sh
ENV NODE_OPTIONS="--import dd-trace/initialize.mjs"
ENV DD_INJECT_FORCE=true
RUN printf 'exec ./node_modules/.bin/next start\n' >> app.sh
CMD ["./app.sh"]

ARG DD_TRACE_C_IMAGE=install.datadoghq.com/apm-library-c-package:latest
ARG AUTO_INJECT_IMAGE=install.datadoghq.com/apm-inject-package:latest

# The base image is alpine:3.22 with oras, jq and zstd installed (see perl-mojolicious-packages.base.Dockerfile)
FROM system_tests_base_c_perl_mojolicious_packages AS packages

ARG DD_TRACE_C_IMAGE
ARG AUTO_INJECT_IMAGE
ARG TARGETARCH

RUN pull_package() { \
        reference="$1"; \
        output="$2"; \
        manifest="$(oras manifest fetch --platform "linux/${TARGETARCH}" "$reference")"; \
        digest="$(printf '%s' "$manifest" | jq -er '.layers[0].digest')"; \
        repository="${reference%:*}"; \
        mkdir -p "$output"; \
        oras blob fetch --output /tmp/package.tar.zst "${repository}@${digest}"; \
        zstd --decompress --stdout /tmp/package.tar.zst | tar -x -C "$output"; \
    }; \
    pull_package "$DD_TRACE_C_IMAGE" /packages/c; \
    pull_package "$AUTO_INJECT_IMAGE" /packages/inject-content; \
    injector_version="$(cat /packages/inject-content/version)"; \
    mkdir -p "/packages/inject/${injector_version}"; \
    cp -a /packages/inject-content/. "/packages/inject/${injector_version}/"; \
    ln -s "$injector_version" /packages/inject/stable

# The base image is debian:bookworm-slim with Perl and Mojolicious installed (see perl-mojolicious-runtime.base.Dockerfile)
FROM system_tests_base_c_perl_mojolicious_runtime

COPY --from=packages /packages/c/ /opt/datadog/apm/library/c/
COPY --from=packages /packages/inject/ /opt/datadog-packages/datadog-apm-inject/
# read by build.sh, to label the image with it, like the healthcheck reports it
COPY --from=packages /packages/c/version /binaries/SYSTEM_TESTS_LIBRARY_VERSION

WORKDIR /app
COPY utils/build/docker/c/perl-mojolicious/ /app/

ENV DD_INJECT_FORCE=true
ENV DD_INJECT_NATIVE=always
ENV DD_TRACE_HOOK_MODULES=socket
ENV DD_TRACE_128_BIT_TRACEID_GENERATION_ENABLED=true

EXPOSE 7777
CMD ["./app.sh"]

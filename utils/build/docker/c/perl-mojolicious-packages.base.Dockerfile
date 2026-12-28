FROM ghcr.io/oras-project/oras:v1.2.3 AS oras

FROM alpine:3.22

# Packages stage of the perl-mojolicious weblog: install the tools that fetch the dd-trace-c and injector OCI
# packages once, so that weblog builds don't depend on ghcr.io, Docker Hub or the Alpine mirrors
COPY --from=oras /bin/oras /usr/local/bin/oras

RUN apk add --no-cache jq zstd

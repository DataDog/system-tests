FROM rust:1.94.1-slim-bookworm AS builder

RUN apt-get update && apt-get install -y openssh-client git jq && rm -rf /var/lib/apt/lists/*

WORKDIR /usr/app
COPY utils/build/docker/rust/axum .
COPY utils/grpc/weblog.proto proto/weblog.proto
COPY utils/build/docker/rust/install_ddtrace.sh /binaries/install_ddtrace.sh

# Copy optional local tracer binary
COPY binaries/ /binaries/

RUN /binaries/install_ddtrace.sh

RUN --mount=type=cache,target=/usr/app/target/ \
    --mount=type=cache,target=/usr/local/cargo/registry/ \
    cargo build --release && cp ./target/release/weblog /usr/app/weblog

RUN bash system_tests_library_version.sh > /usr/app/SYSTEM_TESTS_LIBRARY_VERSION

FROM debian:bookworm-slim AS final

RUN apt-get update && apt-get install -y curl ca-certificates && rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/app/weblog /app/weblog
COPY --from=builder /usr/app/SYSTEM_TESTS_LIBRARY_VERSION /binaries/SYSTEM_TESTS_LIBRARY_VERSION
COPY utils/build/docker/rust/axum/app.sh /app/app.sh
RUN chmod +x /app/app.sh

WORKDIR /app
EXPOSE 7777 7778
CMD ["./app.sh"]

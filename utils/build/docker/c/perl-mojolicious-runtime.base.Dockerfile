FROM debian:bookworm-slim

# Runtime stage of the perl-mojolicious weblog: install Perl and Mojolicious once, so that weblog builds don't
# depend on Docker Hub or the Debian mirrors
RUN apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=3 update \
    && apt-get install --yes --no-install-recommends ca-certificates curl libio-socket-ip-perl libmojolicious-perl perl \
    && rm -rf /var/lib/apt/lists/*

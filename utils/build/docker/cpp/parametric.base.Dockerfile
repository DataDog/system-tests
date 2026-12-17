ARG TARGETARCH
FROM datadog/docker-library:dd-trace-cpp-ci-23768e9-${TARGETARCH}

# Install build dependencies once so parametric shards do not need the Ubuntu mirror.
RUN apt-get update \
 && apt-get -y install pkg-config libabsl-dev curl jq \
 && rm -rf /var/lib/apt/lists/*

# Download dd-trace-cpp's FetchContent dependencies once so parametric shards do not need GitHub.
# parametric/fetchcontent_args.sh makes the dd-trace-cpp build use them.
COPY parametric.fetchcontent-deps.txt /fetchcontent-deps/deps.txt
RUN grep -v '^#' /fetchcontent-deps/deps.txt | while read -r name url sha256; do \
      curl -fsSL --retry 5 "$url" -o /tmp/dep.tar.gz \
      && echo "$sha256  /tmp/dep.tar.gz" | sha256sum -c - \
      && mkdir -p "/fetchcontent-deps/$name" \
      && tar -xzf /tmp/dep.tar.gz -C "/fetchcontent-deps/$name" --strip-components=1 \
      && rm /tmp/dep.tar.gz \
      || exit 1; \
    done

# Runtime stage of the parametric test client: pulled from MCR and given curl once here, so that parametric
# shards depend neither on mcr.microsoft.com nor on the Debian mirrors.
FROM mcr.microsoft.com/dotnet/aspnet:8.0

RUN apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=3 update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
